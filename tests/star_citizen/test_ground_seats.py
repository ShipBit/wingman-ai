"""Which rover the player sits in, from the name of the seat: rovers send no vehicle."""

import pytest

from services.sc_telemetry.ground_seats import ground_vehicle_of
from services.sc_telemetry.situation import detect_mode
from tests.star_citizen.telemetry import load_frames


@pytest.mark.parametrize("seat, vehicle", [
    ("RSI_Ursa_Rover_SCItem_Seat_Pilot_906278872077", "RSI_Ursa_Rover"),
    ("Seat_Chair_Anim_RSI_Ursa_Medivac_1", "RSI_Ursa_Medivac"),
    ("GRIN_ROC_Seat_Driver_1", "GRIN_ROC"),
    ("GRIN_ROC_DS_Seat_Driver_1", "GRIN_ROC_DS"),
    ("GRIN_MXC_SCItem_SeatDashboard_Pilot_1", "GRIN_MTC"),
    ("GRIN_Greycat_SCItem_Seat_Passenger_1", "GRIN_PTV"),
    ("TMBL_Cyclone_SCItem_Seat_Driver_1", "TMBL_Cyclone"),
    ("TMBL_Cyclone_SCItem_Seat_Driver_AA_1", "TMBL_Cyclone_AA"),
    ("TMBL_Storm_AA_SCItem_Seat_Pilot_1", "TMBL_Storm_AA"),
    ("DRAK_Mule_Seat_Driver_1", "DRAK_Mule"),
    ("DRAK_Clipper_Pilot_Seat_1", None),
    ("ANVL_Terrapin_SCItem_Seat_Pilot_1", None),
    ("", None),
    (None, None),
])
def test_the_seat_names_the_rover_and_nothing_else(seat, vehicle):
    assert ground_vehicle_of(seat) == vehicle


def test_the_recorded_rover_is_recognised():
    seats = {(frame.get("actor") or {}).get("state", {}).get("seat_name") for _, frame in
             load_frames("ursa_2026-10-28.jsonl")}
    assert {ground_vehicle_of(seat) for seat in seats} - {None} == {"RSI_Ursa_Rover"}


def test_a_rover_without_weapons_is_a_ground_vehicle_too():
    frame = {"actor": {"state": {"locomotion": "ACTOR_LOCOMOTION_STATE_SEATED", "seat_name": "DRAK_Mule_Seat_Driver_1"}}}
    assert detect_mode(frame) == "ground_vehicle"
