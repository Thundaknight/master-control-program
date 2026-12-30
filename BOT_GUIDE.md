# Master Control Program: guide

This is the admin guide for Master Control Program (MCP), a Discord bot that runs "the Grid" on your
server: ranks from activity, welcomes, the daily Telemetry Report, the Decrypt the Grid word game and
other games with Cipher Shards, shard-paid renames and rewards, and an admin web page with Discord login.
For a short overview and quick install, see [README.md](README.md); every command is in
[COMMANDS.md](COMMANDS.md).

## Changelog

- **2026-12-30, light cycles rejoining a race and the arena city:** coming back to the race page during your race
  (after a reload or a trip to the menu) now asks whether to **Continue** or **Leave this race**, and the track shows as
  it should (it used to come back empty). While you're away your bike rides on straight; a race of your own pauses
  until you're back. Leaving puts you out of the race so you can start a new one when it ends. The arena game now has a
  city of tower outlines all around it and a skyline beyond.
- **2026-12-30, light cycles volume and announcer pacing:** a **Volume** button on both game pages opens sliders for
  game sounds (engines, crashes, beeps) and the announcer, plus music on the race page. Each browser keeps its own
  settings. **Sound on/off** (M) still mutes everything. The announcer's Gemini recordings are now made a minute
  apart (they were 25 seconds), because Gemini's per-minute limit was still being hit.
- **2026-12-30, light cycles after an update:** the game's pages now link their script and style with a version
  number, so a browser or Cloudflare can't keep using an old script after the bot is updated. Before this, the menu's
  new **Race** button could do nothing until a hard refresh (Ctrl+F5).
- **2026-12-30, light cycles race music:** race mode can play background music that loops while a race runs. Put an
  MP3 at `music/race.mp3` in the folder that holds the database (with Docker, `DATA_DIR/music/race.mp3`). With no
  file, races have no music. The song isn't part of the bot, so use one you have the rights to play. Sound off (M)
  mutes it too.
- **2026-12-30, light cycles race mode:** a new **Race** choice on the light cycles menu opens
  `WEB_BASE_URL/lightcycle/race`. Everyone in the same voice channel (up to 8) rides one endless course of ramps,
  jumps, tunnels, raised decks and dips, while red hunter bikes jump in over the course walls and try to capture them.
  Riders don't collide with each other: it's everyone against the hunters, ranked by distance. Space (or the Wall
  button on a phone) switches your light wall on and off; it has 8 seconds of power and recharges while off, and a
  hunter that rides into it is knocked out. Ramming a hunter knocks back its capture and can shove it into a bright
  blue wall. Red course walls bounce you off; bright blue ones knock you out. The bot runs the whole race and the page
  draws it. Outside a voice channel it's a race of your own. Best distances are kept only while the page is open. The
  race's announcer uses the browser's own voice for now.
- **2026-12-30, light cycles bot games with friends:** **Bot game** on the menu is now shared by everyone in the same
  voice channel, so you can ride against the bots alone or together. Alone, a round starts as soon as you press Ready;
  with two or more people there, it counts down for the usual start time so the others can get ready. Anyone in it can
  change the number of bots, and riders plus bots still top out at 8. Someone who isn't in a voice channel gets a
  private bot game as before.
- **2026-12-29, light cycles connection readout:** the change that drew your own bike ahead of the bot is undone:
  it made bikes jump before the start and felt laggier. Instead, press **N** (or add `?net` to the address on a phone)
  to show a readout of frames per second, ping, how many messages are queued for you on the bot, and how late updates
  arrive. It shows where lag comes from.
- **2026-12-29, light cycles over Wi-Fi:** the game was choppy on other devices, such as phones on Wi-Fi, because
  the bot's updates arrive unevenly there. The page now measures how unevenly they arrive and waits a little longer
  behind the bot to match (up to 0.4 seconds, 0.1 on a steady connection). If an update is late anyway, the bikes
  carry on moving instead of stopping.
- **2026-12-29, light cycles announcer pacing:** the announcer's recordings are now sent 25 seconds apart
  instead of all at once, because Gemini's free speech tier allows only 3 requests a minute and the rest were
  refused. If Gemini still says too many requests, it stops and tries again an hour later.
- **2026-12-29, light cycles announcer log:** at start the bot now logs what the announcer is doing: no
  `GEMINI_API_KEY` (browser voice), every line recorded, or how many recordings are left and today's requests.
- **2026-12-29, light cycles announcer style:** the way the announcer speaks can now be changed with
  `LIGHTCYCLE_TTS_STYLE` in `.env`, alongside `LIGHTCYCLE_VOICE`. Changing either records the lines again.
- **2026-12-28, light cycles on phones:** the game is laid out for phones in portrait and landscape, with room for
  the notch and home bar. Touch controls turn on at the first touch, so touchscreen laptops get them too. A portrait
  screen gets a wider view, so it sees as much of the arena as a landscape one. Phones render at a lower resolution to
  keep the frame rate up. On a touchscreen there's a **Full screen** button, the screen stays awake during a round, and
  a crash buzzes the phone. Long presses on the steering buttons no longer open the copy menu.
- **2026-12-27, light cycles (first playable version):** a 3D browser game at `/lightcycle` on the admin page's
  address, off unless `LIGHTCYCLE_ENABLED` is set. Bikes steer freely in third person over an arena with raised mesas,
  ramps, sunken trenches with bridges, and a launch bay where everyone starts side by side, shielded, until they ride
  out and the bay rises to flat ground. It has engine and crash sounds and an announcer. Members in the same voice
  channel share an arena; others can watch. On a test bot, `LIGHTCYCLE_TEST_MODE` plays it without login or voice,
  against bots or a second player on the same keyboard. Riders needed, the grace period after leaving voice and the
  countdown are settings in `.env`. With a Gemini key, the bot records the announcer's lines once with Gemini's
  text-to-speech (at most `LIGHTCYCLE_TTS_PER_DAY` requests a day, 8 by default, which is enough for every line) and
  keeps them in an `announcer` folder beside the database; until then the browser's own voice reads them. Shows as
  **Light cycles announcer** on Audit, AI Usage. A member who logs in to play is returned to the game and isn't logged
  as a refused admin log in. The page opens on a menu: a step-by-step tutorial, private bot games, voice channel
  rounds, and challenges where two members in a voice channel ride for Cipher Shards, with an on/off switch and a
  daily limit (0 = the gift limit) under the new **Games, Light cycles** tab. The arena grows 20% for each rider past
  two. It posts nothing in Discord yet. See [Light cycles](#light-cycles). Schema v50 adds
  `settings.lightcycle_challenge_enabled` and `lightcycle_challenge_daily_max`.
- **2026-12-24, test bot:** a second copy of the bot can now run for trying changes on a test server first, on
  another computer or beside the live one. In `.env`, `MCP_NAME` names the container and its data folder,
  `HOST_PORT` is its port on the host, `DATA_DIR` moves the data folder, and `INSTANCE_LABEL` shows a badge on the
  admin page and in the browser tab. An existing install needs no change: the defaults are the old fixed values. The
  data folder also works on hosts with SELinux, such as Fedora. The host port now also follows `WEB_PORT` inside
  the container. The setup commands no longer use `-p`, because the project name comes from `.env`. See
  [Test bot](#test-bot). No schema change.
- **2026-12-24, Firewall Breach:** a new raid game, off by default (Games, Firewall Breach). The server fights one
  Firewall with a shared HP bar over a weekend, in three teams: Scanners, Breakers and Patchers. Schedule a raid or
  open sign-up at once from the page; see [Firewall Breach](#firewall-breach) for the rules. **Pay Cipher Shards** is
  off by default too, with amounts filled in to adjust. The raid post shows the boss, more damaged as its HP drops. The game has its own rank bonus switch (off), temporary
  channel, editable post text, a line in the Telemetry Report, a place in Stats and its Gemini use under Audit, AI
  Usage. The built-in question list grew from 64 to about 195 questions, which Grid Trivia uses too. Schema v49 adds
  the `raid_*` settings, `channel_settings.raid_breakout` and the tables `raids`, `raid_players`, `raid_questions`,
  `raid_scans`, `raid_charges`, `raid_typers` and `raid_alerts`.
- **2026-12-22, live streams in the Telemetry Report:** new switch **Live streams** on the Telemetry page, off by
  default, so the line is gone until you turn it on. While it's off, Go Live starts aren't recorded for the report.
  The line now counts people, like "🔴 **1 program** went live in voice". It used to count every start, so one person
  restarting a share or changing voice channel showed as several streams. Schema v48.
- **2026-12-22, every game in the Telemetry Report:** the report only showed one Decrypt the Grid round and the
  day's glitches. It now lists every Decrypt round, each with its start time, and adds results for Disc Check, Grid
  Trivia, Recognizer Patrol, Energy Surge, Data Heist and the Cipher Streak. A round goes in one report only: a
  solved Decrypt round in the report covering its solve, everything else in the one covering its end. Before, a
  Decrypt round solved after 9 AM the next day was never reported. No new setting and no schema change.
- **2026-12-22, Decrypt words use UK spelling:** a round used CALDRON instead of CAULDRON. Gemini is now asked for
  UK spelling in the word and clue, and any American spelling it still gives is swapped for the UK one before the
  round starts, from a table of about 1,400 words (`mcpbot/data/uk_spelling.txt`, "-ise" not "-ize"). Words from the
  word list are swapped the same way, and **Add word** saves the UK spelling. In the built-in list FIBER and DIGITIZE
  became FIBRE and DIGITISE, and RECOGNIZER is gone (it's Tron's own name, so it can't be respelled). METER, TIRE,
  CURB, DRAFT and LICENSE are never picked, because they're American for one of their meanings. A round already
  running keeps its word. No schema change.
- **2026-12-22, Decrypt guesses must be real words:** a guess like AAAAA told members where every A was. A guess
  of the right length now has to be a real word: otherwise the member is told it isn't one, hears nothing about the
  letters, and it isn't counted as a guess (the 30 second wait still applies). Gemini does the check and gets only
  the guessed letters. Each answer is saved, so a word is asked about once, and words on the built-in list or your
  word list pass without asking. If Gemini can't answer within 8 seconds the guess is allowed, except one letter
  repeated, which is always refused. New switch **Real words only** on the Decrypt the Grid page, on by default;
  its token use is **Decrypt guess check** under Audit, AI Usage. Schema v47 adds `settings.decrypt_word_check` and
  the `word_checks` table.
- **2026-12-22, mutes on the owner and Administrators:** these were still refused with "Server owners and admins
  can't be muted". They now post a request in the approval channel (or the audit channel), like mutes on members
  above MCP's role. Bots, the immune role and shielded members still can't be muted. No schema change.
- **2026-12-22, tags for events and games, poll choice per event:** an event has a **Tags** box (Event tab), and
  each game on Events, Games has one too. An event with tags only recommends remembered games that share at least
  one of them, both on the suggestions post and in the poll, so a "guest night" event only offers games tagged
  "guest night". Members can still suggest anything. An event with no tags uses every remembered game, as before.
  Merging two games keeps both games' tags. Each event also has its own **Poll choice** (Options, Game poll):
  **Single choice** or **Multiple choice**. The switch in Events, Settings is now **Default poll choice** for new
  events; existing events keep what it was set to. Schema v46 adds `events.tags`, `events.poll_multi` and
  `event_games.tags`.
- **2026-12-22, mutes on higher roles go to the admins:** buying a **Mute** on a member whose roles are above MCP's
  (or when MCP lacks Mute Members, or Discord refuses) now posts a request in the approval channel (the audit
  channel when none is set) instead of failing. An admin server mutes them by hand and presses **Complete**, which
  takes the Cipher Shards and starts the time; **Cancel** charges nothing. If MCP can't unmute them when it's over,
  it asks there once. These requests show on the admin page's bell too. Server owners and Administrators still
  can't be muted. Schema v45 (`reward_requests` gets `kind`, `target_id`, `minutes`, `mute_id` and `why`).
- **2026-12-22, Disc Check hint list and sequel fix:** the Disc Check page has a **Hints in each round** list under
  the preview: when each hint posts, what it shows and what a guess counts as from then on, from the saved settings.
  **Fix:** "Red" was accepted as right for *RED 2*. Matching threw away non-Latin letters, so the film's Japanese
  title "RED リターンズ" became plain "red". Letters of every script now count, and an alternate title that is only
  the title without its sequel number ("Scary MoVie" for *Scary Movie 5*) is ignored. Roman numerals count as
  numbers, so "Mission: Impossible" no longer passes for *Mission: Impossible II*, and "Mission: Impossible 2"
  does. Rounds already played keep their results. The hint, Cipher Shards and Energy boxes sit under their titles,
  so they no longer run into the preview.
- **2026-12-22, editable rank bonuses:** the **Rank bonus** column on Settings, Ranks is now a box per rank (whole
  numbers, 1 to 20) saved with **Save ranks**. The defaults are the same x1 to x5 as before. Payouts, game posts and
  the page's own explanations use your numbers. A new rank starts with the highest rank's bonus, and removing the
  highest rank removes its bonus. Schema v44 adds `settings.rank_bonus_values`.
- **2026-12-22, rank bonus on the Ranks page:** Settings, Ranks now shows each rank's bonus (x1 to x5) in a **Rank
  bonus** column, and a **Rank bonus** section below with a switch per game for which ones multiply the Cipher
  Shards a member wins by it. Decrypt the Grid and Disc Check are on, as before; Grid Trivia, Recognizer Patrol,
  Glitch Hunt, Energy Surge and Cipher Streak are off until you turn them on. Data Heist isn't offered, because its
  payout is the crew's own stakes. The built-in post texts say when the bonus is on, through a new
  `{rank_bonus}` value for Edit text. If you edited a game's text, saving tells you when it no longer matches.
  Schema v43 adds `settings.rank_bonus_games` and `surges.paid_total`.
- **2026-12-21, Energy Surge random length:** a new **Random length** switch (off by default, with a ? tooltip)
  on the Energy Surge page. On, each surge runs a random number of full days, 1 to 7, and its goals are that
  share of a full week's goal, rounded to whole messages or whole voice hours (2 days of 120 = 34). It works with
  auto-adjust, which now tracks a full-week ("weekly") goal per surge and scales it to the days, and with
  overcharge, which steps by the previous weekly goal cut to the same days. A fixed start day still starts each
  surge on that day; a Random start day starts the next one 0 to 6 days after the last ends. The page shows the
  next surge's dates, length and goal (admins only), the preview uses them, and Recent surges has a Days column.
  **Auto-adjust change:** a missed goal now drops back to the goal it was raised from (144 missed -> 120) instead
  of staying the same. Schema v42 adds `surge_random_days`, `surge_next_days` and the surges' `days`, `weekly`
  and `voice_weekly`.
- **2026-12-21, Energy Surge auto-adjust:** a new **Auto-adjust goal** switch (off by default, with a ? tooltip)
  on the Energy Surge page. On, each goal type follows its own last surge instead of the Messages and Voice hours
  goal settings, so alternating weeks don't mix messages and voice. The first auto-adjusted surge is 20% above
  the last surge of its type (100 messages -> 120). After that the goal goes up 20% when the last surge of that
  type met it (120 -> 144) and stays the same when it fell short. Overcharge steps by the previous goal instead of
  a full goal: a 120 goal after 100 overcharges to x2 at 220 and x3 at 320. With no earlier surge of a type, the
  goal setting is used. The page shows the next surge's goal (and what it would be if the running surge still
  hits), and the preview uses it. Schema v41 adds `surge_auto_adjust` and the surges' `step` / `voice_step`.
- **2026-12-21, Approval channel and request bell:** Settings, Rewards, Shop has a new **Approval channel**.
  Custom reward requests, and renames, undos and name restores MCP can't do itself, are posted there (pinging
  the admins, with Complete and Cancel) instead of the busy audit channel. Empty means the audit channel, as
  before, and if the picked channel is deleted MCP falls back to the audit channel. The admin page header has a
  **bell** with a count of requests still waiting; clicking it lists each one (the reward or name change, who
  asked, how long ago) with an **Approve in Discord** link to its post. The page checks every minute, and a
  request your browser hasn't shown yet pops up once in the bottom corner. Recent requests links open requests
  to their post too. Schema v40 (`settings.reward_request_channel_id`).
- **2026-12-21, comment tidy:** removed six block labels in the Stats > Games page code that only repeated
  the card titles under them, and the "(Thunder, date)" tags from code comments and docstrings (the dates are in
  this changelog and git). Migration notes in `db.py` are unchanged. No behaviour change.
- **2026-12-21, temporary channels for every game:** Decrypt the Grid, Glitch Hunt, Energy Surge and Data Heist
  now have the same **Temporary channel category** and **Announcement channel** settings as Grid Trivia,
  Recognizer Patrol and Disc Check. Empty category means off (the default), so nothing changes until you pick
  one. How long each channel lives: Decrypt, one round (deleted when the next round starts; the results and
  Cipher Streak posts go to the announcement channel); Glitch Hunt, one glitch (made when it appears instead of a
  random glitch channel, deleted a minute after it's captured or fades; a capture is announced, a fade isn't);
  Energy Surge, its seven days (goal posts stay in its channel, the final tally goes to the announcement
  channel); Data Heist, while the vault is open (the crack result, or an empty vault, goes to the announcement
  channel). Leftover channels are retried like the other games. Cipher Streak follows Decrypt. Schema v39.
- **2026-12-21, barcode progress and scan:** Audit has a new **Barcodes** sub tab for the Disc Check library:
  how many barcodes are made out of every downloaded film, how many are left, the average a night and nights to
  go, failed films, a chart of barcodes made per night, the newest ones, and films waiting in the queue. A
  **Scan for new movies** button (shown once `BARCODE_SCAN_URL` is set) asks your barcode tool to check Radarr
  for newly downloaded films and queue them, so the next night's run makes them before the backlog. MCP still
  only reads the folder; the new files it reads are `.library-status.json` and `.queued-<tmdbId>` (see Disc
  Check). Each scan press is audit-logged under Games. No schema change.
- **2026-12-21, game stats:** a new **Games** sub tab under Stats. It shows rounds played, players, guesses,
  solve rate, guesses per solve and Cipher Shards earned; players per day by game; **Guesses per member**
  (rounds, guesses, right, solved %, guesses per solve, wins, Ciphers); **Games at a glance** per game;
  leaderboards (Sharpest solvers, Longest Decrypt streaks, Best guessers, Fastest glitch catches); where Cipher
  Shards come from and what they're spent on; every Decrypt, Disc Check and Recognizer round, toughest first;
  and the weekly Data Heists and Energy Surges. Chips narrow it to one game. Member profiles gain a row of game
  numbers. No new tracking and no schema change.
- **2026-12-21, Decrypt round results post:** when a Decrypt the Grid round ends (the next round starts, or one is
  started by hand), MCP can post its results to the **Announcement channel** (the game channel when none is set):
  the key word, the five members who decrypted it in the fewest guesses (ties go to whoever solved it first), each
  with their guess count and how many hints they had out when they solved it (the public hints by then, or the
  ones they'd bought, whichever is more), and a **First to decrypt** line for the first solver when they aren't in
  that five. Mentions in it never ping. Turn it on with **Round results post** on the Decrypt the Grid page (off
  by default). Its wording is editable with the second preview's **Edit text** box, with values `{top}`,
  `{first}`, `{word}`, `{started}`, `{solvers}` and `{players}`. The results post stays up; the "Grid decrypted"
  post is still deleted when the next round starts. Schema v38.
- **2026-12-21, Disc Check guess multipliers:** waiting for the hints no longer wins. Each guess adds 1 to a
  member's score before any hint, then 2 after hint 1, 3 after hint 2, 4 after hint 3 and 8 after hint 4, and
  the lowest score wins (a tie still goes to whoever locked in first). Change them under **Guess multipliers** on
  the Disc Check page (1 to 20 each; 1 means no multiplier). Each round keeps the multipliers it started with;
  rounds already running when you update count every guess as 1. The post's rules list the multipliers (new
  `{multipliers}` value for Edit text), the Hints section says what a guess counts as now and after the next
  hint, each hint message says it too, and private replies show the score. Results show "scored 8 in 1 guess"
  when a member's score isn't their guess count. Schema v37. A post text edited before this keeps its own
  wording: press **Reset to built-in** to get the multipliers line.
- **2026-12-21, leftover game channels are cleaned up:** if a Grid Trivia, Recognizer Patrol or Disc Check
  round ends but its temporary channel isn't deleted (Discord refuses or errors, the bot restarts at the wrong
  moment, or the channel isn't in MCP's cache), the game's loop now tries again every tick (every minute, every
  5 minutes for Recognizer Patrol) until the channel is gone. Deleting also asks Discord for a channel the cache
  missed. Each deleted round channel is logged. Data Heist and the other games don't make temporary channels.
  No schema change.
- **2026-12-21, event polls can allow multiple picks:** Events, Settings has a new **Poll picks** switch,
  **Allow multiple selections** (off by default, so polls still take one pick each). When it's on, new game
  polls let each member pick as many games as they like. The game with the most votes still wins (a tie goes
  to the one higher on the poll), and the winner post reads "Picked by 4 of 9 voters." counting each person
  once. A poll that is already open keeps the setting it was posted with. Database version 36. (Also: a
  new event date now records the tick's time as when it was set up, which fixed a test that broke once its
  fixed date passed; no change in how the bot behaves.)
- **2026-12-20, Recognizer Patrol shows the month only:** the quiz post now says when the quote was sent as a
  month and year, like "October 2026", instead of the full date, so the message is harder to look up with
  Discord search. The month is in Pacific time. The `{sent}` value in an edited post text gives the same
  month and year, so saved texts need no change. No schema change. (This change was written on 2026-12-17
  but never reached main.)

- **2026-12-20, Disc Check made easier:** the round post now shows the film's **year** and **genre** from the
  start (new `{year}` and `{genres}` values for Edit text). The hints are now runtime and rating, then a main
  actor ("Starring ..."), then studio or series, then the title with letters blanked. **Hint timing** on the
  page is either **Spread over the round** (2, 4, 6 and 10 hours of a 12-hour round, scaled, as before) or
  **Set times**, four hours:minutes boxes after the start; a time at or after the close is skipped. Each round
  keeps the timing it started with. The actor hint needs a `cast` list (top-billed first) in each film's
  `.json`; films without one say "No cast on file". Schema v35. A post text edited before this keeps its own
  wording: press **Reset to built-in** to get the year and genre boxes.
- **2026-12-19, Disc Check name:** the movie barcode game is now called **Disc Check** (it was spelled Disk
  Check). Its temporary channel is #disc-check. Settings and rounds are unchanged.
- **2026-12-19, Disc Check:** a new game under **Games**, off by default. Each round posts one film's
  *barcode* (every moment of the film squeezed into one image, left to right) and members guess the film.
  Rounds start on the weekday and time rows in **Round times** (several a day are fine; days with no row have
  none) and stay open 12 hours by default. Members press **Scan disc** and type a title as often as they like,
  once every 15 seconds; every reply is private and nothing public says who's right until the round closes.
  Four hints post over the round (decade and genres, runtime and rating, studio or series, the title with
  letters blanked). At the close the results post in the announcement channel reveals the film and ranks
  everyone who got it by fewest guesses (a tie goes to whoever locked in first): 5, 4 and 3 Cipher Shards for
  1st, 2nd and 3rd and 1 for everyone else, times the rank multiplier, plus 20, 15, 15 and 10 Energy (1st also
  counts as a game win). The films come from a folder of barcode images you make yourself (see Disc Check
  below and `BARCODE_DIR`). Schema v34.
- **2026-12-18, phone menu:** on phones (700px wide and under) the admin page header shows just the logo and
  **MCP** and a menu button. The top tab bar is gone on phones; the menu button opens a dropdown with the full
  name and server at the top, then every section, with your name and **Log out** at the bottom. Stats, Games, Events, Settings and Audit
  fold open to show their sub tabs, with the section you're on already open and the current page highlighted.
  Tap outside or press Escape to close it. Wider screens are unchanged.
- **2026-12-18, Commands tab:** Settings has a new **Commands** sub tab listing every slash command with what it
  does and an on/off switch, on two sub tabs: **Everyone** (`/status`, `/ciphers`, `/rename`, `/unrename`,
  `/recognizer optout|optin`) and **Admin** (every `/mcp` command, grouped by `/mcp rank`, `/mcp game` and so
  on). Turning one off takes it out of Discord's / menu on the server (an out-of-date Discord app that still
  shows it gets a private "turned off" reply). Every change is audit-logged (Settings tag). To make this
  possible MCP now registers its commands **per server** instead of globally: on startup it clears its global
  commands once and sends each server its own list. Commands may vanish for a few seconds while MCP starts.
  New table `disabled_commands` (schema v33).
- **2026-12-18, Rewards limited to ranks:** every custom reward has a **Who can buy** row of rank checkboxes, and
  so do Rename, Mute, Shield, Decrypt hint and Gift on their own tabs. None ticked means every rank (as before).
  A member of another rank who presses the button gets a private "only for ..." reply and nothing is charged;
  `/rename` follows the Rename limit too. Undo rename is never limited, and anyone can receive a gift. The shop
  post adds "Only for @Rank role ..." to a limited reward's line (role names are read live from Discord), and
  My Ciphers only lists rewards the member's rank can buy. Schema v32.
- **2026-12-18, Fun rank-up posts:** rank upgrade posts no longer all say "Program upgrade complete". Gemini
  writes a fresh, excited Tron-style line for each one (warmer for low ranks, more epic near the top), and is
  told the last 8 lines so it doesn't repeat itself. Gemini only gets the old and new rank names, the rank
  number and the server's name, never who ranked up: it writes `{member}` and `{rank}`, which MCP fills in (the
  mention still doesn't ping, and the rank stays bold). A line with a mention, a link, a missing placeholder or
  over 220 characters is thrown away. When Gemini is off, not set up or can't answer, MCP picks one of 10
  built-in lines instead (also never one of the last 8). Turn Gemini off with **Gemini rank-up lines** on
  Settings, next to **Rank announcements**. The post now goes up a moment after the promotion, while Gemini
  writes it. Shows as **Rank-up lines** on Audit, AI Usage. Demotion posts are unchanged. Schema v31.
- **2026-12-18, Gemini tries again when it's busy:** when Gemini answers "busy" or "down" (HTTP 429, 500, 502,
  503 or 504), the connection drops or a call times out, MCP now waits 3 seconds and tries again, then 10 seconds
  and tries once more, before falling back (word list, built-in clue, built-in quips, and so on; the rename check
  still lets a name through that the word filter passed). Before, one busy answer meant the fallback straight away,
  which is why a Decrypt round could get a word-list word on a day Gemini was overloaded for a moment. Other
  errors (a bad key, a refused request) aren't retried. Each try counts as its own call on Audit, AI Usage, and
  the log says which try failed (`Gemini answered HTTP 503 (try 1)`). Also fixed: a round's start time is now
  the time it was due, not the moment the post went up after Gemini answered.
- **2026-12-18, Upload security check:** custom reward uploads only accept images, sounds and video. Each file
  must have an allowed extension (PNG, JPG, GIF, WebP; MP3, WAV, OGG, Opus, FLAC, M4A, AAC; MP4, M4V, MOV, WebM,
  MKV, AVI), Discord must report the same kind, and MCP reads the file's first bytes to make sure it really is one
  (a renamed .exe is refused). Programs, disk images (.iso), documents and archives are refused with a private
  message, and nothing is sent. Files bigger than the server lets MCP post are refused instead of passed on as a
  link. The **File upload** field type is now **Media upload (image, sound or video)**.
- **2026-12-18, Fields and tabs for custom rewards:** each custom reward can ask the member for up to 5 things
  when they redeem it: a **text** box, an **image upload** or a **file upload**, each with a field name, a line
  saying what's requested, and a Required switch. They show in the pop-up after the member presses the button
  (a reward with no fields still offers the optional note). Answers go in the request in the audit channel, and
  uploads are posted with it (a file too big for MCP to post again is passed on as its link). An image field
  only takes images. The Custom page now has its own tabs: **New**, one per reward (where its fields are set),
  and **Recent requests**. Needs discord.py 2.7 or later (`requirements.txt`). Schema v30.
- **2026-12-18, Telemetry covers report to report:** the daily Telemetry report now counts everything from
  9 AM yesterday up to 8:59 AM today (Pacific), the time between two posts, instead of midnight to midnight.
  It is still named for yesterday: the Dec 18 post is "Telemetry for December 17". The date in the post now
  shows the same day in every time zone from UTC-11 to UTC+11. The dashboard's second stats row follows it:
  "Since yesterday 9 AM" before 9 AM and "Since 9 AM today" after, counted from the hourly Stats (so excluded
  channels are left out, as in the report). `/mcp report test` before 9 AM shows the window so far.

- **2026-12-18, Custom rewards:** a new **Custom** sub tab under Settings, Rewards lets admins make their own
  shop rewards, each with its own button text (up to 40 characters), description (its line in the shop post),
  cost in Cipher Shards (0 = free) and an on/off switch. New rewards start off. Up to 15 can be on at once (the
  most a Discord post can hold alongside the built in rewards); they show after the built in rewards with a 🎟️.
  MCP can't hand them out itself, so when a member buys one (with an optional note) it posts a request in the
  audit channel, pinging the MCP admin role and the Administrator roles, with **Complete** and **Cancel**. The
  Cipher Shards are only taken when an admin presses Complete, at the price the member saw. A member can have
  one open request per reward. Without an audit channel custom rewards can't be bought. Completed ones are
  announced in the announcement channel. Schema v29 (`custom_rewards`, `reward_requests`).
- **2026-12-18, Energy Surge overcharge:** a new **Overcharge** switch (off by default) and **Overcharge bonus**
  (10) on the Energy Surge page. With it on, the Grid can go past the goal, and every further full goal adds the
  bonus times that level's number to everyone's payout: x1 = 10, x2 = 10 + 20 = 30, x3 = 10 + 20 + 30 = 60. For
  a both-goals week, the slower goal sets the level. The surge post gets an Overcharge section (the `{overcharge}`
  value for edited post text; older edited text gets it added at the end), the channel hears each new level, and
  Recent surges shows the level and what was paid. Each surge keeps the setting it started with, so turning it
  on applies from the next surge. Schema v28.
- **2026-12-18, Name changes MCP can't make go to the admins:** when a member buys a rename (or an undo) for
  someone whose roles are above MCP's, or Discord refuses the change, MCP no longer turns the buyer away. It posts
  the request in the audit channel, pinging the MCP admin role and every role with Administrator (the owner if
  there are none), with **Complete** and **Cancel** buttons. An admin changes the nickname by hand and presses
  **Complete**: only then are the Cipher Shards taken and the rename started (announced as usual). When such a
  rename ends, MCP posts another request to put the old name back. Cancel charges nothing. Buttons keep working
  after a restart. Without an audit channel MCP refuses these renames as before. Schema v27 (`name_requests`).

- **2026-12-18, Audit tab with AI Usage:** the **Audit log** top tab is now **Audit**, with two sub tabs: **Logs**
  (the audit log, same address as before) and **AI Usage**. MCP now logs every Gemini call with the token counts
  Gemini sends back (input, output, thinking and total), the model, the feature that made it (Decrypt word,
  Decrypt clue, Grid Trivia, Telemetry quips, Bot status, Rename check) and whether it failed. Only the counts are
  kept: no prompt, reply or member. AI Usage shows totals with the change against the previous period, tokens per
  day stacked by feature, tokens by hour and a weekday/hour heatmap of when usage is highest, a share by feature,
  a by-feature table and a day-by-day table (Export CSV downloads both), over 7, 14, 30, 90 days or all time. All
  servers share one Gemini key, so the numbers are the whole bot's. Counting starts when this version is
  installed. **Logs** now gives every entry a **tag** (Security, Ranks, Energy, Settings, Games, Rewards, Events,
  Other), with filter chips that show each tag's count, and a **search** box that matches the action, target,
  details or the member's name. Web page log ins are logged under Security, and so are refused ones (a member
  who isn't an admin); they aren't posted to the audit channel. Until now audit entries were kept forever; now
  each one is deleted once it's older than its tag keeps it, every night at 12:10 AM: **180 days** for Security,
  Ranks and Energy (admin role, audit channel, General settings, log ins, rank and upkeep changes, Energy and
  Cipher Shard adjustments), **90 days** for everything else. AI usage rows are kept a year. Older entries get
  their tag when this version first starts. Schema v26. Also fixed: a **?** tooltip inside a big heading no longer shows through the
  heading text on a phone.

- **2026-12-18, Data Heist waits for its opening day:** turning Data Heist on partway through the week no
  longer opens a vault straight away. The vault opens only on its opening day (Monday by default), at the
  opening hour or later that day if MCP was offline then. **Open this week's vault now** on the Data Heist page still opens one
  early on purpose.

- **2026-12-18, Events > Games and fewer remembered games per poll:** a new **Games** sub tab under Events
  lists the remembered games (with rename, merge and forget), and below them the poll winners that aren't
  remembered yet. It replaces the Game memory table on Events, Settings. With **Use remembered games** on,
  remembered games now fill at most half of a poll's answers: the 2 that won most recently, then random
  picks from the other remembered games. The rest of the answers are the most suggested games. The
  suggestions post's built-in "Already on the poll" heading now reads "Remembered games". No database change.

- **2026-12-18, several Decrypt rounds a day:** the Decrypt the Grid page has a **Round times** list (Pacific,
  **+ Add round**, an on/off switch and **Remove** on each). A round posts at each time and stays open until the
  next one starts, then its posts are deleted as before. One time (12:00, the default) works exactly like
  before. The table under the list shows each round's open window and hint times as you edit. **Hint timing**:
  **Spread** (default) fits all four hints into each round at the same share as 2, 4, 6 and 10 hours of a day
  (a 6 hour round: 30 minutes, 1 hour, 1½ and 2½ hours); **Fixed** keeps 2, 4, 6 and 10 hours and skips the ones
  after the round ends. **Reward in later rounds** (default 50%) is the share of the usual Cipher Shards and
  Energy a win pays from the day's second round on (the third-weekly-win bonus stays whole). **A day counts as
  solved when** (Cipher Streak): any round that day (default) or every round. **Plays** has a **Round** column.
  **Start a round now** (and `/mcp game start`) now always starts a fresh round that runs until the next round
  time; `/mcp game reopen` works on the current round. A round time missed by more than 30 minutes (bot down) is
  skipped. Every setting on the page now has its help in a **?** tooltip, and the On boxes are toggle switches.
  The post text has a new value **{hint_times}** ("2, 4, 6 and 10 hours"); saved texts using {hint_hours} keep
  working. Schema v25.

- **2026-12-18, poll times in hours or minutes, option tooltips:** **Suggestions close** and **Poll ends**
  (on an event's Options tab, and as defaults under Events, Settings, Default Times) now take a number plus
  **hours** or **minutes** before the start, like reminders. Existing events keep their hours. The poll must
  end after suggestions close, or the event isn't saved. The explanations under each option on the Events
  pages are now in a **?** tooltip beside the option's name. Schema v24.

- **2026-12-18, on/off toggles:** every on/off setting on the admin pages (the "On" boxes on Settings, Games
  and Rewards tabs) is now the chrome toggle switch the Events pages use, instead of a tick box. Lists where
  you pick several (weekdays, sector watch counts) and the Bot status "Forever" box stay tick boxes. Saving
  works the same.
- **2026-12-18, event signup start time and post text on new events:** the event page's Event tab has
  **Signup start time**: how many days or hours before the start the signup post, the suggestions post and
  the Discord event go up. 0 (the default) keeps the old way: as soon as the date is set up, right after the
  last date ends. Events, Settings has **Default signup start time** for new events. An event with a poll
  can't open its signup after suggestions close. The **New event** page now shows every post's preview with
  an **Edit text** box, so the wording can be changed before the event is created; the text is saved when
  you press **Create event**. Schema v25.

- **2026-12-18, event planner:** a new top tab **Events** with sub tabs **Calendar**, **Events** and
  **Settings**. Each event has a planning channel and a voice channel, and each date of it becomes a Discord
  scheduled event in that voice channel. Per event, under **Options**: a signup post (MCP's **Sign up** button
  and Discord's **Interested** click both count), any number of reminders (**+ Add reminder**: hours or
  minutes before; a **Final** reminder tags only those signed up and has **Delay 15 min** and **Delay 30 min**
  buttons), a game poll (**+ Add poll**: a suggestions post, then a Discord poll, with remembered games added
  first), auto start when someone signed up is in the voice channel within 30 minutes either side of the
  start, cancel if nobody shows, and an attendance reward (built for later, off). Events repeat one time,
  daily, weekly (the default), every 2 weeks, monthly by weekday or monthly by date. Every post has an
  **Edit text** box. The bot needs **Create Events** (or **Manage Events**) and **Create Polls**, see Setup.
  No new commands. Schema v22.

- **2026-12-17, random glitch count:** the Glitch Hunt page now has **Fewest glitches a day** (was "Glitches a
  day", and can now be 0) and **Most glitches a day**. Each glitch day gets a random number from the fewest to
  the most, so fewest 0 and most 3 gives 0 to 3 glitches. A most of 0, or any most below the fewest, means
  always the fewest, so fewest 2 and most 0 is always 2. Most starts at 0, so nothing changes until you set
  it. The count is drawn with the day's times, so a change applies from the next day. Schema v21.

- **2026-12-17, `/mcp game reopen`:** reposts today's Decrypt the Grid round with its **Transmit guess** button.
  Use it once for a round that was solved and locked before the update above: it opens the round again,
  deletes the old round post and the old "Grid decrypted" post (both showed the word), posts the hints that
  are due so far again and announces the winner again without the word. Anyone who saw the old posts already
  knows the word. On a round that's already open it just reposts it. No database change.

- **2026-12-17, Decrypt the Grid stays open all day:** a solved round no longer locks. It stays open until the
  next round posts at noon, so everyone gets a full day to play. The first member to decrypt it still wins the
  full reward (rank multiplier, Energy, the win and the weekly bonus); everyone who decrypts it after that gets
  a late reward, once: **1** Cipher Shard whatever their rank, half a win's Energy (10) and a game win, but
  never the weekly bonus. All three are settings on the Decrypt the Grid page (**Reward after the first
  solve**, **Energy after the first solve** in percent, **Count it as a win**). The word stays hidden until the round
  closes: the round's post says who cracked it and how many have solved it since, the hints keep posting, and
  the winner's "Grid decrypted" post names the winner, their guess count and total wins, never the word. That
  post can go to its own **Announcement channel** (new setting on the Decrypt the Grid page, empty means the
  game channel) and is still deleted when the next round posts. Members who already solved it can't guess or
  buy hints again. The Telemetry Report leaves the word out while the round is still open (at 9 AM it always
  is), and the Plays view shows "(+N after)" next to the winner. If you edited the Decrypt post text, rules 4
  and 6 of the built-in text changed (rule 4 uses the new `{late_reward}` value): copy them over if you want
  them. Schema v20.

- **2026-12-16, Gemini picks the Decrypt word:** at noon, before the round posts, Gemini picks the day's word
  and writes its clue. Any word is allowed, no theme, 5 to 10 letters A to Z. Gemini only gets those rules
  and the words used in the last 90 days, to skip them, never anything about members. Its pick has to pass
  the same checks as an admin's word, the rename word filter, the 90-day repeat check and the clue check
  (the clue can't give the word away). If Gemini isn't set up, can't be reached or answers twice with
  something unusable, the word comes from the word list as before. Turn it off with **Gemini words** on
  the Decrypt the Grid page or `/mcp game ai false`. The Plays view's Recent rounds table has a new
  **From** column (Gemini or Word list), and `/mcp game words` marks Gemini's rounds. Schema v19.

- **2026-12-16, Decrypt the Grid tidies up:** when the noon round posts, MCP deletes the last round's post and
  its "Grid decrypted" post, so the game channel only holds today's round (Cipher Streak posts stay). A post
  that was already deleted by hand is skipped; one MCP can't delete is tried again at the next round.
  "Grid decrypted" posts from before this update weren't saved, so delete those by hand once. Schema v18.

- **2026-12-16, sector watch checkboxes:** on the web page's Telemetry tab, a sector watch's Counts
  dropdown is now a list of checkboxes (Images, Videos and links, Messages, Voice time), so one watch can
  count any mix. It reads "All (images, videos, messages, voice)" when every box is ticked, otherwise it
  lists the ticked ones. Each watched channel or category is now one row; Remove removes everything
  watched there. No database change: the ticked counts are stored one watch each, or as `all` when every
  box is ticked, so `/mcp report watch` keeps working and its watches show up in the same row.

- **2026-12-16, server-neutral docs:** the README is rewritten as a general introduction with features,
  installation, usage and a screenshot of the admin page's Stats tab (`docs/images/admin-stats.png`, made
  up names). This guide, `COMMANDS.md`, `.env.example` and `docker-compose.yml`'s comments no longer name
  a particular server, domain or host: setup now says "your domain" and "your reverse proxy". The fixed
  `/mcp xp exclude` in setup step 3 now reads `/mcp energy exclude`. The bot itself no longer has a server
  name built in: the Telemetry Report's greetings ("Good morning, <server>."), the Gemini prompts for the
  report and the daily thought, and the admin page's header and login page all use the server's name as
  Discord gives it, live. With no name (or, on the login page, with the bot in more than one server) the
  greeting says "programs" and the page leaves the name out. No schema or command change.

- **2026-12-16, glitch tidy-up and report line:** a Glitch Hunt post is deleted 60 minutes after it's captured
  or fades. "Remove the post after" on the Glitch Hunt page changes that, and 0 keeps posts. The daily
  Telemetry Report has a new line for the day's glitches, like "👾 **2 programs** found glitches. Congrats to
  @a and @b (x2)!", where (x2) means that member caught two. The mentions don't ping, and Gemini only gets
  the number. Schema v17.

- **2026-12-16, Stats panel tooltips:** the short note beside each Stats panel's title (for example "Every
  message in the channels the stats count" or "Top six and everyone else") is now a **?** beside the title.
  No schema change.

- **2026-12-16, bot status thought:** MCP can show a short "thought" under its name in the member list (a
  Discord custom status). Turn it on under **Settings, Bot status**. Each day just after midnight Pacific
  it picks a new one: Gemini writes it when **Gemini thoughts** is on (Gemini only gets the server's theme
  and a few example thoughts, never names or messages), otherwise or when Gemini can't answer, MCP picks
  one at random from the **Built-in thoughts** box (20 to start, one per line, all editable; empty the box
  to get the 20 back). The day's pick is kept, so a restart doesn't change it. **Pick a new thought for
  today** swaps it right away. A **Fixed message** shows instead of the daily thought until its end time
  (Pacific) or forever; when it ends, the daily thought comes back. The page has a member-list preview.
  The status is one per bot, so with more than one server the first with the thought on decides it.
  Schema v16 (`status_*` settings columns). No command change.

- **2026-12-16, dashboard tidy-up:** the "Each band is one rank" note under the rank band, the "Off:"
  list of games under Games, and the "Energy earned since midnight" note are gone. The spoiler hint moved
  into a **?** beside the Games heading. The second stats row is labelled just "Today" (or "Yesterday"
  before 9 AM), with a **?** that says which Telemetry report it goes into. On the Stats pages, "Stats
  counted since" moved into a **?** beside the sub tabs, and the notes under the Emoji, Channels and Members
  titles moved into a **?** beside each title. Under Settings, the notes on Ranks, Energy and Welcome moved
  into a **?** beside the page title, and the Sector watches note on Telemetry into a **?** beside that
  heading. No schema change.

- **2026-12-16, editable game posts:** every game page (Decrypt the Grid, Glitch Hunt, Energy Surge, Data
  Heist, Recognizer Patrol, Grid Trivia) has an **Edit text** box under its preview. The whole post is one
  block of text: a first line starting `# ` is the title, `## Name` starts a full-width section and `### Name`
  a small side-by-side box. Values in braces, like `{questions}`, `{reward}` or `{closes}`, fill in live when
  the post is made; each page lists its own and puts one at the cursor when pressed. The preview follows as
  you type. Unknown values are refused on save so typos show. A section that comes out empty (like Decrypt's
  `{streak}` with the streak off) is left out. **Reset to built-in** goes back to the old wording. Only the
  post while the game runs uses the text (solved, closed and result posts keep theirs; a surge that hits its
  goal still switches its title to "goal reached!"). A post already up uses the new text at its next update.
  Schema v15 (`post_*` settings columns, empty = built-in). No command change.

- **2026-12-16, Energy Surge wording and payout time:** the surge post has new text ("Energy is surging
  through the Grid, we need to collect it. Reach 40 voice hours between Dec 14 to 20.", and a reworded How it
  works ending "Payouts land when the surge subsides."). A surge now ends and pays out the moment its seven
  days are over (midnight Pacific after the last day) instead of waiting for the next surge's post. The
  "Ends" countdown shows that time. The Data Heist post is reworded too ("Pooling Cipher Shards we can
  attempt to overload the vault lock on Friday", and How it works talks about charging the overload; a
  failed overload "consumes all the Ciphers and the whole vault is lost"). Recognizer Patrol's How to play
  is now three steps plus a note, and the message's author may now guess on their own quote, but earns no
  Cipher Shards, can't take the first-right bonus and isn't counted in the reveal. Grid Trivia's post now opens "It's Trivia Night in the Grid! Can you answer
  the questions in time?" with a reworded How to play and a Rewards line. No schema or command change.

- **2026-12-16, dashboard panels:** Modules now lists every module in three groups (Server, Games,
  Rewards), each linking to its page, with a steady light: solid white when on, dark grey when off (the
  old flashing is gone). Beside it, a Games panel shows today's state of each game that's on (Decrypt word,
  hints and Cipher Streak days, glitch catches and the times still to come, surge progress, heist vault,
  Recognizer author, trivia questions). Answers and secret times sit behind a dark bar you click to show,
  like a Discord spoiler. The third column turns every 30 seconds between Programs by rank, Top Energy
  today (top 10 since midnight Pacific) and Top Cipher Shard holders (top 10), with buttons to jump to one.
  No schema change.

- **2026-12-16, game previews:** every game page under Games now has a Discord-style preview of its post
  next to the settings, like Decrypt the Grid: Glitch Hunt (with its red Capture button), Energy Surge,
  Data Heist (with Add Ciphers), Recognizer Patrol (a sample quote and the Who sent it? menu) and Grid Trivia
  (with Start trivia). Each preview is drawn from the saved settings, so rewards, goals, times and the channel
  name match what will post. Previews now also show block quotes, the embed's time in the footer, "in 4 days"
  for long countdowns, and Discord's long date styles. No settings, commands or schema changed.

- **2026-12-16, temporary game channels:** Grid Trivia and Recognizer Patrol can each run in a channel of
  their own that MCP makes when the round starts and deletes when it ends. Pick a **Temporary channel
  category** on the game's page: at the start time MCP makes `#grid-trivia` or `#recognizer-patrol` in that
  category with no permissions of its own, so it stays synced to the category's permissions. When the round
  ends, the result goes to the game's **Announcement channel** (empty means the game channel): Grid Trivia
  posts the results and the answers, Recognizer Patrol posts the quote with the author and who got it right.
  Then the channel is deleted. Leave the category empty to keep posting in the game's usual channel. MCP
  needs **Manage Channels** in the category. If it can't make the channel, the round posts in the usual
  channel instead (and the log has a `couldn't make a channel` line). Schema v14.

- **2026-12-15, Decrypt guess count:** when someone solves Decrypt the Grid, the "Grid decrypted" post,
  the round's post and the winner's private note say how many guesses that member made in the round,
  counting the winning one (for example "in **3** guesses" or "on the first guess"). Guesses blocked by the
  30-second cooldown don't count. Rounds won before this update show no count. Schema v13.

- **2026-12-15, random surge day:** Energy Surge's start day can be **Random**. Each surge still runs seven
  days and pays out when it closes. The next one starts on a random day in the week after, from the day the
  last one closes (so two can run back to back) to six days later, at the post hour. The day is drawn once
  and saved, so a restart doesn't change it. Only the admin page shows it, so members can't tell when the next
  surge comes. With **alternate**, the goal now switches from the last surge's type. Schema v12.

- **2026-12-15, game days and times:** the new games get day and hour choices on their pages, like Grid
  Trivia. **Glitch Hunt** and **Recognizer Patrol** have Days checkboxes (every day by default). Glitch
  Hunt keeps its earliest and latest hour, so it has a random time window on the ticked days. **Energy
  Surge** has a start day and post hour: the surge week runs from that day for seven days, and the next
  post closes and pays out the last one. Its goal can also be **both**, which needs the messages goal and
  the voice hours goal in the same week, with a progress bar for each. **Data Heist** has an opening day and
  hour and a crack day and hour. A vault keeps the crack time it opened with. Defaults are unchanged
  (Monday 9 AM, and the heist cracks Friday 6 PM). Decrypt the Grid is unchanged. Schema v11.

- **2026-12-15, shop post wording:** the Rewards shop post no longer says "Press a button below; only you see
  your choices." or has the "Win Decrypt the Grid to earn more Ciphers." footer.

- **2026-12-15, Mute is voice only:** the Mute reward is now a voice **server mute** instead of a timeout, so
  text chat isn't affected. The member must be in a voice channel when the mute is bought. MCP unmutes them
  when the time is up; if they left voice first, MCP unmutes them as soon as they join again (Discord can
  only unmute someone who is connected). MCP needs **Mute Members** (Timeout Members is no longer needed).
  Schema v10 adds `mutes.lifted_at`.

- **2026-12-15, Rewards shop:** a new **Rewards** sub tab under Settings replaces the Renames tab (the old
  address redirects). It has its own sub tabs: **Shop** (shop channel, announcement channel, immune role,
  **Post shop** and a preview), **Rename** (prices, Gemini check, active renames, name filter), **Mute**,
  **Shield**, **Decrypt hint** and **Gift**. Admins post one shop embed in a channel; members press its buttons (Rename,
  Undo rename, Mute, Shield, Decrypt hint, Gift Ciphers, My Ciphers) and finish in private steps. Changing a reward
  updates the post. New rewards: **Mute** (a Discord timeout, default 40 Cipher Shards for 5 minutes, one
  per buyer every 24 hours, nobody muted twice within 24 hours), **Shield** (default 30 for 3 days, blocks
  new renames and mutes), **Decrypt hint** (default 5 per hint: today's next hint early, privately; bought hints
  don't lower the buyer's reward) and **Gift Ciphers** (free, up to 50 a day per giver). All are off until switched
  on. Mutes need the new **Timeout Members** permission. New admin commands `/mcp rewards shop|mute|shield|hint|gift`.
  Schema v9 (settings columns, tables `mutes`, `shields` and `hint_buys`; gifts are logged in `shard_ledger`).

- **2026-12-15, Grid Trivia:** a new game with its own page under **Games** (off until turned on there).
  On the weekdays ticked on that page (every day by default), at 3 PM Pacific, a set of 5 multiple-choice
  questions posts. Members press **Start trivia** and answer privately, 20 seconds a question. Scores and
  answers post at midnight Pacific: 2 Cipher Shards per right answer and 5 more for a perfect score.
  Gemini writes each round's questions (the built-in list in `mcpbot/data/trivia.txt` fills in when it
  can't). Schema v8 adds the settings and the tables `trivia_rounds`, `trivia_answers` and
  `trivia_results`. See "More games" below.

- **2026-12-15, five more games:** Glitch Hunt, Energy Surge, Data Heist, Recognizer Patrol and the Cipher
  Streak, all paid in Cipher Shards, each with its own switch under **Games** on the admin page (the Cipher
  Streak's is on the Decrypt the Grid page). All five are off until turned on there. Schema v7 adds
  their settings and tables. New member commands: `/recognizer optout` and `/recognizer optin`. See
  "More games" below for the rules.

- **2026-12-15, report footer:** the Telemetry Report no longer has the "Report for <day> (Pacific)" footer, since
  the date is already at the top. The sign-off ("End of line.") is the last line. Test posts still say they are tests.
- **2026-12-15, Stats tab:** a new **Stats** tab in the admin page's top bar, with sub tabs Overview,
  Messages, Voice, Media, Emoji, Channels and Members. Each has a 7, 14, 30 or 90 day or All time range,
  charts you can hover, tables you can search and sort, and Export CSV. Click a member for their own
  charts, favourite channel, favourite emoji and busiest hour. To feed it, MCP now counts every message
  (no cooldown), every minute in voice (muted and alone included, not the AFK channel), images, GIFs,
  videos and other files separately, emoji typed in messages and emoji reactions, all per Pacific hour,
  member and channel (schema v6, tables `stats_hourly` and `stats_emoji`; only counts, never text).
  Energy and ranks are unchanged. Channels left out of the Telemetry report are left out of the stats.
  The stats start counting on the day this version is installed.

- **2026-12-15, wide screens:** the admin page now uses up to 1840px of width (most of a 1920x1080
  screen) and narrows smoothly with the window. The Dashboard puts Modules, Today's Decrypt the Grid and
  Programs by rank side by side when there's room. Settings forms show their fields in two columns on
  windows 1400px and wider. Phone and portrait layouts are unchanged.

- **2026-12-15, dashboard:** the rank band shows each rank's Discord role name, and falls back to R1, R2
  and so on where a band is too narrow for the name. Under the 7-day numbers, a second row shows the same
  four for the day the next Telemetry report covers: yesterday before 9 AM Pacific, today so far after. It
  counts all tracked activity, so it can run a little higher than the report, which leaves out excluded
  channels.

- **2026-12-15, logo:** the admin page header says **Master Control Program** and shows the MCP logo
  (the purple program in the gold circuit ring, with its background made transparent). The logo is also the
  browser tab icon. Both are served from `mcpbot/data/` at `/logo.png` and `/favicon.png`, no login needed.
  On phones the header stays on one line: your name is hidden and Log out sits beside the logo.

- **2026-12-15, /ciphers:** `/shards balance` and `/shards top` are replaced by one command, `/ciphers`, which
  shows your own Cipher Shards. The web page's Members and Game tables say "Ciphers", and bot replies say
  "Cipher Shards" instead of "shards". The admin command `/mcp game shards` is now `/mcp game ciphers`. The old
  `/shards` command disappears from Discord on the next start.
- **2026-12-15, separate cooldowns:** messages and image, GIF or file messages each have their own seconds
  setting and their own timer, shown on the same line as their Energy ("3 Energy, once every 30 seconds").
  New `/mcp energy weight` key `media_cooldown`; it starts from the old shared value.
- **2026-12-15, Energy settings:** voice and Go Live each have a Points and a Minutes setting (for example
  2 Energy every 10 minutes). An image, GIF or file message now earns its own Energy value (default 5)
  instead of a bonus on top of the message Energy. On the web page the order is message, image, seconds
  between counted messages, voice, Go Live, game win. Saved old settings carry over (old bonus + message
  becomes the image value). New `/mcp energy weight` keys: `media`, `voice_points`, `voice_minutes`,
  `stream_points`, `stream_minutes`.
- **2026-12-14, report title:** the daily report's embed title is now "⚡ Telemetry Report" (was
  the server name followed by "Grid Telemetry").

- **2026-12-15, Decrypt the Grid shows only the length:** the round's post no longer shows the scrambled
  letters. Its **Key** line is one blank per letter, and letters fill in only as the letter hints drop.
  A fourth hint at 10 hours shows the middle letters scrambled, between the first and last letter. The
  reward stays at 1 base shard for that hint. The admin page preview and reward note match.

- **2026-12-14, Decrypt the Grid views:** the game's page has two views. **Settings** holds the on/off
  switch, game channel, the round preview, Start today's round and the rewards. **Plays** holds Recent rounds
  and the word list; adding or removing a word returns you to Plays.

- **2026-12-14, game preview and Welcome fix:** Games, Decrypt the Grid now shows a Discord-style preview
  of the round post beside its settings (sample word, the real embed text and the Transmit guess button).
  Channel pickers on the web page no longer spill past their box when a channel name is long.

- **2026-12-14, web page navigation:** the top bar is now Dashboard, Members, Games, Settings and Audit
  log. Games has a Decrypt the Grid sub tab; Settings has Ranks, Energy, Telemetry, Welcome, Renames and
  General (the old Settings tab: admin role, audit channel and the like). On the Members tab the Set
  button sits beside the rank picker instead of under it. On phones all five top tabs fit on one line.

- **2026-12-15, Decrypt the Grid flow:** the round's post now has a **How to play** section with the
  rules and how to guess. Hints are no longer written into the post: each hint is its own embed in the
  game channel (with the new reward and a link back to the round), and hints are deleted once someone
  wins or the round closes. When someone wins, the **Transmit guess** button is greyed out until the
  next round instead of disappearing, the channel gets a "Grid decrypted" embed naming the winner and how
  many times they've won, and the winner privately sees the shards and Energy they won and their new
  Cipher Shard total. Schema v5 keeps each round's hint message ids so they can be removed after a restart.

- **2026-12-14, web page restyle and phones:** the admin page now has a dark metallic "Liquid Chrome"
  look: graphite black with polished silver headings, buttons and rank band, in Sora and Manrope. It
  replaces the Tron Legacy colours; the layout and top tabs stay the same. On phones the tab bar scrolls
  sideways and opens with the current tab in view, the rank band becomes two rows of five, and wide tables
  (Members, Ranks, rounds, words, audit log) turn into one card per row with each value labelled.

- **2026-12-13, temporary voice channels:** voice in VoiceMaster's join-to-create channels now counts in
  the Telemetry report and in sector watches on their category, even though those channels are deleted
  before the report runs. MCP saves each voice stay's category and channel name (schema v4). Deleted
  channels are counted but never named as the busiest. Stays logged before this update had no category,
  so they can't be recovered.

- **2026-12-13, Energy only:** XP and Energy are now one number, **Energy**. Images, Go Live and game
  wins add Energy too (so they also count toward weekly upkeep). Ranks 3 to 5 need 40, 100 and 250
  Energy. Existing totals were merged when the bot updated (schema v3): everyone keeps the higher of
  their old XP and Energy. `/mcp xp` is now `/mcp energy`; `/mcp rank set` no longer has `min_xp`.

- **2026-12-13, Decrypt rewards by rank:** a win now pays a base of 4 Cipher Shards (3, 2 or 1 as
  hints appear) times a rank multiplier (x1 for Ranks 1-2, x2 for 3-4, x3 for 5-6, x4 for 7-8, x5 from
  Rank 9) instead of 10/8/6/4 by hints.
  The weekly streak bonus of 5 stays.

- **2026-12-12, editable sector watches:** on the web page's Telemetry tab, each sector watch now has
  dropdowns for its channel or category and what it counts (images, videos and links, messages, voice
  time, or all), with a Save button, so a watch can be changed without removing and re-adding it.

- **2026-12-12, channel lists and forums:** channel pickers on the web page now list channels in
  Discord's sidebar order with each channel's ID, an icon for its kind (💬 forum, 📁 category, 🔊 voice,
  📢 announcement) and a note on any channel MCP can't see. `/mcp sync`'s Rank 2 backfill now also reads
  forum posts and archived threads (it used to read only text channels, voice chat and open threads).

- **2026-12-13, web page redesign:** the admin page has a Tron Legacy look (near-black, cyan and
  orange, Orbitron and Exo 2) with the tabs in a bar across the top. The Dashboard opens with a rank
  band showing how many members hold each rank, then the week's stats, module status lights and today's
  Decrypt the Grid round. The Welcome tab shows a Discord-style preview of the saved message next to the
  editor. No settings, commands or environment variables changed.

- **2026-12-12, Channels & Roles link:** in the welcome message, `{channel:Channels & Roles}` now links
  Discord's built-in Channels & Roles page (it has no channel ID). `{channel:Browse Channels}` and
  `{channel:Server Guide}` and `{channel:Linked Roles}` work the same way; the full list is on the web
  page's Welcome tab and in `/mcp welcome test`. Server Hub, Events and Members have no link Discord
  lets bots post.

- **2026-12-12, compose project name:** `docker-compose.yml` now sets `name: master-control-program`,
  so a Compose manager UI and the command line manage the same container instead of clashing.

- **2026-12-12, welcome test:** `/mcp welcome test` (and a new button on the web page's Welcome tab)
  now posts the preview in the audit channel instead of the current channel, labelled as a test and
  without pinging anyone.

- **2026-12-13, phases 2 to 5:** the Grid Telemetry report (`/mcp report`), Go Live
  tracking, Decrypt the Grid with Cipher Shards (`/ciphers`, `/mcp game`), renames with the SFW name
  filter (`/rename`, `/unrename`, `/mcp rename`), and the admin web page. New setup: Gemini and web
  variables in `.env`, an OAuth redirect, the compose port, and a reverse proxy host (see
  "Setup").

- **2026-12-12, phase 1 (foundation):** activity tracking (XP and Energy), ranks 1 to 10 with
  promotion and weekly demotion, welcome messages, voice stay logging for the coming report, `/status`
  and the `/mcp` admin commands. New setup: see "Setup" below.

## How ranks work

- **Energy** is the one activity total: everything a member earns adds to it.
- Earning (defaults, change with `/mcp energy weight`):

  | Activity | Energy |
  | --- | --- |
  | Message (one per 30 seconds per member) | 3 |
  | Message with an image, GIF or file (instead of the 3; one per 30 seconds, its own timer) | 5 |
  | Every 10 voice minutes (unmuted, undeafened, not AFK, with someone else there); points and minutes are both settable | 1 |
  | Every 10 minutes streaming with Go Live, on top of voice; points and minutes are both settable | +1 |
  | Winning Decrypt the Grid | 20 |

- Default ranks (change with `/mcp rank set`):

  | Rank | Needs (lifetime) | Weekly upkeep (Energy) |
  | --- | --- | --- |
  | 1 | Joins the server | none |
  | 2 | 5 messages | none |
  | 3 | 40 Energy | none |
  | 4 | 100 Energy | none |
  | 5 | 250 Energy | none |
  | 6 | 600 Energy | 60 |
  | 7 | 1,200 Energy | 90 |
  | 8 | 2,000 Energy and 3 game wins | 120 |
  | 9 | 3,200 Energy | 160 |
  | 10 | 5,000 Energy | 200 |

- **Promotion** is checked whenever someone earns Energy, and again every night at 00:10 Pacific. Reaching a
  rank with an upkeep also needs that much Energy in the last 7 days, so a demoted member can't bounce
  straight back. A member can climb several ranks at once. Climbing stops at a rank with no role mapped.
- **Demotion**: every Monday at 09:00 Pacific, anyone at Rank 6 or above who earned less Energy than
  their rank's upkeep last Monday to Sunday drops one rank. Nobody drops below the floor (Rank 5).
  Members on hold (`/mcp member hold`) are skipped.
- **Warnings**: with `/mcp config upkeep warnings:dm`, MCP DMs members on Thursday at 09:00 Pacific
  when they're behind the pace for their upkeep.
- Each member holds exactly one rank role. Role names and colours are read live from Discord.
- **Upgrade posts** go to the Rank announcements channel. Gemini writes each line when **Gemini rank-up
  lines** is on (it gets rank names only, never the member), otherwise a built-in line is picked.

### Rank bonus

Higher ranks can win more Cipher Shards. By default it's x1 for Ranks 1-2, x2 for 3-4, x3 for 5-6, x4 for 7-8 and x5
from Rank 9. Change each rank's number (1 to 20) in the **Rank bonus** column on Settings, Ranks, and the switches under **Rank bonus** pick the games that use it. Decrypt
the Grid and Disc Check start on; the others start off. Energy is never multiplied. A change counts for every payout
from then on, including rounds already running. Data Heist can't have it: its payout is the crew's own stakes.

## Telemetry Report

Every day at 09:00 Pacific MCP posts the numbers since the last report in the report channel: from 9 AM
yesterday up to 8:59 AM today, Pacific, so nothing falls between two reports. The post is still named for
yesterday (the report posted on Dec 18 says "Telemetry for December 17" and covers 9 AM Dec 17 to 8:59 AM
Dec 18):

- **Grid status**: DORMANT ⬛, IDLE 🟦, STABLE 🔷, ENERGIZED ⚡ or POWER SURGE 🌩️ with a load %. One
  activity unit is a message or five minutes in voice; the bands start at 40, 100, 200 and 350 units
  (`/mcp report thresholds`).
- New members, voice (people, total time, busiest channel, peak), rank upgrades, Monday's demotions,
  members who went live in voice (if **Live streams** is on), sector watches, the busiest channel and the most reacted message. Lines with nothing to say are
  left out; a day with nothing posts nothing.
- **Games**, each only when it had a result:
  - Decrypt the Grid: every round solved, or ended unsolved, since the last report, with the winner, how long it
    took and how many solved it after. The word shows only once the round has closed. An unsolved round that is
    still running waits for the next report.
  - Disc Check (film, winner, how many identified it), Grid Trivia (players, top score) and Recognizer Patrol
    (right picks, who was first), for rounds that closed since the last report. Rounds nobody played are left out.
  - Firewall Breach: a raid won or lost since the last report.
  - Glitch Hunt: who caught glitches, with "(x2)" for more than one.
  - Energy Surge when its goal is reached and again when it ends, the Data Heist result, and a completed Cipher
    Streak.
- Every channel MCP can read counts toward the status, except excluded ones and the audit channel.
  Only channels @everyone (or the report's member role) can see are ever named.
- Gemini writes the opener, a one-line summary and the sign-off. It gets numbers, the server's name and public channel
  names only, never usernames or message text. Without a key, built-in Grid quips are used.
- The date in the post is a Discord timestamp, so everyone sees it in their own time zone.

## Decrypt the Grid and Cipher Shards

- A round is posted in the game channel at each of the page's **Round times** (Pacific; 12:00 by default, so one
  round a day at noon). Each round runs until the next round time. Gemini picks the word (any word, 5 to 10
  letters, UK spelling, no theme) and writes its clue just before it posts. When **Gemini words** is off, Gemini isn't
  set up, or its answer is unusable, the word comes from the list instead (195 built-in network and Grid
  words with clues, editable). Words aren't reused for 90 days, whichever way they were picked.
- The round's post shows only the word's length (one blank per letter), the current reward and a **How
  to play** section. The first and last letters fill in on the post once their hints drop.
- Press **Transmit guess** and type the word in the window that opens. Every guess gets a reply only the
  guesser can see; wrong ones say how many letters are in the right place. One guess per member every
  30 seconds: pressing the button sooner gives a private "recharging" note with when to try again.
- With **Real words only** on (the default), a guess of the right length that isn't a real word is refused: no
  letters are given away and it isn't counted, but the 30 second wait applies. Gemini checks each new word once,
  from the letters alone. When Gemini can't answer, the guess is allowed. If it refuses a word it shouldn't, add
  that word to the word list (Plays view or `/mcp game addword`); listed words always pass.
- Hints: the first letter after 2 hours, a clue after 4 hours, the last letter after 6 hours, and the
  middle letters scrambled (between the first and last letter) after 10 hours, for a round open 24 hours. With
  several rounds a day, **Hint timing** Spread fits the four hints into each round at the same share; Fixed keeps
  those hours and skips the hints that would come after the round ends. Wins from the day's second round on pay
  the **Reward in later rounds** percent of the Cipher Shards and Energy. Each hint
  is its own embed in the game channel with the new reward and a link back to the round. The round's
  post shows when the next hint is due as a Discord timestamp. Hints keep posting after a win and are deleted
  when the round closes.
- When someone wins, the round stays open. Its post says who cracked it, how many guesses they made and how
  many have decrypted it since, but not the word. The announcement channel (the game channel when none is
  set) gets a "Grid decrypted" embed with the winner, how many guesses it took them (the winning guess
  included) and how many times they've won (no ping), never the word. The winner privately sees their guess
  count, the shards and Energy they won and their new total.
- Everyone who decrypts it after the winner gets the late reward, once: by default **1** Cipher Shard (no
  rank multiplier), half a win's Energy and a game win (counts toward total wins and Rank 8's three wins),
  never the weekly bonus. Change it on the Decrypt the Grid page: **Reward after the first solve**, **Energy
  after the first solve** (percent of a win's Energy, 0 for none) and **Count it as a win**. Members who
  already decrypted it can't guess again or buy hints for it.
- The first right guess wins a base of **4** Cipher Shards (3 after the first hint, 2 after the second,
  1 after the third or fourth) times the winner's rank multiplier (see Rank bonus under How ranks work), by default x1 for Ranks 1-2, x2 for 3-4, x3 for 5-6, x4 for 7-8
  and x5 from Rank 9 (with no hints: 4, 8, 12, 16 or 20 shards), plus **5** on a member's third win in
  one Monday to Sunday week. A win also gives 20
  Energy and counts toward Rank 8's three wins.
- A round stays open until the next round starts, solved or not. When the next round posts, MCP closes it
  and deletes its post and its "Grid decrypted" post, so the channel only shows today's round.
- With **Round results post** on, a round that ends also posts its results to the announcement channel: the key,
  the five fewest-guess solvers with the hints each had out, and the first solver if they aren't among them (no
  pings). The text is editable under the page's second preview. Off by default.

## More games

All of these pay Cipher Shards. Each posts in its own channel when one is set on its admin page, and in
the game channel otherwise. Every number below is a setting on its page under **Games**.

- **Glitch Hunt:** on the days ticked on its page (every day by default), 2 glitches a day (or a random number
  between **Fewest glitches a day** and **Most glitches a day**, drawn each morning) at random times
  between 10 AM and 10 PM Pacific, at least an hour apart, each in a random channel from the page's list (the game channel when the list is empty). The
  first member to press **Capture** wins 3 to 8 Cipher Shards (random). A glitch nobody catches fades
  after 10 minutes. Either way, the post is deleted 60 minutes later (0 on the page keeps it), and the next
  Telemetry Report congratulates the day's catchers. A day's times are drawn when the day starts, so changes apply from the next day.
  Glitches give Cipher Shards only: they aren't game wins and give no Energy.
- **Energy Surge:** every week, on the start day and post hour picked on its page (Monday at 9 AM Pacific by
  default), a goal for the next seven days (fewer with Random length) posts. It alternates between messages (500) and voice hours (40),
  or can be fixed to one of them or to **both** (both goals in the same week). It counts only activity that
  earns Energy, so cooldowns and no-Energy channels apply. The post updates every 10 minutes and the channel
  hears when the goal is hit. The surge ends at midnight Pacific after its seventh day, and right then, if the
  goal was hit, everyone who earned at least 20 Energy that week gets 10 Cipher Shards. The page shows the last four weeks' averages to help pick goals. Moving the
  start day lets the running surge finish its days, and the new schedule starts after it. With a
  **Random** start day, each surge runs its days and the next starts on a random day up to six days
  after it closes (shown only on the admin page). With **Overcharge** on (off by default), the Grid can keep
  going past the goal: every further full goal (2x, 3x, 4x...) adds the **Overcharge bonus** (10) times that
  number to the payout, so x1 = 10, x2 = 10 + 20 = 30, x3 = 60, x4 = 100. The post shows the ladder and the
  next step, the channel hears each new level, and payouts use the level reached when the surge ends.
  With **Auto-adjust goal** on (off by default), each goal type follows its own last surge: the first
  auto-adjusted surge is 20% above it, then the goal goes up 20% after a surge that met it and drops back one
  step (to the goal it was raised from: 144 -> 120) after one that fell short. Overcharge then steps by the
  previous goal (120 after 100: x2 at 220, x3 at 320). The page shows the next goal. Turned off, the fixed goal
  settings apply again; turned back on, it starts from the last surge's goal.
  With **Random length** on (off by default), each surge runs a random number of full days, 1 to 7, and its
  goal is that share of a full week's goal, rounded to whole messages or whole voice hours (2 days of 120
  messages = 34, 1 day = 17). Auto-adjust raises and drops the full-week goal, then it's cut to the days, so a
  short surge doesn't shrink the next one: 100 met (7 days) -> 2 days of 120 = 34, met -> 7 days of 144, missed
  -> 1 day of 120 = 17. Overcharge steps by the previous full-week goal cut to the same days. With a fixed start
  day, the surge still starts on that day each week and the rest of the week has no surge; with a Random start
  day, the next one starts 0 to 6 days after the last one ends. The next length is drawn ahead and shown only on
  the admin page, with the goal it gives, and the preview uses both. The 20 Energy "active" amount isn't scaled.
- **Data Heist:** every week on its opening day and hour (Monday at 9 AM Pacific by default) a vault opens
  with 10 Cipher Shards from MCP. Members press **Add Ciphers** to stake up to 50 of their own each week
  (taken straight away). On the crack day and hour (Friday at 6 PM by default; a vault keeps the crack time
  it opened with) MCP rolls: the chance is 40% plus 5% per crew member, at most 80%. A crack pays 150% of the whole vault,
  split by stake. A failed crack loses the stakes and the vault (the default; the page can carry half
  or all of it over instead). A week with no crew closes quietly.
- **Recognizer Patrol:** on the days ticked on its page (every day by default), at 6 PM Pacific, MCP quotes a random message at least 30 days old and
  offers four possible authors in a menu. Each member gets one guess. The author may guess too, but earns no Cipher Shards and can't take the first-right bonus. A right
  guess pays 3 Cipher Shards straight away, plus 2 for the first right answer. After 6 hours the author is
  revealed. Quotes only come from channels the member role (General settings) can see, never the game,
  report, NSFW or no-Energy channels. Messages from bots or opted-out members, or with mentions, links,
  files or embeds, or under 20 or over 300 characters, are skipped. MCP reads the text from Discord when
  it posts; the database keeps only the message's ids and author.
- **Cipher Streak:** when every Decrypt the Grid round from Monday to Sunday is solved (by anyone),
  everyone at Rank 2 and up who's still in the server gets 10 Cipher Shards, paid the moment Sunday's
  round is solved. The round's post shows the streak so far. Turn it on with the Cipher Streak switch on
  the Decrypt the Grid page (off by default).
- **Grid Trivia:** on the days ticked on its page (every day by default), at 3 PM Pacific, a set of 5
  multiple-choice questions posts with a **Start trivia** button. Each member gets one private run, one
  question at a time with A to D buttons and 20 seconds per question (0 turns the timer off). An answer
  can't be changed, and nobody is told what they got right until the round closes at midnight Pacific.
  Leaving and pressing **Start trivia** again picks up where they left off, but the timer keeps running,
  so a question left too long counts as wrong. At midnight the round's post shows the answers and a
  results post lists every player's score: 2 Cipher Shards per right answer and 5 more for getting them
  all. Gemini writes a new set for each round from random categories (it never gets anything about
  members); without a Gemini key, or if its answer isn't usable, the built-in list fills in. Questions
  from the last 60 rounds aren't repeated. **Post today's trivia now** on the page posts one straight away.
- **Disc Check:** on each weekday and time in **Round times** (Friday at 7 PM Pacific by default), MCP posts
  a film's barcode with a **Scan disc** button, in a temporary #disc-check channel when a category is picked.
  Members type the film's title as often as they like, once every 15 seconds; replies are private, and a
  member who gets it is locked in with their guess count. A guess counts when it's close to the title, the
  original title or an alternate title (no typos under 5 letters, then one per 6 letters; "Ten" is "10" and "II" is "2";
  numbers must match, so "Toy Story 3" or "Toy Story" never wins a "Toy Story 2" round) and no other film in the library is
  closer. The post shows the film's year and genre. Four hints follow: runtime and rating, a main actor,
  studio or series, and the title with letters blanked. **Hint timing** spreads them over the round (2, 4, 6
  and 10 hours of a 12-hour round, scaled for other lengths) or uses your own **Hint times**. Each guess adds 1
  to the member's score, or the **Guess multipliers** once hints are out (2, 3, 4 and 8 by default), and the
  lowest score wins. **Hints in each round**, under the preview, lists what each hint shows and when. At the close MCP pays everyone who identified it by place (Cipher Shards times the rank
  multiplier, plus Energy; both lists are on the page), posts the film, the top 3 and how many others got it
  in the announcement channel, and deletes the temporary channel. Films don't repeat until every film in
  the library has had a round. **Skip these films** keeps titles out; **Start a round now** starts one
  straight away.
  The library is a folder of `Title (Year) [tmdb-ID].png` images, each with a `.json` beside it holding
  `title`, `year` and `tmdbId` (required) and, for matching and hints, `originalTitle`, `alternateTitles`,
  `genres`, `runtimeMinutes`, `certification`, `cast` (a list of names, top-billed first), `studio` and
  `collection`. MCP reads it from `barcodes` beside
  the database (`/data/barcodes`) or from `BARCODE_DIR`, and picks up new films as they appear. Any tool can
  make them; one way is an n8n workflow that runs ffmpeg on each film overnight
  (`-skip_frame nokey -vf fps=W/T,scale=1:H,tile=Wx1`, with letterbox bars trimmed by `cropdetect`) and
  writes the `.json` from Radarr's movie list, with the cast from Radarr's credits (`/api/v3/credit`). MCP never changes the folder.
  **Audit, Barcodes** shows the library's progress. It counts the `.png` files and two optional marker files:
  `.failed-<tmdbId>` (a film the tool couldn't read) and `.queued-<tmdbId>` (a new film waiting to be made).
  For the total and what's left it reads `.library-status.json`, which a scan writes: `scannedAt`, `trigger`,
  `libraryIds` (the TMDB ids of every film that has a file), `notDownloaded`, and `lastNewFilms`/`lastNewAt`
  (the films the last scan found new, as `title`, `year`, `tmdbId`). The **Scan for new movies** button POSTs
  to `BARCODE_SCAN_URL` (once a minute at most) and shows the JSON answer's `ok`, `newThisScan`,
  `newlyQueued`, `libraryFilms` and `remaining`. One way is an n8n webhook workflow that lists the folder,
  reads Radarr's `/api/v3/movie` once, touches a `.queued-` file for each film not in the last scan's
  `libraryIds`, and writes the status file; the barcode run then sorts queued films first and deletes the
  marker once a film is done or failed.
- **Temporary channels (every game):** with a **Temporary channel category** picked on the game's page, each round
  gets its own channel in that category, synced to the category's permissions. When the round ends the result
  posts in the **Announcement channel** and the round's channel is deleted. A "round" is a Decrypt round (until
  the next round time), one glitch (until it's captured or fades, plus up to a minute), a surge's run, or a
  Data Heist vault from opening to the crack roll, or a Firewall Breach raid from sign-up to the end.
  If that delete fails, MCP keeps retrying on the game's next ticks (the 20 latest finished rounds are checked).

### Firewall Breach

A raid for the whole server, off by default. Nothing starts by itself: on Games, Firewall Breach, **Schedule**, pick
when sign-up opens (Friday 8 PM Pacific is filled in) or press **Open sign-up now**. Several raids can be scheduled,
but they can't overlap.

1. **Sign-up (8 hours).** Members press a team button on the raid post, which MCP pins. A team is for the whole raid.
   Joining a crowded team asks "Do you really want this?" first and never blocks. With fewer than 3 players, sign-up
   is extended once, then the raid is called off. **Start the fight now** skips the rest of sign-up.
2. **The fight (48 hours).** The Firewall's HP is set from the number of players when sign-up closes: 2,000 plus 200
   each. The picture on the raid post changes at 75%, 50%, 25% and 5% HP (**Boss picture** on the Fight tab).
   - **Scanners** press **Scan** on the question and solve a cipher. That shows them, privately, two of the
     four answers, one of which is right, so they can tell the Breakers.
   - **Breakers** answer. A right answer deals 100 damage, less 25 for each wrong answer already given on that question,
     and never under 25. The **Fight** tab sets all three, plus an optional bonus for scanned questions, and shows what
     each try is worth. A wrong one is crossed out for everyone, drains the
     Capacitor (less if the question was scanned), makes the question worth less and keeps that Breaker waiting 2
     minutes; the question stays open for the others.
   - **Patchers** press **Charge** to get a secret phrase, then get people to type it in the raid channel. Everyone
     who types it, with or without a team, charges the **Team Capacitor**. The fuller it is, the faster questions
     come: every 5 minutes when full, every 30 when empty.
3. **The breakout (30 minutes).** At 5% HP, whatever the time of day, questions stop and alerts pop up in other
   channels. Anyone can press the button on one within 2 minutes to block it. Each one missed heals the Firewall, up
   to a limit. MCP deletes the alerts afterwards, and the fight carries on to the end.
4. **The end.** At 0 HP the raid is won; when time runs out it's lost. An After-Action Report goes to the announcement
   channel, raid roles are taken back and a temporary channel is deleted.

**Rewards** are off until **Pay Cipher Shards** is on. A win then pays 15 Cipher Shards to everyone who did at least 3
useful things, plus a bonus pool of 10 per contributing player, split so every team earns the same on average and
whoever did more in a team gets more of it. Everyone who took part gets a **Synergy bonus** of 5 when the smallest
team is at least 30% the size of the largest, and the finishing blow pays 10. A loss pays half, without the finishing
blow. A raid an admin ends early pays nothing.

**Setup** has the lengths, channels, optional Discord role per team and announcements (off by default). Raid roles
can't be rank roles, the MCP admin role or roles with moderator permissions. **Fight** and **Breakout** have the
numbers, each explained on the page, and Breakout has the list of channels alerts can use. With none listed, alerts
use every channel that earns Energy and that the member role can see and write in.

Gemini writes the questions, ciphers and phrases ahead of time, and gets only recent questions to avoid, never anything
about members. The built-in lists fill in without it. If MCP is offline when a breakout alert is due, nobody could have
seen it, so it doesn't heal.

### Light cycles

A 3D browser game at `WEB_BASE_URL/lightcycle`, off by default. Bikes ride freely and leave a light wall behind them.
Hit a wall, the arena's edge or the side of a mesa and you're out, and your wall goes with you. The last bike riding
wins; if the last ones crash together it's a draw. The bot moves the bikes and decides every crash: browsers only
send steering and throttle.

- **Turn it on:** `LIGHTCYCLE_ENABLED=1` in `.env`, then `docker compose up -d`. Members of a server the bot is in log
  in with Discord.
- **Start menu:** **Tutorial** (a solo ride that teaches the controls step by step and ends when you crash), **Bot
  game** (1 to 7 bots, private), **Ride with your voice channel** and **Challenge**. The last two need a voice channel.
- **Voice channel rounds:** everyone in one voice channel shares one arena, up to 8 riders, once enough people are in
  it (`LIGHTCYCLE_MIN_RIDERS`, 2). Bots don't count, and neither do stages or the AFK channel.
- **Challenge:** in a voice channel, pick someone else there who has the game open and a number of Cipher Shards. If
  they accept, the two ride alone; the winner takes the stake from the loser, a draw changes nothing. Shards move only
  when the round ends, and a loser who spent theirs meanwhile pays what they have. Both need the shards when it's sent
  and accepted. Turned on or off, with a daily limit (what one member can win or lose in 24 hours; 0 = the gift limit),
  under **Games, Light cycles**, which also lists recent challenges. Leaving voice before the start calls it off.
- **Starting:** when enough riders press **Ready**, a countdown runs (`LIGHTCYCLE_START_SECONDS`, 5) so others can join,
  then a 3 second count on the grid. Everyone starts side by side in the sunken launch bay. Bikes flash and can't crash
  until they ride up its ramp; once the bay is empty, or after 10 seconds, it rises to flat ground and any bike still
  in it loses its shield.
- **The arena:** a plateau in the middle and two corner mesas, each with ramps (their sides are walls), and two
  trenches with ramps at the ends and bridges you can ride over or under. Walls on another level don't count. Orange
  lines mark the floor's edge where it drops. It is 400 by 260 for two riders and 20% wider and longer for each rider
  after that.
- **Race:** the **Race** choice opens `/lightcycle/race`: an endless course shared by everyone in your voice channel
  (alone, it starts when you press Ready; with others, after the `LIGHTCYCLE_START_SECONDS` countdown). Red hunters
  jump in over the course walls, and one that stays beside you for 2 seconds captures you. Ram one to knock back its
  hold, or switch on your light wall (Space, or **Wall** on a phone; 8 seconds of power) so it rides into it. Red
  course walls bounce you off, bright blue ones knock you out, and blue ones get more common the further you go. The
  race ends when every rider is out, ranked by distance. Riders pass through each other. Outside a voice channel it's
  a private race.
- **Race music:** an MP3 at `music/race.mp3` beside the database (`DATA_DIR/music/race.mp3` with Docker) loops while
  a race runs. Without one there's no music.
- **Leaving voice** mid-round gives `LIGHTCYCLE_GRACE_SECONDS` (15) to come back, then the bike is out.
- **Watching:** members can watch a voice channel's round from the menu if they can see the channel in Discord.
- **Controls** (taught by the tutorial): hold W (or up) to speed up, A and D (or left and right) to steer; letting go
  eases back to cruising speed. Space is **Ready**, M is sound, N shows a connection readout, Esc is the menu.
- **Phones and tablets:** the game works on touchscreens in portrait or landscape. The bike always rides at full speed
  and the two buttons at the bottom steer. A touchscreen laptop switches to these buttons at the first touch. On a
  touchscreen there's a **Full screen** button (Android; iPhones don't allow it for web pages), the screen stays awake
  during a round, and the phone buzzes when your bike crashes, where the phone supports it.
- **Announcer:** counts down, calls the start, every crash (by bike colour, never a member's name) and the winner. With
  `GEMINI_API_KEY` set, the bot records the lines with Gemini's text-to-speech in the background, a whole colour's
  lines per request, at most `LIGHTCYCLE_TTS_PER_DAY` (8) requests a day. All the lines take 8 requests, sent a minute apart to stay under Gemini's free limit of 3 a minute. The clips are
  kept in `announcer/` beside the database and made only once; changing `LIGHTCYCLE_VOICE`, `LIGHTCYCLE_TTS_STYLE` or
  `LIGHTCYCLE_TTS_MODEL` makes them again. A recording that doesn't cut cleanly into its lines is tried again the next day. Until a line has a
  clip, the browser's own voice reads it (a **Backup voice** list picks which). To hear Gemini's voices before
  picking one, try them free in Google AI Studio's speech page; its **Get code** button shows the exact voice name and
  model to put in `.env`.

**Bot game** is shared by everyone in the same voice channel (alone, it starts at once; with others, it counts down
`LIGHTCYCLE_START_SECONDS`). Without voice it's a private game.

It runs inside the bot, so a restart ends any round. Wins are kept only while the page is open. The page loads its 3D
library from cdn.jsdelivr.net. Behind a reverse proxy, turn on WebSocket support for this address.

**Test mode:** `LIGHTCYCLE_TEST_MODE=1` also turns the game on and lets anyone who can open the page ride with no login
or voice. **Ride with your voice channel** becomes a shared test arena for every tab on the computer, and a bot game or
the test arena can add a second player on the same keyboard (W A D and the arrow keys). Challenges need a real login. The
bot ignores it unless `WEB_BASE_URL` is `localhost` or a private network address. `/lightcycle?voice=1` plays by the
real rules on the same bot.

## Renames

- `/rename @member name` costs 25 Cipher Shards and lasts 7 days, or until someone else renames that
  member (a fresh 7 days starts). One rename per member per day. The owner, bots and the immune role
  can't be renamed.
- **Members with roles above MCP** (or any rename Discord refuses): MCP posts the request in the approval
  channel (Settings, Rewards, Shop; the audit channel when that's empty), pinging the admins, with **Complete** and **Cancel**. Change the nickname by hand, then press
  Complete: that takes the buyer's Cipher Shards and starts the rename. Undos and putting the old name back
  when the rename ends work the same way (putting it back costs nothing). Only MCP admins can press the
  buttons. With neither channel set, MCP refuses these renames.
- The renamed member can pay 10 shards with `/unrename`. When a rename ends, the nickname they had
  before the first rename comes back.
- **Tip:** members who have Change Nickname can simply change it themselves, which ends the rename.
  To make renames stick, remove Change Nickname from @everyone (and member roles).
- **Name filter:** 2 to 32 characters; no mentions, links, invite codes, invisible characters or zalgo.
  The name is folded (accents, lookalike letters from other alphabets and leetspeak such as `4` → a are
  undone; stretched letters still match) and checked against the
  [LDNOOBW English list](https://github.com/LDNOOBW/List-of-Dirty-Naughty-Obscene-and-Otherwise-Bad-Words)
  (CC BY 4.0), MCP's own list of slurs and terms admins add. Long terms match anywhere; short ones only
  as whole words, so names like "Classic" or "Scunthorpe" pass. Names copying MCP, the owner or another
  member are refused. Optionally Gemini gives a second opinion.
- A blocked name costs nothing and gets a generic private reply. Three blocked names in 24 hours lock
  `/rename` for that member for a day. Blocked tries show on the web page's Rewards, Rename tab.

## Rewards shop

- An admin picks a shop channel (Settings, Rewards, Shop) and presses **Post shop**, or runs
  `/mcp rewards shop`. MCP posts one embed listing every reward that's switched on, with a button for each.
  Pressing Post shop again updates the same post; picking a new channel moves it. Saving a reward's
  settings updates the post by itself.
- Buttons keep working after restarts. Every step after the button is private to the member who pressed it.
- **Rename / Undo rename:** the same rules as `/rename` and `/unrename` (pick a member, then type the name).
- **Mute:** pick a member who is in a voice channel, then confirm. MCP server mutes them in voice for the set
  minutes (text chat isn't affected), then unmutes them; if they left voice before it ended, they're
  unmuted when they next join. Bots, the immune role and shielded members can't be muted. The server
  owner, Administrators and members above MCP's role are muted by an admin instead: the request goes to the approval channel, and the Cipher Shards
  are taken and the time starts when the admin presses **Complete**. A buyer waits the set hours between mutes, and the same member can't be muted
  again for the set protection hours. Admins can unmute early in Discord (no refund).
- **Shield:** blocks new renames and mutes on the buyer for the set days. A rename already running keeps
  running.
- **Decrypt hint:** shows the member, privately, the next hint of today's round they haven't seen yet (posted
  hints count as seen), up to the last one. A bought clue is the same clue the public hint shows later. Bought
  hints don't lower the buyer's reward: it still uses the hints posted publicly.
- **Gift Ciphers:** pick a member and type an amount. Each member can gift up to the daily limit in any
  24 hours.
- **Custom rewards** (Settings, Rewards, Custom): rewards admins make, with their own button text,
  description, cost and on/off switch (up to 15 on at once). Buying one sends a request to the approval channel
  (the audit channel when none is set) with Complete and Cancel; the admin gives the member the reward by hand,
  then presses Complete, which takes the Cipher Shards. Cancel charges nothing. Needs an approval or audit
  channel. The Custom page has a tab per reward, plus New and Recent requests.
- **Approval channel** (Settings, Rewards, Shop): where requests that need an admin go, so they don't get lost
  in the audit channel. The bell at the top of the admin page counts the ones still waiting and links to each
  post.
- A custom reward's **fields** (up to 5, on its tab) are what the member fills in when they redeem it: text, an
  image upload or a media upload (image, sound or video), each with a name and what's requested. Uploads are
  checked by name, type and contents; anything else (.exe, .iso, documents, archives) is refused. The answers and uploads come with the
  request. With no fields, the member can add an optional note instead.
- **Who can buy:** any reward except Undo rename can be limited to some ranks with the rank checkboxes on its
  tab. None ticked means every rank. Other ranks are refused privately before anything is charged.
- Renames, mutes, shields, gifts and completed custom rewards are announced in the announcement channel (if
  set) and audit-logged.

## Event planner

- **Events, Events** lists every event; **New event** opens a blank one that starts from Events, Settings.
  The event page has an **Event** tab (name, description, planning channel, voice channel, first date and
  start time in Pacific time, length, repeat, ping role) and an **Options** tab (the switches, the reminders
  list and the game poll). Beside it, a preview of every post with an **Edit text** box.
- MCP sets up one date at a time. At the date's **Signup start time** (days or hours before the start; 0 =
  within a minute of the date being set up) it makes the Discord event and posts the signup (and the
  suggestions post when the event has a poll), pinging the event's role. Post text can be edited on the New
  event page before the event exists, and on the event's page after. When a date finishes, the
  next one is set up. Discord doesn't let bots add people to an event, so MCP keeps its own signup list:
  pressing **Sign up** and clicking **Interested** on the Discord event both put a member on it.
- Reminders post in the planning channel with no ping. A **Final** reminder tags those signed up and has two
  delay buttons (lengths and who may press them in Events, Settings). One delay per date.
- **Game poll:** members suggest up to 3 games each until suggestions close; then a Discord poll opens. With
  **Use remembered games** on, up to half its answers are remembered games (games that won the set number of
  polls): the 2 that won most recently, then random ones. The rest are the most suggested, up to 10 answers in
  all. When the poll ends the winner is posted and counted as a win. **Events, Games** lists the remembered
  games and can tag, rename, merge or forget them. **Poll choice** is set per event: with **Single choice** each
  member picks one game; with **Multiple choice** they can pick several, the most-voted game wins, and the winner
  post counts voters rather than votes. New events start from **Default poll choice** in Events, Settings.
- **Tags:** give an event a tag (such as "guest night") and give the same tag to games on **Events, Games**. That
  event then only recommends remembered games sharing one of its tags. Capitals don't matter. The event page
  lists the matching games. A tagged game still has to win enough polls to be remembered first. Members'
  suggestions aren't filtered, and an event with no tags uses every remembered game.
- **Auto start:** Discord never starts a voice event by itself. MCP starts it when someone signed up is in
  the voice channel inside the window (30 minutes either side by default, from the delayed time). If the
  window passes with nobody, the date is cancelled (or left to finish, with cancel off). Discord ends a live
  event a few minutes after the voice channel empties; MCP then marks the date done.
- The page's **This date** panel shows who signed up, the timeline, and buttons to repost the signup, start
  now, delay, skip or cancel the date, or end it. The **Calendar** shows each month with a card on hover.

## Admin web page

At your `WEB_BASE_URL` (for example `https://bot.example.com`), log in with Discord. Members with **Administrator** get in, and so does
the MCP admin role (picked under Settings, General by an Administrator). Top tabs: Dashboard, Stats
(sub tabs: Overview, Messages, Voice, Media, Emoji, Channels, Members, Games; see below), Members
(set rank, upkeep hold, shards), Games (sub tabs: Decrypt the Grid, Glitch Hunt, Energy Surge, Data Heist,
Recognizer Patrol, Grid Trivia, Disc Check, Firewall Breach with its own Schedule, Setup, Fight, Breakout, Rewards and
Post text tabs, Light cycles for its challenge settings), Events (sub tabs: Calendar, Events, Games, Settings; see Event planner below), Settings (sub tabs: Ranks, Energy, Telemetry, Welcome, Bot status (the daily thought under MCP's name), Rewards with its own
Shop, Rename, Mute, Shield, Decrypt hint and Gift tabs (Rename has the filter tester, terms and active renames),
Commands (every slash command with an on/off switch, on Everyone and Admin sub tabs) and General) and Audit (sub tabs: Logs, the audit log with tags, search and 90/180 day retention; AI Usage, Gemini
tokens by day, hour and feature; Barcodes, Disc Check library progress and the new film scan).
Page addresses didn't change, so old bookmarks still work. Every change is audit-logged with "(via the
web page)". Times on the page are Pacific. The Dashboard has three columns: Modules (every module,
white light = on), Games (today's state, answers hidden until clicked) and a panel that turns every 30
seconds between Programs by rank, Top Energy today and Top Cipher Shard holders. The Dashboard's rank band and the
Welcome tab's preview are read live from the database and Discord, the same as the tables. Each game page
shows a preview of that game's post, built from its saved settings with sample content (the Decrypt word and
the Recognizer quote are made up). **Edit text** under a preview rewrites that game's post, with `{values}`
for live numbers and times; **Reset to built-in** undoes it.

**Stats** counts differently from Energy: every message with no cooldown, and every minute anyone spends
in voice (except the AFK channel). Images, GIFs (including Tenor and Giphy links), videos and other files
are counted by a post's first attachment. Emoji are counted when typed in a message and when added as a
reaction; server emoji show their live name and picture. Channels and categories left out of the
Telemetry report are left out of the stats too. Sessions and Longest sessions on the Voice tab come from
the voice stays the Telemetry report already logs. Export CSV downloads every table on the current tab.

**Stats > Games** reads only what the games already record (rounds, guesses, Trivia answers, glitch catches,
Heist stakes and the Cipher Shard ledger), so nothing new is tracked and older rounds show up too. Guesses are
every Decrypt the Grid and Disc Check guess, one per Recognizer Patrol pick and each Grid Trivia question
answered; Decrypt rounds from before per-member guess counts (schema v13) show the winner only. The chips
under the heading narrow the page to one game. Answers in the Rounds table stay hidden until the round closes.
Gifts, admin changes and event rewards are left out of the Cipher Shard donuts. A member's profile (Members,
click a name) also shows their game rounds, guesses, wins and most played game.

## Setup

### Discord developer portal

1. Create an application and a bot. Copy the bot token.
2. Under **Bot → Privileged Gateway Intents**, turn on **Server Members Intent** and **Message Content
   Intent**.
3. Invite the bot with the `bot` and `applications.commands` scopes and the permissions **Manage
   Roles**, **Manage Nicknames**, **Mute Members** (for the Mute reward), **View Channels**, **Send
   Messages**, **Embed Links** and **Read Message History**. A bot invited before the Rewards shop needs
   Mute Members added to its role in Server Settings, Roles. For temporary game channels, also give the
   MCP role **Manage Channels** in the category you pick (on the category's permissions is enough). For the
   event planner, also **Create Events** (or **Manage Events**) and **Create Polls**, and the MCP role needs
   **View Channel** and **Connect** on each event's voice channel. For Firewall Breach, also **Pin Messages**, **Attach Files** (the boss picture), and
   **Mention Everyone** if a role it pings isn't set to be mentionable by anyone. Its team roles must sit below the
   MCP role.
4. In Server Settings → Roles, drag the MCP role **above every rank role**.

### Admin web page and Gemini

1. In the developer portal, **OAuth2 → Redirects**: add `WEB_BASE_URL/callback` (for example `https://bot.example.com/callback`). Copy
   the Client ID and Client Secret into `.env` (`DISCORD_CLIENT_ID`, `DISCORD_CLIENT_SECRET`).
2. Set `WEB_SESSION_SECRET` to 32+ random characters.
3. Point an HTTPS reverse proxy (Nginx, Caddy, Traefik, Nginx Proxy Manager and so on) for your domain
   at `http://<docker host>:8095`, and add the domain's DNS record. Behind Cloudflare's proxy, use SSL
   mode **Full**.
4. Optional: `GEMINI_API_KEY` from Google AI Studio.

### On the Docker host

```
git clone https://github.com/Thundaknight/master-control-program
cd master-control-program
cp .env.example .env      # paste DISCORD_TOKEN
docker compose up -d --build
```

The database is `mcp.db` in the folder mounted at `/data` (`DATA_DIR` in `.env`; the
default path suits Unraid's appdata share, so set it on other hosts). Back it up nightly. To update: `git pull`
then the same `docker compose up -d --build` (a plain `restart`
doesn't pick up changes).

### In Discord, once

1. Map each rank to its role: `/mcp rank set number:1 role:@YourRole`, and so on to Rank 10.
2. `/mcp config auditlog`, `/mcp config promotions`, `/mcp welcome channel`, `/mcp report channel`,
   `/mcp game channel`, `/mcp rename setup`, `/mcp rewards shop` (or do all of it on the web page).
   Turn on Glitch Hunt, Energy Surge, Data Heist and Recognizer Patrol on their pages under **Games**.
3. Exclude spam or bot channels: `/mcp energy exclude`.
4. Run `/mcp sync` once. It keeps existing rank roles, gives Rank 1 to everyone else, and moves members
   with 5+ past messages to Rank 2.

### Test bot

A second copy of the bot, with its own Discord application, on a small test server. New work runs there first, from
the `dev` branch, and reaches the live bot when it's merged to `main`. The steps below run it on another computer,
such as a laptop, that is only on while you test. It needs Git and Docker with the Compose plugin, but no domain or
reverse proxy.

1. **Discord:** make a private server for testing. In the developer portal create a second application, set it up as
   in [Discord developer portal](#discord-developer-portal), and invite it to the test server only. Never give
   two running copies the same token: both would answer everything. Under **OAuth2 → Redirects** add
   `http://localhost:8095/callback`.
2. **Code:** clone the `dev` branch:

   ```
   git clone -b dev https://github.com/Thundaknight/master-control-program mcp-test
   cd mcp-test
   cp .env.example .env
   ```

3. **`.env`:** fill in the test application's values, never the live bot's:

   ```
   DISCORD_TOKEN=<the test bot's token>
   DISCORD_CLIENT_ID=<the test application's>
   DISCORD_CLIENT_SECRET=<the test application's>
   WEB_BASE_URL=http://localhost:8095
   WEB_SESSION_SECRET=<a new random value>
   MCP_NAME=mcp-test
   DATA_DIR=./data
   INSTANCE_LABEL=TEST
   ```

   Leave `BARCODE_SCAN_URL` empty, or the test page's Scan button starts the real job.
4. **Start it:** `docker compose up -d --build`, then open `http://localhost:8095` on that computer.

| To | Run in the `mcp-test` folder |
| --- | --- |
| Update to the newest `dev` | `git pull`, then `docker compose up -d --build` |
| Watch the log | `docker compose logs -f` |
| Turn it off | `docker compose down` (it stays off until the next `up`, and keeps its database) |
| Start again with an empty database | `docker compose down`, then delete the `data` folder (Docker creates it, so on Linux this needs `sudo`) |

To try [Light cycles](#light-cycles) there, add `LIGHTCYCLE_TEST_MODE=1` to `.env`, run `docker compose up -d --build` and
open `http://localhost:8095/lightcycle`.

The admin page's login only works at the address in `WEB_BASE_URL`. To open it from another device, use the
computer's own address there and in the redirect, such as `http://192.168.1.50:8095`.

**On the same machine as the live bot:** use another folder, and also set `HOST_PORT=8096` with the matching address
and redirect. Don't start it with `-p`: a project name given there replaces `MCP_NAME`, and the live bot's name would
replace the live container with the test one.

## Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `DISCORD_TOKEN` | (required) | The bot token. |
| `DB_PATH` | `/data/mcp.db` | Database file inside the container. |
| `BARCODE_DIR` | `barcodes` beside the database | Disc Check's film barcode library (`Title (Year) [tmdb-ID].png` plus `.json` per film). |
| `BARCODE_SCAN_URL` | (empty) | Optional. A webhook that scans for new films and queues them (see Disc Check). Set it to show **Scan for new movies** on Audit, Barcodes. Treat it as a secret if the webhook has no other check. |
| `LOG_LEVEL` | `INFO` | Logging detail. |
| `MCP_NAME` | `master-control-program` | Docker Compose: the container's name, and its data folder's. A second copy needs its own. |
| `HOST_PORT` | `8095` | Docker Compose: the admin page's port on the host. |
| `DATA_DIR` | `/mnt/user/appdata/<MCP_NAME>` | Docker Compose: the host folder mounted at `/data`. |
| `INSTANCE_LABEL` | (empty) | A badge on the admin page and browser tab, such as `TEST` (16 characters at most). |
| `GEMINI_API_KEY` | (empty) | Optional. Telemetry quips, the daily Decrypt word and clue, the real word check on Decrypt guesses, clues for list words without one, the rename check, Grid Trivia questions, Firewall Breach questions, ciphers and phrases, the daily status thought. |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Gemini model. Token use per call shows under Audit, AI Usage. |
| `WEB_BASE_URL` | (empty) | The admin page's public address, such as `https://bot.example.com`. The page starts only when all four web variables are set. |
| `DISCORD_CLIENT_ID`, `DISCORD_CLIENT_SECRET` | (empty) | The application's OAuth2 client. |
| `WEB_SESSION_SECRET` | (empty) | 32+ random characters that sign login cookies. |
| `WEB_PORT` | `8095` | Port inside the container (the compose file maps it). |
| `LIGHTCYCLE_ENABLED` | (empty) | `1` turns on the light cycle game at `/lightcycle`. It needs the admin web page. |
| `LIGHTCYCLE_TEST_MODE` | (empty) | `1` lets anyone who can open the page play without login or voice. Test bots only; ignored unless `WEB_BASE_URL` is a local address. |
| `LIGHTCYCLE_MIN_RIDERS` | `2` | People needed in the voice channel, and ready, for a round (2 to 8). |
| `LIGHTCYCLE_GRACE_SECONDS` | `15` | Time to come back after leaving voice in a round (0 to 120). |
| `LIGHTCYCLE_START_SECONDS` | `5` | Countdown once enough riders are ready (0 to 60). Test mode skips it. |
| `LIGHTCYCLE_VOICE` | `Alnilam` | A Gemini voice (hear them in Google AI Studio) for the announcer's recorded lines. Changing it records them again. |
| `LIGHTCYCLE_TTS_STYLE` | a booming stadium announcer | How the announcer delivers its lines, in plain words (up to 300 characters). Changing it records them again. |
| `LIGHTCYCLE_TTS_MODEL` | `gemini-3.8-flash-tts` | Gemini text-to-speech model for the announcer. |
| `LIGHTCYCLE_TTS_PER_DAY` | `8` | Most announcer recording requests a day (0 to 50); 8 records every line. `0` keeps the browser's voice. |

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Reward requests don't show in the approval channel | MCP needs View Channel, Send Messages and Embed Links there. If that channel was deleted, requests go to the audit channel instead. The admin page bell still counts them. |
| A game's temporary channel stays after the round | MCP retries each minute; if it stays, the log says `couldn't delete the round channel`. Give the MCP role **Manage Channels** in the category. |
| Bot won't start: `PrivilegedIntentsRequired` | Turn on both privileged intents in the developer portal. |
| Ranks don't change | `/mcp rank list`: is the next rank's role mapped? Is the MCP role above the rank roles? The audit channel shows a warning when Discord refuses a role change. |
| Images don't earn the image Energy | Message Content Intent is off. |
| Voice time isn't counting | Voice Energy needs two people in the channel, unmuted and undeafened, not in the AFK channel or an excluded channel. |
| Stats tab is empty or starts recently | Stats are counted from the day the Stats version was installed; nothing earlier exists. |
| Emoji or reactions don't show up on Stats | Message Content Intent must be on for emoji in messages; reactions need nothing extra. Excluded channels are left out. |
| Decrypt words always come from the word list | Is **Gemini words** on (Decrypt the Grid page)? The Plays view's **From** column says where each round's word came from. "Word list" every day means Gemini wasn't reached or its answers didn't pass the checks: check `GEMINI_API_KEY` and the log for `Decrypt word:` and `Decrypt the Grid: no usable word` lines. `HTTP 503` (or 429) three times in a row means Gemini was overloaded or over its quota for a while; that clears on its own. |
| Decrypt accepts made-up words as guesses | Is **Real words only** on (Decrypt the Grid page)? Guesses are allowed whenever Gemini can't answer: check `GEMINI_API_KEY` and the log for `Decrypt guess:` lines. |
| Decrypt refuses a real word | Add it to the word list (`/mcp game addword`). Listed words always pass. |
| Grid Trivia questions always come from the built-in list | The page's Recent rounds table says where each round's questions came from. "Built-in" means Gemini wasn't reached or its answer wasn't usable: check `GEMINI_API_KEY` and the log for `Grid Trivia:` lines. |
| No Telemetry post | `/mcp report test`. A day with no activity posts nothing. Is the channel set and can MCP post there? |
| An event's Discord event isn't made | MCP needs **Create Events** or **Manage Events**, and View Channel and Connect on the voice channel. A date less than a minute away gets no Discord event. The log has `Events: couldn't create` lines. |
| The event poll never appears | MCP needs **Create Polls** in the planning channel. A poll needs at least 2 games; with one, it's posted as the winner straight away. |
| An event didn't start by itself | Auto start needs someone who signed up (button or Interested) in the event's voice channel inside the window. |
| Decrypt the Grid button says "closed" or is greyed out | That round ended; the newest post has the live button. |
| Yesterday's Decrypt post is still there | MCP deletes it when the next round posts. A "Grid decrypted" post from before 2026-12-16 wasn't saved: delete it by hand. Otherwise check the log for `couldn't delete round` lines. |
| No thought under MCP's name | Settings, Bot status: is Daily thought on? Discord only shows it while MCP is online, and the member list can take a minute to update. A thought from the built-in list every day means Gemini wasn't reached: check `GEMINI_API_KEY` and the log for `Status:` lines. |
| Audit, AI Usage is empty | It counts Gemini calls from the day this version was installed. With no `GEMINI_API_KEY` MCP makes no calls (the page says so). Failed calls count as calls with no tokens; the log shows why (`Gemini answered HTTP ...`). A busy answer is tried up to three times, and each try counts. |
| Old Decrypt hints didn't disappear | MCP deletes only the hints it saved. If a hint was posted but couldn't be saved (rare), delete it by hand. |
| No glitch, surge, vault or quiz appears | Is it turned on under **Games**, and is its channel (or the game channel) set? Each page has a button to start it now. Glitch times are drawn at the start of the day, so turning it on mid-day only uses times still left. |
| Recognizer Patrol says no message was found | It needs channels the member role can see with messages at least 30 days old, and MCP needs Read Message History there. Lower the age on its page if the server is new. |
| A Data Heist vault didn't open | A vault opens only on its opening day, from the opening hour to the end of that day (Monday from 9 AM by default). If you turn it on later in the week, the first vault opens on the next opening day, or press **Open this week's vault now** on the Data Heist page to open one now. Only one vault is open at a time. |
| A temporary game channel isn't made, and the round posts in the usual channel | MCP needs View Channel and Manage Channels on the category. Check the log for `couldn't make a channel`. |
| `/lightcycle` says 404 | `LIGHTCYCLE_ENABLED` (or `LIGHTCYCLE_TEST_MODE` on a test bot) isn't set, or the container wasn't recreated after the change: `docker compose up -d`. |
| `/lightcycle` asks for a login in test mode | The log says `LIGHTCYCLE_TEST_MODE ignored` when `WEB_BASE_URL` isn't `localhost` or a private address. |
| Light cycles has no announcer clips (a robotic voice) | Needs `GEMINI_API_KEY`. Search the log for `Announcer:`: at start it says whether the key is missing, or how many recordings are left and how many requests today allows. Then it says `Announcer: recorded the ... lines` for each batch, or why one failed (`Gemini answered HTTP 429` means a speech rate limit was hit, 3 a minute or about 10 a day on the free tier; it tries again in an hour). Clips show up on the next page load. |
| Light cycles is choppy on a phone or another computer, smooth on the bot's own machine | The page adapts to uneven Wi-Fi by itself within a few seconds. If it stays choppy, try a wired connection or move nearer the router. If it's slow even in the menu, the device's graphics are the limit. Press **N** (or open `/lightcycle?net`) for a readout: a high ping or bot queue means the network; low fps means the device. |
| Light cycles shows only the panel, no arena | The browser couldn't load the 3D library from cdn.jsdelivr.net, or has WebGL turned off. |
| Light cycles says it can't reach the bot | Open it at the same address as `WEB_BASE_URL`, and turn on WebSocket support in the reverse proxy. A login lasts 7 days; reload to log in again. |
| A temporary game channel is left behind | MCP deletes it when the round closes. If it was offline at that moment, it closes the round and deletes the channel when it's back. A channel MCP couldn't delete (missing Manage Channels) has to be deleted by hand. |
| Disc Check says the barcode library is empty | Its page shows how many films MCP found. Each film needs both its `.png` and its `.json` in the folder (`/data/barcodes`, or `BARCODE_DIR`), and the `.json` needs `title` and `tmdbId`. |
| Audit, Barcodes shows no total or Still to make | Those come from the last scan's `.library-status.json`. Press **Scan for new movies** (or run your scan once). Without `BARCODE_SCAN_URL` the page counts only the barcodes made. |
| **Scan for new movies** says it didn't finish | The message says why: `couldn't reach n8n` (check the URL from inside the container), `HTTP 404` (the workflow isn't published or the path is wrong), or no answer in 90 seconds. |
| A right Disc Check guess was refused | A title is matched with one typo per 6 letters (none under 5) and numbers must match. If another film in the library is a closer match, the guess counts for that one instead. Add a spelling to the film's `alternateTitles` in its `.json` to accept it. |
| A Firewall Breach raid didn't open | Is the game on (its **Setup** tab), and is a temporary channel category, raid channel or game channel set? A scheduled raid is called off if the game is off when it comes up, or if MCP was offline for over a day. |
| The raid post has no boss picture | Is **Boss picture** on (its **Fight** tab)? The MCP role needs **Attach Files** in the raid's channel or its category. |
| The raid post isn't pinned, or team roles aren't given | Give the MCP role **Pin Messages** and **Manage Roles**, and put it above the team roles. The raid runs without either. |
| Firewall Breach alerts don't show in a channel | The member role has to see and write in the channel, and MCP needs View Channel, Send Messages and Embed Links there. Check the channel list on the **Breakout** tab. |
| A raid paid nothing | **Pay Cipher Shards** on its **Rewards** tab is off by default, and a raid an admin ends early never pays. |
| A game didn't post today | Check the Days boxes on its page (Glitch Hunt, Recognizer Patrol) or the start or opening day (Energy Surge, Data Heist). |
| `/rename` says it can't change the nickname | MCP needs Manage Nicknames and its role above the member's roles. Set an audit channel and those renames go to the admins instead. |
| A name change request is in the audit channel | MCP couldn't change that nickname itself. Change it by hand (right-click the member, Edit Server Profile or Change Nickname), then press **Complete**. Complete says the buyer no longer has enough Cipher Shards: press **Cancel**. |
| A custom reward says it can't be bought right now | Set an audit log channel on Settings, General. Custom reward requests go there. |
| A reward request is in the audit channel | A member bought a custom reward. Give it to them, then press **Complete** (that takes the Cipher Shards). If Complete says they no longer have enough, or it can't be done, press **Cancel**. |
| A member's upload for a custom reward was refused | Uploads take only images, sounds and video (by extension, type and the file's contents), up to the server's upload size for bots. Ask them to send a PNG, JPG, MP3, MP4 or similar. |
| Mute says it can't mute someone, or every mute goes to the admins | Give MCP's role Mute Members in Server Settings, Roles. The server owner, Administrators and members above MCP's role need an approval (or audit) channel, where an admin mutes them by hand. |
| A mute request is in the approval channel | MCP couldn't mute that member itself. While they're in voice, right-click them and pick Server Mute, then press **Complete**. If they've left voice, wait until they're back or press **Cancel**. |
| A member is still server muted after their mute ended | They left voice before it ended. MCP unmutes them when they next join voice, or an admin can unmute them by hand. |
| Shop buttons say "This interaction failed" | The bot was offline when pressed, or the post is from an old version: press Post shop again. |
| A slash command is missing from the / menu | Is it switched off on Settings, Commands? A change there can take a minute to reach Discord apps; restarting Discord (Ctrl+R on desktop) refreshes the list. If the page says Discord refused the list, MCP retries when it restarts; the log has `Couldn't sync commands` lines. |
| Commands show up twice | An old copy of MCP's global commands is cached by the Discord app. Restart Discord; MCP clears the global list every time it starts. |
| Web page "Login failed" | The redirect in the developer portal must be exactly `WEB_BASE_URL/callback`. |
| `Conflict. The container name "/master-control-program" is already in use` | A container from another compose project has the name. Run `docker rm -f master-control-program` once, then `docker compose up -d --build`. |
| Scheduled checks happen at the wrong hour | They run on `America/Vancouver`; the image needs tzdata 2026.2 or newer (in `requirements.txt`). |
