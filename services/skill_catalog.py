"""SkillCatalog — Core-global, static pre-flight gate for skills.

Scans every available skill manifest ONCE at startup and assigns an eligibility verdict
without instantiating or activating anything. Per-Wingman managers consume the eligible set.
Pure data + dedup; broadcasting is done by WingmanCore.
"""

import hashlib
from dataclasses import dataclass, replace
from enum import Enum
from typing import Optional

from api.interface import SkillConfig
from services.module_manager import ModuleManager
from services.platform_utils import normalize_platform
from services.printr import Printr
from services.skill_copies import SkillCopy, find_duplicates
from api.enums import LogType

SKILL_API_VERSION = 3
SUPPORTED_SKILL_API_VERSIONS = {3}

printr = Printr()


class SkillVerdict(str, Enum):
    OK = "ok"
    LEGACY = "legacy"      # missing / unsupported api_version
    INVALID = "invalid"    # unreadable manifest or failed import probe


_VERDICT_TO_OUTCOME = {
    SkillVerdict.OK: "ok",
    SkillVerdict.LEGACY: "legacy_v2",
    SkillVerdict.INVALID: "quarantined",
}


# Custom skills whose job Core took over. They would run next to Core and do
# everything twice, so they never load, whatever version is installed. Where a
# bundled skill has the same folder, the bundled one wins
# (ModuleManager.read_available_skill_configs).
REPLACED_BY_CORE = {
    "sc_log_reader": "replaced by Core's Star Citizen log reader",
    "sc_log_reader_2": "replaced by Core's Star Citizen log reader",
    "sc_accountant": "replaced by the bundled Star Citizen Accountant",
    "hud": "replaced by Core's own HUD (HUD profiles in the settings)",
}


def _is_boolean(prop) -> bool:
    kind = getattr(prop, "property_type", None)
    return getattr(kind, "value", kind) == "boolean"


def property_group_problems(config: SkillConfig) -> list[str]:
    """Mistakes in a skill's groups. The UI works around each of them."""
    groups = config.property_groups or []
    props = {prop.id: prop for prop in config.custom_properties or []}
    known = {group.id for group in groups}
    problems = [
        f"setting '{prop.id}' names the group '{prop.group}', which property_groups "
        "does not define with an id and a name. It is shown ungrouped."
        for prop in props.values()
        if prop.group and prop.group not in known
    ]
    problems += [
        f"group '{group.id}' is switched by '{group.toggle}', which is no boolean "
        "setting of the skill. The group has no switch in its heading."
        for group in groups
        if group.toggle and not _is_boolean(props.get(group.toggle))
    ]
    return problems


def _id_hash(folder: str) -> str:
    return hashlib.sha256(folder.encode("utf-8")).hexdigest()[:12]


@dataclass(frozen=True)
class SkillCatalogEntry:
    folder: str
    name: Optional[str]
    version: Optional[str]
    origin: str                 # "bundled" | "custom"
    api_version: Optional[int]
    verdict: SkillVerdict
    reason: str
    id_hash: str
    module: Optional[str] = None

    @property
    def outcome(self) -> str:
        return _VERDICT_TO_OUTCOME[self.verdict]


class SkillCatalog:
    """Process-wide singleton (house pattern, like Printr/SecretKeeper)."""

    _instance: "SkillCatalog | None" = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._entries = []
            cls._instance._duplicates = {}  # folder -> folder that runs instead
            cls._instance._runtime_outcomes = {}  # id_hash -> dict (deduped)
        return cls._instance

    # ---- scanning ----

    def scan(self) -> list[SkillCatalogEntry]:
        """Scan all available skills and compute verdicts. Idempotent per boot."""
        self._entries = []
        self._runtime_outcomes = {}
        for folder, config_path, is_custom, _is_local in ModuleManager.read_available_skill_configs():
            self._entries.append(self._evaluate(folder, config_path, is_custom))
        self._update_duplicates()

        ok = [e.folder for e in self._entries if e.verdict == SkillVerdict.OK]
        skipped = [(e.folder, e.verdict.value) for e in self._entries if e.verdict != SkillVerdict.OK]
        printr.print(
            f"SkillCatalog: {len(ok)} eligible, {len(skipped)} skipped {skipped}",
            color=LogType.INFO, server_only=True,
        )
        return self._entries

    def rescan_folder(self, folder: str) -> None:
        """Look at one folder again after it was added, replaced or removed."""
        self._entries = [e for e in self._entries if e.folder != folder]
        self._runtime_outcomes.pop(_id_hash(folder), None)
        for found, config_path, is_custom, _is_local in ModuleManager.read_available_skill_configs():
            if found == folder:
                self._entries.append(self._evaluate(folder, config_path, is_custom))
        self._update_duplicates()

    def _update_duplicates(self) -> None:
        self._duplicates = find_duplicates(
            SkillCopy(
                folder=e.folder,
                name=e.name,
                module=e.module,
                version=e.version,
                is_custom=e.origin == "custom",
                can_run=e.verdict == SkillVerdict.OK,
            )
            for e in self._entries
        )
        for folder, running in self._duplicates.items():
            entry = self.entry_for_folder(folder)
            printr.print(
                f"Skill '{entry.name}' is installed twice: '{running}' runs, "
                f"'{folder}' does not. One of the two folders can go.",
                color=LogType.WARNING, server_only=True,
            )

    def _evaluate(self, folder: str, config_path: str, is_custom: bool) -> SkillCatalogEntry:
        raw = ModuleManager.read_config(config_path)
        entry = self._judge(folder, raw, is_custom)
        return replace(entry, module=raw.get("module")) if raw else entry

    def _judge(self, folder: str, raw: Optional[dict], is_custom: bool) -> SkillCatalogEntry:
        origin = "custom" if is_custom else "bundled"
        h = _id_hash(folder)

        if is_custom and folder in REPLACED_BY_CORE:
            return SkillCatalogEntry(folder, None, None, origin, None,
                                     SkillVerdict.INVALID, REPLACED_BY_CORE[folder], h)

        if not raw:
            return SkillCatalogEntry(folder, None, None, origin, None,
                                     SkillVerdict.INVALID, "manifest unreadable", h)

        name = raw.get("name")
        version = raw.get("version")
        api_version = raw.get("api_version")

        if api_version is None:
            return SkillCatalogEntry(folder, name, version, origin, None,
                                     SkillVerdict.LEGACY, "missing api_version (pre-v3)", h)
        if api_version not in SUPPORTED_SKILL_API_VERSIONS:
            return SkillCatalogEntry(folder, name, version, origin, api_version,
                                     SkillVerdict.LEGACY, f"unsupported api_version {api_version}", h)

        try:
            config = SkillConfig(**raw)
        except Exception as e:
            return SkillCatalogEntry(folder, name, version, origin, api_version,
                                     SkillVerdict.INVALID, f"invalid manifest: {e}", h)

        for problem in property_group_problems(config):
            printr.print(f"Skill '{folder}': {problem}", color=LogType.WARNING, server_only=True)

        if config.platforms and normalize_platform() not in config.platforms:
            return SkillCatalogEntry(folder, name, version, origin, api_version,
                                     SkillVerdict.OK,
                                     f"eligible; import probe skipped (platform {config.platforms})", h)

        try:
            ModuleManager.probe_import(config)
        except Exception as e:
            return SkillCatalogEntry(folder, name, version, origin, api_version,
                                     SkillVerdict.INVALID, f"import probe failed: {e}", h)

        return SkillCatalogEntry(folder, name, version, origin, api_version,
                                 SkillVerdict.OK, "ok", h)

    # ---- consumers ----

    def entries(self) -> list[SkillCatalogEntry]:
        return list(self._entries)

    def eligible_folders(self) -> set[str]:
        return {e.folder for e in self._entries if e.verdict == SkillVerdict.OK}

    def ineligible_skill_names(self) -> set[str]:
        """Skill class names that are NOT eligible (legacy/invalid). Used to auto-disable
        them from Wingman configs. Excludes entries with no name, and copies that do not
        run: the name stands for the copy that does."""
        return {e.name for e in self._running() if e.verdict != SkillVerdict.OK and e.name}

    def ineligible_folders(self) -> set[str]:
        """Skill FOLDER names that are NOT eligible. Needed next to
        ineligible_skill_names() because `discoverable_skills` stores skill names
        while a Wingman's `skills` entries are addressed by module/folder."""
        return {e.folder for e in self._entries if e.verdict != SkillVerdict.OK}

    def _running(self) -> list[SkillCatalogEntry]:
        return [e for e in self._entries if e.folder not in self._duplicates]

    def is_duplicate(self, folder: str) -> bool:
        """Whether another copy of the skill runs instead of this one."""
        return folder in self._duplicates

    def is_eligible(self, folder: str) -> bool:
        return folder in self.eligible_folders()

    def entry_for_folder(self, folder: str) -> SkillCatalogEntry | None:
        return next((e for e in self._entries if e.folder == folder), None)

    # ---- per-Wingman runtime failures (deduped by id_hash) ----

    def record_runtime_failure(self, folder: str, error: str) -> dict | None:
        """Called by WingmanSkillManager when an eligible skill crashes at
        instantiate/prepare/activate. Returns the telemetry record the FIRST time
        a given skill fails this boot, else None (deduped)."""
        h = _id_hash(folder)
        if h in self._runtime_outcomes:
            return None
        entry = self.entry_for_folder(folder)
        record = {
            "skill": (entry.name if entry else None) or folder,
            "version": entry.version if entry else None,
            "origin": entry.origin if entry else "custom",
            "outcome": "failed",
            "api_version": entry.api_version if entry else None,
            "id_hash": h,
        }
        self._runtime_outcomes[h] = record
        return record

    def current_records(self) -> list[dict]:
        """Scan verdicts with this boot's runtime failures folded in.

        The same records WingmanCore broadcasts, but as a snapshot a client can
        ask for. The broadcast only happens once, while the tower initializes -
        a client that reloads after that has no way to learn why a skill is off.
        """
        by_hash = {rec["id_hash"]: rec for rec in self.telemetry_records()}
        for rec in self._runtime_outcomes.values():
            by_hash[rec["id_hash"]] = rec
        return list(by_hash.values())

    def telemetry_records(self) -> list[dict]:
        """Scan verdicts (one per skill) as telemetry records. The client looks
        them up by name, so a copy that does not run has none."""
        return [
            {
                "skill": e.name or e.folder,
                "version": e.version,
                "origin": e.origin,
                "outcome": e.outcome,
                "api_version": e.api_version,
                "id_hash": e.id_hash,
            }
            for e in self._running()
        ]

    def drain_runtime_records(self) -> list[dict]:
        """The runtime-failure records recorded so far. They stay recorded, because
        current_records() still reports them to a client that connects later."""
        records = list(self._runtime_outcomes.values())
        return records
