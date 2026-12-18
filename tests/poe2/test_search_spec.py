"""Search spec -> the trade site's query: weights, defence types, levels, sorting."""

import pytest

from api.enums import Poe2Importance
from api.interface import Poe2PropFilter, Poe2SearchSpec, Poe2StatFilter
from services.poe2.search_spec import request_body, summary, trade_weight


def gloves_spec() -> Poe2SearchSpec:
    return Poe2SearchSpec(
        category="armour.gloves",
        defence="ar",
        stats=[
            Poe2StatFilter(
                stat_id="pseudo.pseudo_total_life",
                text="+# total maximum Life",
                importance=Poe2Importance.HIGH,
                scale=150,
            ),
            Poe2StatFilter(
                stat_id="explicit.stat_681332047",
                text="#% increased Attack Speed",
                importance=Poe2Importance.MUST,
                scale=16,
            ),
            Poe2StatFilter(
                stat_id="explicit.stat_3917489142",
                text="#% increased Rarity of Items found",
                importance=Poe2Importance.OFF,
            ),
        ],
    )


def test_weighted_request_body():
    spec = gloves_spec()
    body = request_body(spec)
    groups = body["query"]["stats"]
    assert [g["type"] for g in groups] == ["and", "weight"]
    assert [f["id"] for f in groups[0]["filters"]] == ["explicit.stat_681332047"]
    weights = [f["value"]["weight"] for f in groups[1]["filters"]]
    assert weights == [pytest.approx(2.67), pytest.approx(25)]  # 4 x 100 / 150, 4 x 100 / 16
    assert body["sort"] == {"statgroup.0": "desc"}
    equipment = body["query"]["filters"]["equipment_filters"]["filters"]
    assert equipment["ar"] == {"min": 1}
    assert equipment["ev"] == {"max": 0}
    assert equipment["es"] == {"max": 0}
    assert body["query"]["status"] == {"option": "securable"}

    spec.sort_by = "price"
    assert request_body(spec)["sort"] == {"price": "asc"}


def test_only_weights_have_no_and_group():
    spec = gloves_spec()
    spec.stats[1].importance = Poe2Importance.LOW
    groups = request_body(spec)["query"]["stats"]
    assert [g["type"] for g in groups] == ["weight"]


def test_importance_levels_scale_the_weight():
    f = Poe2StatFilter(stat_id="x", text="x", scale=100)
    expected = {
        Poe2Importance.LOW: 1,
        Poe2Importance.MID: 2,
        Poe2Importance.HIGH: 4,
        Poe2Importance.MUST: 4,
    }
    for importance, weight in expected.items():
        f.importance = importance
        assert trade_weight(f) == weight
    f.importance = Poe2Importance.MID
    f.scale = None  # unknown slot: 100
    assert trade_weight(f) == 2
    f.scale = 0.2  # never divide by less than 1
    assert trade_weight(f) == 200


def test_a_minimum_makes_a_weighted_stat_required():
    spec = gloves_spec()
    spec.stats[0].min = 60
    groups = request_body(spec)["query"]["stats"]
    assert [f["id"] for f in groups[0]["filters"]] == [
        "pseudo.pseudo_total_life",
        "explicit.stat_681332047",
    ]
    assert groups[0]["filters"][0]["value"] == {"min": 60}


def test_plain_filters_keep_the_and_search():
    legacy = Poe2SearchSpec(
        stats=[Poe2StatFilter(stat_id="pseudo.pseudo_total_life", text="x", min=50)]
    )
    body = request_body(legacy)
    assert [g["type"] for g in body["query"]["stats"]] == ["and"]
    assert body["sort"] == {"price": "asc"}


def test_count_group():
    spec = Poe2SearchSpec(
        min_matching=2,
        stats=[
            Poe2StatFilter(stat_id="a", text="a", importance=Poe2Importance.MID),
            Poe2StatFilter(stat_id="b", text="b"),
        ],
    )
    groups = request_body(spec)["query"]["stats"]
    assert groups == [
        {
            "type": "count",
            "filters": [{"id": "a", "disabled": False}, {"id": "b", "disabled": False}],
            "value": {"min": 2},
        }
    ]


def test_own_defence_value_wins_over_defence_type():
    spec = gloves_spec()
    spec.props.append(Poe2PropFilter(group="equipment_filters", key="ar", label="Armour", min=200))
    equipment = request_body(spec)["query"]["filters"]["equipment_filters"]["filters"]
    assert equipment["ar"] == {"min": 200}


def test_own_level_wins_over_max_level():
    spec = Poe2SearchSpec(
        props=[Poe2PropFilter(group="req_filters", key="lvl", label="Level", max=30)]
    )
    req = request_body(spec, max_level=60)["query"]["filters"]["req_filters"]["filters"]
    assert req["lvl"] == {"max": 30}


def test_disabled_props_and_other_filters():
    spec = Poe2SearchSpec(
        name="Andvarius",
        type="Gold Ring",
        rarity="unique",
        corrupted=False,
        indexed="1day",
        props=[Poe2PropFilter(group="type_filters", key="ilvl", label="", min=80, enabled=False)],
    )
    query = request_body(spec)["query"]
    assert query["name"] == "Andvarius" and query["type"] == "Gold Ring"
    filters = query["filters"]
    assert filters["type_filters"]["filters"] == {"rarity": {"option": "unique"}}
    assert filters["misc_filters"]["filters"]["corrupted"] == {"option": "false"}
    assert filters["trade_filters"]["filters"]["indexed"] == {"option": "1day"}


def test_request_body_leaves_the_spec_alone():
    spec = Poe2SearchSpec()
    request_body(spec, max_level=40)
    assert spec.props == []


def test_summary():
    spec = gloves_spec()
    spec.price = None
    assert summary(spec, "Gloves") == "Gloves · 2 Stats"
    assert summary(Poe2SearchSpec()) == "Everything"
