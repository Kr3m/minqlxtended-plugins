# quakepub - tournament essentials for QuakePub servers.
# Author: Kr3m
#
# Derived from minqlx's essentials plugin, Copyright (C) 2015 Mino <mino@minomino.org>, by way of
# the myessentials variant (iouonegirl's name-or-ID extension). Modified by Kr3m: merged mymaps and mverify, added minqlx /
# minqlxtended dual-runtime support, the home-team !cointoss / !coinflip and !map pool
# enforcement.

# This file is part of minqlxtended.

# minqlx is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

# minqlx is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.

# You should have received a copy of the GNU General Public License
# along with minqlxtended. If not, see <http://www.gnu.org/licenses/>.

"""quakepub - tournament essentials for QuakePub servers (minqlx and minqlxtended).

One plugin replaces four. Load quakepub INSTEAD of them; about 3 seconds after it loads it
unloads whichever of them is still loaded (REPLACED_PLUGINS):

    essentials / myessentials   every myessentials command, hook, cvar and helper, plus
                                !coinflip as an alias of the home-team !cointoss.
    mymaps                      map-pool-aware !map / !changemap and native map-vote factory
                                rewriting (qlx_mymaps_enable, qlx_mymaps_vote_enable,
                                qlx_defaultFactory).
    mverify                     !mverify / !mv: list upcoming tournament matches, or verify the
                                server against a match roster, correct the teams and publish
                                the team names (qlx_mverify_* cvars).

Every cvar keeps the name it had in the plugin it came from, so server configs, other plugins
and Redis data carry over unchanged.

Runtime: imports minqlxtended when present and falls back to classic minqlx (the dual-runtime
shim below). The iouonegirl superclass must match the runtime: minqlxtended servers use the
iouonegirl.py in this repo, classic minqlx servers use upstream dsverdlo/minqlx-plugins'
iouonegirl.py (downloaded automatically on minqlx when it is missing).

--------------------------------------------------------------------------------------------
!cointoss / !coinflip (permission 1)
--------------------------------------------------------------------------------------------
Home-team coin toss. Only a player on red (home = team1 in !mverify) may flip, and must call
it: !coinflip heads|tails. Blue is told only the home team can flip; anyone else is told
someone on <home> must flip. <home> comes from qlx_mverify_redTeamName, then this plugin's
red_team_name, then a still-loaded mverify plugin's red_team_name, then "Red Team".

--------------------------------------------------------------------------------------------
!map / !changemap <mapname> [factory] (permission 2, priority HIGHEST) - from mymaps
--------------------------------------------------------------------------------------------
Enabled (qlx_mymaps_enable 1):
  1) An explicit [factory] wins.
  2) Else the map's factory from sv_mapPoolFile (fs_homepath/baseq3, then fs_basepath/baseq3;
     absolute paths allowed; parsed pools are cached by path + stat fingerprint).
  3) Else nonblank qlx_defaultFactory.
  4) Else the currently running factory.
  5) Else log an error, tell the caller and load nothing.
Disabled: stock essentials behavior, change_map(msg[1], msg[2] if given else None).

Native map votes (qlx_mymaps_vote_enable 1): a /callvote map <name> (or /callvote <name> for a
pool map, or an installed map on minqlxtended) without a factory is reissued as
"callvote map <name> <factory>" with the factory resolved as above, and the original attempt is
blocked. g_voteFlags bit 8 (factory votes disallowed) skips rewriting. A rejected rewrite
replays the original vote once. client_command delivery alone is not acceptance: a new active
vote is what counts.

vote_called order: the myessentials checks run first (team size limits, then the
qlx_enforceMappool map pool), then the map-vote rewrite, then auto-pass (qlx_votepass) is armed
for the vote that actually stands - the reissued one when a rewrite happened.

--------------------------------------------------------------------------------------------
!mverify / !mv [<match_id>] (permission 2) - from mverify
--------------------------------------------------------------------------------------------
The roster comes from the tournament site's match API::

    GET <qlx_mverify_apiUrl>/api/v1/match/<match_id>
    -> {"id": 4, "team1_players": ["7656119..."], "team2_players": ["7656119..."],
        "team1_name": "Sloppy Snowjobs", "team2_name": "Ctrl Alt Defrost"}

Fixed contract: team1 is ALWAYS red, team2 is ALWAYS blue. Every verify moves rostered players
who are on red/blue but on the wrong colour to their colour at any team size: misplaced pairs
are swapped with Player.switch(), the rest moved with put(), each player re-resolved and their
team re-read right before the move. Spectators, unrostered players and SteamIDs in both rosters
are never moved, only reported. The report is taken from a fresh snapshot after the moves.

Fragdex linked alts (qlx_fragdexUrl / qlx_fragdexKey, owned by fragdex.py, only read here): a
red/blue player who is not rostered but is linked to a rostered SteamID counts as (and is moved
as) that rostered entry. Lookups are cached FRAGDEX_CACHE_TTL seconds; if Fragdex is
unreachable the check falls back to roster-only and says so.

Team names: cg_redTeamName / cg_blueTeamName are set from team1_name / team2_name, and every
successful fetch publishes qlx_mverify_redTeamName / qlx_mverify_blueTeamName plus the instance
attributes red_team_name / blue_team_name (cleared when the match has no names, unchanged on a
fetch error). !cointoss reads the home name from there.

Bare !mverify lists upcoming matches (GET <apiUrl>/api/v1/match, at most MAX_LISTED, colour
codes kept). All HTTP runs on a worker thread (@ql.thread); chat, cvars and moves happen back
on the game thread (@ql.next_frame).

Cvars: qlx_mverify_enable "1", qlx_mverify_apiUrl "" (bare host gets https://, a pasted
/api/v1/match suffix is stripped), qlx_mverify_timeout "5" (clamped 1-30),
qlx_mverify_redTeamName / qlx_mverify_blueTeamName "" (written by !mverify).
"""

# The plugin subclasses iouonegirlPlugin (iouonegirl.py) only as a runtime dependency: it supplies
# name-or-ID player lookup and the !v_<plugin> command hook. quakepub reports its own version and
# author (see iouonegirlplugin_check_version below).

import datetime
import importlib
import itertools
import os
import re
import time
import urllib.parse
from collections import deque
from random import randint

import requests

# ---- dual-runtime shim (pattern from fragq.py / mymaps.py) ---------------------------------
try:
    import minqlxtended as ql
except ModuleNotFoundError as _exc:
    if _exc.name != "minqlxtended":
        raise
    import minqlx as ql

    RUNTIME = "minqlx"
    STOP = ql.RET_STOP
    STOP_EVENT = ql.RET_STOP_EVENT
    STOP_ALL = ql.RET_STOP_ALL
    USAGE = ql.RET_USAGE
    PRI_LOW = ql.PRI_LOW
    HIGHEST = ql.PRI_HIGHEST
else:
    RUNTIME = "minqlxtended"
    STOP = ql.Return.STOP
    STOP_EVENT = ql.Return.STOP_EVENT
    STOP_ALL = ql.Return.STOP_ALL
    USAGE = ql.Return.USAGE
    PRI_LOW = ql.Priority.LOW
    HIGHEST = ql.Priority.HIGHEST

ql_database = importlib.import_module(ql.__name__ + ".database")

VERSION = "1.1.2"
AUTHOR = "^1K^7r3m"  # shown by !v_quakepub / !versions

DATETIME_FORMAT = "%Y-%m-%d %H:%M:%S"
TIME_FORMAT = "%H:%M:%S"
DEFAULT_HOME_TEAM = "Red Team"  # !cointoss home team name until !mverify publishes one
COIN_CALLS = ("heads", "tails")
COIN_COMMANDS = ("cointoss", "coinflip")  # both names run the same home-team coin toss

# Plugins quakepub replaces. Each registers the same commands, hooks or cvars, so none of them
# may run alongside it.
REPLACED_PLUGINS = ("essentials", "myessentials", "mymaps", "mverify")

# ---- mverify constants ---------------------------------------------------------------------
MAX_MATCH_ID = 4294967295
API_PATH = "/api/v1/match"
FRAGDEX_CACHE_TTL = 300  # seconds a linked-accounts lookup is reused
MAX_TEAM_NAME = 32       # cg_redTeamName / cg_blueTeamName length cap after sanitizing
MAX_DISPLAY_NAME = 80    # chat-only cap for names in the match list (colour codes count)
MAX_STATUS = 24          # chat-only cap for a match status in the match list
MAX_LISTED = 10          # most matches the bare !mverify prints, to avoid flooding chat
TEAM_CVARS = {"red": "cg_redTeamName", "blue": "cg_blueTeamName"}
# Fixed contract with the tournament site: team1 always plays red, team2 always plays blue.
MAPPING = {1: "red", 2: "blue"}
TEAM_OF_COLOUR = {"red": 1, "blue": 2}
SAFE_VOTE_TOKEN = r"[A-Za-z0-9_./-]+"  # map / factory names safe to reissue in a callvote


def _text(value):
    """Chat-safe text: the QL client treats % as a format code, so swap in a full-width ％."""
    return str(value).replace("%", "％")


# This code makes sure the required superclass is loaded automatically. The upstream copy
# imports classic minqlx, so it is only downloaded on that runtime; on minqlxtended the
# repo's own iouonegirl.py must be installed next to this plugin.
try:
    from .iouonegirl import iouonegirlPlugin
except Exception as _import_error:  # noqa: BLE001 - missing or wrong-runtime superclass
    try:
        if RUNTIME != "minqlx":
            raise RuntimeError("install this repo's iouonegirl.py next to quakepub.py "
                               "({})".format(_import_error)) from None
        abs_file_path = os.path.join(os.path.dirname(__file__), "iouonegirl.py")
        res = requests.get("https://raw.githubusercontent.com/dsverdlo/minqlx-plugins/master/iouonegirl.py")
        if res.status_code != requests.codes.ok:
            raise RuntimeError("HTTP {}".format(res.status_code))
        with open(abs_file_path, "a+") as f:
            f.write(res.text)
        from .iouonegirl import iouonegirlPlugin
    except Exception as e:
        ql.CHAT_CHANNEL.reply("^1quakepub^7: could not load its iouonegirl.py dependency: {}".format(_text(e)))
        raise

try:
    # Reuse fragdex.py's URL normalizer when the plugin is importable.
    from fragdex import _api_url as fragdex_api_url
except Exception:  # noqa: BLE001 - fragdex.py absent or not importable: replicate its logic
    def fragdex_api_url(url):
        """Replica of fragdex.py's _api_url(): host or full URL -> '.../api/v1' base, or None."""
        url = (url or "").strip().rstrip("/")
        if not url:
            return ""
        if "://" not in url:
            url = "https://" + url
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc or parts.query or parts.fragment:
            return None
        return url if url.endswith("/api/v1") else url + "/api/v1"


# ============================================================================================
#                         mverify pure helpers (no game state, testable)
# ============================================================================================

def normalize_api_url(raw):
    """Return the base URL without trailing slash / API path, or "" if unset.

    Admins type "kr3m.one", "https://kr3m.one/" or paste the whole endpoint. All are accepted and
    the endpoint is rebuilt here, so the match ID is never concatenated onto a user-supplied
    path. A missing scheme defaults to https; http:// is honoured if given explicitly.
    """
    url = (raw or "").strip()
    if not url:
        return ""
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", url):
        url = "https://" + url
    url = url.rstrip("/")
    if url.endswith(API_PATH):
        url = url[: -len(API_PATH)].rstrip("/")
    return url


def sanitize_team_name(value):
    """Make an API team name safe for a QL cvar and for chat. Returns "" for missing/null.

    Removes characters that break a cvar value or an info string (" ; \\ and every control
    character, which covers \r and \n), replaces % with a full-width ％ (the QL client treats %
    as a format code), collapses whitespace runs, and caps the length at MAX_TEAM_NAME.
    """
    if value is None:
        return ""
    text = str(value)
    text = "".join(" " if ch in "\r\n\t" else ch for ch in text
                   if ch not in '";\\' and (ch in "\r\n\t" or (ord(ch) >= 32 and ord(ch) != 127)))
    text = " ".join(text.replace("%", "％").split())
    return text[:MAX_TEAM_NAME].strip()


def sanitize_display_text(value, limit=MAX_DISPLAY_NAME):
    """Make API text safe to print in chat while keeping Quake colour codes. "" for missing/null.

    Unlike sanitize_team_name (which feeds a cvar and so also drops ; and \\), this is for chat
    display only: ^0-^9 colour codes are kept, control characters (\\r \\n \\t included) become
    spaces so a name cannot inject extra chat lines, " becomes ' (the engine cannot escape it),
    % becomes a full-width ％ and whitespace runs collapse. A lone ^ left dangling by the length
    cut is dropped.
    """
    if value is None:
        return ""
    text = "".join(" " if ord(ch) < 32 or ord(ch) == 127 else ch for ch in str(value))
    text = " ".join(text.replace('"', "'").replace("%", "％").split())
    return text[:limit].rstrip().rstrip("^").rstrip()


def parse_match_list(data):
    """Validate the GET /api/v1/match JSON. Returns (matches, skipped).

    matches is a list of {"id": int, "team1_name": str, "team2_name": str, "status": str} with
    display-sanitized text ("" when a field is missing/null), in API order. skipped counts
    entries that are not objects or have no positive integer id. Raises ValueError when the
    payload is not a JSON array.
    """
    if not isinstance(data, list):
        raise ValueError("response is not a JSON array")
    matches, skipped = [], 0
    for entry in data:
        mid = entry.get("id") if isinstance(entry, dict) else None
        if isinstance(mid, str) and re.fullmatch(r"[0-9]+", mid.strip()):
            mid = int(mid.strip())
        if isinstance(mid, bool) or not isinstance(mid, int) or not 1 <= mid <= MAX_MATCH_ID:
            skipped += 1
            continue
        matches.append({"id": mid,
                        "team1_name": sanitize_display_text(entry.get("team1_name")),
                        "team2_name": sanitize_display_text(entry.get("team2_name")),
                        "status": sanitize_display_text(entry.get("status"), MAX_STATUS)})
    return matches, skipped


def format_match_list(matches, limit=MAX_LISTED):
    """Turn parse_match_list output into chat lines ("" = blank separator line). Pure.

    Every name is followed by ^7 so a name's colour codes never bleed into the rest of the line.
    """
    if not matches:
        return ["^6mverify^7: no upcoming matches found."]
    shown = matches[:limit]
    head = f"^6mverify^7: {len(matches)} match{'es' if len(matches) != 1 else ''}"
    if len(matches) > len(shown):
        head += f" (showing the first {len(shown)})"
    lines = [head + " - use ^5!mv <id>^7 to verify:"]
    for m in shown:
        t1 = m["team1_name"] or "TBD"
        t2 = m["team2_name"] or "TBD"
        lines += ["", f"^3MATCH ID# ^7{m['id']}", f"^7{t1}^7 vs. {t2}^7", f"^7[{m['status'] or 'UNKNOWN'}^7]"]
    return lines


def parse_roster(data):
    """Validate the API JSON and return (team1, team2, team1_name, team2_name).

    team1/team2 are lists of stripped SteamID strings. The names are sanitized strings, ""
    when the payload has no name (older payloads), so callers never see None.
    Raises ValueError with a human-readable message on any structural problem.
    """
    if not isinstance(data, dict):
        raise ValueError("response is not a JSON object")
    rosters = []
    for key in ("team1_players", "team2_players"):
        if key not in data:
            raise ValueError(f"missing key '{key}'")
        value = data[key]
        if not isinstance(value, list):
            raise ValueError(f"'{key}' is not an array")
        # SteamIDs stay strings. Whitespace is trimmed; nothing else is altered.
        rosters.append([str(sid).strip() for sid in value if str(sid).strip()])
    if not rosters[0] and not rosters[1]:
        raise ValueError("both rosters are empty")
    return (rosters[0], rosters[1],
            sanitize_team_name(data.get("team1_name")), sanitize_team_name(data.get("team2_name")))


def compare_rosters(team1, team2, live, linked=None, team1_name="", team2_name=""):
    """Pure comparison of API rosters against a live snapshot.

    :param team1: SteamID strings of API team1.
    :param team2: SteamID strings of API team2.
    :param live: {"red": [(name, sid)], "blue": [...], "spectator": [...],
                  "skipped": [(name, reason)]} - SteamIDs as strings.
    :param linked: optional {live_sid: rostered_sid} from Fragdex linked accounts; a live
                   player not in the roster but linked to a rostered SteamID counts as that
                   rostered entry (the linked-account exception).
    :param team1_name: sanitized API team1 name ("" if none); carried through as
                       summary["team_names"] keyed by both roster number and colour.
    :param team2_name: likewise for team2.
    :returns: summary dict (see the keys built below); contains no game objects.
    """
    roster = {sid: 1 for sid in team1}
    roster.update({sid: 2 for sid in team2 if sid not in roster})
    overlap = set(team1) & set(team2)

    # Linked-account exception: extend the roster so an alt inherits its primary's roster slot.
    alias_of = {}
    for alt, primary in (linked or {}).items():
        if alt not in roster and primary in roster:
            alias_of[alt] = primary
            roster[alt] = roster[primary]

    wrong_n = sum(1 for c in ("red", "blue") for _n, sid in live[c]
                  if sid in roster and sid not in overlap and MAPPING[roster[sid]] != c)

    teams = {}
    linked_ok = []
    for colour in ("red", "blue"):
        expected = TEAM_OF_COLOUR[colour]
        t = {"not_in_roster": [], "wrong_team": [], "from": {1: [], 2: []}, "ok": 0}
        for name, sid in live[colour]:
            r = roster.get(sid)
            if r is None:
                t["not_in_roster"].append((name, sid))
                continue
            if sid in alias_of:
                linked_ok.append((name, sid, alias_of[sid]))
            t["from"][r].append((name, sid))
            if r != expected and sid not in overlap:
                t["wrong_team"].append((name, sid, "blue" if colour == "red" else "red", colour))
            else:
                t["ok"] += 1
        t["mixed"] = bool(t["from"][1]) and bool(t["from"][2])
        t["verdict"] = "MISMATCH" if (t["not_in_roster"] or t["wrong_team"] or t["mixed"]) else "OK"
        t["expected_roster"] = expected
        teams[colour] = t

    # Missing / spectator policy: a rostered player who is spectating IS on the server and is
    # reported as info. A rostered player not connected at all is a warning but does not by
    # itself make a team MISMATCH (a late player is normal); see summary["missing"].
    on_server = {sid for c in ("red", "blue", "spectator") for _n, sid in live[c]}
    # A primary whose linked alt is on the server is represented by that alt, not "missing".
    on_server.update(alias_of[sid] for sid in list(on_server) if sid in alias_of)
    spectating = [(n, sid, roster[sid]) for n, sid in live["spectator"] if sid in roster]
    missing = [(sid, roster[sid]) for sid in list(team1) + [s for s in team2 if s not in set(team1)]
               if sid not in on_server]

    names = {1: team1_name or "", 2: team2_name or ""}
    return {
        "mapping": dict(MAPPING),
        # 1/2 -> API name; "red"/"blue" -> name of the team that plays that colour.
        "team_names": {1: names[1], 2: names[2], "red": names[1], "blue": names[2]},
        "teams": teams,
        "linked_ok": linked_ok,
        "spectating": spectating,
        "missing": missing,
        "skipped": list(live["skipped"]),
        "overlap": sorted(overlap),
        "wrong_total": wrong_n,
        "ok": all(t["verdict"] == "OK" for t in teams.values()),
    }


def format_summary(match_id, s):
    """Turn a summary dict into (level, text) lines; level is "info" or "warning"."""
    lines = []
    m = s["mapping"]
    names = s.get("team_names") or {}

    def label(r):
        return f"team{r}={m[r]}" + (f" ({names[r]})" if names.get(r) else "")

    lines.append(("info", f"match {match_id}: {label(1)}, {label(2)}"))
    if s["overlap"]:
        lines.append(("warning", f"SteamID(s) in BOTH rosters: {', '.join(s['overlap'])}"))
    for colour in ("red", "blue"):
        t = s["teams"][colour]
        lines.append(("info" if t["verdict"] == "OK" else "warning",
                      f"{colour.upper()}: {t['verdict']} (expects team{t['expected_roster']} roster, {t['ok']} correct)"))
        for name, sid in t["not_in_roster"]:
            lines.append(("warning", f"{name} ({sid}) is on {colour} but not in either roster"))
        for name, sid, expected, actual in t["wrong_team"]:
            lines.append(("warning", f"{name} ({sid}) is on the wrong team: expected {expected}, actual {actual}"))
        if t["mixed"]:
            parts = [f"team{r}: " + ", ".join(f"{n} ({sid})" for n, sid in t["from"][r]) for r in (1, 2)]
            lines.append(("warning", f"{colour} has mixed rosters - " + " | ".join(parts)))
    for name, sid, primary in s.get("linked_ok", []):
        lines.append(("info", f"{name} ({sid}) is not in the roster but passes via linked account of rostered {primary}"))
    for name, sid, r in s["spectating"]:
        lines.append(("info", f"{name} ({sid}) is in the team{r} roster but spectating"))
    for sid, r in s["missing"]:
        lines.append(("warning", f"{sid} (team{r} roster) is not on the server"))
    for name, reason in s["skipped"]:
        lines.append(("info", f"skipped {name}: {reason}"))
    lines.append(("info", "RESULT: " + ("all OK" if s["ok"] else "MISMATCH") +
                  f" | wrong-team={s['wrong_total']} missing={len(s['missing'])} spectating={len(s['spectating'])}"))
    return lines


def team_name_updates(s):
    """Decide the cg_redTeamName / cg_blueTeamName updates for a summary. Pure; touches no cvars.

    :returns: {cvar: name}, only for colours that have a non-empty name.
    """
    names = s.get("team_names") or {}
    return {TEAM_CVARS[c]: names[c] for c in ("red", "blue") if names.get(c)}


def plan_moves(s):
    """Which live SteamIDs must change colour. Pure.

    Only players listed in a team's "wrong_team" are candidates, so spectators, unrostered
    players and SteamIDs in both rosters are never moved. Linked alts count as their rostered
    primary (compare_rosters already put them in wrong_team when misplaced).

    :returns: {"to_blue": [sid on red that belongs on blue], "to_red": [sid on blue for red]}
    """
    return {"to_blue": [sid for _n, sid, _exp, _act in s["teams"]["red"]["wrong_team"]],
            "to_red": [sid for _n, sid, _exp, _act in s["teams"]["blue"]["wrong_team"]]}


# ============================================================================================
#                                         the plugin
# ============================================================================================

class quakepub(iouonegirlPlugin):
    database = ql_database.Redis

    def __init__(self):
        super().__init__(self.__class__.__name__, VERSION)

        self.unload_essentials()

        self.add_hook("player_connect", self.handle_player_connect)
        self.add_hook("player_disconnect", self.handle_player_disconnect)
        self.add_hook("vote_called", self.handle_vote_called)
        self.add_hook("command", self.handle_command, priority=PRI_LOW)
        self.add_command("id", self.cmd_id, 1, usage="[part_of_name] ...")
        self.add_command("players", self.cmd_players, 1)
        self.add_command(("disconnects", "dcs"), self.cmd_disconnects, 1)
        self.add_command(("commands", "cmds"), self.cmd_commands, 2)
        self.add_command("shuffle", self.cmd_shuffle, 1)
        self.add_command(("pause", "timeout"), self.cmd_pause, 1)
        self.add_command(("unpause", "timein"), self.cmd_unpause, 1)
        self.add_command("slap", self.cmd_slap, 2, usage="<id> [damage]")
        self.add_command("slay", self.cmd_slay, 2, usage="<id>")
        self.add_command("sounds", self.cmd_enable_sounds, usage="<0/1>")
        self.add_command("sound", self.cmd_sound, 1, usage="<path>")
        self.add_command("music", self.cmd_music, 1, usage="<path>")
        self.add_command("stopsound", self.cmd_stopsound, 1)
        self.add_command("stopmusic", self.cmd_stopmusic, 1)
        self.add_command("kick", self.cmd_kick, 2, usage="<id>")
        self.add_command(("kickban", "tempban"), self.cmd_kickban, 2, usage="<id>")
        self.add_command("yes", self.cmd_yes, 2)
        self.add_command("no", self.cmd_no, 2)
        self.add_command("random", self.cmd_random, 1, usage="<limit>")
        self.add_command(COIN_COMMANDS, self.cmd_cointoss, 1)
        self.add_command("switch", self.cmd_switch, 1, usage="<id> <id>")
        self.add_command("red", self.cmd_red, 1, usage="<id>")
        self.add_command("blue", self.cmd_blue, 1, usage="<id>")
        self.add_command(("spectate", "spec", "spectator"), self.cmd_spectate, 1, usage="<id>")
        self.add_command("free", self.cmd_free, 1, usage="<id>")
        self.add_command("addmod", self.cmd_addmod, 5, usage="<id>")
        self.add_command("addadmin", self.cmd_addadmin, 5, usage="<id>")
        self.add_command("demote", self.cmd_demote, 5, usage="<id>")
        self.add_command("mute", self.cmd_mute, 1, usage="<id>")
        self.add_command("unmute", self.cmd_unmute, 1, usage="<id>")
        self.add_command("lock", self.cmd_lock, 1, usage="[team]")
        self.add_command("unlock", self.cmd_unlock, 1, usage="[team]")
        self.add_command("allready", self.cmd_allready, 2)
        self.add_command("abort", self.cmd_abort, 2)
        # From mymaps: map-pool-aware !map. HIGHEST so it wins over any other !map handler, and
        # it returns STOP_ALL after handling. Permission 2 matches essentials' !map.
        self.add_command(("map", "changemap"), self.cmd_map, permission=2,
                         priority=HIGHEST, usage="<mapname> [factory]")
        self.add_command(("help", "about", "version"), self.cmd_help)
        self.add_command("db", self.cmd_db, 5, usage="<key> [value]")
        self.add_command("seen", self.cmd_seen, usage="<steam_id>")
        self.add_command("time", self.cmd_time, usage="[timezone_offset]")
        self.add_command(("teamsize", "ts"), self.cmd_teamsize, 2, usage="<size>")
        self.add_command("rcon", self.cmd_rcon, 5)
        self.add_command(("mappool", "maps", "maplist"), self.cmd_mappool, client_cmd_perm=0)
        # From mverify: permission 2 because every call makes an outbound HTTP request and the
        # <match_id> form moves players.
        self.add_command(("mverify", "mv"), self.cmd_mverify, permission=2, usage="[<match_id>]")

        # Cvars (myessentials).
        self.set_cvar_once("qlx_votepass", "1")
        self.set_cvar_limit_once("qlx_votepassThreshold", "0.33", "0", "1")
        self.set_cvar_once("qlx_teamsizeMinimum", "1")
        self.set_cvar_once("qlx_teamsizeMaximum", "8")
        self.set_cvar_once("qlx_enforceMappool", "0")
        # Cvars (mymaps). Toggles and the default factory are read live.
        self.set_cvar_once("qlx_mymaps_enable", "1")
        self.set_cvar_once("qlx_mymaps_vote_enable", "1")
        self.set_cvar_once("qlx_defaultFactory", "")
        # Cvars (mverify). Read live on every command, so changing one needs no reload.
        self.set_cvar_once("qlx_mverify_enable", "1")
        self.set_cvar_once("qlx_mverify_apiUrl", "")
        self.set_cvar_once("qlx_mverify_timeout", "5")
        # Shared with !cointoss (and any other plugin): the home (red, team1) and away (blue,
        # team2) names of the last match fetched by !mverify. "" = unknown / no name.
        # qlx_fragdexUrl / qlx_fragdexKey are deliberately NOT set here: fragdex.py owns them.
        self.set_cvar_once("qlx_mverify_redTeamName", "")
        self.set_cvar_once("qlx_mverify_blueTeamName", "")

        # Vote counter. We use this to avoid automatically passing votes we shouldn't.
        self.vote_count = itertools.count()
        self.last_vote = 0

        # A short history of recently executed commands.
        self.recent_cmds = deque(maxlen=11)
        # A short history of recently disconnected players.
        self.recent_dcs = deque(maxlen=10)

        # Map voting stuff (qlx_enforceMappool). fs_homepath takes precedence.
        self.mappool = self.load_mappool()

        # mymaps: in-memory map pool cache for !map / vote factory resolution, invalidated by
        # path or stat changes, and the reissued-vote recursion guard.
        self._cached_pool_path = None
        self._cached_pool_stamp = None
        self._cached_pool_data = None
        self._cached_pool_factories = None  # map -> every factory the pool lists, for !map enforcement
        self._reissuing_vote = False

        # mverify: last published team names, Fragdex linked-account cache and warnings.
        self.red_team_name = ""
        self.blue_team_name = ""
        self._fdx_cache = {}      # steam_id -> (expires_at, [linked steam_ids]); worker threads only
        self._fdx_warned = set()  # one-time configuration warnings already logged

    def version_message(self):
        """The !v_quakepub line: quakepub's own author and version, never the superclass's."""
        return "^7Currently using {}^7's ^6{}^7 plugin version ^6{}^7.".format(AUTHOR, self.__class__.__name__, VERSION)

    def iouonegirlplugin_check_version(self, player=None, channel=None):
        """Replaces iouonegirlPlugin's version check, which !v_quakepub, !versions and the
        admin-connect hook call. The inherited one looked quakepub up in iouonegirl's GitHub repo
        (always a 404, plus a needless network request), then credited iouonegirl. This one makes
        no request and credits the actual author. It has no auto-update path: quakepub is not
        published there."""
        if channel:
            channel.reply(self.version_message())
        elif player:
            player.tell(self.version_message())

    @ql.delay(3)
    def unload_essentials(self):
        # Unload every plugin quakepub replaces; one that is not loaded raises, which is fine.
        for name in REPLACED_PLUGINS:
            try:
                ql.unload_plugin(name)
            except Exception:
                pass

    # ---- runtime compatibility -------------------------------------------------------------

    def _cvar(self, name, return_type=str, default=None):
        """get_cvar with a default on both runtimes: classic minqlx's get_cvar takes no default
        and raises converting an unset cvar to int/float/bool."""
        try:
            value = self.get_cvar(name, return_type)
        except (TypeError, ValueError):
            return default
        return default if value is None else value

    def _game_action(self, name, *args):
        """Run a game action that minqlxtended keeps on Game and classic minqlx (partly) keeps on
        Plugin: shuffle, pause, unpause, slap, slay, switch, lock, unlock, allready, abort."""
        game = self.game
        action = getattr(game, name, None) if game is not None else None
        if not callable(action):
            action = getattr(self, name, None)
        if not callable(action):
            raise AttributeError("no {} action on this runtime ({})".format(name, RUNTIME))
        return action(*args)

    def _force_vote(self, pass_it):
        force = getattr(self, "force_vote", None) or ql.force_vote
        return force(pass_it)

    def find_by_name_or_id(self, player, target):
        # legacy: a bare integer is a client ID and resolves before any name matching,
        # like stock essentials. The iouonegirl resolver merges the ID hit into the
        # name-substring matches and then bails out as "ambiguous", so "!switch 1 3"
        # listed alternatives (e.g. "Kr3m" also contains "3") instead of acting.
        if target.isdigit() and 0 <= int(target) < 64:
            try:
                return self.player(int(target))
            except ql.NonexistentPlayerError:
                # Empty slot: fall back to the superclass' name/substring behavior.
                matches = []
                for p in self.find_player(target):
                    if p not in matches:
                        matches.append(p)
                if not matches:
                    player.tell("Sorry, but no players matched your tokens: {}.".format(target))
                    return None
                if len(matches) > 1:
                    player.tell("A total of ^6{}^7 players matched for {}:".format(len(matches), target))
                    out = ""
                    for p in matches:
                        out += "  {}^6:^7 {}\n".format(p.id, p.name)
                    player.tell(out[:-1])
                    return None
                return matches.pop()

        # Names, partial names and the id:X syntax keep the superclass behavior,
        # including the "A total of N players matched" disambiguation.
        try:
            return super().find_by_name_or_id(player, target)
        except ql.NonexistentPlayerError:
            # COMPAT: minqlxtended's Plugin.player() raises NonexistentPlayerError for
            # an empty client slot, but the superclass only expects ValueError there.
            player.tell("Sorry, but no players matched your tokens: {}.".format(target))
            return None

    # ---- hooks -----------------------------------------------------------------------------

    def handle_player_connect(self, player, is_bot):
        self.update_player(player)

    def handle_player_disconnect(self, player, reason):
        self.recent_dcs.appendleft((player, time.time()))
        self.update_seen_player(player)

    def handle_vote_called(self, caller, vote, args):
        # 1) myessentials rules: team size limits and the enforced map pool.
        if self._enforce_vote_rules(caller, vote, args) == STOP_ALL:
            return STOP_ALL
        # 2) mymaps: reissue a factory-less map vote with the resolved factory. The original
        #    attempt is then blocked; the reissued (or replayed) vote came through this hook on
        #    its own and armed auto-pass there, so it is not armed again for the blocked one.
        if self._rewrite_map_vote(caller, vote, args) == STOP_ALL:
            return STOP_ALL
        # 3) myessentials automatic vote passing.
        self._arm_votepass()

    def _enforce_vote_rules(self, caller, vote, args):
        # Enforce teamsizes.
        if vote.lower() == "teamsize":
            try:
                args = int(args)
            except ValueError:
                return

            if args > self.get_cvar("qlx_teamsizeMaximum", int):
                if caller:
                    caller.tell("The team size is larger than what the server allows.")
                return STOP_ALL
            elif args < self.get_cvar("qlx_teamsizeMinimum", int):
                if caller:
                    caller.tell("The team size is smaller than what the server allows.")
                return STOP_ALL

        # Enforce map pool.
        if vote.lower() == "map" and self.mappool and self.get_cvar("qlx_enforceMappool", bool):
            split_args = args.split()
            if len(split_args) == 0:
                if caller:
                    caller.tell("Available maps and factories:")
                    self.tell_mappool(caller, indent=2)
                return STOP_ALL

            map_name = split_args[0].lower()
            # Validate explicit factories only; the map-vote rewrite or native QL resolves
            # omitted ones (and the rewritten vote comes back through here with a factory).
            factory = split_args[1] if len(split_args) > 1 else None
            if map_name in self.mappool:
                if factory and factory not in self.mappool[map_name]:
                    if caller:
                        caller.tell("This factory is not allowed on that map. Use {}mappool to see available options."
                                    .format(self.get_cvar("qlx_commandPrefix")))
                    return STOP_ALL
            else:
                if caller:
                    caller.tell("This map is not allowed. Use {}mappool to see available options."
                                .format(self.get_cvar("qlx_commandPrefix")))
                return STOP_ALL

    def _arm_votepass(self):
        if self.get_cvar("qlx_votepass", bool):
            self.last_vote = next(self.vote_count)
            self.force(self.get_cvar("qlx_votepassThreshold", float), self.last_vote)

    def handle_command(self, caller, command, args):
        self.recent_cmds.appendleft((caller, command, args))

    # ---- myessentials commands -------------------------------------------------------------

    def cmd_id(self, player, msg, channel):
        """What you'll usually call before a lot of the other commands.
        You give it parts of people's names and it replies with a list
        of players that matched it. It ignores colors.

        Ex.: ``!id min cool`` would list all players with those two
        tokens in their name. "Mino", "COOLLER" and "^5I A^2M MI^6NO"
        would all be possible candidates.

        You can always do /players in the console, but this can save you
        some time if you're only looking for a player or two, especially
        since it can be done from chat too.

        """
        def list_alternatives(players, indent=2):
            out = ""
            for p in players:
                out += " " * indent
                out += "{}^6:^7 {}\n".format(p.id, p.name)
            player.tell(out[:-1])

        player_list = self.players()
        if not player_list:
            player.tell("There are no players connected at the moment.")
        elif len(msg) == 1:
            player.tell("All connected players:")
            list_alternatives(player_list)
        else:
            players = []
            for name in msg[1:]:
                for p in self.find_player(name):
                    if p not in players:
                        players.append(p)
            if players:
                player.tell("A total of ^6{}^7 players matched:".format(len(players)))
                list_alternatives(players)
            else:
                player.tell("Sorry, but no players matched your tokens.")

        # We reply directly to the player, so no need to let the event pass.
        return STOP_ALL

    def cmd_players(self, player, msg, channel):
        """A command that mimics the output of the "players" console command."""
        players = self.players()
        if not len(players):
            player.tell("There are no players connected at the moment.")
            return STOP_ALL

        res = "{:^} | {:^17} | {:^15} | {:^}\n".format("ID", "SteamID64", "IP Address", "Name")
        for p in players:
            res += "{:2} | {:17} | {:15} | {}\n".format(p.id, p.steam_id, p.ip, p)

        player.tell(res)
        return STOP_ALL

    def cmd_disconnects(self, player, msg, channel):
        if len(self.recent_dcs) == 0:
            player.tell("No players have disconnected yet.")
        else:
            player.tell("The most recent ^6{}^7 player disconnects:".format(len(self.recent_dcs)))
            for x in self.recent_dcs:
                p, t = x
                player.tell("  {} ({}): ^6{}^7 seconds ago".format(p.name, p.steam_id, round(time.time() - t)))

        return STOP_ALL

    def cmd_commands(self, player, msg, channel):
        if len(self.recent_cmds) == 1:
            player.tell("No commands have been recorded yet.")
        else:
            player.tell("The most recent ^6{}^7 commands executed:".format(len(self.recent_cmds) - 1))
            for cmd in list(self.recent_cmds)[1:]:
                player.tell("  {} executed: {}".format(cmd[0].name, cmd[2]))

        return STOP_ALL

    # COMPAT: minqlxtended removed the Plugin.shuffle/pause/unpause/slap/slay/switch/
    # lock/unlock/allready/abort convenience wrappers that classic minqlx had; they now
    # live on Game. _game_action uses Game when it has the action and falls back to the
    # classic Plugin wrapper, so the same code runs on both runtimes.
    def cmd_shuffle(self, player, msg, channel):
        """Forces a shuffle instantly."""
        self._game_action("shuffle")

    def cmd_pause(self, player, msg, channel):
        """Pauses the game."""
        self._game_action("pause")

    def cmd_unpause(self, player, msg, channel):
        """Unpauses the game."""
        self._game_action("unpause")

    def cmd_slap(self, player, msg, channel):
        """Slaps a player with optional damage."""
        if len(msg) < 2:
            return USAGE

        target_player = self.find_by_name_or_id(player, msg[1])
        if not target_player:
            return STOP_EVENT

        if len(msg) > 2:
            try:
                dmg = int(msg[2])
            except ValueError:
                player.tell("Invalid damage value.")
                return STOP_EVENT
        else:
            dmg = 0

        self._game_action("slap", target_player, dmg)
        return STOP_EVENT

    def cmd_slay(self, player, msg, channel):
        """Kills a player instantly."""
        if len(msg) < 2:
            return USAGE

        target_player = self.find_by_name_or_id(player, msg[1])
        if not target_player:
            return STOP_EVENT

        self._game_action("slay", target_player)
        return STOP_ALL

    def cmd_enable_sounds(self, player, msg, channel):
        flag = self.db.get_flag(player, "essentials:sounds_enabled", default=True)
        self.db.set_flag(player, "essentials:sounds_enabled", not flag)

        if flag:
            player.tell("Sounds have been disabled. Use ^6{}sounds^7 to enable them again."
                        .format(self.get_cvar("qlx_commandPrefix")))
        else:
            player.tell("Sounds have been enabled. Use ^6{}sounds^7 to disable them again."
                        .format(self.get_cvar("qlx_commandPrefix")))

        return STOP_ALL

    def cmd_sound(self, player, msg, channel):
        """Plays a sound for the those who have it enabled."""
        if len(msg) < 2:
            return USAGE

        if not self.db.get_flag(player, "essentials:sounds_enabled", default=True):
            player.tell("Sounds are disabled. Use ^6{}sounds^7 to enable them again."
                        .format(self.get_cvar("qlx_commandPrefix")))
            return STOP_ALL

        # Play locally to validate.
        if not self.play_sound(msg[1], player):
            player.tell("Invalid sound.")
            return STOP_ALL

        # Play to all other players who haven't disabled sound
        players = self.players()
        players.remove(player)
        for p in players:
            if self.db.get_flag(p, "essentials:sounds_enabled", default=True):
                self.play_sound(msg[1], p)

        return STOP_ALL

    def cmd_music(self, player, msg, channel):
        """Plays music, but only for those with music volume on and the sounds flag on."""
        if len(msg) < 2:
            return USAGE

        if not self.db.get_flag(player, "essentials:sounds_enabled", default=True):
            player.tell("Sounds are disabled. Use ^6{}sounds^7 to enable them again."
                        .format(self.get_cvar("qlx_commandPrefix")))
            return STOP_ALL

        # Play locally to validate.
        if not self.play_music(msg[1], player):
            player.tell("Invalid sound.")
            return STOP_ALL

        # Play to all other players who haven't disabled sounds.
        players = self.players()
        players.remove(player)
        for p in players:
            if self.db.get_flag(p, "essentials:sounds_enabled", default=True):
                self.play_music(msg[1], p)

        return STOP_ALL

    def cmd_stopsound(self, player, msg, channel):
        """Stops all sounds playing. Useful if someone plays one of those really long ones."""
        if not self.db.get_flag(player, "essentials:sounds_enabled", default=True):
            player.tell("Sounds are disabled. Use ^6{}sounds^7 to enable them again."
                        .format(self.get_cvar("qlx_commandPrefix")))
            return STOP_ALL

        self.stop_sound()

    def cmd_stopmusic(self, player, msg, channel):
        """Stops any music playing."""
        if not self.db.get_flag(player, "essentials:sounds_enabled", default=True):
            player.tell("Sounds are disabled. Use ^6{}sounds^7 to enable them again."
                        .format(self.get_cvar("qlx_commandPrefix")))
            return STOP_ALL

        self.stop_music()

    def cmd_kick(self, player, msg, channel):
        """Kicks a player. A reason can also be provided."""
        if len(msg) < 2:
            return USAGE

        target_player = self.find_by_name_or_id(player, msg[1])
        if not target_player:
            return STOP_EVENT

        if len(msg) > 2:
            self.after_command(lambda: target_player.kick(" ".join(msg[2:])))
        else:
            self.after_command(lambda: target_player.kick())

    def cmd_kickban(self, player, msg, channel):
        """Kicks a player and prevent the player from joining for the remainder of the map."""
        if len(msg) < 2:
            return USAGE

        target_player = self.find_by_name_or_id(player, msg[1])
        if not target_player:
            return STOP_EVENT

        self.after_command(lambda: target_player.tempban())

    def cmd_yes(self, player, msg, channel):
        """Passes the current vote."""
        if self.is_vote_active():
            self._force_vote(True)
        else:
            channel.reply("There is no active vote!")

    def cmd_no(self, player, msg, channel):
        """Vetoes the current vote."""
        if self.is_vote_active():
            self._force_vote(False)
        else:
            channel.reply("There is no active vote!")

    def cmd_random(self, player, msg, channel):
        """Presents a random number in chat."""
        if len(msg) < 2:
            return USAGE

        try:
            n = randint(1, int(msg[1]))
        except ValueError:
            player.tell("Invalid upper limit. Use a positive integer.")
            return STOP_ALL

        channel.reply("^3Random number is: ^5{}".format(n))

    def _home_team_name(self):
        """The home (red, team1) team's display name, chat-safe.

        Source order: the shared cvar qlx_mverify_redTeamName (written by !mverify), then this
        plugin's red_team_name, then a still-loaded legacy mverify plugin's red_team_name, then
        DEFAULT_HOME_TEAM ("Red Team") before any !mv.
        """
        name = (self._cvar("qlx_mverify_redTeamName", str, "") or "").strip()
        if not name:
            name = (getattr(self, "red_team_name", "") or "").strip()
        if not name:
            try:
                plugin = (getattr(self, "plugins", None) or {}).get("mverify")
            except Exception:  # noqa: BLE001 - plugin registry unavailable: use the default
                plugin = None
            name = (getattr(plugin, "red_team_name", "") or "").strip()
        return _text(name or DEFAULT_HOME_TEAM)

    def _coin_command(self, msg):
        """The coin command the caller typed ("!cointoss" or "!coinflip"), for usage hints."""
        prefix = self._cvar("qlx_commandPrefix", str, "!") or "!"
        typed = (msg[0] if msg else "").strip().lower()
        if typed.startswith(prefix):
            typed = typed[len(prefix):]
        name = typed if typed in COIN_COMMANDS else COIN_COMMANDS[0]
        return _text(prefix + name)

    def cmd_cointoss(self, player, msg, channel):
        """Home-team coin toss (!cointoss or !coinflip). Only a player on red (the home team,
        team1 in !mverify) may flip, and they must call it: !cointoss heads|tails. The result
        says whether the call won."""
        home = self._home_team_name()
        team = str(player.team)
        if team == "blue":
            channel.reply(f"^3Only the home team (^7{home}^3) can flip the coin.")
            return
        if team != "red":
            channel.reply(f"^3Someone on ^7{home}^3 must flip the coin.")
            return

        call = msg[1].lower() if len(msg) > 1 else ""
        if call not in COIN_CALLS:
            cmd = self._coin_command(msg)
            channel.reply(f"^7{home}^3: call it first - ^5{cmd} heads ^3or ^5{cmd} tails^3.")
            return

        result = "heads" if randint(0, 1) else "tails"
        outcome = "^2won^7" if result == call else "^1lost^7"
        # Two short replies: one long line was wrapped by the chat output, and the HUD drew the
        # injected newline as a missing-glyph box right before "the call.".
        channel.reply(f"^7{_text(player.name)}^3 called ^5{call.upper()}^3 for ^7{home}^3. "
                      f"The coin is: ^5{result.upper()}^3.")
        channel.reply(f"^7{home} {outcome} ^3the call.")

    def cmd_switch(self, player, msg, channel):
        """Switches the teams of the two players."""
        if len(msg) < 3:
            return USAGE

        player1 = self.find_by_name_or_id(player, msg[1])
        if not player1:
            return STOP_EVENT

        player2 = self.find_by_name_or_id(player, msg[2])
        if not player2:
            return STOP_EVENT

        # COMPAT: Game.switch (minqlxtended) / Plugin.switch (minqlx) raise ValueError
        # (e.g. both players on the same team), so reply instead of letting the dispatcher
        # swallow it silently.
        try:
            self._game_action("switch", player1, player2)
        except ValueError as e:
            channel.reply("^1{}".format(e))
            return STOP_EVENT

    def cmd_red(self, player, msg, channel):
        """Moves a player to the red team."""
        if len(msg) < 2:
            return USAGE

        target_player = self.find_by_name_or_id(player, msg[1])
        if not target_player:
            return STOP_EVENT

        target_player.put("red")

    def cmd_blue(self, player, msg, channel):
        """Moves a player to the blue team."""
        if len(msg) < 2:
            return USAGE

        target_player = self.find_by_name_or_id(player, msg[1])
        if not target_player:
            return STOP_EVENT

        target_player.put("blue")

    def cmd_spectate(self, player, msg, channel):
        """Moves a player to the spectator team."""
        if len(msg) < 2:
            return USAGE

        target_player = self.find_by_name_or_id(player, msg[1])
        if not target_player:
            return STOP_EVENT

        target_player.put("spectator")

    def cmd_free(self, player, msg, channel):
        """Moves a player to the free team."""
        if len(msg) < 2:
            return USAGE

        target_player = self.find_by_name_or_id(player, msg[1])
        if not target_player:
            return STOP_EVENT

        target_player.put("free")

    def cmd_addmod(self, player, msg, channel):
        """Give a player mod status."""
        if len(msg) < 2:
            return USAGE

        target_player = self.find_by_name_or_id(player, msg[1])
        if not target_player:
            return STOP_EVENT

        target_player.addmod()

    def cmd_addadmin(self, player, msg, channel):
        """Give a player admin status."""
        if len(msg) < 2:
            return USAGE

        target_player = self.find_by_name_or_id(player, msg[1])
        if not target_player:
            return STOP_EVENT

        target_player.addadmin()

    def cmd_demote(self, player, msg, channel):
        """Remove admin status from someone."""
        if len(msg) < 2:
            return USAGE

        target_player = self.find_by_name_or_id(player, msg[1])
        if not target_player:
            return STOP_EVENT

        target_player.demote()

    def cmd_mute(self, player, msg, channel):
        """Mute a player."""
        if len(msg) < 2:
            return USAGE

        target_player = self.find_by_name_or_id(player, msg[1])
        if not target_player:
            return STOP_EVENT

        if target_player == player:
            channel.reply("I refuse.")
        else:
            self.after_command(lambda: target_player.mute())

    def cmd_unmute(self, player, msg, channel):
        """Unmute a player."""
        if len(msg) < 2:
            return USAGE

        target_player = self.find_by_name_or_id(player, msg[1])
        if not target_player:
            return STOP_EVENT

        target_player.unmute()

    def cmd_lock(self, player, msg, channel):
        """Lock a team."""
        if len(msg) > 1:
            if msg[1][0].lower() == "s":
                self.after_command(lambda: self._game_action("lock", "spectator"))
            elif msg[1][0].lower() == "r":
                self.after_command(lambda: self._game_action("lock", "red"))
            elif msg[1][0].lower() == "b":
                self.after_command(lambda: self._game_action("lock", "blue"))
            else:
                player.tell("Invalid team.")
                return STOP_ALL
        else:
            self.after_command(lambda: self._game_action("lock"))

    def cmd_unlock(self, player, msg, channel):
        """Unlock a team."""
        if len(msg) > 1:
            if msg[1][0].lower() == "s":
                self.after_command(lambda: self._game_action("unlock", "spectator"))
            elif msg[1][0].lower() == "r":
                self.after_command(lambda: self._game_action("unlock", "red"))
            elif msg[1][0].lower() == "b":
                self.after_command(lambda: self._game_action("unlock", "blue"))
            else:
                player.tell("Invalid team.")
                return STOP_ALL
        else:
            self.after_command(lambda: self._game_action("unlock"))

    def cmd_allready(self, player, msg, channel):
        """Forces all players to ready up."""
        if self.game.state == "warmup":
            self._game_action("allready")
        else:
            channel.reply("But the game's already in progress, you silly goose!")

    def cmd_abort(self, player, msg, channel):
        """Forces a game in progress to go back to warmup."""
        if self.game.state != "warmup":
            self._game_action("abort")
        else:
            channel.reply("But the game isn't even on, you doofus!")

    def cmd_help(self, player, msg, channel):
        player.tell("minqlx: ^6{}^7 - Plugins: ^6{}".format(
            getattr(ql, "__version__", "unknown"), getattr(ql, "__plugins_version__", "unknown")))
        player.tell("See ^6github.com/MinoMino/minqlx^7 for more info about the mod and its commands.")
        return STOP_ALL

    def cmd_db(self, player, msg, channel):
        """Prints the value of a key in the database."""
        if len(msg) < 2:
            return USAGE

        try:
            if msg[1] not in self.db:
                channel.reply("The key is not present in the database.")
            else:
                t = self.db.type(msg[1])
                if t == "string":
                    out = self.db[msg[1]]
                elif t == "list":
                    out = str(self.db.lrange(msg[1], 0, -1))
                elif t == "set":
                    out = str(self.db.smembers(msg[1]))
                elif t == "zset":
                    out = str(self.db.zrange(msg[1], 0, -1, withscores=True))
                else:
                    out = str(self.db.hgetall(msg[1]))

                channel.reply(out)
        except Exception as e:
            channel.reply("^1{}^7: {}".format(e.__class__.__name__, e))
            raise

    def cmd_seen(self, player, msg, channel):
        """Responds with the last time a player was seen on the server."""
        if len(msg) < 2:
            return USAGE

        try:
            steam_id = int(msg[1])
            if steam_id < 64:
                channel.reply("Invalid SteamID64.")
                return
        except ValueError:
            channel.reply("Unintelligible SteamID64.")
            return

        p = self.player(steam_id)
        if p:
            channel.reply("That would be {}^7, who is currently on this very server!".format(p))
            return

        key = "minqlx:players:{}:last_seen".format(steam_id)
        name = "that player" if steam_id != ql.owner() else "my ^6master^7"
        if key in self.db:
            then = datetime.datetime.strptime(self.db[key], DATETIME_FORMAT)
            td = datetime.datetime.now() - then
            r = re.match(r'((?P<d>.*) days*, )?(?P<h>..?):(?P<m>..?):.+', str(td))
            if r.group("d"):
                channel.reply("^7I saw {} ^6{}^7 day(s), ^6{}^7 hour(s) and ^6{}^7 minute(s) ago."
                              .format(name, r.group("d"), r.group("h"), r.group("m")))
            else:
                channel.reply("^7I saw {} ^6{}^7 hour(s) and ^6{}^7 minute(s) ago."
                              .format(name, r.group("h"), r.group("m")))
        else:
            channel.reply("^7I have never seen {} before.".format(name))

    def cmd_time(self, player, msg, channel):
        """Responds with the current time."""
        tz_offset = time.timezone if (time.localtime().tm_isdst == 0) else time.altzone
        tz_offset = tz_offset // 60 // 60 * -1
        tz = datetime.timezone(offset=datetime.timedelta(hours=tz_offset))
        now = datetime.datetime.now(tz)

        if len(msg) > 1:
            try:
                tz_offset = int(msg[1])
                tz = datetime.timezone(offset=datetime.timedelta(hours=tz_offset))
                now = datetime.datetime.now(tz)
            except ValueError:
                self.after_command(lambda: channel.reply("Unintelligible time zone offset."))
                return

        if tz_offset > 0:
            self.after_command(lambda: channel.reply("The current time is: ^6{} UTC+{}"
                                                     .format(now.strftime(TIME_FORMAT), tz_offset)))
        elif tz_offset < 0:
            self.after_command(lambda: channel.reply("The current time is: ^6{} UTC{}"
                                                     .format(now.strftime(TIME_FORMAT), tz_offset)))
        else:
            self.after_command(lambda: channel.reply("The current time is: ^6{} UTC"
                                                     .format(now.strftime(TIME_FORMAT))))

    def cmd_teamsize(self, player, msg, channel):
        """Calls a teamsize vote and passes it immediately."""
        if len(msg) < 2:
            return USAGE

        try:
            n = int(msg[1])
        except ValueError:
            channel.reply("^7Unintelligible size.")
            return

        self.game.teamsize = n
        self.msg("The teamsize has been set to ^6{}^7 by {}.".format(n, player))
        return STOP_ALL

    def cmd_rcon(self, player, msg, channel):
        """Sends an rcon command to the server."""
        if len(msg) < 2:
            return USAGE

        with ql.redirect_print(channel):
            ql.console_command(" ".join(msg[1:]))

    def cmd_mappool(self, player, msg, channel):
        if not self.mappool or not self.get_cvar("qlx_enforceMappool", bool):
            player.tell("No map pool is being enforced. You are free to vote any map.")
        else:
            self.tell_mappool(player)

        return STOP_ALL

    # ---- myessentials helpers --------------------------------------------------------------

    def update_player(self, player):
        """Updates the list of recent names and IPs used by the player,
        and adds entries to the player list and IP entries.

        """
        base_key = "minqlx:players:" + str(player.steam_id)
        db = self.db.pipeline()

        # Add to IP set and make IP entry.
        if player.ip:
            db.sadd("minqlx:ips", player.ip)
            db.sadd("minqlx:ips:" + player.ip, player.steam_id)
            db.sadd(base_key + ":ips", player.ip)

        # Make or update player entry.
        if base_key not in self.db:
            db.lpush(base_key, player.name)
            db.sadd("minqlx:players", player.steam_id)
        else:
            names = [self.clean_text(n) for n in self.db.lrange(base_key, 0, -1)]
            if player.clean_name not in names:
                db.lpush(base_key, player.name)
                db.ltrim(base_key, 0, 19)

        db.execute()

    def update_seen_player(self, player):
        key = "minqlx:players:" + str(player.steam_id) + ":last_seen"
        self.db[key] = datetime.datetime.now().strftime(DATETIME_FORMAT)

    @ql.delay(29)
    def force(self, require, vote_id):
        if self.last_vote != vote_id:
            # This is not the vote we should be resolving.
            return

        votes = self.current_vote_count()
        if self.is_vote_active() and votes and votes[0] > votes[1]:
            if require:
                teams = self.teams()
                players = teams["red"] + teams["blue"] + teams["free"]
                if sum(votes) / len(players) < require:
                    return
            ql.force_vote(True)

    def load_mappool(self):
        """The qlx_enforceMappool pool, read once at load: fs_homepath/baseq3/<sv_mappoolfile>,
        else fs_basepath/baseq3/<sv_mappoolfile>. None when unset or not found."""
        pool_file = self._cvar("sv_mappoolfile", str, "")
        if not pool_file:
            return None
        for root_cvar in ("fs_homepath", "fs_basepath"):
            root = self._cvar(root_cvar, str, "")
            if not root:
                continue
            path = os.path.join(root, "baseq3", pool_file)
            if os.path.isfile(path):
                return self.parse_mappool(path)
        return None

    def parse_mappool(self, path):
        """Read and parse the map pool file into a dictionary.

        Structure as follows:
        {'campgrounds': ['ca', 'ffa'], 'overkill': ['ca']}

        """
        mappool = {}
        try:
            with open(path, "r") as f:
                lines = f.readlines()
        except Exception:
            ql.log_exception()
            return None

        for line in lines:
            li = line.lstrip()
            # Ignore commented lines.
            if not li.startswith("#") and "|" in li:
                key, value = line.split('|', 1)
                # Maps are case-insensitive, but not factories.
                key = key.lower()

                if key in mappool:
                    mappool[key].append(value.strip())
                else:
                    mappool[key] = [value.strip()]

        return mappool

    def tell_mappool(self, player, indent=0):
        out = ""
        for m in self.mappool:
            out += ("{0}Map: {1:25} Factories: {2}\n"
                    .format(" " * indent, m, ", ".join(val for val in self.mappool[m])))
        player.tell(out.rstrip("\n"))

    @ql.delay(0.1)
    def after_command(self, func):
        func()

    # ============================================================================================
    #                    mymaps: !map factory resolution and map-vote rewriting
    # ============================================================================================

    def cmd_map(self, player, msg, channel):
        """Changes the map, resolving a missing factory from the map pool (qlx_mymaps_enable)."""
        if len(msg) < 2:
            return USAGE

        map_name = msg[1].strip()
        if not map_name:
            return USAGE

        explicit_factory = msg[2].strip() if len(msg) > 2 and msg[2].strip() else None

        # qlx_enforceMappool: !map obeys the pool exactly like /callvote map does. Checked before
        # the qlx_mymaps_enable toggle, so the pool is enforced in both modes. (Restored from
        # mymaps 5bfd96f; fb9737c dropped it from mymaps and quakepub 1.1.0 inherited that.)
        if self._enforce_mappool_enabled():
            allowed, pool_factory = self._validate_against_mappool(map_name, explicit_factory, channel)
            if not allowed:
                return STOP_ALL
            if not self._feature_enabled():
                return self._load_map(map_name, pool_factory, channel)
            # The pool's own spelling of the factory, or its first factory for this map.
            explicit_factory = pool_factory

        # Toggle branch:
        # - disabled => reimplement stock !map without pool/default-factory lookup
        # - enabled  => apply enhanced map-pool-aware factory resolution
        if not self._feature_enabled():
            return self._default_map_behavior(player, msg, channel)

        resolved_factory = self._resolve_factory(map_name, explicit_factory)
        if resolved_factory is None:
            self.logger.error(
                "Cannot load map '%s': qlx_defaultFactory is empty and the current factory is unavailable.",
                map_name,
            )
            channel.reply(
                "^1Cannot load map '{}': no factory is available. "
                "Specify a factory explicitly or set qlx_defaultFactory.".format(_text(map_name))
            )
            return STOP_ALL

        return self._load_map(map_name, resolved_factory, channel)

    def _validate_against_mappool(self, map_name, explicit_factory, channel):
        """Check !map <map> [factory] against the live map pool (qlx_enforceMappool on).

        Returns (True, pool_factory) when allowed: the pool's spelling of the explicit factory
        (matched case-insensitively), or the map's first pool factory when none was given.
        Returns (False, None) after telling the channel why when blocked. A missing or unreadable
        pool blocks !map, since nothing can be verified.
        """
        pool = self._parse_map_pool()
        allowed_by_map = self._cached_pool_factories if pool is not None else None
        if not allowed_by_map:
            self.logger.warning(
                "qlx_enforceMappool is enabled, but map pool could not be loaded; blocking !map %s.",
                map_name,
            )
            channel.reply("^1Cannot change map: qlx_enforceMappool is enabled, but the map pool is unavailable.")
            return False, None

        allowed_factories = allowed_by_map.get(map_name.lower())
        if not allowed_factories:
            self.logger.info("!map %s blocked: not in the map pool (qlx_enforceMappool).", map_name)
            channel.reply(
                "^1Map '^7{}^1' is not in the map pool (qlx_enforceMappool is enabled). "
                "Use ^7{}mappool^1 to see available options.".format(
                    _text(map_name), _text(self._read_cvar("qlx_commandPrefix", "!") or "!"))
            )
            return False, None

        if explicit_factory:
            for factory in allowed_factories:
                if factory.lower() == explicit_factory.lower():
                    return True, factory
            self.logger.info("!map %s %s blocked: factory not in the map pool (qlx_enforceMappool).",
                             map_name, explicit_factory)
            channel.reply(
                "^1Factory '^7{}^1' is not allowed for '^7{}^1'. Allowed: ^7{}^1.".format(
                    _text(explicit_factory), _text(map_name), _text(", ".join(allowed_factories))
                )
            )
            return False, None

        # No factory specified: use the first pool factory for this map.
        return True, allowed_factories[0]

    def _rewrite_map_vote(self, caller, vote, args):
        """mymaps' vote_called logic. Returns STOP_ALL when the original vote was replaced by a
        reissued (or replayed) one, None when the vote is left alone."""
        # Diagnostic 1: raw hook inputs, before every early return.
        self.logger.info(
            f"vote_called ENTER: vote={vote!r} args={args!r} caller={caller.name if caller else 'server'}"
        )
        # Reissued commands must not recurse into resolution.
        if self._reissuing_vote:
            self.logger.info("vote_called SKIP: reissued command; recursion guard active.")
            return
        if not self._vote_feature_enabled():
            self.logger.info("vote_called SKIP: qlx_mymaps_vote_enable is disabled.")
            return
        if caller is None:
            self.logger.warning("Map vote resolution requires a player caller; leaving vote unchanged.")
            return

        vote_name = vote.strip()
        parts = args.split()
        if vote_name.lower() == "map":
            # Native args omit "map"; tolerate a redundant keyword from other callers.
            if parts and parts[0].lower() == "map":
                parts = parts[1:]
        elif not parts and self._is_map_vote_shorthand(vote_name):
            parts = [vote_name]
        else:
            self.logger.info("vote_called SKIP: not a recognized map vote.")
            return
        if len(parts) not in (1, 2):
            self.logger.warning("Map vote has unexpected arguments %r; leaving it unchanged.", args)
            return
        map_name = parts[0]
        explicit_factory = parts[1] if len(parts) == 2 else None
        self.logger.info("Map vote parsed: map=%r explicit_factory=%r.", map_name, explicit_factory)
        # Reuse !map's priority chain, but fail open when the pool cannot be read.
        factory, rule = self._resolve_factory_details(map_name, explicit_factory, require_pool=True)
        self.logger.info("Map vote resolved: map=%r factory=%r rule=%r.", map_name, factory, rule)
        if not factory:
            self.logger.warning("Map vote '%s': no factory resolved; rewritten=no.", map_name)
            return
        if explicit_factory:
            self.logger.info("Map vote '%s': %s factory '%s'; rewritten=no.", map_name, rule, factory)
            return
        if not all(re.fullmatch(SAFE_VOTE_TOKEN, value) for value in (map_name, factory)):
            self.logger.warning(
                "Map vote '%s': %s factory %r is unsafe for reissuance; rewritten=no.",
                map_name, rule, factory
            )
            return

        flags = self._read_cvar("g_voteFlags", None)
        try:
            factory_votes_disabled = bool(int(flags) & 8)
        except (ValueError, TypeError):
            self.logger.warning(
                "Map vote '%s': %s factory '%s'; cannot read g_voteFlags %r, rewritten=no.",
                map_name, rule, factory, flags
            )
            return
        if factory_votes_disabled:
            self.logger.warning(
                "Map vote '%s': %s factory '%s'; g_voteFlags bit 8 is set. "
                "Clear bit 8 to allow factory rewriting; rewritten=no.",
                map_name, rule, factory
            )
            return
        if self.is_vote_active():
            self.logger.info(
                "Map vote '%s': %s factory '%s'; another vote is active, rewritten=no.",
                map_name, rule, factory
            )
            return

        command = f"callvote map {map_name} {factory}"
        self.logger.info(
            "Vote rewrite context: g_voteFlags=%r qlx_enforceMappool=%r.",
            flags, self._read_cvar("qlx_enforceMappool")
        )
        self._reissuing_vote = True
        try:
            # Diagnostic 2: immediately before attempting the rewritten command.
            self.logger.info(f"REWRITING vote: map={map_name!r} factory={factory!r}")
            if self._try_vote_command(caller, command, is_rewrite=True):
                self.logger.info(
                    "Map vote '%s': %s factory '%s'; rewritten=yes.", map_name, rule, factory
                )
            else:
                # Nested client_command replaces engine tokens: replay, then block the outer call.
                self.logger.error(
                    "Map vote '%s': %s factory '%s'; rewrite rejected, rewritten=no. "
                    "Replaying original vote.", map_name, rule, factory
                )
                original = f"callvote {vote}" + (f" {args}" if args else "")
                if not self._try_vote_command(caller, original):
                    self.logger.error("Original vote replay also failed: %r.", original)
        finally:
            self._reissuing_vote = False
        self.logger.info("vote_called EXIT: returning STOP_ALL after rewrite/replay.")
        return STOP_ALL

    def _try_vote_command(self, caller, command, *, is_rewrite=False):
        delivered = None
        try:
            delivered = ql.client_command(caller.id, command)
            # Diagnostic 3: command returned without raising; QL may still have rejected it.
            if is_rewrite:
                self.logger.info("REWRITE client_command sent")
            else:
                self.logger.info("Original vote replay client_command sent")
        except (ValueError, TypeError, RuntimeError) as exc:
            self.logger.error("Vote command %r failed: %s.", command, exc)
        else:
            if not delivered:
                self.logger.error("Vote command %r was not delivered.", command)
        # client_command reports delivery, not QL acceptance. A new active vote is observable.
        active = self.is_vote_active()
        self.logger.info(
            "Vote command result: command=%r delivered=%r active=%r.", command, delivered, active
        )
        return active

    def _is_map_vote_shorthand(self, vote):
        if not re.fullmatch(SAFE_VOTE_TOKEN, vote):
            return False
        pool = self._parse_map_pool()
        if pool is None:
            return False
        if vote.lower() in pool:
            return True
        map_info = getattr(ql, "map_info", None)
        if map_info is None:
            self.logger.debug("Cannot identify bare vote %r as a map; use /callvote map <mapname>.", vote)
            return False
        try:
            return map_info(vote) is not None
        except (OSError, ValueError, RuntimeError) as exc:
            self.logger.warning("Could not identify bare map vote %r: %s.", vote, exc)
            return False

    def _load_map(self, map_name, factory, channel):
        try:
            self.change_map(map_name, factory)
        except (ValueError, RuntimeError, ql.NonexistentGameError):
            self.logger.exception("Failed to load map '%s' with factory '%s'.", map_name, factory)
            channel.reply("^1Failed to load map '{}'. See the server log for details.".format(_text(map_name)))

        # Prevent lower-priority !map handlers from running.
        return STOP_ALL

    def _read_cvar(self, name, default=""):
        try:
            value = self.get_cvar(name)
        except Exception as exc:
            self.logger.warning("Failed reading %s (%s). Using default %r.", name, exc, default)
            return default
        return default if value is None else value

    def _feature_enabled(self):
        return self._enabled_cvar("qlx_mymaps_enable")

    def _vote_feature_enabled(self):
        return self._enabled_cvar("qlx_mymaps_vote_enable")

    def _enforce_mappool_enabled(self):
        return self._enabled_cvar("qlx_enforceMappool", default="0")

    def _enabled_cvar(self, name, default="1"):
        # Read as a string with _read_cvar: works on both runtimes (classic minqlx's
        # get_cvar(name, bool) raises on an unset cvar and has no default argument).
        raw_value = self._read_cvar(name, default)
        normalized = str(raw_value).strip().lower()
        if normalized in {"1", "true", "on", "yes"}:
            return True
        if normalized in {"0", "false", "off", "no"}:
            return False

        fallback = default.strip().lower() in {"1", "true", "on", "yes"}
        self.logger.warning(
            "Invalid %s value '%s'. Expected 0/1 (or true/false/on/off). "
            "Falling back to %s.",
            name,
            raw_value,
            "enabled" if fallback else "disabled",
        )
        return fallback

    def _get_default_factory_cvar(self):
        return self._read_cvar("qlx_defaultFactory").strip()

    def _default_map_behavior(self, player, msg, channel):
        return self._load_map(msg[1], msg[2] if len(msg) > 2 else None, channel)

    def _resolve_factory(self, map_name, explicit_factory):
        factory, _ = self._resolve_factory_details(map_name, explicit_factory)
        return factory

    def _resolve_factory_details(self, map_name, explicit_factory, require_pool=False):
        # Factory resolution decision tree (enabled mode):
        # 1) explicit factory argument wins
        # 2) else map-pool factory for listed maps
        # 3) else nonblank qlx_defaultFactory
        # 4) else currently running factory
        # 5) else fail without issuing a map command
        if explicit_factory:
            return self._resolved_factory(map_name, explicit_factory, "explicit"), "explicit"

        pool = self._parse_map_pool()
        if pool is None and require_pool:
            return None, None
        if pool:
            pool_factory = pool.get(map_name.lower())
            if pool_factory:
                return self._resolved_factory(map_name, pool_factory, "pool"), "pool"

        default_factory = self._get_default_factory_cvar()
        if default_factory:
            return self._resolved_factory(map_name, default_factory, "qlx_defaultFactory"), "qlx_defaultFactory"

        current_factory = self._current_factory()
        if current_factory:
            return self._resolved_factory(map_name, current_factory, "current factory"), "current factory"

        return None, None

    def _resolved_factory(self, map_name, factory, rule):
        self.logger.debug("Map '%s': resolved factory '%s' using %s.", map_name, factory, rule)
        return factory

    def _current_factory(self):
        try:
            game = self.game
            if game is None:
                return None
            factory = game.factory
        except (ql.NonexistentGameError, KeyError) as exc:
            self.logger.warning("Could not determine the current factory: %s", exc)
            return None

        return factory.strip() if factory else None

    def _parse_map_pool(self):
        pool_path = self._resolve_map_pool_path()
        if not pool_path:
            self._clear_pool_cache()
            return None

        try:
            stat = os.stat(pool_path)
            pool_stamp = (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino)
        except OSError as exc:
            self.logger.warning("Could not stat map pool file '%s': %s", pool_path, exc)
            self._clear_pool_cache()
            return None

        if (
            self._cached_pool_data is not None
            and self._cached_pool_path == pool_path
            and self._cached_pool_stamp == pool_stamp
        ):
            return self._cached_pool_data

        parsed = {}
        allowed = {}  # every listed factory per map (resolution above keeps only the first)
        try:
            with open(pool_path, "r", encoding="utf-8") as pool_file:
                for line_number, raw_line in enumerate(pool_file, start=1):
                    line = raw_line.strip()
                    if not line or line.startswith("#"):
                        continue

                    if line.count("|") != 1:
                        self.logger.warning(
                            "Skipping malformed map pool line %d in '%s': expected one '|'.",
                            line_number,
                            pool_path,
                        )
                        continue

                    map_name, factory = [part.strip() for part in line.split("|", 1)]
                    if not map_name or not factory:
                        self.logger.warning(
                            "Skipping malformed map pool line %d in '%s': empty map or factory.",
                            line_number,
                            pool_path,
                        )
                        continue

                    key = map_name.lower()
                    listed = allowed.setdefault(key, [])
                    if factory.lower() not in (f.lower() for f in listed):
                        listed.append(factory)
                    if key in parsed and parsed[key] != factory:
                        self.logger.warning(
                            "Duplicate map '%s' in '%s' line %d. Keeping '%s', ignoring '%s'.",
                            map_name,
                            pool_path,
                            line_number,
                            parsed[key],
                            factory,
                        )
                        continue

                    parsed[key] = factory
        except (OSError, UnicodeError) as exc:
            self.logger.warning("Could not read map pool file '%s': %s", pool_path, exc)
            self._clear_pool_cache()
            return None

        self._cached_pool_path = pool_path
        self._cached_pool_stamp = pool_stamp
        self._cached_pool_data = parsed
        self._cached_pool_factories = allowed
        return parsed

    def _resolve_map_pool_path(self):
        map_pool_cvar = self._read_cvar("sv_mapPoolFile").strip()
        if not map_pool_cvar:
            self.logger.warning("sv_mapPoolFile/sv_mappoolfile is not set.")
            return None

        if os.path.isabs(map_pool_cvar):
            if os.path.isfile(map_pool_cvar):
                return map_pool_cvar
            self.logger.warning("Configured map pool file does not exist: '%s'.", map_pool_cvar)
            return None

        candidates = []
        fs_homepath = self._read_cvar("fs_homepath")
        fs_basepath = self._read_cvar("fs_basepath")

        if fs_homepath:
            candidates.append(os.path.join(fs_homepath, "baseq3", map_pool_cvar))
        if fs_basepath:
            candidates.append(os.path.join(fs_basepath, "baseq3", map_pool_cvar))

        seen = set()
        for candidate in candidates:
            if candidate in seen:
                continue
            seen.add(candidate)

            if os.path.isfile(candidate):
                return candidate

        self.logger.warning(
            "Map pool file '%s' not found in fs_homepath/fs_basepath candidate locations.",
            map_pool_cvar,
        )
        return None

    def _clear_pool_cache(self):
        self._cached_pool_path = None
        self._cached_pool_stamp = None
        self._cached_pool_data = None
        self._cached_pool_factories = None

    # ============================================================================================
    #           mverify: tournament match listing, roster verification, team correction
    # ============================================================================================

    def _http_get(self, url, timeout):
        """Blocking GET of the match API. Worker thread only. Returns the response (any status);
        raises RuntimeError with a caller-safe message on timeout / connection / URL errors."""
        try:
            res = requests.get(url, timeout=timeout, headers={
                "Accept": "application/json",
                "User-Agent": f"quakepub/{VERSION} ({RUNTIME})",
            })
        except requests.Timeout:
            self.logger.warning("mverify: timeout after %ss for %s", timeout, url)
            raise RuntimeError(f"request timed out after {timeout:g}s") from None
        except requests.ConnectionError as e:
            self.logger.warning("mverify: connection failed for %s: %s", url, e)
            raise RuntimeError("could not connect to the API (connection refused/unreachable)") from None
        except requests.RequestException as e:
            self.logger.warning("mverify: bad request for %s: %s", url, e)
            raise RuntimeError("invalid qlx_mverify_apiUrl") from None
        return res

    def fetch_roster(self, base_url, match_id, timeout):
        """Blocking HTTP GET + parse. Only ever called from a worker thread; touches no game state.

        Returns (team1, team2, team1_name, team2_name). Raises RuntimeError with a caller-safe message.
        """
        url = f"{base_url}{API_PATH}/{match_id}"
        res = self._http_get(url, timeout)
        if res.status_code == 404:
            self.logger.warning("mverify: match %s not found (404)", match_id)
            raise RuntimeError(f"match {match_id} not found")
        if res.status_code != 200:
            self.logger.warning("mverify: HTTP %s from %s", res.status_code, url)
            raise RuntimeError(f"API returned HTTP {res.status_code}")
        try:
            return parse_roster(res.json())
        except ValueError as e:
            self.logger.warning("mverify: bad API payload from %s: %s", url, e)
            raise RuntimeError(f"unusable API response: {e}") from None

    def fetch_match_list(self, base_url, timeout):
        """Blocking GET of the upcoming-match list + parse. Worker thread only; touches no game
        state. Returns (matches, skipped) as parse_match_list does. Raises RuntimeError with a
        caller-safe message."""
        url = base_url + API_PATH
        res = self._http_get(url, timeout)
        if res.status_code != 200:
            self.logger.warning("mverify: HTTP %s from %s", res.status_code, url)
            raise RuntimeError(f"API returned HTTP {res.status_code}")
        try:
            matches, skipped = parse_match_list(res.json())
        except ValueError as e:
            self.logger.warning("mverify: bad match list payload from %s: %s", url, e)
            raise RuntimeError(f"unusable API response: {e}") from None
        if skipped:
            self.logger.warning("mverify: skipped %d match list entr%s without a valid id",
                                skipped, "y" if skipped == 1 else "ies")
        return matches, skipped

    def _fragdex_config(self, timeout):
        """Read fragdex.py's cvars (main thread). Returns {"url", "key", "timeout"} or None when
        the linked-account check must be skipped (unset key / invalid URL). Warns once per reason."""
        key = (self._cvar("qlx_fragdexKey", str, "") or "").strip()
        if not key:
            if "key" not in self._fdx_warned:
                self._fdx_warned.add("key")
                self.logger.warning("mverify: qlx_fragdexKey is empty - linked-account checks disabled (roster-only)")
            return None
        url = fragdex_api_url(self._cvar("qlx_fragdexUrl", str, ""))
        if not url or not url.startswith(("http://", "https://")):
            if "url" not in self._fdx_warned:
                self._fdx_warned.add("url")
                self.logger.warning("mverify: qlx_fragdexUrl is missing or invalid - linked-account checks disabled")
            return None
        return {"url": url, "key": key, "timeout": timeout}

    def _fetch_linked(self, fdx, sid):
        """Blocking GET of Fragdex linked accounts for one SteamID, cached for FRAGDEX_CACHE_TTL.

        Worker thread only. Returns a list of linked SteamID strings (empty on 404 / none known).
        Raises RuntimeError if Fragdex is unavailable or the reply is unusable.
        """
        now = time.time()
        cached = self._fdx_cache.get(sid)
        if cached and cached[0] > now:
            return cached[1]
        url = f"{fdx['url']}/players/{sid}/linked"
        try:
            res = requests.get(url, timeout=fdx["timeout"], headers={
                "Authorization": "Bearer " + fdx["key"],
                "Accept": "application/json",
                "User-Agent": f"quakepub/{VERSION} ({RUNTIME})",
            })
        except requests.RequestException as e:
            self.logger.warning("mverify: fragdex request failed for %s: %s", sid, e)
            raise RuntimeError("fragdex unreachable") from None
        if res.status_code == 404:
            linked = []
        elif res.status_code == 200:
            try:
                data = res.json()
                if isinstance(data, dict):
                    data = data.get("linked") or []
                if not isinstance(data, list):
                    raise ValueError("not an array")
                linked = [s for s in (str(a.get("steam_id", "")).strip() for a in data if isinstance(a, dict)) if s]
            except ValueError as e:
                self.logger.warning("mverify: bad fragdex payload from %s: %s", url, e)
                raise RuntimeError("unusable fragdex response") from None
        else:
            self.logger.warning("mverify: fragdex HTTP %s from %s", res.status_code, url)
            raise RuntimeError(f"fragdex HTTP {res.status_code}")
        if len(self._fdx_cache) > 512:
            self._fdx_cache = {k: v for k, v in self._fdx_cache.items() if v[0] > now}
        self._fdx_cache[sid] = (now + FRAGDEX_CACHE_TTL, linked)
        return linked

    def _linked_roster_matches(self, fdx, candidates, roster_sids):
        """Worker thread only. For each candidate SteamID not in the roster, find a Fragdex-linked
        SteamID that IS in the roster. Returns ({candidate: rostered_sid}, unavailable_flag).
        Stops at the first Fragdex failure to keep request volume low."""
        matches = {}
        for sid in candidates:
            try:
                linked = self._fetch_linked(fdx, sid)
            except RuntimeError:
                return matches, True
            for alt in linked:
                if alt in roster_sids:
                    matches[sid] = alt
                    self.logger.info("mverify: %s passes via linked-account exception: linked to rostered %s", sid, alt)
                    break
        return matches, False

    def snapshot_live(self):
        """Capture red/blue/spectator players as (name, sid-string). Main thread only."""
        live = {"red": [], "blue": [], "spectator": [], "skipped": []}
        for p in self.players():
            name = p.clean_name
            if p.is_bot:
                live["skipped"].append((name, "bot"))
                continue
            sid = str(p.steam_id).strip()
            if not sid or sid == "0":
                live["skipped"].append((name, "no SteamID"))
                continue
            team = str(p.team)
            if team in live and team != "skipped":
                live[team].append((name, sid))
        return live

    def verify(self, team1, team2, linked=None, team1_name="", team2_name=""):
        """Compare rosters to the current server state and return the summary dict (main thread)."""
        return compare_rosters(team1, team2, self.snapshot_live(), linked, team1_name, team2_name)

    def emit(self, channel, match_id, summary):
        self.emit_lines(channel, format_summary(match_id, summary))

    def correct_teams(self, summary):
        """Move misplaced rostered players to their assigned colour. Main thread only.

        Each player is re-resolved by SteamID and its team re-read right before the move, so a
        player who left, went to spectator or was already moved since the snapshot is skipped.
        Misplaced red and blue players are swapped in pairs with Player.switch(); whoever is
        left over is moved with put(). Team sizes don't matter (2v3, 1v0 ... all work).

        :returns: list of (level, text) lines describing what was done.
        """
        plan = plan_moves(summary)
        if not plan["to_blue"] and not plan["to_red"]:
            return []
        by_sid = {}
        for p in self.players():
            if not p.is_bot:
                by_sid.setdefault(str(p.steam_id).strip(), p)

        def still_on(sids, colour):
            # Double check right before moving: still connected and still on the wrong colour.
            return [by_sid[sid] for sid in sids if sid in by_sid and str(by_sid[sid].team) == colour]

        to_blue = still_on(plan["to_blue"], "red")
        to_red = still_on(plan["to_red"], "blue")
        lines = []
        npairs = min(len(to_blue), len(to_red))
        for p_red, p_blue in zip(to_blue[:npairs], to_red[:npairs]):
            try:
                p_red.switch(p_blue)
                lines.append(("info", f"switched {p_red.clean_name} (to blue) <-> {p_blue.clean_name} (to red)"))
            except Exception as e:  # noqa: BLE001 - report and keep going with the others
                self.logger.exception("mverify: switch failed")
                lines.append(("warning", f"could not switch {p_red.clean_name} <-> {p_blue.clean_name}: {e}"))
        for p, target in [(p, "blue") for p in to_blue[npairs:]] + [(p, "red") for p in to_red[npairs:]]:
            try:
                p.put(target)
                lines.append(("info", f"moved {p.clean_name} to {target}"))
            except Exception as e:  # noqa: BLE001
                self.logger.exception("mverify: put failed")
                lines.append(("warning", f"could not move {p.clean_name} to {target}: {e}"))
        return lines

    def emit_lines(self, channel, lines):
        for level, text in lines:
            color = "^3" if level == "warning" else "^7"
            channel.reply(f"^6mverify^7: {color}{_text(text)}")
            if level == "warning":
                self.logger.warning("mverify: %s", text)
            else:
                self.logger.info("mverify: %s", text)

    def publish_team_names(self, team1_name, team2_name):
        """Share the fetched names with !cointoss and other plugins. Main thread only. Called on
        every successful fetch, so a match without names clears the previous match's names."""
        self.red_team_name = team1_name or ""
        self.blue_team_name = team2_name or ""
        self.set_cvar("qlx_mverify_redTeamName", self.red_team_name)
        self.set_cvar("qlx_mverify_blueTeamName", self.blue_team_name)

    def apply_team_names(self, channel, summary):
        """Set cg_redTeamName / cg_blueTeamName from the summary's team names. Main thread only (it is
        called from the next_frame callback): cvar writes must not happen on a worker thread."""
        updates = team_name_updates(summary)
        if not updates:
            self.logger.info("mverify: no team names in API response; cg_redTeamName/cg_blueTeamName unchanged")
            return
        for cvar, name in updates.items():
            self.set_cvar(cvar, name)
        text = ", ".join(f"{cvar}={name}" for cvar, name in updates.items())
        channel.reply(f"^6mverify^7: set {text}")
        self.logger.info("mverify: set %s", text)

    def cmd_mverify(self, player, msg, channel):
        """!mverify / !mv lists upcoming matches; !mverify <match_id> verifies and corrects teams."""
        if not self._cvar("qlx_mverify_enable", bool, True):
            channel.reply("^6mverify^7: disabled (qlx_mverify_enable 0).")
            return

        base_url = normalize_api_url(self._cvar("qlx_mverify_apiUrl", str, ""))
        if not base_url:
            channel.reply("^6mverify^7: apiUrl not configured. Set ^3qlx_mverify_apiUrl^7 (e.g. https://kr3m.one).")
            return

        if len(msg) == 2:
            if not re.fullmatch(r"[0-9]+", msg[1]) or not (1 <= int(msg[1]) <= MAX_MATCH_ID):
                return USAGE
        elif len(msg) != 1:
            return USAGE

        timeout = self._cvar("qlx_mverify_timeout", float, 5.0)
        try:
            timeout = min(30.0, max(1.0, float(timeout)))
        except (TypeError, ValueError):
            timeout = 5.0

        if len(msg) == 1:
            channel.reply("^6mverify^7: fetching upcoming matches...")
            self.fetch_and_list(base_url, timeout, channel)
            return

        match_id = int(msg[1])
        channel.reply(f"^6mverify^7: fetching match {match_id}...")
        # Snapshot now (main thread) the red/blue SteamIDs the worker may need to look up in
        # Fragdex; the roster comparison itself still uses a fresh snapshot at reply time.
        snap = self.snapshot_live()
        live_sids = [sid for colour in ("red", "blue") for _name, sid in snap[colour]]
        self.fetch_and_verify(base_url, match_id, timeout, channel,
                              self._fragdex_config(timeout), live_sids)

    # HTTP on the worker thread, chat on the game thread (same pattern as fetch_and_verify).
    @ql.thread
    def fetch_and_list(self, base_url, timeout, channel):
        matches, error = [], None
        try:
            matches, _skipped = self.fetch_match_list(base_url, timeout)
        except RuntimeError as e:
            error = str(e)
        except Exception:
            self.logger.exception("mverify: unexpected error while fetching the match list")
            error = "unexpected error (see server log)"

        @ql.next_frame
        def finish():
            if error:
                channel.reply(f"^6mverify^7: ^1error^7: {_text(error)}")
                return
            self.logger.info("mverify: listed %d upcoming match(es)", len(matches))
            # One reply: the chat channel splits on \n (blank lines included) and batches lines.
            channel.reply("\n".join(format_match_list(matches)))

        finish()

    # Async strategy: command handlers run on the server's main thread, so a blocking
    # requests.get would freeze the game frame for up to the timeout. @ql.thread runs ONLY the
    # network calls (roster fetch + Fragdex linked-account lookups; no game objects are touched
    # there), then @ql.next_frame marshals back to the main thread, where the live snapshot is
    # taken (so it reflects the moment of the reply), players are moved, cvars are written and
    # the channel reply is sent. Every failure path is caught and reported the same way.
    @ql.thread
    def fetch_and_verify(self, base_url, match_id, timeout, channel, fdx=None, live_sids=None):
        try:
            team1, team2, team1_name, team2_name = self.fetch_roster(base_url, match_id, timeout)
            error = None
        except RuntimeError as e:
            team1 = team2 = None
            team1_name = team2_name = ""
            error = str(e)
        except Exception:
            self.logger.exception("mverify: unexpected error while fetching")
            team1 = team2 = None
            team1_name = team2_name = ""
            error = "unexpected error (see server log)"

        linked, fdx_unavailable = {}, False
        if not error and fdx:
            roster_sids = set(team1) | set(team2)
            candidates = [sid for sid in dict.fromkeys(live_sids or []) if sid not in roster_sids]
            try:
                linked, fdx_unavailable = self._linked_roster_matches(fdx, candidates, roster_sids)
            except Exception:
                self.logger.exception("mverify: unexpected error during fragdex lookups")
                fdx_unavailable = True

        @ql.next_frame
        def finish():
            if error:
                channel.reply(f"^6mverify^7: ^1error^7: {_text(error)}")
                return
            try:
                self.publish_team_names(team1_name, team2_name)
            except Exception:
                self.logger.exception("mverify: publishing team names failed")
            if fdx_unavailable:
                channel.reply("^6mverify^7: ^3linked-account check unavailable (Fragdex error); roster-only results.")
            try:
                summary = self.verify(team1, team2, linked, team1_name, team2_name)
                moves = self.correct_teams(summary)
                if moves:
                    self.emit_lines(channel, moves)
                    # put/switch run synchronously on the game thread, so a fresh snapshot
                    # already shows the corrected teams; report that state, not the old one.
                    summary = self.verify(team1, team2, linked, team1_name, team2_name)
                self.emit(channel, match_id, summary)
            except Exception:
                self.logger.exception("mverify: verification failed")
                channel.reply("^6mverify^7: ^1error^7: verification failed (see server log)")
                return
            try:
                self.apply_team_names(channel, summary)
            except Exception:
                self.logger.exception("mverify: setting team name cvars failed")
                channel.reply("^6mverify^7: ^1error^7: could not set cg_redTeamName/cg_blueTeamName (see server log)")

        finish()
