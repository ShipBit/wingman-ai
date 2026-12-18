"""Path of Exile 2 passive tree coach for the Wingman: "where does my next
point go?", and switching the character or build the coach (and the trade
search) follows.

The work happens in Core's PoE2 service (`self.wingman.poe2`, the coach in
services/poe2/tree_coach.py): the build guide's tree, the player's current
tree and the way from one to the other. This skill turns the answer into a
few spoken sentences and shows the tree section in the PoE2 overlay.
"""

from typing import TYPE_CHECKING, Optional

from api.interface import SettingsConfig, SkillConfig
from skills.skill_base import Skill, tool

if TYPE_CHECKING:
    from wingmen.wingman_context import WingmanContext

MAX_COUNT = 5
STAT_CHARS = 90


def _gives(node) -> str:
    """What a node gives, in a few words: its first stat lines."""
    text = ""
    for stat in node.stats:
        more = f"{text}; {stat}" if text else stat
        if len(more) > STAT_CHARS:
            break
        text = more
    return text or (node.stats[0][:STAT_CHARS] if node.stats else "")


def _target_line(target, first: bool) -> str:
    gives = _gives(target.node)
    head = "Next" if first else "Then"
    line = f"{head}: {target.description}."
    if gives:
        line += f" {target.node.name} gives: {gives}."
    return line


def answer(found, count: int) -> str:
    """The tool's answer from a Poe2TreeNext: short, for speech."""
    lines = []
    if found.points.note:
        lines.append(found.points.note)
    if not found.known_tree:
        start = f"the {found.class_name} class start" if found.class_name else "the class start"
        if found.points.note:
            lines.append(f"The way is counted from {start}.")
        else:
            lines.append(
                f"The player's current tree is unknown, so the way is counted from {start} "
                "(import the character on Mobalytics, or say done after taking points)."
            )
    if not found.targets:
        lines.append(f"The guide's main tree ({found.guide_title}) is complete.")
    for i, target in enumerate(found.targets[:count]):
        lines.append(_target_line(target, i == 0))
    if found.ascendancy is not None:
        a = found.ascendancy
        lines.append(f"Next ascendancy point (after the next trial): {a.description}.")
    points = found.points
    if points.available is not None:
        lines.append(
            f"Points free: {points.available} of {points.total} (level {points.level}, "
            f"{points.quest_points} from quests as the player set)."
        )
    return " ".join(lines)


class PathOfExile2Coach(Skill):
    def __init__(
        self, config: SkillConfig, settings: SettingsConfig, wingman: "WingmanContext"
    ) -> None:
        super().__init__(config=config, settings=settings, wingman=wingman)

    def _show_tree(self) -> bool:
        value = self.retrieve_custom_property_value("show_tree", [])
        return True if value is None else bool(value)

    @tool(
        description=(
            "Path of Exile 2 passive tree: where the user's next passive points go by their build guide, "
            "what the nodes give and how to find them from a node the user already has. "
            "Set done=true when the user says they took the points named last time "
            '("done", "got it, what next?"). count: how many next nodes (default 1).'
        )
    )
    async def next_passive_points(self, count: int = 1, done: bool = False) -> str:
        """
        Name the next passive tree nodes of the build guide and the way there.

        Args:
            count: How many next nodes to name, 1 to 5.
            done: True when the user took the points named last time.
        """
        poe2 = self.wingman.poe2
        said = ""
        if done:
            taken = await poe2.confirm_passives()
            said = (
                f"Marked {len(taken)} point{'s' if len(taken) != 1 else ''} as taken. "
                if taken
                else "Nothing was named before to mark as taken. "
            )
        count = max(1, min(int(count or 1), MAX_COUNT))
        try:
            found = await poe2.next_passives(count)
        except Exception as error:
            return said + f"No passive advice: {error}"
        if self._show_tree() and (found.targets or found.ascendancy):
            try:
                poe2.show_tree(found)
            except Exception as error:  # the answer stands without the overlay
                self.log.warning(f"Could not show the tree: {error}", server_only=True)
        return said + answer(found, count)

    @tool(
        description=(
            "Switch the user's active Path of Exile 2 character and/or build: trade searches, "
            "build checks and the passive coach follow it. character: a name, class or ascendancy "
            '("Kessa", "my Mercenary"); build: a build title or stage ("Endgame", "the Titan guide"). '
            "Returns the new active character, or a question to ask the user when several fit."
        )
    )
    async def set_active(self, character: Optional[str] = None, build: Optional[str] = None) -> str:
        """
        Switch the active Path of Exile 2 character and/or build.

        Args:
            character: The character's name, class or ascendancy.
            build: The build's title or stage.
        """
        try:
            return await self.wingman.poe2.set_active(character, build)
        except Exception as error:
            return f"Not switched: {error}"
