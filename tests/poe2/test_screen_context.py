"""The block the Wingman gets about the results on screen stays small."""

from api.enums import Poe2Importance
from api.interface import Poe2ItemView, Poe2ModLine, Poe2ModSection, Poe2StatFilter
from services.poe2.screen_context import MAX_CHARS, results_block, wanted_lines


def _item(n: int, lines: list[Poe2ModLine]) -> Poe2ItemView:
    return Poe2ItemView(
        id=f"l{n}",
        name="Doom Grasp " * 4,
        type_line="Sapphire Ring",
        properties=[],
        sections=[Poe2ModSection(kind="explicit", lines=lines)],
        corrupted=False,
        price_amount=n + 0.5,
        price_currency="divine",
        score=120 + n,
        seller="x",
        online=True,
        instant_buyout=True,
    )


LIFE = Poe2StatFilter(stat_id="pseudo.pseudo_total_life", text="+# total maximum Life", min=80)
COLD = Poe2StatFilter(
    stat_id="explicit.stat_4220027924", text="+#% to Cold Resistance", importance=Poe2Importance.HIGH
)
LINES = [
    Poe2ModLine(text="+18 to maximum Mana", hash="stat.explicit.stat_1050105434"),
    Poe2ModLine(text="+70 to maximum Life " + "very long " * 20),
    Poe2ModLine(text="+12% to Cold Resistance", hash="stat.explicit.stat_4220027924"),
    Poe2ModLine(text="+40 to maximum Life"),
    Poe2ModLine(text="+30 to maximum Life"),
]


def test_wanted_mods_match_stat_ids_and_pseudo_totals():
    found = wanted_lines(_item(0, LINES), [LIFE, COLD])
    assert len(found) == 3 and found[1] == "+12% to Cold Resistance"
    assert "Mana" not in " ".join(found)
    # Stats switched off do not count; without stats the first mods show.
    off = COLD.model_copy(update={"importance": Poe2Importance.OFF})
    assert wanted_lines(_item(0, LINES), [off])[0] == "+18 to maximum Mana"


def test_block_is_capped():
    items = [_item(n, LINES) for n in range(8)]
    summary = "Ring · " + " · ".join(f"stat {n} 100+" for n in range(40))
    block = results_block(summary, 1234, "best match", items, [LIFE, COLD])
    assert len(block) <= MAX_CHARS
    roomy = results_block("Ring", 1234, "best match", items, [LIFE, COLD], max_chars=10_000)
    listings = [l for l in roomy.splitlines() if l[:2] in {f"{n}." for n in range(1, 10)}]
    assert len(listings) == 5  # five listings at most
    assert all(l.count(";") <= 2 for l in listings)  # three mods each at most
    assert "1. Doom Grasp" in roomy and "0.5 divine, score 120" in roomy
