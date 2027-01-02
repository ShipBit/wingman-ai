"""3.3.7: the text the AI picks StarHead by covers all StarHead knows, also for users who already have an mcp.yaml."""

from copy import deepcopy
from unittest.mock import MagicMock

from services.migrations.migration_336_to_337 import OLD_DESCRIPTION, OLD_KEYWORDS, Migration336To337
from tests.support import template

SHIPPED = next(s for s in template("mcp.template.yaml")["servers"] if s["name"] == "wingman_starhead")
AS_336 = {**SHIPPED, "description": OLD_DESCRIPTION, "discovery_keywords": OLD_KEYWORDS}


def migrate_servers(*servers):
    return Migration336To337(MagicMock()).migrate_mcp({"servers": deepcopy(list(servers))}, {})["servers"]


def test_new_and_existing_users_get_the_same_text():
    other = {"name": "mine", "description": OLD_DESCRIPTION, "discovery_keywords": OLD_KEYWORDS}

    assert migrate_servers(other, AS_336) == [other, SHIPPED]


def test_what_the_user_wrote_stays():
    own_text = {**AS_336, "description": "Everything about ship parts."}
    own_keywords = {**AS_336, "discovery_keywords": ["mining laser"]}

    assert migrate_servers(own_text) == [{**SHIPPED, "description": own_text["description"]}]
    assert migrate_servers(own_keywords) == [{**SHIPPED, "discovery_keywords": ["mining laser"]}]


def test_an_mcp_yaml_without_servers_is_left_alone():
    assert Migration336To337(MagicMock()).migrate_mcp({"servers": None}, {}) == {"servers": None}
