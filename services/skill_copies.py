"""Which copy of a skill runs when it is installed more than once.

A Wingman knows a skill by the `name` in its manifest. Two folders can carry
the same one, usually a new version unpacked next to the old (#597). Run both,
and everything happens twice; so one runs, and the client shows the other as a
copy that can be removed.
"""

import re
from dataclasses import dataclass
from typing import Iterable, Optional


@dataclass(frozen=True)
class SkillCopy:
    folder: str
    name: Optional[str]
    module: Optional[str]
    version: Optional[str]
    is_custom: bool
    can_run: bool
    """False for a skill the catalog refuses to load."""


def module_folder(module: Optional[str]) -> Optional[str]:
    """'skills.star_head.main' -> 'star_head': where Core looks for the code
    and under which it saves the settings, whatever folder the manifest is in."""
    parts = str(module or "").split(".")
    return parts[-2] if len(parts) > 1 else None


def _rank(copy: SkillCopy) -> tuple:
    return (
        # Another folder's code would run under this manifest.
        module_folder(copy.module) == copy.folder,
        copy.can_run,
        # The user's own skill overrides the one Core brings.
        copy.is_custom,
        [int(number) for number in re.findall(r"\d+", str(copy.version or ""))],
    )


def find_duplicates(copies: Iterable[SkillCopy]) -> dict[str, str]:
    """The folder of every copy that does not run, with the one that runs
    instead."""
    by_name: dict[str, list[SkillCopy]] = {}
    for copy in copies:
        if copy.name:
            by_name.setdefault(copy.name, []).append(copy)

    duplicates = {}
    for group in by_name.values():
        # By folder first: max() keeps the first of equals, and the order in
        # which the disk lists them must not decide.
        running = max(sorted(group, key=lambda copy: copy.folder), key=_rank)
        duplicates.update(
            {copy.folder: running.folder for copy in group if copy is not running}
        )
    return duplicates
