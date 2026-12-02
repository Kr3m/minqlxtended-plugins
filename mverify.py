# This file is part of minqlxtended.
#
# minqlxtended is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

"""mverify - check that the players on red/blue match a tournament match roster.

The roster comes from the tournament site's match API::

    GET <qlx_mverify_apiUrl>/api/v1/match/<match_id>
    -> {"id": 4, "team1_id": 1, "team2_id": 2,
        "team1_players": ["7656119..."], "team2_players": ["7656119..."],
        "team1_name": "Sloppy Snowjobs", "team2_name": "Ctrl Alt Defrost"}

Team mapping is fixed: team1 is ALWAYS red and team2 is ALWAYS blue.

Team correction: every run moves rostered players who are on red/blue but on the wrong colour
to their assigned colour, whatever the team sizes (1v0, 2v3, 4v4 ...). Misplaced red and blue
players are paired and swapped with Player.switch(); the rest are moved with put(). Spectators
and unrostered players are never moved, only reported. The report is produced from a fresh
snapshot taken after the moves.

team1_name / team2_name are optional (missing or null = no name). When present, !mverify sets
cg_redTeamName to team1_name and cg_blueTeamName to team2_name.

On every successful fetch the names are also published for other plugins (myessentials'
!cointoss reads the home team name from here): qlx_mverify_redTeamName / qlx_mverify_blueTeamName
and the instance attributes red_team_name / blue_team_name. A match without names clears them.

Cvars (all read live on every command, so changing one needs no reload):

    qlx_mverify_enable   "1"  Master switch. "0" makes !mverify reply "disabled" and do no HTTP.
    qlx_mverify_apiUrl   ""   Base URL of the site, e.g. "https://kr3m.one". A bare host gets
                              https:// prepended; a trailing slash or a pasted
                              "/api/v1/match" suffix is stripped. Empty = not configured.
    qlx_mverify_timeout  "5"  HTTP timeout in seconds (clamped to 1-30).

Linked-account exception (optional, via fragdex.py's cvars - they are owned by fragdex.py and
only *read* here, never set): if qlx_fragdexUrl / qlx_fragdexKey are configured, a player who
is NOT in the roster but whose SteamID is linked in Fragdex (GET /players/<sid>/linked) to a
rostered SteamID passes verification as that rostered entry. Lookups run in the same worker
thread as the roster fetch, are cached for FRAGDEX_CACHE_TTL seconds so !mverify can be
repeated freely, and if Fragdex is unreachable the command falls back to roster-only results
and says so.

Commands (alias !mv; permission level 2 (admin): they make the server issue an outbound
HTTP request per call, and the <match_id> form moves players):

    !mverify              List the site's upcoming matches so an admin can pick an ID:
                              GET <qlx_mverify_apiUrl>/api/v1/match
                              -> [{"id": 25, "team1_name": "...", "team2_name": "...",
                                   "status": "PENDING"}, ...]
                          Each match is shown as "MATCH ID# 25" / "<team1> vs. <team2>" /
                          "[PENDING]", separated by a blank line. Quake colour codes (^0-^9) in
                          team names are kept so names render in colour; only control
                          characters / newlines are removed, " becomes ' and % becomes a
                          full-width ％. At most MAX_LISTED matches are shown (the rest are
                          counted). An empty list replies "no upcoming matches found". Entries
                          without an integer id are skipped (logged). Nothing is moved and no
                          cvars are written.
    !mverify <match_id>   Verify the server against that match's roster, correct the teams and
                          set the team names (see above). <match_id> is a positive integer
                          (<= 4294967295, the range the API accepts).

Any other argument count, or a non-integer / out-of-range ID, prints the usage.

SteamIDs are compared as strings throughout (trimmed, exact match).
"""

import re
import time
import urllib.parse

import minqlxtended
import requests

VERSION = "1.0.0"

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


def normalize_api_url(raw):
    """Return the base URL without trailing slash / API path, or "" if unset.

    Decision point: normalization. Admins will type "kr3m.one", "https://kr3m.one/" or paste the
    whole endpoint. We accept all of them and rebuild the endpoint ourselves, so the match ID is
    never concatenated onto a user-supplied path. A missing scheme defaults to https because the
    live site is https-only; http:// is still honoured if given explicitly.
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
    text = " ".join(text.replace("%", "\uff05").split())
    return text[:MAX_TEAM_NAME].strip()


def sanitize_display_text(value, limit=MAX_DISPLAY_NAME):
    """Make API text safe to print in chat while keeping Quake colour codes. "" for missing/null.

    Unlike sanitize_team_name (which feeds a cvar and so also drops ; and \\), this is for chat
    display only: ^0-^9 colour codes are kept, control characters (\\r \\n \\t included) become
    spaces so a name cannot inject extra chat lines, " becomes ' (the engine cannot escape it),
    % becomes a full-width ％ (the QL client treats % as a format code) and whitespace runs
    collapse. The length cap is generous because the chat channel wraps long lines itself; a
    lone ^ left dangling by the cut is dropped.
    """
    if value is None:
        return ""
    text = "".join(" " if ord(ch) < 32 or ord(ch) == 127 else ch for ch in str(value))
    text = " ".join(text.replace('"', "'").replace("%", "\uff05").split())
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

    # Decision point: missing / spectator policy. A rostered player who is spectating IS on the
    # server, so they are reported as an info line ("in roster but spectating"), not as missing.
    # A rostered player who is not connected at all is a warning, but does not by itself turn a
    # team's verdict to MISMATCH: the verdict is about who is on the wrong side, and a late
    # player is normal. Callers that want strictness can check summary["missing"].
    on_server = {sid for c in ("red", "blue", "spectator") for _n, sid in live[c]}
    # A primary whose linked alt is on the server is represented by that alt, not "missing".
    on_server.update(alias_of[sid] for sid in list(on_server) if sid in alias_of)
    spectating = [(n, sid, roster[sid]) for n, sid in live["spectator"] if sid in roster]
    missing = [(sid, roster[sid]) for sid in list(team1) + [s for s in team2 if s not in set(team1)] if sid not in on_server]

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


class mverify(minqlxtended.Plugin):
    def __init__(self):
        super().__init__()
        self.set_cvar_once("qlx_mverify_enable", "1")
        self.set_cvar_once("qlx_mverify_apiUrl", "")
        self.set_cvar_once("qlx_mverify_timeout", "5")
        # Shared with other plugins (myessentials' !cointoss): the home (red, team1) and away
        # (blue, team2) names of the last match fetched by !mverify. "" = unknown / no name.
        self.set_cvar_once("qlx_mverify_redTeamName", "")
        self.set_cvar_once("qlx_mverify_blueTeamName", "")
        self.red_team_name = ""
        self.blue_team_name = ""
        self.add_command(["mverify", "mv"], self.cmd_mverify, permission=2, usage="[<match_id>]")
        # qlx_fragdexUrl / qlx_fragdexKey are deliberately NOT set_cvar_once here: fragdex.py
        # owns their defaults and duplicating them risks a load-order conflict. Read-only.
        self._fdx_cache = {}      # steam_id -> (expires_at, [linked steam_ids]); worker threads only
        self._fdx_warned = set()  # one-time configuration warnings already logged

    # ---- helpers ----------------------------------------------------------------------------

    def _http_get(self, url, timeout):
        """Blocking GET of the match API. Worker thread only. Returns the response (any status);
        raises RuntimeError with a caller-safe message on timeout / connection / URL errors."""
        try:
            res = requests.get(url, timeout=timeout, headers={"Accept": "application/json"})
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
        key = (self.get_cvar("qlx_fragdexKey", str, "") or "").strip()
        if not key:
            if "key" not in self._fdx_warned:
                self._fdx_warned.add("key")
                self.logger.warning("mverify: qlx_fragdexKey is empty - linked-account checks disabled (roster-only)")
            return None
        url = fragdex_api_url(self.get_cvar("qlx_fragdexUrl", str, ""))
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
            res = requests.get(url, timeout=fdx["timeout"],
                               headers={"Authorization": "Bearer " + fdx["key"], "Accept": "application/json"})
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
            channel.reply(f"^6mverify^7: {color}{text}")
            if level == "warning":
                self.logger.warning("mverify: %s", text)
            else:
                self.logger.info("mverify: %s", text)

    def publish_team_names(self, team1_name, team2_name):
        """Share the fetched names with other plugins. Main thread only. Called on every
        successful fetch, so a match without names clears the previous match's names."""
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

    # ---- command ----------------------------------------------------------------------------

    def cmd_mverify(self, player, msg, channel):
        if not self.get_cvar("qlx_mverify_enable", bool, True):
            channel.reply("^6mverify^7: disabled (qlx_mverify_enable 0).")
            return

        base_url = normalize_api_url(self.get_cvar("qlx_mverify_apiUrl", str, ""))
        if not base_url:
            channel.reply("^6mverify^7: apiUrl not configured. Set ^3qlx_mverify_apiUrl^7 (e.g. https://kr3m.one).")
            return

        if len(msg) == 2:
            if not re.fullmatch(r"[0-9]+", msg[1]) or not (1 <= int(msg[1]) <= MAX_MATCH_ID):
                return minqlxtended.RET_USAGE
        elif len(msg) != 1:
            return minqlxtended.RET_USAGE

        try:
            timeout = min(30.0, max(1.0, self.get_cvar("qlx_mverify_timeout", float, 5.0)))
        except ValueError:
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

    # Same async pattern as fetch_and_verify below: HTTP on the worker, chat on the game thread.
    @minqlxtended.thread
    def fetch_and_list(self, base_url, timeout, channel):
        matches, error = [], None
        try:
            matches, _skipped = self.fetch_match_list(base_url, timeout)
        except RuntimeError as e:
            error = str(e)
        except Exception:
            self.logger.exception("mverify: unexpected error while fetching the match list")
            error = "unexpected error (see server log)"

        @minqlxtended.next_frame
        def finish():
            if error:
                channel.reply(f"^6mverify^7: ^1error^7: {error}")
                return
            self.logger.info("mverify: listed %d upcoming match(es)", len(matches))
            # One reply: the chat channel splits on \n (blank lines included) and batches lines.
            channel.reply("\n".join(format_match_list(matches)))

        finish()

    # Decision point: async strategy. The hook/command handlers run on the server's main thread,
    # so a blocking requests.get would freeze the game frame for up to the timeout. Precedent in
    # this repo: balance.py does its HTTP in a worker thread and hands results back with
    # @minqlxtended.next_frame. We do the same: @minqlxtended.thread runs ONLY the network call
    # (no game objects are touched there), then next_frame marshals back to the main thread where
    # the live player snapshot is taken (so it reflects the moment of the reply, not the request)
    # and the channel reply is sent. Every failure path is caught and reported the same way.
    # The Fragdex linked-account lookups follow the same pattern (fragdex.py likewise does all
    # its HTTP on worker threads and marshals replies back with next_frame): they run here, in
    # the same worker thread, and only the resulting {sid: rostered_sid} dict crosses back.
    @minqlxtended.thread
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

        @minqlxtended.next_frame
        def finish():
            if error:
                channel.reply(f"^6mverify^7: ^1error^7: {error}")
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
