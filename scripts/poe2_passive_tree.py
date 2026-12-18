#!/usr/bin/env python3
"""Write services/poe2/data/passive-tree.json.gz: the part of GGG's official
passive tree export that the passive tree coach needs.

    python scripts/poe2_passive_tree.py            # downloads data.json from GitHub
    python scripts/poe2_passive_tree.py --file data.json [--commit <sha>]

The export is https://github.com/grindinggear/poe2-skilltree-export (Grinding
Gear Games' own, `data.json`, about 5 MB). Only needed after a game patch;
Core reads the gzip file.

Output (gzip JSON):
- "nodes": node id (GGG's skill id, as Mobalytics, Maxroll and Path of Building
  use it) -> {"n": name, "k": kind, "s": stat lines, "x", "y": position,
  "c": neighbour ids, "a": ascendancy name (ascendancy nodes only),
  "i": the node's text id ("strength37"), the one Client.txt logs when the
  player allocates or refunds it,
  "arc": {neighbour id: [cx, cy]} for edges the game draws as an arc}.
  kind: "normal", "notable", "keystone", "mastery", "jewel", "attribute",
  "start" (a class start). Stat lines without the game's markup
  ("[Hit|Hits]" -> "Hits").
- "classes": class name -> {"start": node id, "ascendancies": [names]}.
- "ascendancies": ascendancy name -> {"class": class name, "start": node id}.
- "overrides": class or ascendancy name -> {node id: {"n", "s"}}: nodes that
  show another passive for that class (the Witch's "Spell Damage" is "Spell
  and Minion Damage").
- "source", "commit", "written".

Positions: the export has x/y per node (y grows downward, as on screen). A
node without them gets group position + orbit radius at its orbit angle, with
the radii and node counts per orbit that Path of Building uses for PoE2; they
reproduce the export's own positions to about one unit.

The data is Grinding Gear Games' (docs/poe2.md, Passive tree coach).
"""

from __future__ import annotations

import argparse
import datetime
import gzip
import json
import math
import os
import re
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

OUT = os.path.join(REPO_ROOT, "services", "poe2", "data", "passive-tree.json.gz")
REPO = "grindinggear/poe2-skilltree-export"
DATA_URL = f"https://raw.githubusercontent.com/{REPO}/main/data.json"
COMMIT_URL = f"https://api.github.com/repos/{REPO}/commits/main"

ORBIT_RADII = [0, 82, 162, 335, 493, 662, 846, 251, 1080, 1322]
ORBIT_NODES = [1, 12, 24, 24, 72, 72, 72, 24, 72, 144]
_MARKUP = re.compile(r"\[([^\]|]*)(?:\|([^\]]*))?\]")


def user_agent() -> str:
    from services.system_manager import LOCAL_VERSION

    return f"WingmanAI/{LOCAL_VERSION} (+https://www.wingman-ai.com)"


def download() -> tuple[dict, str | None]:
    import httpx

    headers = {"User-Agent": user_agent()}
    with httpx.Client(headers=headers, timeout=60, follow_redirects=True) as client:
        response = client.get(DATA_URL)
        response.raise_for_status()
        commit = None
        try:
            answer = client.get(COMMIT_URL, headers={"Accept": "application/vnd.github+json"})
            if answer.status_code == 200:
                commit = answer.json().get("sha")
        except httpx.HTTPError:
            pass
        return response.json(), commit


def plain(stat: str) -> str:
    return _MARKUP.sub(lambda m: m.group(2) or m.group(1), stat)


def position(node: dict, groups: dict) -> tuple[int, int]:
    if "x" in node and "y" in node:
        return round(node["x"]), round(node["y"])
    group = groups.get(str(node.get("group")))
    if not group:
        return 0, 0
    orbit = node.get("orbit") or 0
    radius = ORBIT_RADII[orbit] if orbit < len(ORBIT_RADII) else 0
    count = ORBIT_NODES[orbit] if orbit < len(ORBIT_NODES) else 1
    angle = 2 * math.pi * (node.get("orbitIndex") or 0) / count
    return round(group["x"] + radius * math.sin(angle)), round(group["y"] - radius * math.cos(angle))


def kind(node: dict) -> str:
    if node.get("classStartIndex") is not None:
        return "start"
    if node.get("isKeystone"):
        return "keystone"
    if node.get("isMastery"):
        return "mastery"
    if node.get("isJewelSocket"):
        return "jewel"
    if node.get("isGenericAttribute"):
        return "attribute"
    if node.get("isNotable"):
        return "notable"
    return "normal"


def derive(export: dict, commit: str | None = None) -> dict:
    groups = export.get("groups") or {}
    raw = {k: v for k, v in (export.get("nodes") or {}).items() if k != "root" and "skill" in v}

    ascendancy_names: dict[str, str] = {}
    classes: dict[str, dict] = {}
    ascendancies: dict[str, dict] = {}
    overrides: dict[str, dict] = {}
    skill_overrides = export.get("skillOverrides") or {}

    def override_map(pairs) -> dict:
        out = {}
        for node_id, skill in (pairs or {}).items() if isinstance(pairs, dict) else []:
            o = skill_overrides.get(str(skill))
            if o and str(node_id) in raw:
                out[str(node_id)] = {"n": o.get("name") or "", "s": [plain(s) for s in o.get("stats") or []]}
        return out

    for index, c in enumerate(export.get("classes") or []):
        name = c.get("name")
        start = next(
            (int(k) for k, n in raw.items() if index in (n.get("classStartIndex") or [])), None
        )
        names = []
        for a in c.get("ascendancies") or []:
            if not a.get("id"):
                continue
            a_name = (a.get("name") or "").strip() or a["id"]
            ascendancy_names[a["id"]] = a_name
            names.append(a_name)
            ascendancies[a_name] = {"class": name, "start": None}
            mapped = override_map(a.get("overridePairs"))
            if mapped:
                overrides[a_name] = mapped
        classes[name] = {"start": start, "ascendancies": names}
        mapped = override_map(c.get("overridePairs"))
        if mapped:
            overrides[name] = mapped

    nodes: dict[str, dict] = {}
    for key, n in raw.items():
        x, y = position(n, groups)
        neighbours = sorted(
            {int(o) for o in (n.get("out") or []) + (n.get("in") or []) if o in raw}, key=int
        )
        entry = {"n": (n.get("name") or "").strip(), "k": kind(n), "s": [plain(s) for s in n.get("stats") or []],
                 "x": x, "y": y, "c": neighbours}  # fmt: skip
        if n.get("id"):
            entry["i"] = n["id"]
        if n.get("ascendancyId"):
            a_name = ascendancy_names.get(n["ascendancyId"], n["ascendancyId"])
            entry["a"] = a_name
            if n.get("isAscendancyStart") and a_name in ascendancies:
                ascendancies[a_name]["start"] = int(key)
                entry["n"] = entry["n"] or a_name
        arcs = {
            str(c["to"]): [round(c["orbitX"]), round(c["orbitY"])]
            for c in n.get("connections") or []
            if c.get("orbit") and str(c.get("to")) in raw and "orbitX" in c
        }
        if arcs:
            entry["arc"] = arcs
        nodes[key] = entry

    return {
        "source": f"https://github.com/{REPO}",
        "commit": commit,
        "written": datetime.date.today().isoformat(),
        "nodes": nodes,
        "classes": classes,
        "ascendancies": ascendancies,
        "overrides": overrides,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--file", help="a downloaded data.json instead of fetching it")
    parser.add_argument("--commit", help="the export's commit, with --file")
    parser.add_argument("--out", default=OUT)
    args = parser.parse_args()
    if args.file:
        with open(args.file, "r", encoding="utf-8") as f:
            export, commit = json.load(f), args.commit
    else:
        export, commit = download()
    derived = derive(export, commit)
    payload = json.dumps(derived, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    with gzip.GzipFile(args.out, "wb", compresslevel=9, mtime=0) as f:
        f.write(payload)
    sys.stdout.write(
        f"{len(derived['nodes'])} nodes, {len(derived['classes'])} classes -> {args.out} "
        f"({os.path.getsize(args.out) // 1024} KB, {len(payload) // 1024} KB unpacked)\n"
    )


if __name__ == "__main__":
    main()
