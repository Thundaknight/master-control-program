# Notes for Claude working on Master Control Program

- The build plan lives in Thunder's Claude doc "Master Control Program build plan". Phases: 1 foundation
  (ranks, Energy, welcomes), 2 Telemetry report, 3 Decrypt the Grid, 4 admin web page, 5 renaming.
- Patterns are copied from Thunder's Frostgate bot (Arctic Academy Weather Station). Keep them:
  pure logic in modules with no Discord calls (`grid.py`, `telemetry.py`, `decrypt.py`, `namefilter.py`),
  cogs do the Discord work, fakes in tests. The admin web page is `web.py` (aiohttp, in the bot process).
- Gemini never gets usernames or message text, and the key is only ever sent in a header. Secrets stay in
  the environment, never in the database or on the web page.
- Vocabulary: everything a member earns is **Energy**. Never show "XP" to users (the `xp` column and
  `*_per_xp` weight keys are internal leftovers kept equal to Energy). Ranks are numbers; role names are always read live from Discord, never stored.
- All schedules use `America/Vancouver` (BC, fixed UTC-7). Any time shown in a Discord message uses a
  Discord timestamp (`grid.discord_ts`) so each reader sees their own time zone.
- **Never edit a migration that may have shipped.** Add a new entry to `MIGRATIONS` and bump
  `SCHEMA_VERSION`.
- `COMMANDS.md` is the command reference. When a command is added, removed or changed, update it in
  the same change.
- After any change, add a dated entry at the top of `BOT_GUIDE.md`'s Changelog and update the sections
  it affects (setup, environment variables, troubleshooting).
- Comments say why, not what the code already says. Don't tag comments or docstrings with who asked or when
  (no "(Thunder, date)"); that goes in the changelog. Existing migration notes in `db.py` keep theirs.
- Run tests with `python -m pytest -q` (install `requirements-dev.txt` first).
