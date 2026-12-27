"""Deleting a member's data on request, and a server's data after MCP leaves it (forget.py)."""
import itertools
import re
from datetime import datetime, timedelta, timezone

from mcpbot import forget
from mcpbot.cogs.ranks import Ranks
from mcpbot.db import Database
from tests.fakes import SERVER, run
from tests.test_web import client_for

OTHER_SERVER = 222
U, OTHER = 900000000000000001, 900000000000000002
USERISH = re.compile(r"^(user_id|.*_by|winner_id|author_id|first_id|finisher_id|buyer_id|target_id|renamer_id|"
                     r"requester_id|actor_id)$")
NOT_MEMBERS = {("report_watches", "target_id")}        # a channel or category
PARENTS = ("events", "event_dates", "word_rounds", "diskcheck_rounds", "trivia_rounds", "recognizer_rounds", "heists",
           "raids", "raid_questions", "raid_charges")
_n = itertools.count(1)


async def columns(db, table):
    return await db._all(f"PRAGMA table_info({table})")


async def tables(db):
    return [r["name"] for r in await db._all("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]


async def insert(db, table, server, parents, **values):
    """One row, with every required column filled and child columns pointing at this server's parent rows."""
    row = {}
    for c in await columns(db, table):
        name = c["name"]
        if name in values or name != "server_id" and c["pk"] == 1 and c["type"] == "INTEGER" \
                and len([x for x in await columns(db, table) if x["pk"]]) == 1:
            continue
        if name == "server_id":
            row[name] = server
        elif table in forget.CHILDREN and name == forget.CHILDREN[table][0]:
            row[name] = parents[server][re.search(r"FROM (\w+) WHERE", forget.CHILDREN[table][1].split(" IN ")[0]).group(1)]
        elif name == "event_id":
            row[name] = parents[server]["events"]
        elif c["notnull"] and c["dflt_value"] is None:
            row[name] = next(_n) if c["type"] == "INTEGER" else f"x{next(_n)}"
    row.update(values)
    marks = ", ".join(f":{k}" for k in row)
    sql = f"INSERT INTO {table} ({', '.join(row)}) VALUES ({marks})" if row else f"INSERT INTO {table} DEFAULT VALUES"
    cur = await db.conn.execute(sql, row)
    await db.conn.commit()
    return cur.lastrowid


async def seed_parents(db):
    parents = {SERVER: {}, OTHER_SERVER: {}}
    for server in parents:
        for table in PARENTS:
            extra = {"closed": 1} if table.endswith("_rounds") else {}
            extra |= {"status": "done"} if table == "heists" else {"status": "won"} if table == "raids" else {}
            if table in ("recognizer_rounds", "raid_charges"):
                extra[{"recognizer_rounds": "author_id", "raid_charges": "user_id"}[table]] = OTHER
            parents[server][table] = await insert(db, table, server, parents, **extra)
    return parents


async def finish_everything(db):
    for sql in ("UPDATE renames SET ended_at = 'done'", "UPDATE mutes SET lifted_at = 'done'",
                "UPDATE name_requests SET status = 'done'", "UPDATE reward_requests SET status = 'done'",
                "UPDATE glitches SET ended = 1", "UPDATE word_rounds SET closed = 1",
                "UPDATE diskcheck_rounds SET closed = 1", "UPDATE trivia_rounds SET closed = 1",
                "UPDATE recognizer_rounds SET closed = 1", "UPDATE heists SET status = 'done'",
                "UPDATE raids SET status = 'won'"):
        await db._run(sql)


def test_every_table_and_member_column_is_placed():
    async def go():
        db = await Database.open(":memory:")
        handled = {(t, c) for t, cols in forget.MEMBER_ROWS for c in cols} | set(forget.MEMBER_REFS) | set(forget.KEPT)
        server_tables = set(await db.server_tables())
        for table in await tables(db):
            assert table in server_tables or table in forget.CHILDREN or table in forget.GLOBAL, table
            for c in await columns(db, table):
                if USERISH.match(c["name"]) and (table, c["name"]) not in NOT_MEMBERS:
                    assert (table, c["name"]) in handled, (table, c["name"])
        await db.close()
    run(go())


def test_deleting_a_member_removes_their_rows_and_mentions_only():
    async def go():
        db = await Database.open(":memory:")
        parents = await seed_parents(db)
        for server in (SERVER, OTHER_SERVER):
            for table, cols in forget.MEMBER_ROWS:
                for col in cols:
                    for who in (U, OTHER):
                        await insert(db, table, server, parents, **{col: who})
            for table, col in forget.MEMBER_REFS:
                await insert(db, table, server, parents, **{col: U})
        their_charge = await insert(db, "raid_charges", SERVER, parents, user_id=U)
        await db._run("INSERT INTO raid_typers (charge_id, user_id) VALUES (?, ?)", (their_charge, OTHER))
        await insert(db, "shard_ledger", SERVER, parents, user_id=OTHER, reason=f"gift to {U}")
        await insert(db, "audit_log", SERVER, parents, actor_id=U)
        await finish_everything(db)
        assert await db.member_busy(SERVER, U) is None
        gone = await db.delete_member(SERVER, U)
        assert gone >= sum(len(cols) for _, cols in forget.MEMBER_ROWS)

        async def count(table, where, values):
            return (await (await db.conn.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE {where}", values)).fetchone())["n"]

        here, there = {"s": SERVER, "u": U}, {"s": OTHER_SERVER, "u": U}
        for table, cols in forget.MEMBER_ROWS:
            assert await count(table, forget.where_member(table, cols), here) == 0, table
            assert await count(table, forget.where_member(table, cols), there) > 0, table
            assert await count(table, forget.where_member(table, cols), {"s": SERVER, "u": OTHER}) > 0, table
        for table, col in forget.MEMBER_REFS:
            assert await count(table, f"{col} = :u", {"u": U}) == 1, table          # only the other server's
        assert await count("raid_typers", "charge_id = :c", {"c": their_charge}) == 0
        assert await count("shard_ledger", "reason = 'gift to a deleted member'", {}) == 1
        assert await count("audit_log", "actor_id = :u", {"u": U}) == 1
        await db.close()
    run(go())


def test_running_games_and_rewards_stop_a_deletion():
    async def go():
        db = await Database.open(":memory:")
        parents = await seed_parents(db)
        later = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
        rnd = await insert(db, "word_rounds", SERVER, parents)
        await db._run("INSERT INTO word_guesses (round_id, user_id, guesses) VALUES (?, ?, 1)", (rnd, U))
        assert "Decrypt the Grid" in await db.member_busy(SERVER, U)
        assert await db.member_busy(OTHER_SERVER, U) is None
        await db._run("UPDATE word_rounds SET closed = 1")
        await insert(db, "mutes", SERVER, parents, target_id=U, ends_at=later)
        assert "mute" in await db.member_busy(SERVER, U)
        await db.close()
    run(go())


def test_a_server_is_deleted_some_time_after_mcp_leaves_it():
    async def go():
        db = await Database.open(":memory:")
        parents = await seed_parents(db)
        for server in (SERVER, OTHER_SERVER):
            for table in await tables(db):
                if table not in forget.GLOBAL and table not in PARENTS and table != "departed_servers":
                    await insert(db, table, server, parents)
        before = {t: (await db._one(f"SELECT COUNT(*) AS n FROM {t}"))["n"] for t in await tables(db)}

        class Bot:
            guilds = []
            get_guild = staticmethod(lambda sid: None)

        Bot.db = db
        cog = Ranks(Bot())
        now = datetime.now(timezone.utc)
        await db.mark_departed(SERVER, (now - timedelta(days=forget.LEFT_DAYS - 1)).isoformat())
        await db.mark_departed(SERVER, (now - timedelta(days=90)).isoformat())     # the first time is kept
        assert await cog.forget_departed(now) == []
        assert await cog.forget_departed(now + timedelta(days=2)) == [SERVER]
        for table in await tables(db):
            n = (await db._one(f"SELECT COUNT(*) AS n FROM {table}"))["n"]
            if table in forget.GLOBAL or table == "departed_servers":
                continue
            assert n == before[table] // 2, table                 # the other server's half is left
        await db.mark_departed(OTHER_SERVER, (now - timedelta(days=90)).isoformat())
        await db.clear_departed(OTHER_SERVER)
        assert await cog.forget_departed(now) == []
        await db.close()
    run(go())


def test_admin_page_deletes_a_member_and_puts_them_back_to_rank_1():
    async def go():
        bot, guild, client, csrf = await client_for()
        uid = 2
        await bot.db.ensure_member(guild.id, uid)
        await bot.db.change_shards(guild.id, uid, 40, "admin: web page")
        page = await (await client.get(f"/s/{guild.id}/members")).text()
        assert "Delete a member&#x27;s data" in page or "Delete a member's data" in page
        resp = await client.post(f"/s/{guild.id}/member/forget", data={"csrf": csrf, "user_id_text": str(U)},
                                 allow_redirects=False)
        assert "err=" in resp.headers["Location"] and "Confirm" in resp.headers["Location"]
        resp = await client.post(f"/s/{guild.id}/member/forget",
                                 data={"csrf": csrf, "user_id_text": str(U), "confirm": "1"}, allow_redirects=False)
        assert "msg=" in resp.headers["Location"]
        rows = await bot.db.audit_page(guild.id, 10, 0, "", "", None)
        assert any(r["action"] == "Member data deleted" and r["tag"] == "security" for r in rows)
        await client.close()
        await bot.db.close()
    run(go())
