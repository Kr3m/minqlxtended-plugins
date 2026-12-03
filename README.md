# minqlxtended plugins

A flat collection of Quake Live server plugins for minqlxtended / minqlx. Each
`*.py` file in the repository root is one plugin. Load a plugin by adding its name to
`qlx_plugins`, e.g. `set qlx_plugins "plugin_manager, myessentials, quakepub"`.

Per-plugin documentation lives in [`docs/`](docs/) (and `discord_ql_mover.md` for the Discord mover).

---

## mverify.py — tournament match roster verification and team correction

`!mverify <match_id>` fetches a match roster from the tournament site, puts misplaced rostered
players on their assigned colour, and reports the result. **team1 always plays Red and team2
always plays Blue.** It also writes the team names to `cg_redTeamName` / `cg_blueTeamName`.

Full documentation: [docs/mverify.md](docs/mverify.md).

### Commands

| Command | Alias | Permission | Description |
|---|---|---|---|
| `!mverify <match_id>` | `!mv <match_id>` | 2 (admin) | Fetch match `<match_id>`, move misplaced rostered players to their colour, report in chat, and set `cg_redTeamName` / `cg_blueTeamName`. |

`<match_id>` is a positive integer up to 4294967295. The command is admin-only because it moves
players and sends an outbound HTTP request on every call.

### Cvars

| Cvar | Default | Description |
|---|---|---|
| `qlx_mverify_enable` | `1` | Master switch. `0` disables the command; it sends no HTTP requests. |
| `qlx_mverify_apiUrl` | `""` | Base URL of the tournament site, e.g. `https://kr3m.one`. A bare host gets `https://`. A trailing `/` or a pasted `/api/v1/match` suffix is stripped. |
| `qlx_mverify_timeout` | `5` | HTTP timeout in seconds, clamped to 1–30. |
| `qlx_mverify_redTeamName` | `""` | Written by mverify: the home (Red, team1) team name from the last successful `!mv`. Read by `!cointoss`. |
| `qlx_mverify_blueTeamName` | `""` | Written by mverify: the away (Blue, team2) team name from the last successful `!mv`. |
| `qlx_fragdexUrl` | *(owned by fragdex.py)* | Optional. Fragdex API base for the linked-account check. mverify only reads it. |
| `qlx_fragdexKey` | *(owned by fragdex.py)* | Optional. Fragdex API key. Empty means a roster-only check. |

mverify reads every cvar each time the command runs, so changes need no plugin reload.

### API contract

```
GET <qlx_mverify_apiUrl>/api/v1/match/<match_id>
```

```json
{
  "id": 16,
  "team1_id": 9,
  "team2_id": 17,
  "team1_players": ["76561197970943204", "..."],
  "team2_players": ["76561197963564780", "..."],
  "team1_name": "Sloppy Snowjobs",
  "team2_name": "Ctrl Alt Defrost"
}
```

* `team1_players` / `team2_players` are required arrays of 64-bit SteamID strings.
  **team1 = Red, team2 = Blue**, always.
* `team1_name` / `team2_name` are optional. If a name is missing or `null`, it is treated as no name,
  so older payloads still work.
* `404` is reported as "match not found". Any other non-200 status is reported as an HTTP error.

### Automatic team correction

Every run fixes misplaced players, whatever the team sizes (1v0, 2v3, 3v4, 4v4 and so on):

* **Who moves:** a rostered player on Red or Blue who is on the wrong colour. That includes a
  Fragdex-linked alt of a rostered player.
* **How:** misplaced Red and Blue players are paired up and swapped with `Player.switch()`. Anyone
  left over is moved with `put("red")` / `put("blue")`.
* **Never moved:** spectators, who stay in spectator and are listed in the report; unrostered
  players, who stay put and are reported as "not in either roster"; and SteamIDs listed in both
  rosters.
* **When:** moves run on the game thread. Each player is looked up again, and their team re-read,
  right before the move. A failed move is reported and the others still go ahead.
* **Report:** the summary is built from a fresh snapshot taken after the moves, so it shows the
  corrected teams (`wrong-team=0` when every move succeeded).

### Team names

If the payload has names, mverify sets `cg_redTeamName` to `team1_name` and `cg_blueTeamName` to
`team2_name`, and confirms in chat and the log with `set cg_redTeamName=…, cg_blueTeamName=…`. If
there are no names, nothing is set.

Before use, names are sanitized: `"`, `;`, `\`, and control characters such as CR and LF are removed,
`%` becomes `％`, whitespace is collapsed, and the result is cut to 32 characters.

> **Gotcha:** `cg_redTeamName` / `cg_blueTeamName` are *client* cvars. Each player's game draws its
> scoreboard header from its own copy. Setting them on the server creates server-side cvars that
> other plugins and rcon can read, but **it does not change players' scoreboards**. Quake Live
> (protocol 91) gives the server no way to do that. The server's game module hardcodes "Red Team"
> / "Blue Team", there is no team-name configstring, and the client accepts no server command that
> sets a cvar. A caster who wants the names on screen has to set those cvars in their own console.

### Shared team names (for other plugins)

On every successful fetch, mverify publishes the match's team names for other plugins. It sets
`qlx_mverify_redTeamName` to `team1_name` and `qlx_mverify_blueTeamName` to `team2_name`. It also
sets the instance attributes `red_team_name` / `blue_team_name`, available through
`self.plugins["mverify"]`. A match without names clears them to `""`. A failed fetch (404,
timeout and so on) leaves the previous values unchanged.

### Fragdex linked accounts

If `qlx_fragdexKey` and `qlx_fragdexUrl` are set, a player on Red or Blue who isn't in either roster
gets one more check. mverify asks Fragdex for that player's linked SteamIDs
(`GET /players/<steam_id>/linked`). If one of them is rostered, the player counts as that rostered
entry: they pass verification, and they're moved if they're on the wrong colour. Lookups are cached
for 5 minutes. If Fragdex can't be reached, the check falls back to the roster only and says so in
chat.

### Requirements

minqlxtended and the `requests` package.

---

## quakepub.py — tournament add-ons (runs alongside essentials / myessentials)

Author: Kr3m. `VERSION = "2.0.0"`. quakepub replaces **mymaps** and **mverify**, and runs
**alongside** `essentials` or `myessentials`, which keep every general admin command. Load one of
them as well. quakepub unloads no plugin.

| quakepub contains | Commands / hooks |
|---|---|
| Home-team coin toss | `!cointoss` / `!coinflip heads\|tails` (permission 1) |
| Map and map pool (from mymaps and essentials) | `!map` / `!changemap` (permission 2), `!mappool` / `!maps` / `!maplist`, and map-vote enforcement plus factory rewriting in `vote_called` |
| Match verification (from mverify) | `!mverify` / `!mv [<match_id>]` (permission 2) |
| Version | `!v_quakepub` |

**Overriding essentials.** `!cointoss`, `!map`, `!changemap`, `!mappool`, `!maps` and `!maplist`
are also registered by essentials / myessentials. quakepub registers them at **HIGHEST** priority
(essentials uses NORMAL). Every one of its handlers returns **STOP_ALL**, including when it prints a
usage line. minqlx and minqlxtended stop running a command's handlers at the first STOP_ALL, so the
essentials copy never runs and nothing is answered twice, whatever the order in `qlx_plugins`.

**Votes.** quakepub's `vote_called` hook is also HIGHEST and handles only map votes:

* With `qlx_enforceMappool 1`, a map or factory outside the pool is rejected, and an empty
  `/callvote map` lists the pool. If the pool file can't be read, votes aren't enforced, as in
  essentials.
* With `qlx_mymaps_vote_enable 1`, a map vote without a factory is reissued with the resolved
  factory.

In both cases the original vote returns STOP_ALL, so essentials never sees it. The reissued vote then
goes through essentials' hook normally, including its automatic vote passing. All other votes
(`teamsize`, `kick`, `shuffle`, ...) go untouched to essentials / myessentials.

**Map pool.** One parser reads `sv_mapPoolFile` (fs_homepath/baseq3, then fs_basepath/baseq3, or an
absolute path) and re-reads it whenever the file changes, with no reload needed. `!map`, `!mappool`
and vote enforcement all use it, and factories are matched case-insensitively.

* `!map` with `qlx_enforceMappool 1` refuses a map that isn't in the pool, and a factory the pool
  doesn't list for that map. With no factory given, it uses the map's first pool factory. If the
  pool can't be read, `!map` is blocked.
* Otherwise, with `qlx_mymaps_enable 1`, the factory is the explicit one, else the pool's, else
  `qlx_defaultFactory`, else the current one. With `qlx_mymaps_enable 0`, `!map` behaves like stock
  essentials' `!map`.

**Runtimes.** quakepub imports `minqlxtended` when it's installed and falls back to classic `minqlx`.
It subclasses the framework's own `Plugin`, so it needs no other plugin file (no `iouonegirl.py`).
Cvar reads with a default also work with classic minqlx's `get_cvar`, which takes no default
argument.

**Server config:**

```
set qlx_plugins "plugin_manager, myessentials, quakepub, fragdex, ..."
```

1. Copy `quakepub.py` into the plugins folder. Keep `essentials` or `myessentials`, and keep
   `fragdex` if you use linked alts.
2. Remove `mymaps` and `mverify` from `qlx_plugins`. They register `!map` and `!mverify` too.
3. Restart, or `!unload mymaps`, `!unload mverify`, then `!load quakepub` (or `!reload quakepub`).

All cvar names are unchanged: `qlx_enforceMappool`, `qlx_mymaps_*`, `qlx_defaultFactory` and
`qlx_mverify_*`. The `mverify` features are described in the
[mverify section](#mverifypy--tournament-match-roster-verification-and-team-correction) above and in
[`docs/mverify.md`](docs/mverify.md).

`!v_quakepub` replies `Currently using Kr3m's quakepub plugin version 2.0.0.`

### myessentials.py

`myessentials.py` is upstream's stock myessentials (iouonegirl's essentials with name-or-ID
targeting), `VERSION = "v0.11.2"`. Its `!cointoss` is the plain one; quakepub's overrides it. The
only changes from upstream v0.11.1 are minqlxtended fixes:

* shuffle, pause, slap, slay, switch, lock, unlock, allready and abort go through `self.game`;
* a bare client ID 0-63 is resolved before name matching;
* `!help` uses `plugins_version()`.

### !cointoss / !coinflip (quakepub)

| Command | Permission | Description |
|---|---|---|
| `!cointoss heads\|tails` / `!coinflip heads\|tails` | 1 | Flip a coin for the home team. Both names behave the same way. |

The home team is the Red team, which is team1 in `!mverify`. Its display name comes from
`qlx_mverify_redTeamName`, then from quakepub's own `red_team_name` (set by `!mv`), then from a
still-loaded mverify plugin. It falls back to **"Red Team"** when `!mv` hasn't run or the match
had no name.

| Caller | Result |
|---|---|
| On Blue, with any arguments | No flip. Reply: `Only the home team (<home>) can flip the coin.` |
| Not on Red (spectator, free, or an admin who isn't playing) | No flip. Reply: `Someone on <home> must flip the coin.` |
| On Red, with no argument or an argument other than heads/tails | No flip. Asks them to choose heads or tails, using the command name they typed (`!coinflip heads` or `!coinflip tails` after `!coinflip`). |
| On Red, with `heads` or `tails` (any case) | Flips and announces, in two short lines, the call and the result, then whether `<home>` won or lost the call. |

The home team name and the caller's name go through a chat-safe helper that turns `%` into `％`.
