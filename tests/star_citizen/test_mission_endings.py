"""How a contract leaves the list of active missions.

Star Citizen 5.0 no longer shows "Contract Complete / Failed / Withdrawn" on the HUD. The log tells the end of a
mission in its own lines (MissionEnded, EndMission, PlayerLeft), which carry the mission's id but not its name. And
no mission survives leaving the universe: joining it again starts with none. The lines are from a 5.0 Game.log.
"""

from services.sc_gamelog.reader import Instructions, Reader, bundled_bytes
from services.sc_gamelog.state import State

MISSION = "7983642c-0984-4b58-b648-c69ea3e10aaf"
SALVAGE = "a935b3ca-d4f4-4c68-9cf8-a8e1541a2b4f"
GEID = "200000000001"

CHARACTER = (
    "<2026-12-23T09:01:22.503Z> [Notice] <AccountLoginCharacterStatus_Character> Character: createdAt 1797679420442 - "
    f"updatedAt 1797679420846 - geid {GEID} - accountId 1 - name TestPilot - state STATE_CURRENT [Team_GameServices]"
)
JOIN = (
    "<2026-12-23T09:02:34.494Z> [Notice] <Join PU> address[10.0.0.1] port[64358] shard[pub_euw1b_13459838_130] "
    "locationId[562954248454145] [Team_GameServices][GIM][Matchmaking]"
)
JOIN_AGAIN = (
    "<2026-12-23T13:07:39.062Z> [Notice] <Join PU> address[10.0.0.2] port[64363] shard[pub_euw1b_13459838_240] "
    "locationId[1407379178586113] [Team_GameServices][GIM][Matchmaking]"
)


def accepted(mission, name, at="10:06:46.754"):
    return (
        f'<2026-12-23T{at}Z> [Notice] <SHUDEvent_OnNotification> Added notification "Contract Accepted:  {name}: " '
        f"[23] to queue. New queue size: 1, MissionId: [{mission}], ObjectiveId: [] "
        "[Team_CoreGameplayFeatures][Missions][Comms]"
    )


def hud_complete(mission, name, at="10:28:43.400"):
    return accepted(mission, name, at).replace("Contract Accepted", "Contract Complete")


def ended(mission, state, at="10:28:43.491"):
    return (
        f"<2026-12-23T{at}Z> [Notice] <MissionEnded> Received MissionEnded push message for: mission_id {mission} - "
        f"mission_state MISSION_STATE_{state} [Team_GameServices][Missions]"
    )


def end_mission(mission, player, completion, reason, at="10:28:43.491"):
    return (
        f"<2026-12-23T{at}Z> [Notice] <EndMission> Ending mission for player. MissionId[{mission}] Player[{player}] "
        f"PlayerId[{GEID}] CompletionType[{completion}] Reason[{reason}] [Team_MissionFeatures][Missions]"
    )


def player_left(mission, player_id, at="12:34:46.875"):
    return (
        f"<2026-12-23T{at}Z> [Notice] <PlayerLeft> Received PlayerLeft push message for: mission_id {mission} - "
        f"player_id {player_id} [Team_GameServices][Missions]"
    )


class Log:
    """Reads log lines with the rules Core ships, as the service does."""

    def __init__(self):
        instructions = Instructions.load(bundled_bytes())
        self.reader = Reader(instructions)
        self.state = State(instructions.data["lookups"])
        self.n = 0
        self.read(CHARACTER, JOIN)

    def read(self, *lines):
        told = []
        for line in lines:
            event = self.reader.parse(line)
            if event is None or event.errors:
                continue
            self.n += 1
            for row in self.state.apply(event, f"o{self.n}", "g"):
                told.append((row["event_type"], row["data"].get("mission_name")))
        return told

    @property
    def active(self):
        return [mission["name"] for mission in self.state.data["active_missions"].values()]


def test_a_completed_mission_leaves_the_list_and_is_told_by_name():
    log = Log()
    log.read(accepted(MISSION, "Secure Site"))
    assert log.read(
        ended(MISSION, "COMPLETED"), end_mission(MISSION, "TestPilot", "Complete", "Mission Ended")
    ) == [("mission_complete", "Secure Site")]
    assert log.active == []


def test_a_failed_mission_leaves_the_list():
    log = Log()
    log.read(accepted(MISSION, "Secure Site"))
    assert log.read(ended(MISSION, "FAILED")) == [("mission_failed", "Secure Site")]
    assert log.active == []


def test_a_withdrawn_mission_leaves_the_list():
    log = Log()
    log.read(accepted(MISSION, "A Call to Arms"))
    assert log.read(ended(MISSION, "WITHDRAWN")) == [("mission_withdrawn", "A Call to Arms")]
    assert log.active == []


def test_an_abandoned_mission_leaves_the_list():
    log = Log()
    log.read(accepted(MISSION, "Secure Site"))
    assert log.read(end_mission(MISSION, "TestPilot", "Abandon", "Player left")) == [
        ("mission_withdrawn", "Secure Site")
    ]
    assert log.active == []


def test_the_player_leaving_a_mission_takes_it_off_the_list():
    log = Log()
    log.read(accepted(SALVAGE, "Claim #85379: Esperia Prowler Salvage Rights"))
    assert log.read(player_left(SALVAGE, GEID)) == [
        ("mission_withdrawn", "Claim #85379: Esperia Prowler Salvage Rights")
    ]
    assert log.active == []


def test_another_player_leaving_a_shared_mission_changes_nothing():
    log = Log()
    log.read(accepted(SALVAGE, "Claim #85379"))
    assert log.read(
        player_left(SALVAGE, "200000000002"), end_mission(SALVAGE, "SomeoneElse", "Abandon", "Player left")
    ) == []
    assert log.active == ["Claim #85379"]


def test_the_end_of_a_mission_nobody_accepted_is_not_told():
    assert Log().read(ended(MISSION, "COMPLETED"), player_left(SALVAGE, GEID)) == []


def test_an_end_shown_on_the_hud_too_is_told_once():
    for lines in (
        (hud_complete(MISSION, "Secure Site"), ended(MISSION, "COMPLETED")),
        (ended(MISSION, "COMPLETED"), hud_complete(MISSION, "Secure Site")),
    ):
        log = Log()
        log.read(accepted(MISSION, "Secure Site"))
        assert log.read(*lines) == [("mission_complete", "Secure Site")]


def test_joining_the_universe_again_starts_without_missions():
    log = Log()
    log.read(accepted(MISSION, "A Call to Arms"), accepted(SALVAGE, "Claim #85379", "10:08:44.609"))
    log.read(JOIN_AGAIN)
    assert log.active == []
    # A mission accepted after that is counted.
    log.read(accepted(MISSION, "A Call to Arms", "13:10:00.000"))
    assert log.active == ["A Call to Arms"]


def test_the_huds_highlights_do_not_get_into_names_and_objectives():
    log = Log()
    objective = accepted(SALVAGE, "Go to <EM3>Sector 2</EM3>").replace("Contract Accepted", "New Objective")

    log.read(accepted(SALVAGE, "Locate Missing Family Member <EM4>[200 Rep]</EM4>"), objective)

    mission = log.state.data["active_missions"][SALVAGE]
    assert mission["name"] == "Locate Missing Family Member [200 Rep]"
    assert mission["objectives"] == ["Go to Sector 2"]
