"""The live telemetry view: values named and formatted by CIG's field catalog."""

from services.sc_telemetry import live


def field(field_id: str) -> dict:
    return next(f for f in live.catalog() if f["id"] == field_id)


def test_values_follow_the_catalogs_rules():
    assert live.format_value(field("speed"), 60.0) == "216.0 km/h"  # m/s as the HUD's km/h
    assert live.format_value(field("alt"), 1234.4) == "1234 m"
    assert live.format_value(field("alt"), 25_000.0) == "25.0k"
    assert live.format_value(field("alt"), 3.4e38) == "—"  # in space
    assert live.format_value(field("h2_fuel"), 0.5) == "50%"


def test_enums_bools_and_missing_values_read_as_words():
    assert live.format_value(field("gear"), "VEHICLE_COMPONENT_DEPLOYMENT_STATE_DEPLOYED") == "DEPLOYED"
    assert live.format_value(field("pwr_plants"), True) == "ON"
    assert live.format_value(field("pwr_plants"), False) == "OFF"
    assert live.format_value(field("speed"), None) == "—"


def test_the_view_groups_what_the_frame_carries_and_reads_repeated_fields():
    frame = {
        "vehicle": {"state": {
            "power": {"powerplants": True, "engines": False},
            "shields": {"faces": [0.9, 0.4]},
            "flight": {"instruments": {"speed": 10.0}},
        }},
        "weapons": {"countermeasures": [
            {"type": "COUNTERMEASURE_TYPE_DECOY", "amount": 20}, {"type": "COUNTERMEASURE_TYPE_DECOY", "amount": 4},
        ]},
        "actor": {"state": {"location": {
            "hierarchy": [{"display_name": "Stanton"}, {"display_name": "Port Olisar"}],
            "jurisdiction": {"display_name": "Crusader"},
        }}},
    }

    groups = {group["id"]: {f["id"]: f["value"] for f in group["fields"]} for group in live.view(frame)}

    assert groups["power"]["pwr_plants"] == "ON" and groups["power"]["pwr_all"] == "OFF"
    assert groups["defense"]["shield_front"] == "90%" and "shield_left" not in groups["defense"]
    assert groups["weapons"]["wpn_decoys"] == "24"
    assert groups["location"]["location"] == "Port Olisar"
    assert groups["location"]["location_system"] == "Stanton"
    assert groups["location"]["jurisdiction"] == "Crusader"
    assert list(groups) == ["flight", "defense", "power", "weapons", "location"]
    assert live.view(None) == []


def test_each_value_says_where_in_the_frame_it_comes_from_and_what_the_game_sent():
    frame = {
        "vehicle": {"state": {
            "shields": {"faces": [0.9]},
            "annunciators": {"pwr": "ANNUNCIATOR_STATE_MINOR_FLASHING"},
            "flight": {"instruments": {"speed": 10.25}},
        }},
    }

    fields = {f["id"]: f for g in live.view(frame) for f in g["fields"]}

    assert (fields["speed"]["source"], fields["speed"]["raw"]) == ("vehicle.state.flight.instruments.speed", "10.25")
    assert fields["ann_pwr"]["raw"] == '"ANNUNCIATOR_STATE_MINOR_FLASHING"'
    assert (fields["shield_front"]["source"], fields["shield_front"]["raw"]) == (
        "vehicle.state.shields.faces[0]", "0.9")


def test_every_extractor_names_what_it_reads():
    assert set(live.SOURCES) == set(live.EXTRACTORS)


def test_ambient_readings_are_grouped_with_the_environment_even_when_sent_as_vitals():
    frame = {"actor": {
        "vitals": {"heart_rate": 78, "gravity": 0.9, "pressure": 1.0},
        "environment": {"external_temperature": 24.0},
    }}

    groups = {g["id"]: {f["id"] for f in g["fields"]} for g in live.view(frame)}

    assert groups["vitals"] == {"heart_rate"}
    assert groups["environment"] == {"gravity", "pressure", "ext_temp"}


def test_every_catalog_field_lands_in_a_group_or_is_left_out_on_purpose():
    grouped = {f["id"] for f in live.catalog()}
    assert grouped  # the catalog loads
    for f in live.catalog():
        assert f["group"] in {group for group, _ in live.GROUPS}
        assert "extract" not in f or f["extract"] in live.EXTRACTORS


def test_dials_get_the_number_shown_and_bars_their_ratio():
    assert live.numbers(field("speed"), 60.0) == (216.0, None)
    assert live.numbers(field("h2_fuel"), 0.25) == (25.0, 0.25)
    assert live.numbers(field("health"), {"current": 50.0, "max": 100.0}) == (50.0, 0.5)
    assert live.numbers(field("alt"), 3.4e38) == (None, None)  # in space: no number to draw
    assert live.numbers(field("gear"), "VEHICLE_COMPONENT_DEPLOYMENT_STATE_DEPLOYED") == (None, None)


def test_the_tracked_contract_reads_as_its_own_group():
    import time

    frame = {"actor": {"state": {"tracked_contract": {"revision": 2, "details": {
        "title": "Medical supplies", "giver_name": "Covalex", "current_objective": {"text": "Deliver 4 SCU"},
        "objectives_completed": 1, "objectives_total": 3, "ends_at_unix_ms": int((time.time() + 600) * 1000)}}}}}

    contract = {f["id"]: f["value"] for g in live.view(frame) if g["id"] == "contract" for f in g["fields"]}

    assert contract["contract_title"] == "Medical supplies"
    assert contract["contract_objective"] == "Deliver 4 SCU"
    assert contract["contract_progress"] == "1 / 3"
    assert contract["contract_left"] in ("10:00", "9:59")


def test_health_reads_out_of_100_after_an_injury_lowered_the_maximum():
    from services.sc_telemetry.live import view

    frame = {"actor": {"vitals": {"health": {"current": 51.8, "max": 95.16}}}}
    health = next(f for g in view(frame) for f in g["fields"] if f["source"] == "actor.vitals.health")
    assert round(health["ratio"], 3) == 0.518


def test_the_heading_is_left_out_in_space_where_the_game_lets_it_stand_still():
    def shown(altitude):
        instruments = {"heading": 18.4, "speed": 120.0, **altitude}
        frame = {"vehicle": {"state": {"flight": {"instruments": instruments}}}}
        return {f["id"] for group in live.view(frame) for f in group["fields"]}

    assert {"heading", "speed"} <= shown({"altitude": 1523.4})
    assert "heading" not in shown({"altitude": 3.4028235e38})
    assert "heading" not in shown({})
    assert "speed" in shown({})
