# mverify — tournament match roster verification and team correction

> **quakepub.py (1.1.0 and later) includes mverify.** Everything on this page also applies to quakepub's `!mverify` / `!mv`, with the same cvars and output. On servers running quakepub, don't load `mverify` as well; quakepub unloads it.

`mverify.py` checks the players on Red and Blue against a tournament match roster. It moves
misplaced rostered players to their assigned colour and writes the team names to
`cg_redTeamName` / `cg_blueTeamName`.

**Contract: team1 always plays Red, team2 always plays Blue.**

## Setup

1. Put `mverify.py` in the server's plugin directory. It needs minqlxtended and the `requests`
   package.
2. Add it to `qlx_plugins`:
   ```
   set qlx_plugins "plugin_manager, essentials, mverify"
   ```
3. Point it at the tournament site:
   ```
   set qlx_mverify_apiUrl "https://kr3m.one"
   ```
4. Optional: to enable the linked-account check, configure Fragdex through `fragdex.py`'s cvars:
   ```
   set qlx_fragdexUrl "https://fragdex.example.com"
   set qlx_fragdexKey "<key>"
   ```

## Configuration

| Cvar | Default | Description |
|---|---|---|
| `qlx_mverify_enable` | `1` | `0` makes `!mverify` reply "disabled" and send no HTTP requests. |
| `qlx_mverify_apiUrl` | `""` | Site base URL. `kr3m.one`, `https://kr3m.one/` and `https://kr3m.one/api/v1/match` all normalize to `https://kr3m.one`. An empty value means not configured. |
| `qlx_mverify_timeout` | `5` | HTTP timeout in seconds, clamped to 1–30. It also applies to Fragdex lookups. |
| `qlx_mverify_redTeamName` | `""` | Written by mverify on every successful fetch: `team1_name` (home / Red). Read by `!cointoss` / `!coinflip` in quakepub (and `!cointoss` in myessentials). |
| `qlx_mverify_blueTeamName` | `""` | Written by mverify on every successful fetch: `team2_name` (away / Blue). |
| `qlx_fragdexUrl` / `qlx_fragdexKey` | owned by `fragdex.py` | mverify reads these but never sets them. If either is unset or invalid, the check is roster-only, and a one-time warning is logged. |

mverify reads all cvars each time the command runs, so no reload is needed. It writes
`cg_redTeamName` and `cg_blueTeamName`; see [Team names](#team-names).

## Command

```
!mverify <match_id>      (alias: !mv <match_id>)     permission level 2
```

`<match_id>` must be an integer from 1 to 4294967295. Any other value shows the usage line.

## API schema

```
GET <qlx_mverify_apiUrl>/api/v1/match/<match_id>
Accept: application/json
```

| Field | Type | Required | Notes |
|---|---|---|---|
| `team1_players` | array of strings | yes | 64-bit SteamIDs of the team that plays **Red**. They are trimmed and compared as strings. |
| `team2_players` | array of strings | yes | 64-bit SteamIDs of the team that plays **Blue**. At least one roster must be non-empty. |
| `team1_name` | string or null | no | Red team's display name. If missing or `null`, it is treated as `""`. |
| `team2_name` | string or null | no | Blue team's display name. |
| `id`, `team1_id`, `team2_id` | int | no | mverify ignores these. |

Example (`/api/v1/match/16`):

```json
{
  "id": 16, "team1_id": 9, "team2_id": 17,
  "team1_players": ["76561197970943204", "76561198004781551", "76561198020900695", "76561198031229872", "76561198257125819"],
  "team2_players": ["76561197963564780", "76561197983515580", "76561197995199007", "76561198083168993", "76561198159880684"],
  "team1_name": "Sloppy Snowjobs",
  "team2_name": "Ctrl Alt Defrost"
}
```

## Behavior

1. **Fetch, off the game thread.** The HTTP request and any Fragdex lookups run in a worker thread
   (`@minqlxtended.thread`). The results are handed back to the game thread with
   `@minqlxtended.next_frame`. Live players are read, players are moved, chat replies are sent, and
   cvars are set only on the game thread.
2. **Fixed mapping.** Roster 1 is expected on Red and roster 2 on Blue. Nothing is inferred.
3. **Team correction, at any team size.** A player is *misplaced* when they're rostered, or are a
   Fragdex-linked alt of a rostered player, and they're on Red or Blue but on the other colour.
   * Each misplaced player is looked up again by SteamID, and their team re-read
     (`str(player.team)` must still be the wrong colour), right before the move. A player who left,
     went to spectator or has already been moved is skipped.
   * Misplaced Red and misplaced Blue players are paired and swapped with
     `p_red.switch(p_blue)`, which is minqlxtended's `Game.switch` and runs two `put` commands.
   * Anyone left unpaired is moved with `p.put("blue")` or `p.put("red")`. This covers uneven
     line-ups such as 2v3, 1v0 or 3v4.
   * A move that raises an error is reported as a warning, and the remaining moves still run.
   * **Never moved:** spectators, unrostered players, bots, players without a SteamID, and SteamIDs
     listed in both rosters.
4. **Re-verify.** `put` runs synchronously on the game thread, so mverify takes a fresh snapshot
   right after the moves. The report shows the corrected teams.
5. **Verdicts.** Each colour gets `OK` or `MISMATCH`. A colour is a `MISMATCH` if it has a player
   who isn't in either roster, a player from the other roster (for example after a failed move), or
   a mix of both rosters. Rostered spectators are listed as info. Rostered players who aren't
   connected are listed as a warning but don't cause a `MISMATCH`.
6. **Linked accounts.** If Fragdex is configured, a player who isn't in either roster counts as a
   rostered entry when one of their Fragdex-linked SteamIDs is rostered. Lookups are cached for
   300 s. If Fragdex fails, chat says "linked-account check unavailable", the results are
   roster-only, and such players count as unrostered and aren't moved.

### Team names

Names are sanitized first: `"`, `;`, `\`, and control characters (including CR and LF) are removed,
`%` becomes `％`, whitespace is collapsed and trimmed, and the result is capped at 32 characters.
Then mverify sets `cg_redTeamName` to `team1_name` and `cg_blueTeamName` to `team2_name`, and
confirms with `set cg_redTeamName=…, cg_blueTeamName=…`. A name that is empty after sanitizing is
not written. If there are no names, only an info line is logged.

**Gotcha: this does not rename the teams on players' scoreboards.** `cg_redTeamName` /
`cg_blueTeamName` are client cvars. Every player's game draws the scoreboard header from its own
copy, which defaults to "Red Team" / "Blue Team". A scan of the engine and client turned up:

* The server's `qagamex64.so` has no team-name cvar. Its team-name function returns the
  hardcoded strings "Red Team" and "Blue Team".
* Protocol 91 has no team-name configstring. Indices 692 and 693 are `CS_REDTEAMBASE` /
  `CS_BLUETEAMBASE`, which are team-base status, and the older clan-name slots are now award slots.
* The client accepts only a fixed list of server commands (`cs`, `cp`, `print`, `chat`, `scores_*`
  and so on). None of them sets a client cvar, and there is no `stuff` command.

So the server-side values are only metadata that other plugins and rcon can read. A caster or
streamer who wants the names on screen must set the cvars in their own console.

### Shared team names

After a successful fetch, and before any players are moved, mverify publishes the names for other
plugins:

* the cvars `qlx_mverify_redTeamName` = `team1_name` and `qlx_mverify_blueTeamName` = `team2_name`
* the instance attributes `red_team_name` / `blue_team_name` (`self.plugins["mverify"].red_team_name`)

A match whose payload has no names clears them to `""`. A failed fetch leaves the previous match's
names in place. Consumers should treat `""` as "unknown" and use their own default.

**Consumer: quakepub `!cointoss` / `!coinflip` (also myessentials `!cointoss`).** Only a player on Red (the home team) can flip, and they
must call `heads` or `tails`. The home team is named from `qlx_mverify_redTeamName`, falling back
to "Red Team":

* A player on Blue gets: Only the home team (Sloppy Snowjobs) can flip the coin.
* A spectator, or an admin who isn't playing, gets: Someone on Sloppy Snowjobs must flip the coin.
* A Red player who types bare `!cointoss` is asked to choose `!cointoss heads` or `!cointoss tails`.
* A Red player who types `!cointoss heads` gets the flip, and the result says whether the home team
  won the call.

### Example output

The run below is `!mv 16` with team 2 standing on Red and team 1 on Blue, in a 2v2 with the
other six players spectating:

```
mverify: fetching match 16...
mverify: switched Alice (to blue) <-> Bob (to red)
mverify: switched Carol (to blue) <-> Dave (to red)
mverify: match 16: team1=red (Sloppy Snowjobs), team2=blue (Ctrl Alt Defrost)
mverify: RED: OK (expects team1 roster, 2 correct)
mverify: BLUE: OK (expects team2 roster, 2 correct)
mverify: Erin (7656119...) is in the team1 roster but spectating
...
mverify: RESULT: all OK | wrong-team=0 missing=0 spectating=6
mverify: set cg_redTeamName=Sloppy Snowjobs, cg_blueTeamName=Ctrl Alt Defrost
```

An uneven case, with one team2 player on Red and nobody misplaced on Blue:

```
mverify: moved Frank to blue
```

The game log gets the same lines, prefixed with `mverify:`. Warnings are logged at WARNING level and
the rest at INFO.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `apiUrl not configured` | Set `qlx_mverify_apiUrl`. |
| `disabled (qlx_mverify_enable 0)` | Set `qlx_mverify_enable 1`. |
| `error: match N not found` | The API returned 404. Check the match ID. |
| `error: request timed out after Ns` / `could not connect` | The site is down or unreachable from the server. Raise `qlx_mverify_timeout` or check firewall and DNS. |
| `error: API returned HTTP 5xx` | A server-side error on the tournament site. |
| `error: unusable API response: missing key 'team1_players'` | The payload doesn't match the schema above. |
| Teams were swapped the wrong way round | The site listed the teams in the wrong order. team1 is always Red. Fix the match on the site and run `!mv` again. |
| `could not move X to red: …` / `could not switch …` | The engine refused the move (for example, the team is locked or full). Unlock teams or fix it by hand, then run `!mv` again. |
| A rostered player wasn't moved | They're spectating (by design), already on the right colour, or listed in both rosters. |
| `X is on red but not in either roster` | They're unrostered and never moved. Check whether they play on a linked alt that Fragdex doesn't know about. |
| The scoreboard still says Red Team / Blue Team | Expected. See the gotcha under [Team names](#team-names). |
| A name looks shortened or is missing characters | Names are capped at 32 characters, and `" ; \` and control characters are removed. |
| `linked-account check unavailable (Fragdex error)` | Fragdex is unreachable or returned an error. Check `qlx_fragdexUrl` / `qlx_fragdexKey`. The results shown are roster-only. |

## Tests

```
.venv/bin/pytest tests/test_mverify.py -q
```

The suite stubs minqlxtended, with fake players whose `put` and `switch` calls are recorded. It
covers:

* the fixed mapping
* 4v4 swaps (switch only)
* 2v3 and 1v0 corrections (switch, then put)
* spectators, unrostered players and both-roster SteamIDs left alone
* linked and unlinked alts
* the re-check before each move
* failed moves
* team-name sanitizing and cvars
* the full command against a local fake API
