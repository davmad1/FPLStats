#!/usr/bin/env python3
"""
FPL Transfer Targets Table Generator
-------------------------------------
Fetches the top 25 most-transferred-in players AND the top 25 by Effective
Ownership (EO) for the current gameweek, then builds an HTML page with a
toggle between the two lists, each with:
  - GW[next] fixture + difficulty rating (FPL / Premier League Opta API)
  - Effective Ownership % (sampled from FPL's global "Overall" league)
  - Shots, shots on target & touches in opposition box per game over the
    stats window (Premier League Opta API, single per-player call)
  - Form (FPL — rolling last-5-GW average)
  - xGI per game over the stats window (FPL / Opta)
  - Averages row per list, frozen under the header while scrolling
  - Sortable columns, position filter, pagination

Run:
    python3 fpl_table.py                # writes fpl_gw<next>.html
    python3 fpl_table.py --top 20        # change number of players per list
    python3 fpl_table.py --eo-sample 500 # sample more managers for EO (slower)

No API keys or third-party dependencies required. All data is plain HTTP
JSON from the FPL and Premier League Opta APIs — no browser automation and
no scraping of pages that can silently change shape.
"""

import argparse
import datetime
import concurrent.futures
import json
import re
import sys
import time
import unicodedata
import urllib.request
from pathlib import Path


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------

FPL_HEADERS = {"User-Agent": "Mozilla/5.0"}
PL_HEADERS  = {"Origin": "https://www.premierleague.com", "User-Agent": "Mozilla/5.0"}


def get(url, headers, retries=3, delay=0.3):
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=15) as r:
                return json.load(r)
        except Exception as e:
            if attempt == retries - 1:
                raise
            print(f"  Retry {attempt+1}/{retries} for {url}: {e}", file=sys.stderr)
            time.sleep(delay * (attempt + 1))


PL_RETRY_WAITS = (5, 15, 30, 60)   # seconds


def get_pl(url):
    """GET from the PL Opta API, which occasionally rejects valid requests (e.g. 401)
    for a short spell. Wait it out rather than failing the whole run."""
    for wait in PL_RETRY_WAITS:
        try:
            return get(url, PL_HEADERS, retries=1)
        except Exception as e:
            print(f"  PL API error ({e}); retrying in {wait}s", file=sys.stderr)
            time.sleep(wait)
    return get(url, PL_HEADERS, retries=1)


# ---------------------------------------------------------------------------
# FPL API
# ---------------------------------------------------------------------------

def fetch_bootstrap():
    return get("https://fantasy.premierleague.com/api/bootstrap-static/", FPL_HEADERS)


def current_and_next_gw(events):
    """Return (current_gw_id, next_gw_id) from FPL events list."""
    current = next((e for e in events if e.get("is_current")), None)
    nxt     = next((e for e in events if e.get("is_next")),    None)
    if not current or not nxt:
        raise RuntimeError("Could not determine current/next gameweek from FPL events.")
    return current["id"], nxt["id"]


def build_player_record(el, teams_by_id, eo_map):
    """Return an enriched player dict for one FPL element."""
    pos_map = {1: "GKP", 2: "DEF", 3: "MID", 4: "FWD"}
    return {
        "id":                          el["id"],
        "name":                        el["web_name"],
        "team_id":                     el["team"],
        "team":                        teams_by_id[el["team"]]["short_name"],
        "pos":                         pos_map.get(el["element_type"], "?"),
        "price":                       el["now_cost"] / 10,
        "transfers_in":                el.get("transfers_in_event", 0),
        "eo":                          eo_map.get(el["id"], 0.0),
        "form":                        el.get("form", "0.0"),
        "xGI_season":                  float(el.get("expected_goal_involvements", 0)),
        "news":                        el.get("news", ""),
        "cost_change_event":           el.get("cost_change_event", 0),
        "chance_of_playing_next_round":el.get("chance_of_playing_next_round"),
        "opta_code":                   el.get("opta_code"),
        "price_change_pct":            _parse_num(el.get("price_change_percent")) or 0.0,
        "price_change_projections":    el.get("price_change_projections") or [],
    }


def top_n_elements(elements, n, key_func):
    """Return the top-n raw FPL element dicts by key_func, descending."""
    return sorted(elements, key=key_func, reverse=True)[:n]


# ---------------------------------------------------------------------------
# Effective Ownership (EO)
# ---------------------------------------------------------------------------
# FPL's public API doesn't expose captaincy directly, but the same technique
# sites like LiveFPL/FotPrem use works fine here: sample the picks of the
# top-ranked managers in FPL's global "Overall" classic league (id 314) for
# the current (already-locked) gameweek, and tally:
#   EO% = (managers who own the player + who captained them + who triple-
#          captained them) / sample size * 100
# A pick's "multiplier" is 2 for a normal captain and 3 for a triple captain,
# so no separate chip lookup is needed.

OVERALL_LEAGUE_ID = 314


def fetch_overall_league_sample(sample_size):
    """Return up to sample_size entry IDs from the top of the global 'Overall'
    classic league, ordered by rank."""
    entry_ids = []
    page = 1
    while len(entry_ids) < sample_size:
        data = get(
            f"https://fantasy.premierleague.com/api/leagues-classic/{OVERALL_LEAGUE_ID}/standings/"
            f"?page_standings={page}",
            FPL_HEADERS,
        )
        results = data.get("standings", {}).get("results", [])
        if not results:
            break
        entry_ids.extend(r["entry"] for r in results)
        if not data.get("standings", {}).get("has_next"):
            break
        page += 1
    return entry_ids[:sample_size]


def fetch_entry_picks(entry_id, gw_id):
    """Return one manager's picks list for gw_id, or None on any failure
    (private/deleted entry, transient error, etc.) — callers should skip it."""
    try:
        data = get(
            f"https://fantasy.premierleague.com/api/entry/{entry_id}/event/{gw_id}/picks/",
            FPL_HEADERS,
            retries=2,
            delay=0.2,
        )
        return data.get("picks", [])
    except Exception:
        return None


def fetch_eo_map(gw_id, sample_size, max_workers=10):
    """Sample the top `sample_size` 'Overall' league managers' picks for gw_id
    and return (eo_map: {element_id: eo_pct}, actual_sample_count)."""
    entry_ids = fetch_overall_league_sample(sample_size)
    owned, captain, triple = {}, {}, {}
    ok = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as ex:
        for picks in ex.map(lambda eid: fetch_entry_picks(eid, gw_id), entry_ids):
            if picks is None:
                continue
            ok += 1
            for p in picks:
                el = p["element"]
                owned[el] = owned.get(el, 0) + 1
                if p.get("is_captain"):
                    captain[el] = captain.get(el, 0) + 1
                if p.get("multiplier", 1) == 3:
                    triple[el] = triple.get(el, 0) + 1
    if ok == 0:
        return {}, 0
    all_ids = set(owned) | set(captain) | set(triple)
    eo_map = {
        el: round((owned.get(el, 0) + captain.get(el, 0) + triple.get(el, 0)) / ok * 100, 1)
        for el in all_ids
    }
    return eo_map, ok


def _parse_num(val):
    """Parse FPL numeric-string fields; None if missing or malformed."""
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def fetch_next_gw_fixtures(next_gw_id):
    """Return list of {team_h, team_a, team_h_difficulty, team_a_difficulty} for next GW."""
    data = get(
        f"https://fantasy.premierleague.com/api/fixtures/?event={next_gw_id}",
        FPL_HEADERS,
    )
    return data  # list of fixture dicts


def fetch_fixtures_for_gws(gw_ids):
    """Return combined list of fixture dicts (each still tagged with its own
    'event' field) for every GW id in gw_ids. One HTTP call per GW — the FPL
    fixtures endpoint only accepts a single ?event= at a time."""
    all_fixtures = []
    for gw_id in gw_ids:
        all_fixtures.extend(fetch_next_gw_fixtures(gw_id))
    return all_fixtures


def build_fixture_lookup(fixtures):
    """Return dict: team_id -> list of {event, opponent_id, home, fdr}, sorted
    by GW. A list allows multiple entries per team per GW for double gameweeks,
    and the fixtures passed in may span several GWs at once.
    """
    lookup = {}
    for f in fixtures:
        h, a = f["team_h"], f["team_a"]
        gw = f["event"]
        lookup.setdefault(h, []).append({"event": gw, "opponent_id": a, "home": True,  "fdr": f["team_h_difficulty"]})
        lookup.setdefault(a, []).append({"event": gw, "opponent_id": h, "home": False, "fdr": f["team_a_difficulty"]})
    for team_id in lookup:
        lookup[team_id].sort(key=lambda x: x["event"])
    return lookup


def fetch_element_summary(element_id, gw_start, gw_end):
    """Return (xGI_total, games_count, history) for rounds in [gw_start, gw_end].
    history is the list of raw FPL GW dicts (goals, assists, CS, pts, etc.).
    """
    data = get(
        f"https://fantasy.premierleague.com/api/element-summary/{element_id}/",
        FPL_HEADERS,
    )
    history = [
        h for h in data["history"]
        if gw_start <= h["round"] <= gw_end and h["minutes"] > 0
    ]
    xGI   = sum(float(h["expected_goal_involvements"]) for h in history)
    games = len(history)
    return round(xGI, 2), games, history


# ---------------------------------------------------------------------------
# Premier League Opta API  (team short names for fixture display)
# ---------------------------------------------------------------------------

PL_SEASON_LABEL = "English Premier League Season 2026/2027"


def fetch_pl_season_id():
    data = get_pl(
        "https://footballapi.pulselive.com/football/competitions/1/compseasons?page=0&pageSize=10",
    )
    for s in data.get("content", []):
        if s.get("label") == PL_SEASON_LABEL:
            return int(s["id"])
    raise RuntimeError(f"PL season '{PL_SEASON_LABEL}' not found — update PL_SEASON_LABEL.")


def fetch_pl_fixture_ids(pl_season_id, gw_start, gw_end):
    """Return comma-joined fixture ID strings for the given GW range."""
    data = get_pl(
        f"https://footballapi.pulselive.com/football/fixtures?compSeasons={pl_season_id}&comps=1&pageSize=380&sort=asc",
    )
    ids = [
        str(int(f["id"]))
        for f in data.get("content", [])
        if gw_start <= f["gameweek"]["gameweek"] <= gw_end
    ]
    return ",".join(ids)


def build_pl_name_id_map(pl_season_id):
    """Return dict: display_name -> (pl_id, team_abbr) from ranked TOB + appearances lists."""
    lookup = {}
    for stat in ["touches_in_opp_box", "appearances"]:
        try:
            data = get_pl(
                f"https://footballapi.pulselive.com/football/stats/ranked/players/{stat}"
                f"?comps=1&compSeasons={pl_season_id}&pageSize=200&page=0",
            )
            for p in data.get("stats", {}).get("content", []):
                owner = p["owner"]
                name  = owner["name"]["display"]
                pl_id = int(owner["id"])
                abbr  = owner.get("currentTeam", {}).get("club", {}).get("abbr", "")
                lookup[name] = (pl_id, abbr)
        except Exception as e:
            print(f"  Warning: could not fetch PL ranked {stat}: {e}", file=sys.stderr)
    return lookup


def build_opta_id_map(pl_season_id):
    """Return dict: Opta code (e.g. 'p424876') -> PL player ID for the whole league.
    FPL exposes the same code per player (opta_code), so this match is exact."""
    lookup = {}
    page = 0
    try:
        while True:
            data = get_pl(
                f"https://footballapi.pulselive.com/football/players?pageSize=100"
                f"&compSeasons={pl_season_id}&altIds=true&page={page}&type=player",
            )
            for p in data.get("content", []):
                code = p.get("altIds", {}).get("opta")
                if code:
                    lookup[code] = int(p["id"])
            page += 1
            if page >= data["pageInfo"]["numPages"]:
                break
    except Exception as e:
        print(f"  Warning: could not fetch full PL player list: {e}", file=sys.stderr)
    return lookup


def _fold(text):
    """Lowercase and strip accents, so 'Muharemović' matches 'Muharemovic'."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).lower()


def find_pl_player_id(fpl_name, team_short, pl_name_id_map, opta_code=None, opta_id_map=None):
    """Return PL player ID for the given FPL player, or None if not found.
    Tries the exact Opta code, then PLAYER_PL_CONFIG, then name matching."""
    if opta_code and opta_id_map and opta_code in opta_id_map:
        return opta_id_map[opta_code]
    if fpl_name in PLAYER_PL_CONFIG:
        return PLAYER_PL_CONFIG[fpl_name]

    tokens = [_fold(t) for t in re.split(r"[\s.\-]+", fpl_name) if len(t) > 1]
    candidates = []
    for pl_name, (pl_id, abbr) in pl_name_id_map.items():
        pl_lower = _fold(pl_name)
        if any(tok in pl_lower for tok in tokens):
            same_team = team_short.upper() in abbr.upper() or abbr.upper() in team_short.upper()
            candidates.append((not same_team, pl_id, pl_name))

    if not candidates:
        return None
    candidates.sort()
    return candidates[0][1]


def fetch_player_match_stats(pl_player_id, fixture_ids, pl_season_id):
    """Return (touches_in_opp_box, total_shots, shots_on_target) for a player
    summed across the given fixtures, all from a single PL Opta API call."""
    data = get_pl(
        f"https://footballapi.pulselive.com/football/stats/player/{pl_player_id}"
        f"?comps=1&compSeasons={pl_season_id}&fixtures={fixture_ids}",
    )
    stats = {s.get("name"): s.get("value") for s in data.get("stats", [])}
    tob   = int(stats.get("touches_in_opp_box") or 0)
    shots = int(stats.get("total_scoring_att") or 0)
    sot   = int(stats.get("ontarget_scoring_att") or 0)
    return tob, shots, sot


# ---------------------------------------------------------------------------
# Player insight bullets
# ---------------------------------------------------------------------------

def generate_bullets(p, teams_by_id, next_gw):
    """Return up to 3 (css_class, text) tuples summarising why this player is popular.

    Classes: bul-dgw (blue), bul-warn (amber), bul-good (green), bul-info (grey).
    """
    bullets = []

    # 1. Double gameweek
    fixes = p.get("all_fixtures", [])
    if len(fixes) >= 2:
        parts = []
        for f in fixes:
            opp   = teams_by_id[f["opponent_id"]]["short_name"]
            venue = "H" if f["home"] else "A"
            parts.append(f"{opp}({venue})")
        bullets.append(("bul-dgw", f"DGW{next_gw}: {' & '.join(parts)}"))

    # 2. Injury / availability news from FPL
    news   = (p.get("news") or "").strip()
    chance = p.get("chance_of_playing_next_round")
    if news:
        short = news[:48] + ("…" if len(news) > 48 else "")
        bullets.append(("bul-warn", short))
    elif chance is not None and chance < 100:
        bullets.append(("bul-warn", f"{chance}% chance to play"))

    # 3. Goals / assists in stats window
    history = p.get("element_history", [])
    n       = len(history)
    goals   = sum(h.get("goals_scored",  0) for h in history)
    assists = sum(h.get("assists",        0) for h in history)
    cs      = sum(h.get("clean_sheets",   0) for h in history)
    hauls   = sum(1 for h in history if h.get("total_points", 0) >= 9)

    if goals and assists:
        bullets.append(("bul-good", f"{goals}g {assists}a in last {n}"))
    elif goals:
        bullets.append(("bul-good", f"{goals} goal{'s' if goals > 1 else ''} in last {n}"))
    elif assists:
        bullets.append(("bul-good", f"{assists} assist{'s' if assists > 1 else ''} in last {n}"))
    elif p["pos"] in ("DEF", "GKP") and cs >= 2:
        bullets.append(("bul-good", f"{cs} clean sheets in last {n}"))
    elif hauls:
        bullets.append(("bul-good", f"{hauls}× 9+ pt haul in window"))

    # 4. Big hauls as a second good bullet if there's room and goals/assists already shown
    good_count = sum(1 for cls, _ in bullets if cls == "bul-good")
    if hauls and good_count == 1 and len(bullets) < 3:
        bullets.append(("bul-good", f"{hauls}× 9+ pt haul in window"))

    # 5. Price rising this GW
    cost_change = p.get("cost_change_event", 0)
    if cost_change > 0 and len(bullets) < 3:
        bullets.append(("bul-info", f"↑ £{cost_change / 10:.1f}m this GW"))

    return bullets[:3]


# ---------------------------------------------------------------------------
# HTML output
# ---------------------------------------------------------------------------

FDR_BG   = {1:"#00ff85", 2:"#01f9a7", 3:"#e7e7e7", 4:"#ff8060", 5:"#cc0000"}
FDR_FG   = {1:"#333",    2:"#333",    3:"#333",    4:"#fff",    5:"#fff"}


def _fdr_strip_html(strip):
    """Render the next-5-GW difficulty strip: one small colored box per GW,
    each with a custom data-tip tooltip (see the page's JS tooltip handler)
    showing the opponent (CAPS = home, lowercase = away). Also returns the
    data-sort value (sum of known FDRs, lower = easier run of fixtures)."""
    if not strip:
        return '<span class="chip muted">—</span>', ""

    boxes = []
    known_fdrs = []
    for slot in strip:
        fdr = slot["fdr"]
        if fdr is None:
            boxes.append(f'<span class="fdr-box muted" data-tip="GW{slot["gw"]}: BLANK">–</span>')
        else:
            known_fdrs.append(fdr)
            bg = FDR_BG.get(fdr, "#ddd")
            fg = FDR_FG.get(fdr, "#666")
            boxes.append(
                f'<span class="fdr-box" style="background:{bg};color:{fg}" '
                f'data-tip="GW{slot["gw"]}: {slot["tooltip"]}">{fdr}</span>'
            )
    sort_val = str(sum(known_fdrs)) if known_fdrs else ""
    return f'<div class="fdr-strip">{"".join(boxes)}</div>', sort_val


def _points_tooltip(p):
    """Return a data-tip string of this player's actual FPL points in each
    GW of the stats window, for the tooltip on hovering their name."""
    hist = sorted(p.get("element_history", []), key=lambda h: h["round"])
    if not hist:
        return "No minutes in stats window"
    parts = [f"GW{h['round']}: {h['total_points']}pt{'s' if h['total_points'] != 1 else ''}" for h in hist]
    return "Recent points — " + " · ".join(parts)


def _price_change_tooltip(p):
    """Build a data-tip string from FPL's own 3-day price-change projection
    (price_change_projections: [{offset, projected_percent, likelihood}])."""
    proj = p.get("price_change_projections") or []
    if not proj:
        return "No price-change projection available"
    day_labels = {0: "Today", 1: "Tomorrow", 2: "In 2 days"}
    parts = []
    for slot in proj[:3]:
        try:
            val = float(slot.get("projected_percent", 0))
        except (TypeError, ValueError):
            val = 0.0
        symbol = "▲" if val > 0 else ("▼" if val < 0 else "–")
        label = day_labels.get(slot.get("offset"), f"+{slot.get('offset')}d")
        parts.append(f"{label}: {symbol} {abs(val):.0f}%")
    return "Price change (FPL's own projection) — " + " · ".join(parts)


def _price_change_cell(p):
    """Render the Chance-to-rise/fall cell: FPL's own price_change_percent
    (today's progress toward the next threshold; +ve = trending to rise,
    -ve = trending to fall). Returns (html, sort_value)."""
    pct = p.get("price_change_pct") or 0.0
    tip = _price_change_tooltip(p)
    if abs(pct) < 1:
        return f'<span class="chip muted" data-tip="{tip}">–</span>', 0.0
    direction = "rise" if pct > 0 else "fall"
    arrow = "▲" if pct > 0 else "▼"
    html = f'<span class="chance-pill {direction}" data-tip="{tip}">{arrow} {abs(pct):.0f}%</span>'
    return html, pct


def _safe_float(val, default=0.0):
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _avg(players_data, key, digits=1):
    vals = [_safe_float(p.get(key, 0)) for p in players_data]
    return round(sum(vals) / len(vals), digits) if vals else 0.0


def _avg_or_none(players_data, key, digits=1):
    """Like _avg, but returns None if every player is missing this stat
    (e.g. shots when no PL ID was found); missing players are skipped."""
    vals = [p.get(key) for p in players_data if p.get(key) is not None]
    return round(sum(vals) / len(vals), digits) if vals else None


def _dash(val):
    """Display value, with a dash for missing data."""
    return "—" if val is None else val


def _build_metric_rows(players_data, rank_key, metric):
    """Build the avg-row + per-player rows HTML for one metric's top-N list.
    rank_key: 'rank_transfers' or 'rank_eo' — which rank number to display.
    metric:   'transfers' or 'eo' — stamped on every <tr> as data-metric so
              the page's JS can show/hide whole lists on toggle."""
    avgs = {
        "price":            _avg(players_data, "price", 1),
        "eo":               _avg(players_data, "eo", 1),
        "shots_pg":         _avg_or_none(players_data, "shots_pg", 1),
        "sot_pg":           _avg_or_none(players_data, "sot_pg", 1),
        "tob_pg":           _avg_or_none(players_data, "tob_pg", 1),
        "form":             _avg(players_data, "form", 1),
        "xGI_pg":           _avg(players_data, "xGI_pg", 2),
        "transfers_in":     round(sum(p["transfers_in"] for p in players_data) / len(players_data)) if players_data else 0,
        "price_change_pct": _avg(players_data, "price_change_pct", 0),
    }
    avg_pc = avgs["price_change_pct"]
    avg_pc_display = "–" if abs(avg_pc) < 1 else f"{avg_pc:+.0f}%"

    rows = f"""
    <tr class="avg-row" data-pos="AVG" data-metric="{metric}">
      <td class="l rank">avg</td>
      <td class="l"><span class="player" style="color:#666">Top {len(players_data)} Avg</span></td>
      <td class="price">£{avgs['price']:.1f}m</td>
      <td>{avg_pc_display}</td>
      <td class="green">+{avgs['transfers_in']:,}</td>
      <td>{avgs['eo']}%</td>
      <td>—</td>
      <td>—</td>
      <td>—</td>
      <td>{_dash(avgs['shots_pg'])}</td>
      <td>{_dash(avgs['sot_pg'])}</td>
      <td>{_dash(avgs['tob_pg'])}</td>
      <td><span class="form">{avgs['form']}</span></td>
      <td>{avgs['xGI_pg']}</td>
    </tr>"""

    for p in players_data:
        fix    = p.get("fixture_str", "—")
        fdr_html, fdr_sort = _fdr_strip_html(p.get("fdr_strip", []))
        fix_html = (
            '<span class="chip muted">BLANK</span>' if fix == "BLANK"
            else fix
        )
        form_val = _safe_float(p.get("form", 0))
        form_cls = "hi" if form_val >= 8 else ("md" if form_val >= 5 else "lo")
        apps     = p.get("fpl_games", 0)
        apps_str = f'{apps}{"⚠" if apps < 3 else ""}'

        pos_cls = p["pos"]
        pills_html = ""
        bullets = p.get("bullets", [])
        if bullets:
            pills = "".join(f'<span class="bul {cls}">{txt}</span>' for cls, txt in bullets)
            pills_html = f'<div class="bullets">{pills}</div>'

        points_tip = _points_tooltip(p)
        chance_html, chance_sort = _price_change_cell(p)

        rows += f"""
    <tr data-pos="{p['pos']}" data-metric="{metric}">
      <td class="l rank">{p[rank_key]}</td>
      <td class="l">
        <span class="player" data-tip="{points_tip}">{p['name']}</span><br>
        <span class="meta">{p['team']} · <span class="pos {pos_cls}">{p['pos']}</span></span>
        {pills_html}
      </td>
      <td class="price">£{p['price']:.1f}m</td>
      <td data-sort="{chance_sort}">{chance_html}</td>
      <td class="green">+{p['transfers_in']:,}</td>
      <td>{p['eo']}%</td>
      <td>{fix_html}</td>
      <td data-sort="{fdr_sort}">{fdr_html}</td>
      <td>{apps_str}</td>
      <td data-sort="{-1 if p['shots_pg'] is None else p['shots_pg']}">{_dash(p['shots_pg'])}</td>
      <td data-sort="{-1 if p['sot_pg'] is None else p['sot_pg']}">{_dash(p['sot_pg'])}</td>
      <td data-sort="{-1 if p['tob_pg'] is None else p['tob_pg']}">{_dash(p['tob_pg'])}</td>
      <td><span class="form {form_cls}">{p['form']}</span></td>
      <td>{p['xGI_pg']}</td>
    </tr>"""

    return rows


def render_html(transfer_players, eo_players, next_gw_id, gw_start, gw_end, output_path,
                 eo_sample_actual, eo_sample_requested):
    window_games = gw_end - gw_start + 1
    updated_utc = datetime.datetime.now(datetime.timezone.utc)
    updated_iso = updated_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    updated_txt = updated_utc.strftime("%b %d, %H:%M UTC")

    rows = (
        _build_metric_rows(transfer_players, "rank_transfers", "transfers")
        + _build_metric_rows(eo_players, "rank_eo", "eo")
    )

    if gw_start == gw_end:
        window_str = f"GW{gw_start} only"
    else:
        window_str = f"GW{gw_start}–{gw_end}"

    early_season_banner = ""
    if window_games < 5:
        early_season_banner = f"""
<div class="early-season">
  ⚠ Early season: the per-game columns below (Apps, Shots/G, SOT/G, TOB/G, xGI/G) are based on
  just <strong>{window_games} gameweek{'s' if window_games != 1 else ''}</strong> ({window_str}),
  not the usual 5-GW window — treat these as a small-sample snapshot, not a trend.
</div>"""

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>FPL GW{next_gw_id} Transfer Targets</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
         padding: 24px; background: #f5f5f5; }}
  h1   {{ color: #37003c; font-size: 22px; margin-bottom: 4px; }}
  p.sub {{ color: #666; font-size: 13px; margin-bottom: 16px; }}
  table {{ border-collapse: collapse; width: 100%; background: #fff;
           box-shadow: 0 1px 4px rgba(0,0,0,.1); border-radius: 8px; }}
  th   {{ background: #37003c; color: #fff; padding: 10px 12px;
          text-align: center; font-size: 12px; white-space: nowrap;
          cursor: pointer; user-select: none; position: sticky; top: 0; z-index: 3; }}
  th.l {{ text-align: left; }}
  th:hover {{ background: #55006a; }}
  th.sort-asc  .sort-icon::after {{ content: " ▲"; font-size: 10px; }}
  th.sort-desc .sort-icon::after {{ content: " ▼"; font-size: 10px; }}
  th:not(.sort-asc):not(.sort-desc) .sort-icon::after {{ content: " ⇅"; font-size: 9px; opacity: 0.4; }}
  td   {{ padding: 9px 12px; border-bottom: 1px solid #f0f0f0;
          font-size: 13px; text-align: center; white-space: nowrap; }}
  td.l {{ text-align: left; }}
  tr:last-child td {{ border-bottom: none; }}
  tr:hover td {{ background: #fafafa; }}
  tr.avg-row td {{ background: #f0eaf5; font-weight: 600; border-bottom: 2px solid #c9a8d4;
                    position: sticky; z-index: 2; }}
  tr.avg-row:hover td {{ background: #e8dff0; }}
  tr.hidden, tr.paged-hidden {{ display: none; }}
  .rank  {{ color: #999; font-size: 11px; }}
  .player {{ font-weight: 600; color: #37003c; }}
  .meta  {{ font-size: 11px; color: #666; }}
  .pos   {{ display: inline-block; padding: 1px 5px; border-radius: 3px;
            font-size: 10px; font-weight: 700; }}
  .FWD {{ background: #e8fce8; color: #1a7a1a; }}
  .MID {{ background: #e8f0ff; color: #1a3ab8; }}
  .DEF {{ background: #fff0e8; color: #b85a1a; }}
  .GKP {{ background: #fffbe8; color: #7a6000; }}
  .green  {{ font-weight: 600; color: #00a859; }}
  .price  {{ color: #666; font-size: 12px; }}
  .chip   {{ display: inline-block; padding: 3px 8px; border-radius: 4px;
             font-weight: 700; font-size: 12px; }}
  .muted  {{ background: #ddd; color: #666; }}
  .fdr-strip {{ display: inline-flex; gap: 3px; }}
  .fdr-box {{ display: inline-flex; align-items: center; justify-content: center;
              width: 18px; height: 18px; border-radius: 3px; font-weight: 700;
              font-size: 10px; }}
  .fdr-box.muted {{ background: #eee; color: #aaa; }}
  [data-tip] {{ cursor: help; }}
  #custom-tip {{ position: fixed; z-index: 9999; background: #222; color: #fff; font-size: 11px;
                 padding: 6px 9px; border-radius: 5px; pointer-events: none; max-width: 260px;
                 line-height: 1.5; box-shadow: 0 2px 8px rgba(0,0,0,.25); display: none; }}
  .form   {{ font-weight: 700; }}
  .hi {{ color: #008000; }}
  .md {{ color: #cc8800; }}
  .lo {{ color: #cc0000; }}
  p.footer {{ color: #999; font-size: 11px; margin-top: 10px; }}
  .filters {{ display: flex; align-items: center; gap: 8px; margin-bottom: 12px; flex-wrap: wrap; }}
  .filter-label {{ font-size: 12px; color: #666; font-weight: 600; }}
  .pill {{ display: inline-block; padding: 4px 12px; border-radius: 20px;
           font-size: 12px; font-weight: 600; cursor: pointer; border: 2px solid transparent;
           background: #e0e0e0; color: #555; transition: all 0.15s; }}
  .pill:hover {{ background: #c9a8d4; color: #37003c; }}
  .pill.active {{ background: #37003c; color: #fff; border-color: #37003c; }}
  .search-box {{ padding: 5px 10px; border: 1px solid #ccc; border-radius: 20px;
                 font-size: 12px; outline: none; width: 160px; }}
  .search-box:focus {{ border-color: #37003c; }}
  .bullets {{ margin-top: 4px; display: flex; flex-wrap: wrap; gap: 3px; }}
  .bul  {{ font-size: 10px; font-weight: 600; padding: 2px 6px; border-radius: 3px; white-space: nowrap; }}
  .bul-dgw  {{ background: #dbeafe; color: #1e40af; }}
  .bul-warn {{ background: #fef3c7; color: #92400e; }}
  .bul-good {{ background: #dcfce7; color: #166534; }}
  .bul-info {{ background: #f3f4f6; color: #374151; }}
  .chance-pill {{ display: inline-flex; align-items: center; gap: 2px; padding: 3px 8px;
                  border-radius: 4px; font-weight: 700; font-size: 11px; }}
  .chance-pill.rise {{ background: #dcfce7; color: #166534; }}
  .chance-pill.fall {{ background: #fee2e2; color: #b91c1c; }}
  .early-season {{ background: #fef3c7; color: #92400e; border: 1px solid #f5d78e;
                    border-radius: 6px; padding: 10px 14px; font-size: 12.5px;
                    margin-bottom: 14px; }}
  .metric-toggle {{ display: flex; gap: 8px; margin-bottom: 12px; }}
  .metric-pill {{ padding: 6px 16px; font-size: 13px; }}
  .pagination {{ display: flex; justify-content: center; align-items: center;
                 gap: 6px; margin-top: 14px; flex-wrap: wrap; }}
  .page-btn {{ padding: 5px 11px; border-radius: 6px; border: 1px solid #ddd; background: #fff;
               font-size: 12px; cursor: pointer; color: #37003c; }}
  .page-btn:hover {{ background: #f0eaf5; }}
  .page-btn.active {{ background: #37003c; color: #fff; border-color: #37003c; }}
  .page-btn:disabled {{ opacity: .4; cursor: default; }}
</style>
</head>
<body>
<h1 id="page-title">FPL GW{next_gw_id} — Most Transferred In</h1>
<p class="sub">
  Stats cover {window_str} ·
  Shots, SOT &amp; TOB: Premier League Opta API (actual per match) ·
  xGI: FPL/Opta (actual) ·
  Form: FPL rolling last-5 average ·
  EO%: sampled from the top {eo_sample_actual} 'Overall' league managers ({eo_sample_requested} requested) ·
  <span id="updated" data-ts="{updated_iso}">Updated {updated_txt}</span>
</p>
<script>
  (function () {{
    var el = document.getElementById('updated');
    var d = new Date(el.dataset.ts);
    el.textContent = 'Updated ' + d.toLocaleString(undefined, {{
      month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }});
    el.title = d.toString();
  }})();
</script>
{early_season_banner}

<div class="metric-toggle">
  <span class="pill metric-pill active" data-title="FPL GW{next_gw_id} — Most Transferred In" onclick="setMetric('transfers', this)">Most Transferred In</span>
  <span class="pill metric-pill" data-title="FPL GW{next_gw_id} — Highest Effective Ownership" onclick="setMetric('eo', this)">Highest Effective Ownership</span>
</div>

<div class="filters">
  <span class="filter-label">Position:</span>
  <span class="pill active" onclick="setFilter('ALL', this)">All</span>
  <span class="pill" onclick="setFilter('GKP', this)">GKP</span>
  <span class="pill" onclick="setFilter('DEF', this)">DEF</span>
  <span class="pill" onclick="setFilter('MID', this)">MID</span>
  <span class="pill" onclick="setFilter('FWD', this)">FWD</span>
  <input class="search-box" id="search" type="text" placeholder="Search player…" oninput="render()">
</div>

<table id="main-table">
  <thead>
    <tr>
      <th class="l" onclick="sortTable(0)"><span class="sort-icon">#</span></th>
      <th class="l" onclick="sortTable(1)"><span class="sort-icon">Player</span></th>
      <th onclick="sortTable(2)"><span class="sort-icon">£</span></th>
      <th onclick="sortTable(3)"><span class="sort-icon">Chance<br><span style="font-weight:400;font-size:10px">Rise/Fall</span></span></th>
      <th onclick="sortTable(4)"><span class="sort-icon">Transfers</span></th>
      <th onclick="sortTable(5)"><span class="sort-icon">EO%</span></th>
      <th onclick="sortTable(6)"><span class="sort-icon">GW{next_gw_id} Fixture</span></th>
      <th onclick="sortTable(7)"><span class="sort-icon">FDR<br><span style="font-weight:400;font-size:10px">Next 5 GWs</span></span></th>
      <th onclick="sortTable(8)"><span class="sort-icon">Apps<br><span style="font-weight:400;font-size:10px">{window_str}</span></span></th>
      <th onclick="sortTable(9)"><span class="sort-icon">Shots/G</span></th>
      <th onclick="sortTable(10)"><span class="sort-icon">SOT/G</span></th>
      <th onclick="sortTable(11)"><span class="sort-icon">TOB/G</span></th>
      <th onclick="sortTable(12)"><span class="sort-icon">Form</span></th>
      <th onclick="sortTable(13)"><span class="sort-icon">xGI/G</span></th>
    </tr>
  </thead>
  <tbody id="tbody">{rows}
  </tbody>
</table>
<div class="pagination" id="pagination"></div>
<p class="footer">
  Sources: FPL API · Premier League Opta API ·
  TOB/G = Touches in Opposition Box per game (PL Opta API) ·
  — = no Premier League stats found for this player ·
  Chance = FPL's own price-change projection (price_change_percent): ▲ = trending toward a rise, ▼ = trending toward a fall; hover for the 3-day outlook ·
  EO% = Effective Ownership, approximated the way trackers like LiveFPL/FotPrem do: (managers owning + captaining + triple-captaining the player) ÷ sampled managers, from the top-ranked 'Overall' league entries for GW{gw_end} ·
  ⚠ = fewer than 3 appearances in window, small sample ·
  FDR boxes = next 5 GWs, easiest→hardest; hover a box for the opponent (CAPS = home, lowercase = away) ·
  Hover a player's name for their points in each GW of the stats window
</p>

<script>
  var currentSort  = {{col: -1, asc: true}};
  var activeFilter = 'ALL';
  var activeMetric = 'transfers';
  var currentPage  = 1;
  var PAGE_SIZE    = 10;

  function setMetric(metric, el) {{
    activeMetric = metric;
    currentPage = 1;
    currentSort = {{col: -1, asc: true}};
    document.querySelectorAll('.metric-pill').forEach(function(p) {{ p.classList.remove('active'); }});
    el.classList.add('active');
    document.querySelectorAll('#main-table th').forEach(function(th) {{ th.classList.remove('sort-asc', 'sort-desc'); }});
    var title = el.getAttribute('data-title');
    if (title) document.getElementById('page-title').textContent = title;
    render();
    pinAvgRow();
  }}

  function setFilter(pos, el) {{
    activeFilter = pos;
    currentPage = 1;
    document.querySelectorAll('.filters .pill').forEach(function(p) {{ p.classList.remove('active'); }});
    el.classList.add('active');
    render();
  }}

  function sortTable(col) {{
    var table   = document.getElementById('main-table');
    var headers = table.querySelectorAll('th');
    var tbody   = document.getElementById('tbody');
    var rows    = Array.from(tbody.querySelectorAll('tr[data-metric="' + activeMetric + '"]:not(.avg-row)'));

    var asc = (currentSort.col === col) ? !currentSort.asc : true;
    currentSort = {{col: col, asc: asc}};

    headers.forEach(function(th, i) {{
      th.classList.remove('sort-asc', 'sort-desc');
      if (i === col) th.classList.add(asc ? 'sort-asc' : 'sort-desc');
    }});

    rows.sort(function(a, b) {{
      var av = getCellValue(a, col);
      var bv = getCellValue(b, col);
      var an = parseFloat(av.replace(/[^0-9.\-]/g, ''));
      var bn = parseFloat(bv.replace(/[^0-9.\-]/g, ''));
      var cmp = (!isNaN(an) && !isNaN(bn)) ? (an - bn) : av.localeCompare(bv);
      return asc ? cmp : -cmp;
    }});

    var avgRow = tbody.querySelector('tr.avg-row[data-metric="' + activeMetric + '"]');
    rows.forEach(function(r) {{ tbody.appendChild(r); }});
    if (avgRow) tbody.insertBefore(avgRow, rows[0] || null);

    currentPage = 1;
    render();
  }}

  function getCellValue(row, col) {{
    var cell = row.cells[col];
    if (!cell) return '';
    if (cell.dataset && cell.dataset.sort) return cell.dataset.sort;
    return (cell.innerText || cell.textContent).trim();
  }}

  function render() {{
    var query = document.getElementById('search').value.toLowerCase();
    var tbody = document.getElementById('tbody');
    var allRows = Array.from(tbody.querySelectorAll('tr'));
    var visible = [];

    allRows.forEach(function(row) {{
      if (row.getAttribute('data-metric') !== activeMetric) {{
        row.classList.add('hidden');
        row.classList.remove('paged-hidden');
        return;
      }}
      if (row.classList.contains('avg-row')) {{
        row.classList.remove('hidden', 'paged-hidden');
        return;
      }}
      var pos = row.getAttribute('data-pos') || '';
      var text = (row.innerText || row.textContent).toLowerCase();
      var posMatch = (activeFilter === 'ALL' || pos === activeFilter);
      var searchMatch = !query || text.includes(query);
      var match = posMatch && searchMatch;
      row.classList.toggle('hidden', !match);
      if (match) visible.push(row);
    }});

    var totalPages = Math.max(1, Math.ceil(visible.length / PAGE_SIZE));
    if (currentPage > totalPages) currentPage = totalPages;

    visible.forEach(function(row, i) {{
      var page = Math.floor(i / PAGE_SIZE) + 1;
      row.classList.toggle('paged-hidden', page !== currentPage);
    }});

    renderPagination(totalPages, visible.length);
  }}

  function renderPagination(totalPages, total) {{
    var el = document.getElementById('pagination');
    if (total <= PAGE_SIZE) {{ el.innerHTML = ''; return; }}
    var html = '<button class="page-btn" ' + (currentPage === 1 ? 'disabled' : '') +
               ' onclick="goToPage(' + (currentPage - 1) + ')">‹ Prev</button>';
    for (var i = 1; i <= totalPages; i++) {{
      html += '<button class="page-btn' + (i === currentPage ? ' active' : '') +
              '" onclick="goToPage(' + i + ')">' + i + '</button>';
    }}
    html += '<button class="page-btn" ' + (currentPage === totalPages ? 'disabled' : '') +
            ' onclick="goToPage(' + (currentPage + 1) + ')">Next ›</button>';
    el.innerHTML = html;
  }}

  function goToPage(p) {{
    currentPage = p;
    render();
  }}

  function pinAvgRow() {{
    var thead = document.querySelector('#main-table thead');
    if (!thead) return;
    var h = thead.offsetHeight;
    document.querySelectorAll('tr.avg-row td').forEach(function(td) {{ td.style.top = h + 'px'; }});
  }}

  (function initTooltip() {{
    var tip = document.createElement('div');
    tip.id = 'custom-tip';
    document.body.appendChild(tip);
    document.addEventListener('mouseover', function(e) {{
      var el = e.target.closest('[data-tip]');
      if (!el) return;
      tip.textContent = el.getAttribute('data-tip');
      tip.style.display = 'block';
    }});
    document.addEventListener('mousemove', function(e) {{
      if (tip.style.display !== 'block') return;
      var x = e.clientX + 14, y = e.clientY + 14;
      var maxX = window.innerWidth - tip.offsetWidth - 10;
      var maxY = window.innerHeight - tip.offsetHeight - 10;
      tip.style.left = Math.max(4, Math.min(x, maxX)) + 'px';
      tip.style.top = Math.max(4, Math.min(y, maxY)) + 'px';
    }});
    document.addEventListener('mouseout', function(e) {{
      var el = e.target.closest('[data-tip]');
      if (!el) return;
      if (e.relatedTarget && el.contains(e.relatedTarget)) return;
      tip.style.display = 'none';
    }});
  }})();

  pinAvgRow();
  render();
  window.addEventListener('load', pinAvgRow);
  window.addEventListener('resize', pinAvgRow);
</script>
</body>
</html>"""

    Path(output_path).write_text(html, encoding="utf-8")
    print(f"Written → {output_path}")


# ---------------------------------------------------------------------------
# Player config: PL Opta ID overrides
# ---------------------------------------------------------------------------
# PL Opta player IDs — only needed when name-based matching is ambiguous
# (e.g. multiple players share a common surname/first-name token at the
# same club). Add an entry here if a player's Shots/SOT/TOB show 0
# unexpectedly, or the console warns "no PL ID found".
PLAYER_PL_CONFIG = {
    "Gabriel":    50234,   # Gabriel Magalhães (ARS DEF), not Martinelli or Jesus
    "Thiago":     124052,  # Igor Thiago (BRE FWD), not Thiago Alcântara
    "Virgil":     5140,    # Virgil van Dijk (LIV DEF)
    "Xavi":       69274,   # Xavi Simons (TOT MID)
    "João Pedro": 72371,   # João Pedro (CHE FWD), not Pedro Neto (both "Pedro", both CHE)
}


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Generate FPL transfer targets HTML table.")
    parser.add_argument("--top", type=int, default=25, help="Number of players per list (default 25)")
    parser.add_argument("--out", type=str, default=None, help="Output filename (default fpl_gw<N>.html)")
    parser.add_argument("--eo-sample", type=int, default=300,
                         help="Managers sampled from FPL's 'Overall' league to estimate "
                              "Effective Ownership (default 300; higher = slower but more accurate)")
    args = parser.parse_args()

    print("Fetching FPL bootstrap data…")
    bootstrap   = fetch_bootstrap()
    teams_by_id = {t["id"]: t for t in bootstrap["teams"]}
    elements    = bootstrap["elements"]
    events      = bootstrap["events"]

    current_gw, next_gw = current_and_next_gw(events)
    gw_end   = current_gw
    gw_start = max(1, gw_end - 4)   # last 5 gameweeks
    print(f"  Current GW: {current_gw}  |  Next GW: {next_gw}  |  Stats window: GW{gw_start}–{gw_end}")

    output_file = args.out or f"fpl_gw{next_gw}.html"

    print(f"Sampling top {args.eo_sample} 'Overall' league managers for Effective Ownership…")
    eo_map, eo_sample_actual = fetch_eo_map(current_gw, args.eo_sample)
    print(f"  EO computed from {eo_sample_actual}/{args.eo_sample} managers (GW{current_gw} picks)")

    print(f"Selecting top {args.top} by transfers-in and top {args.top} by Effective Ownership…")
    transfer_els = top_n_elements(elements, args.top, lambda x: x.get("transfers_in_event", 0))
    eo_els       = top_n_elements(elements, args.top, lambda x: eo_map.get(x["id"], 0.0))

    players_by_id = {}
    for el in transfer_els + eo_els:
        if el["id"] not in players_by_id:
            players_by_id[el["id"]] = build_player_record(el, teams_by_id, eo_map)

    transfer_players = [players_by_id[el["id"]] for el in transfer_els]
    eo_players       = [players_by_id[el["id"]] for el in eo_els]
    for i, p in enumerate(transfer_players):
        p["rank_transfers"] = i + 1
    for i, p in enumerate(eo_players):
        p["rank_eo"] = i + 1

    players = list(players_by_id.values())  # unique union — enriched once, shared by both lists
    overlap = len(transfer_players) + len(eo_players) - len(players)
    print(f"  {len(players)} unique players ({overlap} appear in both lists)")

    max_gw       = max(e["id"] for e in events)
    next5_gw_ids = [g for g in range(next_gw, next_gw + 5) if g <= max_gw]
    print(f"Fetching GW{next5_gw_ids[0]}–{next5_gw_ids[-1]} fixtures…")
    fixtures    = fetch_fixtures_for_gws(next5_gw_ids)
    fix_lookup  = build_fixture_lookup(fixtures)  # team_id -> [{event, opponent_id, home, fdr}]

    # Attach fixture info to each player (supports DGW/BGW)
    for p in players:
        fixes_all     = fix_lookup.get(p["team_id"], [])
        next_gw_fixes = [f for f in fixes_all if f["event"] == next_gw]
        p["all_fixtures"] = next_gw_fixes  # used by generate_bullets() for DGW detection
        if len(next_gw_fixes) == 0:
            p["fixture_str"] = "BLANK"
            p["fdr"]         = None
        elif len(next_gw_fixes) == 1:
            opp   = teams_by_id[next_gw_fixes[0]["opponent_id"]]["short_name"]
            venue = "H" if next_gw_fixes[0]["home"] else "A"
            p["fixture_str"] = f"{opp} ({venue})"
            p["fdr"]         = next_gw_fixes[0]["fdr"]
        else:  # DGW
            parts = []
            for f in next_gw_fixes:
                opp   = teams_by_id[f["opponent_id"]]["short_name"]
                venue = "H" if f["home"] else "A"
                parts.append(f"{opp}({venue})")
            p["fixture_str"] = " & ".join(parts)
            p["fdr"]         = min(f["fdr"] for f in next_gw_fixes)

        # Next-5-GW difficulty strip: one slot per upcoming GW, each slot
        # carrying the easiest FDR of that GW (DGW) plus a succinct
        # opponent tooltip (CAPS = home, lowercase = away; "/"-joined for DGW).
        strip = []
        for gw in next5_gw_ids:
            gw_fixes = [f for f in fixes_all if f["event"] == gw]
            if not gw_fixes:
                strip.append({"gw": gw, "fdr": None, "tooltip": "BLANK"})
            else:
                labels = []
                for f in gw_fixes:
                    opp = teams_by_id[f["opponent_id"]]["short_name"]
                    labels.append(opp.upper() if f["home"] else opp.lower())
                strip.append({
                    "gw": gw,
                    "fdr": min(f["fdr"] for f in gw_fixes),
                    "tooltip": "/".join(labels),
                })
        p["fdr_strip"] = strip

    print(f"Fetching xGI + history for GW{gw_start}–{gw_end} from FPL…")
    for i, p in enumerate(players):
        xGI, games, history = fetch_element_summary(p["id"], gw_start, gw_end)
        p["xGI_l5"]          = xGI
        p["fpl_games"]        = games
        p["xGI_pg"]          = round(xGI / games, 2) if games else 0.0
        p["element_history"] = history
        print(f"  [{i+1}/{len(players)}] {p['name']}: {games} games, xGI={xGI}")
        time.sleep(0.25)

    print("Fetching PL Opta season ID…")
    pl_season_id = fetch_pl_season_id()
    print(f"  PL season ID: {pl_season_id}")

    print(f"Fetching PL fixture IDs for GW{gw_start}–{gw_end}…")
    pl_fixture_ids = fetch_pl_fixture_ids(pl_season_id, gw_start, gw_end)
    print(f"  {len(pl_fixture_ids.split(','))} fixtures")

    print("Building PL player ID lookup…")
    pl_name_id_map = build_pl_name_id_map(pl_season_id)
    opta_id_map    = build_opta_id_map(pl_season_id)
    print(f"  {len(opta_id_map)} players by Opta code")

    print(f"Fetching Shots/SOT/TOB from PL Opta API…")
    for i, p in enumerate(players):
        pl_id = find_pl_player_id(p["name"], p["team"], pl_name_id_map,
                                  p["opta_code"], opta_id_map)
        games = p.get("fpl_games", 0)
        if pl_id:
            tob, shots, sot = fetch_player_match_stats(pl_id, pl_fixture_ids, pl_season_id)
            p["tob_total"] = tob
            p["tob_pg"]    = round(tob / games, 1) if games else 0.0
            p["shots_pg"]  = round(shots / games, 1) if games else 0.0
            p["sot_pg"]    = round(sot / games, 1) if games else 0.0
            print(f"  [{i+1}/{len(players)}] {p['name']}: shots={shots} sot={sot} tob={tob} over {games}g")
        else:
            # Unknown, not zero
            p["tob_total"] = p["tob_pg"] = p["shots_pg"] = p["sot_pg"] = None
            print(f"  [{i+1}/{len(players)}] {p['name']}: ⚠ no PL ID found", file=sys.stderr)
        time.sleep(0.3)

    print("Generating player insight bullets…")
    for p in players:
        p["bullets"] = generate_bullets(p, teams_by_id, next_gw)
        if p["bullets"]:
            print(f"  {p['name']}: {[t for _, t in p['bullets']]}")

    print(f"Rendering HTML → {output_file}…")
    render_html(transfer_players, eo_players, next_gw, gw_start, gw_end, output_file,
                eo_sample_actual, args.eo_sample)

    # Print summary tables to stdout
    def _print_summary(title, players_data, rank_key):
        print()
        print(title)
        print(f"{'#':<3} {'Player':<14} {'EO%':>6} {'Apps':>4} {'Sh/G':>5} {'SOT/G':>6} {'TOB/G':>6} {'Form':>6} {'xGI/G':>7}  Fixture (FDR)")
        print("-" * 96)
        for p in players_data:
            games = p.get("fpl_games", 0)
            apps = f"{games}{'⚠' if games < 3 else ''}"
            fix  = p.get("fixture_str", "—")
            fdr  = str(p.get("fdr")) if p.get("fdr") is not None else "—"
            print(f"{p[rank_key]:<3} {p['name']:<14} {p['eo']:>5.1f}% {apps:>4} {_dash(p['shots_pg']):>5} {_dash(p['sot_pg']):>6} "
                  f"{_dash(p['tob_pg']):>6} {p['form']:>6} {p['xGI_pg']:>7}  {fix} ({fdr})")

    _print_summary("Top by Transfers In:", transfer_players, "rank_transfers")
    _print_summary("Top by Effective Ownership:", eo_players, "rank_eo")


if __name__ == "__main__":
    main()
