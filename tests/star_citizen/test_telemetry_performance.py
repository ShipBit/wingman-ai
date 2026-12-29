"""The game's debug statistics: in the live view as they are now, and as one sample a second for trends."""

from services.sc_telemetry import live, performance
from services.sc_telemetry.performance import PerformanceHistory


def debug_frame(**changes) -> dict:
    """A frame with the statistics as schema.raw_frame gives them: zeros are there, unset values are not."""
    debug = {
        "fps": 87.4, "frame_time_ms": 11.44, "main_thread_ms": 7.2, "render_thread_ms": 5.1, "gpu_ms": 9.8,
        "vram": {"used_mb": 9100, "budget_mb": 12000},
        "network": {"ping_ms": 42.0, "packet_loss_percent": 0.0, "bits_per_second_in": 256_000,
                    "bits_per_second_out": 64_000},
        "server": {"fps": 28.6, "min_frame_time_ms": 21.0, "max_frame_time_ms": 96.5, "hitch_count": 3},
        "universe_time_unix_ms": 1_700_000_000_000, "shard_id": "pub_euw1b_1234_010", "shard_name": "EU_WEST_010",
    }
    debug.update(changes)
    return {"game": {"state": "GAME_STATE_IN_GAME", "debug": {k: v for k, v in debug.items() if v is not None}}}


def played(frames: list[dict], start: float = 1000.0) -> PerformanceHistory:
    history = PerformanceHistory()
    for second, frame in enumerate(frames):
        history.sample(frame, start + second)
    return history


def series(trends: dict, field_id: str) -> dict:
    return next(entry for entry in trends["series"] if entry["id"] == field_id)


def test_the_live_view_shows_every_statistic_in_a_group_of_its_own():
    group = next(g for g in live.view(debug_frame()) if g["id"] == "performance")
    values = {f["id"]: f["value"] for f in group["fields"]}

    assert values == {
        "fps": "87 fps", "frame_ms": "11.4 ms", "main_ms": "7.2 ms", "render_ms": "5.1 ms", "gpu_ms": "9.8 ms",
        "vram": "9,100 MB", "ping": "42 ms", "packet_loss": "0.0%", "server_fps": "29 fps",
        "vram_budget": "12,000 MB", "net_in": "256 kbit/s", "net_out": "64 kbit/s",
        "server_frame_min": "21.0 ms", "server_frame_max": "96.5 ms", "server_hitches": "3",
        "universe_time": "2023-11-14 22:13:20", "shard": "EU_WEST_010", "shard_id": "pub_euw1b_1234_010",
    }


def test_without_the_games_option_the_view_has_no_such_group_and_no_panel_shows_it_by_itself():
    from services.sc_telemetry import situation

    assert "performance" not in {g["id"] for g in live.view({"game": {"state": "GAME_STATE_IN_GAME"}})}
    assert "performance" not in {slot["group"] for panel in situation.panels() for slot in panel["groups"]}


def test_a_trend_has_one_sample_a_second_with_what_it_is_now_and_its_lowest_average_and_highest():
    history = played([debug_frame(fps=fps) for fps in (60.0, 90.0, 30.0)])
    history.sample(debug_frame(fps=999.0), 1002.4)  # the same second again: no second sample

    trends = history.trends(now=1002.5, seconds=60)
    fps = series(trends, "fps")

    assert trends["state"] == "reporting" and trends["times"] == [1000.0, 1001.0, 1002.0]
    assert fps["values"] == [60.0, 90.0, 30.0]
    assert (fps["number"], fps["value"], fps["unit"]) == (30.0, "30 fps", "fps")
    assert (fps["minimum"], fps["average"], fps["maximum"]) == (30.0, 60.0, 90.0)
    assert series(trends, "net_in")["values"] == [256.0] * 3  # in the unit shown, kbit/s
    assert series(trends, "vram")["limit"] == 12000.0


def test_a_value_the_game_leaves_out_is_a_gap_and_never_zero():
    history = played([debug_frame(), debug_frame(gpu_ms=None, network=None, server=None), debug_frame()])

    trends = history.trends(now=1002.0)

    assert series(trends, "gpu_ms")["values"] == [9.8, None, 9.8]
    assert series(trends, "ping")["values"] == [42.0, None, 42.0]
    assert series(trends, "server_fps")["values"][1] is None
    assert series(trends, "packet_loss")["values"] == [0.0, None, 0.0]  # a real zero stays a zero
    assert series(trends, "ping")["minimum"] == 42.0


def test_only_the_time_span_asked_for_comes_back_and_never_more_than_the_history_holds():
    history = PerformanceHistory()
    for second in range(700):
        history.sample(debug_frame(fps=float(second)), 1000.0 + second)

    assert history.trends(now=1699.0, seconds=10)["times"][0] == 1689.0
    whole = history.trends(now=1699.0, seconds=100_000)
    assert whole["seconds"] == performance.HISTORY_SECONDS and len(whole["times"]) == performance.HISTORY_SECONDS


def test_a_new_shard_is_marked_on_the_trend():
    history = played([debug_frame(), debug_frame(),
                      debug_frame(shard_id="pub_use1b_5678_042", shard_name="US_EAST_042")])

    trends = history.trends(now=1002.0)

    assert trends["marks"] == [{"time": 1002.0, "kind": "shard", "text": "US_EAST_042"}]
    assert trends["shard"] == "US_EAST_042" and trends["universe_time"] == "2023-11-14 22:13:20"


def test_the_shards_id_tells_a_change_and_not_its_name():
    same = played([debug_frame(shard_name=None), debug_frame(), debug_frame(shard_name=None), debug_frame()])
    assert same.trends(now=1003.0)["marks"] == []  # the name came late and dropped out: still the same shard

    namesake = played([debug_frame(), debug_frame(shard_id="pub_euw1b_9999_010")])
    assert [mark["text"] for mark in namesake.trends(now=1001.0)["marks"]] == ["EU_WEST_010"]

    unnamed = played([debug_frame(), debug_frame(shard_id="pub_euw1b_9999_010", shard_name=None)])
    assert [mark["text"] for mark in unnamed.trends(now=1001.0)["marks"]] == ["pub_euw1b_9999_010"]


def test_the_state_tells_the_option_being_off_from_no_game_at_all():
    history = PerformanceHistory()
    assert history.trends(now=1000.0)["state"] == "no_game"

    history.seen(1000.0, reporting=False)
    off = history.trends(now=1001.0)
    assert off["state"] == "off" and off["times"] == [] and series(off, "fps")["value"] == "—"

    history.sample(debug_frame(), 1002.0)
    assert history.trends(now=1002.5)["state"] == "reporting"
    gone = history.trends(now=1002.0 + performance.STALE_SECONDS + 1)
    assert gone["state"] == "no_game" and series(gone, "fps")["number"] is None
    assert series(gone, "fps")["values"] == [87.4]  # what was recorded stays for the trend


def test_what_a_wingman_gets_to_talk_about_is_only_what_the_game_reports_now():
    history = played([debug_frame(gpu_ms=None, server=None)])

    reported = {entry["id"] for entry in history.summary(now=1000.0)}

    assert "fps" in reported and "ping" in reported
    assert not reported & {"gpu_ms", "server_fps", "server_hitches"}


def test_core_records_the_statistics_from_the_stream_also_in_the_menu_and_says_when_the_option_is_off(
        telemetry, game):
    import asyncio

    from tests.star_citizen.gamelog import until

    menu = debug_frame(gpu_ms=None, network=None, server=None, shard_id=None, shard_name=None)
    menu["game"]["state"] = "GAME_STATE_FRONT_END"
    menu["game"]["debug"]["fps"] = 0.0  # a zero the stream leaves out: still a zero, not a gap

    async def run():
        await telemetry.apply_settings(True, "", passphrase="test")
        await until(lambda: game.calls)
        game.send({"game": {"state": "GAME_STATE_IN_GAME"}, "actor": {"state": {"crime_stat": 1}}})
        await until(lambda: telemetry.performance()["state"] == "off")
        assert telemetry.performance()["times"] == []
        game.send(menu)
        await until(lambda: telemetry.performance()["state"] == "reporting")
        trends = telemetry.performance()
        telemetry._performance.seen(0.0, reporting=True)  # as if the last frame were long ago
        game.send(menu)  # the same frame again: nothing new, but the game is there
        await until(lambda: telemetry.performance()["state"] == "reporting")
        await telemetry.stop()
        return trends

    trends = asyncio.run(run())
    assert telemetry.state() is None  # the menu: no ship, no pilot, and still a frame rate
    assert series(trends, "fps")["values"] == [0.0] and series(trends, "gpu_ms")["values"] == [None]
    assert series(trends, "frame_ms")["value"] == "11.4 ms" and trends["shard"] is None
    assert telemetry.performance()["state"] == "no_game" and telemetry.performance()["times"] == []


def test_the_simulator_sends_the_statistics_with_a_server_that_stumbles_so_a_trend_can_be_built_without_the_game():
    from services.sc_telemetry import simulator

    history = PerformanceHistory()
    for t, frame in simulator.frames(delay=10.0, scenario="demo")[:60 * simulator.FRAMES_PER_SECOND]:
        if history.due(t):
            history.sample(frame, t)

    trends = history.trends(now=60.0, seconds=60)
    server = series(trends, "server_fps")
    assert len(trends["times"]) == 60 and None not in server["values"]
    assert server["minimum"] < 12 and server["maximum"] > 25
    assert trends["shard"] == "SIMULATOR 010" and trends["universe_time"].startswith("2956-07-20 00:00")


def test_statistics_that_come_back_after_a_long_break_are_a_new_run_and_a_short_break_is_not():
    history = played([debug_frame(fps=50.0), debug_frame(fps=51.0)])
    history.sample(debug_frame(fps=52.0), 1001.0 + performance.NEW_RUN_SECONDS)  # a reconnect: the same run
    assert series(history.trends(now=1040.0, seconds=600), "fps")["values"] == [50.0, 51.0, 52.0]

    again = 1100.0 + performance.NEW_RUN_SECONDS
    history.sample(debug_frame(fps=70.0, shard_id="pub_use1b_5678_042", shard_name="US_EAST_042"), again)

    trends = history.trends(now=again, seconds=600)
    assert series(trends, "fps")["values"] == [70.0] and series(trends, "fps")["average"] == 70.0
    assert trends["marks"] == []  # the first shard of a run is no change of shard


def test_a_shard_named_like_a_number_stays_a_name():
    group = next(g for g in live.view(debug_frame(shard_name="042", shard_id="1e5")) if g["id"] == "performance")
    shard = {f["id"]: f for f in group["fields"]}

    assert (shard["shard"]["value"], shard["shard"]["number"]) == ("042", None)
    assert shard["shard_id"]["value"] == "1e5"


def test_the_answer_of_the_api_fits_its_model_in_every_state():
    from api.interface import ScTelemetryTrends

    def answer(history, now):
        trends = history.trends(now=now, seconds=float("nan"))
        ScTelemetryTrends(**trends).model_dump_json()
        return trends

    history = PerformanceHistory()
    assert answer(history, 1000.0)["state"] == "no_game"
    history.seen(1000.0, reporting=False)
    assert answer(history, 1000.0)["state"] == "off"
    history.sample(debug_frame(fps=float("nan"), gpu_ms=None), 1001.0)
    assert series(answer(history, 1001.0), "fps")["values"] == [None]  # no number: a gap, and valid JSON
