"""Client.txt: level-ups, areas, trade whispers, and following the file."""

from services.poe2.client_log import ClientLogWatcher, active_log, is_shared_area, is_trade_request, parse_line, scan_text

LEVEL = "2026/12/17 14:58:17 2219567667 fb80d93e [INFO Client 44679] : Exile (Master at Arms) is now level 54"
AREA = '2026/12/17 15:06:27 2220057398 8e5113 [DEBUG Client 44679] Generating level 53 area "G4_town" with seed 1'
WHISPER = (
    "2026/12/17 15:06:27 1 2 [INFO Client 1] @From <GUILD> Buyer: Hi, I would like to buy your "
    "Rune Loop listed for 2 divine in Conquerors of Wraeclast"
)


def test_parse_lines():
    level = parse_line(LEVEL)
    assert (level.type, level.name, level.character_class, level.level) == (
        "level_up",
        "Exile",
        "Master at Arms",
        54,
    )
    area = parse_line(AREA)
    assert (area.type, area.area, area.level) == ("area", "G4_town", 53)
    whisper = parse_line(WHISPER)
    assert whisper.type == "whisper_from" and whisper.name == "Buyer"
    assert is_trade_request(whisper.message)
    to = parse_line("2026/12/17 1 2 [INFO Client 1] @To Seller: hi")
    assert to.type == "whisper_to" and not is_trade_request(to.message)
    assert parse_line("2026/12/17 1 2 [INFO Client 1] : Trade accepted.").type == "trade_accepted"
    assert parse_line("nothing of interest") is None


def test_watcher_primes_and_follows(tmp_path):
    log = tmp_path / "Client.txt"
    field = AREA.replace("G4_town", "G4_1")
    log.write_text(f"{field}\n{LEVEL}\nunrelated\n", encoding="utf-8")
    events = []
    watcher = ClientLogWatcher(events.append, override=str(log))
    assert active_log(str(log)) == log
    watcher.path = log
    offset = watcher._prime(log)
    assert watcher.last_area.area == "G4_1"
    assert watcher.last_level.level == 54
    assert events == []  # history is not news
    assert list(watcher.levels) == ["Exile"]

    with open(log, "a", encoding="utf-8") as f:
        f.write(WHISPER + "\n" + "2026/12/17 1 2 [INFO Client 1] : Exile (Master at Arms) is now")
    offset, partial = watcher._read_new(offset, b"")
    assert [e.type for e in events] == ["whisper_from"]
    with open(log, "a", encoding="utf-8") as f:
        f.write(" level 55\n")
    offset, partial = watcher._read_new(offset, partial)
    assert [e.type for e in events[-2:]] == ["level_up", "character"] and watcher.last_level.level == 55
    assert watcher.levels["Exile"].level == 55

    # A truncated (rotated) log is read from the start again.
    log.write_text(AREA.replace("G4_town", "G1_1") + "\n", encoding="utf-8")
    watcher._read_new(offset, b"")
    assert watcher.last_area.area == "G1_1"


def test_missing_override_finds_nothing(tmp_path):
    assert active_log(str(tmp_path / "nope.txt")) is None


def test_every_characters_last_level_up_is_kept():
    watcher = ClientLogWatcher(lambda e: None)
    line = "2026/12/17 1 2 [INFO Client 1] : {} ({}) is now level {}"
    watcher.prime_from_text("\n".join([
        line.format("Smasher", "Mercenary", 10), line.format("Leafy", "Druid", 62),
        line.format("Smasher", "Mercenary", 11), line.format("Leafy", "Shaman", 63),
    ]))  # fmt: skip
    assert [(e.name, e.character_class, e.level) for e in watcher.levels.values()] == [
        ("Smasher", "Mercenary", 11), ("Leafy", "Shaman", 63),
    ]
    watcher.feed(line.format("Smasher", "Mercenary", 12))
    assert list(watcher.levels) == ["Leafy", "Smasher"] and watcher.last_level.name == "Smasher"


def test_strangers_level_up_in_town_is_not_a_character():
    login = "2026/12/17 23:00:00 1 a [INFO Client 1] Async connecting to fra.login.pathofexile2.com:20481"
    town = '2026/12/17 23:48:43 1 a [DEBUG Client 1] Generating level 60 area "G5_town" with seed 1'
    stranger = "2026/12/17 23:55:20 1 a [INFO Client 1] : LakiLukk (Shaman) is now level 63"
    field = '2026/12/17 23:58:00 1 a [DEBUG Client 1] Generating level 61 area "G5_2" with seed 7'
    mine = "2026/12/17 23:59:00 1 a [INFO Client 1] : Kessa (Mercenary) is now level 34"
    result = scan_text("\n".join([login, town, stranger, field, mine]))
    assert list(result.characters) == ["Kessa"]
    assert result.current == "Kessa"


def test_shared_areas():
    for area in ("G5_town", "HideoutLimestone", "Abyss_Hub", "IncursionHub"):
        assert is_shared_area(area)
    for area in ("G5_1", "G4_11_1b", "Sanctum_1_Foyer_1"):
        assert not is_shared_area(area)
