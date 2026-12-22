"""Game.log lines and helpers the Star Citizen tests share."""

import asyncio
from pathlib import Path

FIRST = "<2026-09-28T10:00:00.000Z> Log started on Mon Sep 28 10:00:00 2026\n"
LOGIN = "<2026-09-28T10:00:01.000Z> User Login Success Handle[TestPilot]\n"
ARMISTICE = (
    '<2026-09-28T10:00:02.000Z> [Notice] <SHUDEvent> Added notification '
    '"Entering Armistice Zone" [3] to queue.\n'
)
CONTRACT = (
    '<2026-09-28T10:00:03.000Z> [Notice] <SHUDEvent> Added notification '
    '"Contract Accepted: Big Delivery: " [3] to queue. MissionId[abc-123]\n'
)

INJURY = (
    '<2026-09-28T10:00:05.000Z> [Notice] <SHUDEvent_OnNotification> Added notification '
    '"Minor Injury Detected - Left arm - Tier 3 Treatment Required : " [39] to queue. New queue size: 1, '
    'MissionId: [00000000-0000-0000-0000-000000000000], ObjectiveId: []\n'
)
NEW_BODY = (
    "<2026-09-28T10:04:16.512Z> [Notice] <Adding non kept item "
    "[CSCActorCorpseUtils::PopulateItemPortForItemRecoveryEntitlement]> Item 'body_01_noMagicPocket_1001 - "
    "Class(body_01_noMagicPocket) - Context(Streamable Runtime-spawned) - Socpak()', Recorded data is: Port Name "
    "'Body_ItemPort', Class GUID: 'dbaa8a7d-755f-4104-8b24-7b58fd1e76f6', KeptId: '1001' "
    "[Team_CoreGameplayFeatures][Unknown]\n"
)
"""One of the about 45 lines the game writes at once when the player died and gets a new body."""


def write_game_log(tmp_path, *lines) -> Path:
    log = tmp_path / "game" / "LIVE" / "Game.log"
    log.parent.mkdir(parents=True)
    log.write_text("".join(lines))
    return log


async def until(condition, seconds=5.0):
    for _ in range(int(seconds / 0.02)):
        if condition():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition not reached")
