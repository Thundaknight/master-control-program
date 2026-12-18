"""Settings > Commands: listing slash commands, leaving the off ones out of Discord's list, refusing stale ones."""
from types import SimpleNamespace

import discord
from discord import app_commands

from mcpbot import slash
from mcpbot.main import Tree
from tests.fakes import run


async def _noop(interaction: discord.Interaction):
    pass


def _tree_commands():
    status = app_commands.Command(name="status", description="Show Grid rank and Energy", callback=_noop)
    recognizer = app_commands.Group(name="recognizer", description="The quiz")
    recognizer.add_command(app_commands.Command(name="optout", description="Leave the quiz", callback=_noop))
    mcp = app_commands.Group(name="mcp", description="Administration",
                             default_permissions=discord.Permissions(administrator=True))
    rank = app_commands.Group(name="rank", description="Rank roles", parent=mcp)
    rank.add_command(app_commands.Command(name="list", description="Show ranks", callback=_noop))
    rank.add_command(app_commands.Command(name="set", description="Map a rank", callback=_noop))
    mcp.add_command(app_commands.Command(name="sync", description="First-run setup", callback=_noop))
    return [status, recognizer, mcp]


def test_catalog_lists_every_command_with_its_audience():
    cmds = {c.name: c for c in slash.catalog(_tree_commands())}
    assert set(cmds) == {"status", "recognizer optout", "mcp rank list", "mcp rank set", "mcp sync"}
    assert cmds["status"].audience == slash.EVERYONE and cmds["recognizer optout"].audience == slash.EVERYONE
    assert cmds["mcp rank set"].audience == slash.ADMIN and cmds["mcp rank set"].section == "mcp rank"
    assert cmds["mcp rank set"].section_description == "Rank roles" and cmds["mcp rank set"].slash == "/mcp rank set"
    admin = [c for c in slash.catalog(_tree_commands()) if c.audience == slash.ADMIN]
    assert [s for s, _, _ in slash.sections(admin)] == ["mcp", "mcp rank"]


def _payload():
    return [
        {"name": "status", "type": 1, "options": []},
        {"name": "recognizer", "type": 1, "options": [{"name": "optout", "type": 1, "options": []}]},
        {"name": "mcp", "type": 1, "options": [
            {"name": "rank", "type": 2, "options": [{"name": "list", "type": 1}, {"name": "set", "type": 1,
                                                    "options": [{"name": "rank", "type": 4}]}]},
            {"name": "sync", "type": 1},
        ]},
        {"name": "Report", "type": 3},
    ]


def test_filter_payload_drops_off_commands_and_empty_groups():
    assert slash.filter_payload(_payload(), set()) == _payload()
    out = slash.filter_payload(_payload(), {"status", "recognizer optout", "mcp rank set"})
    assert [c["name"] for c in out] == ["mcp", "Report"]        # the empty /recognizer group is gone
    mcp = out[0]
    assert mcp["options"][0]["options"] == [{"name": "list", "type": 1}]
    out = slash.filter_payload(_payload(), {"mcp rank list", "mcp rank set"})
    assert [o["name"] for o in out[2]["options"]] == ["sync"]
    out = slash.filter_payload(_payload(), {"mcp rank list", "mcp rank set", "mcp sync"})
    assert "mcp" not in [c["name"] for c in out]
    assert _payload()[2]["options"][0]["options"][1]["name"] == "set"     # the input isn't changed


def test_invoked_name_and_changes():
    data = {"type": 1, "name": "mcp", "options": [
        {"type": 2, "name": "rank", "options": [{"type": 1, "name": "set", "options": [{"type": 4, "name": "rank"}]}]}]}
    assert slash.invoked_name(data) == "mcp rank set"
    assert slash.invoked_name({"type": 1, "name": "status", "options": [{"type": 6, "name": "member"}]}) == "status"
    assert slash.invoked_name({"type": 3, "name": "Report"}) == "" and slash.invoked_name(None) == ""
    off, on = slash.changes(["status", "ciphers", "rename"], turned_on=["ciphers"], disabled_before={"ciphers"})
    assert (off, on) == (["rename", "status"], ["ciphers"])


class _Response:
    def __init__(self):
        self.sent = []

    async def send_message(self, text, ephemeral=False):
        self.sent.append(text)


def test_tree_refuses_an_off_command_an_old_app_still_shows():
    tree = SimpleNamespace(client=SimpleNamespace(disabled_commands={7: {"ciphers"}}))

    def interaction(name, guild_id=7):
        return SimpleNamespace(data={"type": 1, "name": name}, guild_id=guild_id, response=_Response(),
                               type=discord.InteractionType.application_command)

    off = interaction("ciphers")
    assert run(Tree.interaction_check(tree, off)) is False
    assert "turned off" in off.response.sent[0]
    assert run(Tree.interaction_check(tree, interaction("status"))) is True
    assert run(Tree.interaction_check(tree, interaction("ciphers", guild_id=8))) is True
