# Master Control Program

The Grid's Discord bot for Stormburst Network: activity ranks with XP and Energy, weekly upkeep,
welcomes, the daily StormBurst Grid Telemetry report, the Decrypt the Grid word game with Cipher
Shards, shard-paid renames with an SFW name filter, and an admin web page with Discord login.

- Setup, rules and troubleshooting: [BOT_GUIDE.md](BOT_GUIDE.md)
- Every command: [COMMANDS.md](COMMANDS.md)

Python 3.12, discord.py, SQLite. Run locally with `pip install -r requirements-dev.txt`, then
`python -m pytest -q` for tests and `python -m mcpbot` (with `DISCORD_TOKEN` set) for the bot.

The name filter uses the [LDNOOBW English list](https://github.com/LDNOOBW/List-of-Dirty-Naughty-Obscene-and-Otherwise-Bad-Words)
(`mcpbot/data/blocklist_en.txt`), licensed CC BY 4.0.
