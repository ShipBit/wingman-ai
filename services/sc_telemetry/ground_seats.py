"""Which ground vehicle a seat belongs to. Rovers send no vehicle in their frames (recording of an Ursa, October 2026);
the name of the seat is all that says what the player sits in: 'RSI_Ursa_Rover_SCItem_Seat_Pilot_906278872077'.

The names are those of the game files (build 5.0.205). Some versions share a seat and cannot be told apart: every
Cyclone but the AA reads as the Cyclone, the Ursa Medivac's driver as an Ursa Rover."""

import re

_MODELS = re.compile(
    r"(ANVL_(?:Ballista|Centurion|Spartan)|ARGO_CSV|DRAK_Mule|GRIN_(?:Greycat|MDC|MFC|MTC|MXC|PTV|ROC_DS|ROC|STV|UTV)"
    r"|RSI_(?:Lynx|Ursa_Medivac|Ursa_Rover)|TMBL_(?:Cyclone|Nova|Storm_AA|Storm))(?![A-Za-z])", re.IGNORECASE)

_SEATS_OF = {"GRIN_MXC": "GRIN_MTC", "GRIN_Greycat": "GRIN_PTV", "ARGO_CSV": "ARGO_CSV_Cargo"}
"""Seats named after something other than the vehicle's class."""


def ground_vehicle_of(seat: str | None) -> str | None:
    """The class of the ground vehicle the seat is in ('RSI_Ursa_Rover'); None for any other seat."""
    found = _MODELS.search(seat or "")
    if not found:
        return None
    model = found.group(1)
    if model == "TMBL_Cyclone" and re.search(r"Driver_AA(?:_|$)", seat):
        return "TMBL_Cyclone_AA"
    return _SEATS_OF.get(model, model)
