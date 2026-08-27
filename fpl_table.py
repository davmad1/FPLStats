#!/usr/bin/env python3
"""
FPL Transfer Targets Table Generator
-------------------------------------
Fetches the top 15 most-transferred-in players for the current gameweek,
then builds an HTML table with:
  - GW[next] fixture + difficulty rating (FPL / Premier League Opta API)
  - Shots per game over the last 5 gameweeks (Sofascore)
  - Shots on target per game over the last 5 gameweeks (Sofascore)
  - Touches in opposition box per game over the last 5 gameweeks (PL Opta API)
  - Form (FPL — rolling last-5-GW average)
  - xGI per game over the last 5 gameweeks (FPL / Opta)
  - Averages row for all listed players pinned at the top
  - Sortable columns + position filter

Run:
    python3 fpl_table.py            # writes fpl_gw<next>.html
    python3 fpl_table.py --top 20  # change number of players

No API keys required. All data is from public endpoints.
"""

import argparse
import json
import re
import sys
import time
import urllib.request
from pathlib import Path


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------

FPL_HEADERS = {"User-Agent": "Mozilla/5.0"}
PL_HEADERS  = {"Origin": "https://www.premierleague.com", "User-Agent": "Mozilla/5.0"}
SS_HEADERS  = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
    "Accept": "application/json",
}
WEB_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}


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


def top_transferred_in(elements, teams_by_id, n):
    """Return top-n players by transfers_in_event with enriched fields."""
    pos_map = {1: "GKP", 2: "DEF", 3: "MID", 4: "FWD"}
    sorted_els = sorted(elements, key=lambda x: x.get("transfers_in_event", 0), reverse=True)
    results = []
    for el in sorted_els[:n]:
        results.append({
            "id":                          el["id"],
            "name":                        el["web_name"],
            "team_id":                     el["team"],
            "team":                        teams_by_id[el["team"]]["short_name"],
            "pos":                         pos_map.get(el["element_type"], "?"),
            "price":                       el["now_cost"] / 10,
            "transfers_in":                el.get("transfers_in_event", 0),
            "form":                        el.get("form", "0.0"),
            "xGI_season":                  float(el.get("expected_goal_involvements", 0)),
            "news":                        el.get("news", ""),
            "cost_change_event":           el.get("cost_change_event", 0),
            "chance_of_playing_next_round":el.get("chance_of_playing_next_round"),
        })
    return results


def fetch_next_gw_fixtures(next_gw_id):
    """Return list of {team_h, team_a, team_h_difficulty, team_a_difficulty} for next GW."""
    data = get(
        f"https://fantasy.premierleague.com/api/fixtures/?event={next_gw_id}",
        FPL_HEADERS,
    )
    return data  # list of fixture dicts


def build_fixture_lookup(fixtures):
    """Return dict: team_id -> list of {opponent_id, home, fdr}.
    A list allows multiple entries per team for double gameweeks.
    """
    lookup = {}
    for f in fixtures:
        h, a = f["team_h"], f["team_a"]
        lookup.setdefault(h, []).append({"opponent_id": a, "home": True,  "fdr": f["team_h_difficulty"]})
        lookup.setdefault(a, []).append({"opponent_id": h, "home": False, "fdr": f["team_a_difficulty"]})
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
    data = get(
        "https://footballapi.pulselive.com/football/competitions/1/compseasons?page=0&pageSize=10",
        PL_HEADERS,
    )
    for s in data.get("content", []):
        if s.get("label") == PL_SEASON_LABEL:
            return int(s["id"])
    raise RuntimeError(f"PL season '{PL_SEASON_LABEL}' not found — update PL_SEASON_LABEL.")


def fetch_pl_fixture_ids(pl_season_id, gw_start, gw_end):
    """Return comma-joined fixture ID strings for the given GW range."""
    data = get(
        f"https://footballapi.pulselive.com/football/fixtures?compSeasons={pl_season_id}&comps=1&pageSize=380&sort=asc",
        PL_HEADERS,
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
            data = get(
                f"https://footballapi.pulselive.com/football/stats/ranked/players/{stat}"
                f"?comps=1&compSeasons={pl_season_id}&pageSize=200&page=0",
                PL_HEADERS,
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


def find_pl_player_id(fpl_name, team_short, pl_name_id_map):
    """Return PL Opta player ID for the given FPL player, or None if not found."""
    if fpl_name in PLAYER_PL_CONFIG:
        return PLAYER_PL_CONFIG[fpl_name]

    tokens = [t.lower() for t in re.split(r"[\s.\-]+", fpl_name) if len(t) > 1]
    candidates = []
    for pl_name, (pl_id, abbr) in pl_name_id_map.items():
        pl_lower = pl_name.lower()
        if any(tok in pl_lower for tok in tokens):
            same_team = team_short.upper() in abbr.upper() or abbr.upper() in team_short.upper()
            candidates.append((not same_team, pl_id, pl_name))

    if not candidates:
        return None
    candidates.sort()
    return candidates[0][1]


def fetch_player_tob(pl_player_id, fixture_ids, pl_season_id):
    """Return total touches_in_opp_box for player across given fixtures."""
    data = get(
        f"https://footballapi.pulselive.com/football/stats/player/{pl_player_id}"
        f"?comps=1&compSeasons={pl_season_id}&fixtures={fixture_ids}",
        PL_HEADERS,
    )
    stat = next((s for s in data.get("stats", []) if s.get("name") == "touches_in_opp_box"), None)
    return int(stat["value"]) if stat and stat.get("value") else 0


# ---------------------------------------------------------------------------
# Sofascore API
# ---------------------------------------------------------------------------

SS_TOURNAMENT_ID = 17  # Premier League
SS_SEASON_LABEL  = "26/27"


def fetch_ss_season_id():
    data = get(
        f"https://api.sofascore.com/api/v1/unique-tournament/{SS_TOURNAMENT_ID}/seasons",
        SS_HEADERS,
    )
    for s in data.get("seasons", []):
        if s.get("year") == SS_SEASON_LABEL:
            return s["id"]
    raise RuntimeError(f"Sofascore season '{SS_SEASON_LABEL}' not found — update SS_SEASON_LABEL.")


def fetch_ss_events_for_rounds(season_id, gw_start, gw_end):
    """Return list of {id, round, home, away} for all matches in gw_start..gw_end."""
    events = []
    for rnd in range(gw_start, gw_end + 1):
        data = get(
            f"https://api.sofascore.com/api/v1/unique-tournament/{SS_TOURNAMENT_ID}"
            f"/season/{season_id}/events/round/{rnd}",
            SS_HEADERS,
        )
        for e in data.get("events", []):
            events.append({
                "id":    e["id"],
                "round": rnd,
                "home":  e["homeTeam"]["name"],
                "away":  e["awayTeam"]["name"],
            })
        time.sleep(0.25)
    return events


def fetch_player_shots_from_events(players, ss_events):
    """
    For each player in `players`, scan the relevant events and sum
    totalShots, onTargetScoringAttempt, and touchesInOppBox across gw_start..gw_end.

    players: list of dicts with keys 'name', 'team' (short), 'ss_search' (substring to match in Sofascore name)
    Returns dict: player_name -> {shots, sot, tob, games}
    """
    team_to_players = {}
    for p in players:
        tk = p["ss_team_kw"]
        team_to_players.setdefault(tk, []).append(p)

    results = {p["name"]: {"shots": 0, "sot": 0, "games": 0} for p in players}

    for event in ss_events:
        relevant = []
        for tk, plist in team_to_players.items():
            if tk.lower() in event["home"].lower() or tk.lower() in event["away"].lower():
                relevant.extend(plist)
        if not relevant:
            continue

        try:
            lineup = get(
                f"https://api.sofascore.com/api/v1/event/{event['id']}/lineups",
                SS_HEADERS,
            )
        except Exception as e:
            print(f"  Skipping event {event['id']}: {e}", file=sys.stderr)
            time.sleep(0.5)
            continue

        all_match_players = (
            lineup.get("home", {}).get("players", []) +
            lineup.get("away", {}).get("players", [])
        )

        for p in relevant:
            kw = p["ss_name_kw"].lower()
            for mp in all_match_players:
                if kw in mp["player"]["name"].lower():
                    stats = mp.get("statistics", {})
                    if stats.get("minutesPlayed", 0) > 0:
                        results[p["name"]]["shots"] += stats.get("totalShots", 0)
                        results[p["name"]]["sot"]   += stats.get("onTargetScoringAttempt", 0)
                        results[p["name"]]["games"] += 1
                    break

        time.sleep(0.3)

    return results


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
# FPLReview projections
# ---------------------------------------------------------------------------

def fetch_fplreview_projections(next_gw):
    """Return dict: fpl_element_id (int) -> projected xP for next_gw, or
    None if projections are unavailable this run (page unreachable, or its
    structure changed so the server-rendered JSON can no longer be found).

    FPLReview used to embed the full projections JSON server-side into the
    free planner page (id="projections" element).  xP = pts90 * dmins / 90.
    Callers must treat None distinctly from {} — None means "no data at all,
    show xP* as unavailable"; {} would incorrectly read as "every player
    projects to 0".
    """
    print("  Fetching FPLReview free planner (~9 MB, may take a moment)…")
    try:
        req = urllib.request.Request("https://fplreview.com/free-planner/", headers=WEB_HEADERS)
        with urllib.request.urlopen(req, timeout=60) as r:
            html = r.read().decode("utf-8", errors="ignore")
    except Exception as e:
        print(f"  ⚠ Could not fetch FPLReview page: {e}", file=sys.stderr)
        return None

    start = html.find('id="projections"')
    if start == -1:
        print(
            "  ⚠ FPLReview's free planner no longer server-renders a "
            "projections element (it's now a client-rendered app, and the "
            "free planner tool requires a Patreon login) — xP* will be "
            "shown as unavailable for this run.",
            file=sys.stderr,
        )
        return None
    content_start = html.index(">", start) + 1
    content_end   = html.index("</",  content_start)
    try:
        proj = json.loads(html[content_start:content_end].strip())
    except json.JSONDecodeError as e:
        print(f"  ⚠ Could not parse FPLReview projections JSON: {e}", file=sys.stderr)
        return None

    gw_key = str(next_gw)
    result = {}
    for el_id_str, player in proj.items():
        gw_data = player.get(gw_key, {})
        pts90 = float(gw_data.get("pts90") or 0)
        dmins = float(gw_data.get("dmins") or 0)
        result[int(el_id_str)] = round(pts90 * dmins / 90, 1) if pts90 and dmins else 0.0
    return result


# ---------------------------------------------------------------------------
# HTML output
# ---------------------------------------------------------------------------

FDR_BG   = {1:"#00ff85", 2:"#01f9a7", 3:"#e7e7e7", 4:"#ff8060", 5:"#cc0000"}
FDR_FG   = {1:"#333",    2:"#333",    3:"#333",    4:"#fff",    5:"#fff"}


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
    (e.g. xP* when FPLReview projections are unavailable) instead of 0.0."""
    vals = [p.get(key) for p in players_data if p.get(key) is not None]
    return round(sum(vals) / len(vals), digits) if vals else None


def render_html(players_data, next_gw_id, gw_start, gw_end, output_path):
    window_games = gw_end - gw_start + 1
    xp_unavailable = bool(players_data) and all(p.get("fplr_xp") is None for p in players_data)

    # Build averages across all listed players
    avgs = {
        "price":      _avg(players_data, "price", 1),
        "shots_pg":   _avg(players_data, "shots_pg", 1),
        "sot_pg":     _avg(players_data, "sot_pg", 1),
        "tob_pg":     _avg(players_data, "tob_pg", 1),
        "form":       _avg(players_data, "form", 1),
        "xGI_pg":     _avg(players_data, "xGI_pg", 2),
        "transfers_in": round(sum(p["transfers_in"] for p in players_data) / len(players_data)) if players_data else 0,
        "fplr_xp":    _avg_or_none(players_data, "fplr_xp", 1),
    }
    avg_xp_display = "—" if avgs["fplr_xp"] is None else avgs["fplr_xp"]

    avg_row = f"""
    <tr class="avg-row" data-pos="AVG">
      <td class="l rank">avg</td>
      <td class="l"><span class="player" style="color:#666">Top {len(players_data)} Avg</span></td>
      <td class="price">£{avgs['price']:.1f}m</td>
      <td class="green">+{avgs['transfers_in']:,}</td>
      <td>—</td>
      <td>—</td>
      <td>—</td>
      <td>{avgs['shots_pg']}</td>
      <td>{avgs['sot_pg']}</td>
      <td>{avgs['tob_pg']}</td>
      <td><span class="form">{avgs['form']}</span></td>
      <td>{avgs['xGI_pg']}</td>
      <td>{avg_xp_display}</td>
    </tr>"""

    rows = avg_row
    for p in players_data:
        fdr    = p.get("fdr")
        fix    = p.get("fixture_str", "—")
        bg     = FDR_BG.get(fdr, "#ddd")
        fg     = FDR_FG.get(fdr, "#666")
        fdr_html = (
            f'<span class="chip" style="background:{bg};color:{fg}">{fdr}</span>'
            if fdr else '<span class="chip muted">—</span>'
        )
        fix_html = (
            '<span class="chip muted">BLANK</span>' if fix == "BLANK"
            else fix
        )
        form_val = _safe_float(p.get("form", 0))
        form_cls = "hi" if form_val >= 8 else ("md" if form_val >= 5 else "lo")
        apps     = p["ss_games"]
        apps_str = f'{apps}{"⚠" if apps < 3 else ""}'

        xp_display = "—" if p.get("fplr_xp") is None else p["fplr_xp"]

        pos_cls = p["pos"]
        pills_html = ""
        bullets = p.get("bullets", [])
        if bullets:
            pills = "".join(f'<span class="bul {cls}">{txt}</span>' for cls, txt in bullets)
            pills_html = f'<div class="bullets">{pills}</div>'

        rows += f"""
    <tr data-pos="{p['pos']}">
      <td class="l rank">{p['rank']}</td>
      <td class="l">
        <span class="player">{p['name']}</span><br>
        <span class="meta">{p['team']} · <span class="pos {pos_cls}">{p['pos']}</span></span>
        {pills_html}
      </td>
      <td class="price">£{p['price']:.1f}m</td>
      <td class="green">+{p['transfers_in']:,}</td>
      <td>{fix_html}</td>
      <td>{fdr_html}</td>
      <td>{apps_str}</td>
      <td>{p['shots_pg']}</td>
      <td>{p['sot_pg']}</td>
      <td>{p['tob_pg']}</td>
      <td><span class="form {form_cls}">{p['form']}</span></td>
      <td>{p['xGI_pg']}</td>
      <td>{xp_display}</td>
    </tr>"""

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
           box-shadow: 0 1px 4px rgba(0,0,0,.1); border-radius: 8px; overflow: hidden; }}
  th   {{ background: #37003c; color: #fff; padding: 10px 12px;
          text-align: center; font-size: 12px; white-space: nowrap;
          cursor: pointer; user-select: none; position: relative; }}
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
  tr.avg-row td {{ background: #f0eaf5; font-weight: 600; border-bottom: 2px solid #c9a8d4; }}
  tr.avg-row:hover td {{ background: #e8dff0; }}
  tr.hidden {{ display: none; }}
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
  .early-season {{ background: #fef3c7; color: #92400e; border: 1px solid #f5d78e;
                    border-radius: 6px; padding: 10px 14px; font-size: 12.5px;
                    margin-bottom: 14px; }}
</style>
</head>
<body>
<h1>FPL GW{next_gw_id} — Most Transferred In</h1>
<p class="sub">
  Stats cover {window_str} ·
  Shots, SOT &amp; TOB: Sofascore (actual per match) ·
  xGI: FPL/Opta (actual) ·
  Form: FPL rolling last-5 average
</p>
{early_season_banner}

<div class="filters">
  <span class="filter-label">Position:</span>
  <span class="pill active" onclick="setFilter('ALL', this)">All</span>
  <span class="pill" onclick="setFilter('GKP', this)">GKP</span>
  <span class="pill" onclick="setFilter('DEF', this)">DEF</span>
  <span class="pill" onclick="setFilter('MID', this)">MID</span>
  <span class="pill" onclick="setFilter('FWD', this)">FWD</span>
  <input class="search-box" id="search" type="text" placeholder="Search player…" oninput="applyFilters()">
</div>

<table id="main-table">
  <thead>
    <tr>
      <th class="l" onclick="sortTable(0)"><span class="sort-icon">#</span></th>
      <th class="l" onclick="sortTable(1)"><span class="sort-icon">Player</span></th>
      <th onclick="sortTable(2)"><span class="sort-icon">£</span></th>
      <th onclick="sortTable(3)"><span class="sort-icon">Transfers ▲</span></th>
      <th onclick="sortTable(4)"><span class="sort-icon">GW{next_gw_id} Fixture</span></th>
      <th onclick="sortTable(5)"><span class="sort-icon">FDR</span></th>
      <th onclick="sortTable(6)"><span class="sort-icon">Apps<br><span style="font-weight:400;font-size:10px">{window_str}</span></span></th>
      <th onclick="sortTable(7)"><span class="sort-icon">Shots/G</span></th>
      <th onclick="sortTable(8)"><span class="sort-icon">SOT/G</span></th>
      <th onclick="sortTable(9)"><span class="sort-icon">TOB/G</span></th>
      <th onclick="sortTable(10)"><span class="sort-icon">Form</span></th>
      <th onclick="sortTable(11)"><span class="sort-icon">xGI/G</span></th>
      <th onclick="sortTable(12)"><span class="sort-icon">xP*</span></th>
    </tr>
  </thead>
  <tbody id="tbody">{rows}
  </tbody>
</table>
<p class="footer">
  Sources: FPL API · Sofascore · Premier League Opta API ·
  TOB/G = Touches in Opposition Box per game (PL Opta API) ·
  xP* = {"FPLReview projections unavailable this run (see console output)" if xp_unavailable else f"FPLReview projected points for GW{next_gw_id}"} ·
  ⚠ = fewer than 3 appearances in window, small sample
</p>

<script>
  var currentSort = {{col: -1, asc: true}};
  var activeFilter = 'ALL';

  function sortTable(col) {{
    var table = document.getElementById('main-table');
    var headers = table.querySelectorAll('th');
    var tbody = document.getElementById('tbody');
    var rows = Array.from(tbody.querySelectorAll('tr:not(.avg-row)'));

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

    var avgRow = tbody.querySelector('.avg-row');
    rows.forEach(function(r) {{ tbody.appendChild(r); }});
    if (avgRow) tbody.insertBefore(avgRow, tbody.firstChild);

    applyFilters();
  }}

  function getCellValue(row, col) {{
    var cell = row.cells[col];
    return cell ? (cell.innerText || cell.textContent).trim() : '';
  }}

  function setFilter(pos, el) {{
    activeFilter = pos;
    document.querySelectorAll('.pill').forEach(function(p) {{ p.classList.remove('active'); }});
    el.classList.add('active');
    applyFilters();
  }}

  function applyFilters() {{
    var query = document.getElementById('search').value.toLowerCase();
    var tbody = document.getElementById('tbody');
    var rows = tbody.querySelectorAll('tr');
    rows.forEach(function(row) {{
      if (row.classList.contains('avg-row')) return;
      var pos = row.getAttribute('data-pos') || '';
      var text = (row.innerText || row.textContent).toLowerCase();
      var posMatch = (activeFilter === 'ALL' || pos === activeFilter);
      var searchMatch = !query || text.includes(query);
      row.classList.toggle('hidden', !(posMatch && searchMatch));
    }});
  }}
</script>
</body>
</html>"""

    Path(output_path).write_text(html, encoding="utf-8")
    print(f"Written → {output_path}")


# ---------------------------------------------------------------------------
# Player config: Sofascore name/team keywords + PL Opta ID overrides
# ---------------------------------------------------------------------------
# These map an FPL web_name to the search keywords needed to find the player
# in Sofascore lineup data.  Add new entries here if players are missing.

# PL Opta player IDs — only needed when name-based matching is ambiguous
# (e.g. multiple players share a common surname at the same club).
PLAYER_PL_CONFIG = {
    "Gabriel":    50234,   # Gabriel Magalhães (ARS DEF), not Martinelli or Jesus
    "Thiago":     124052,  # Igor Thiago (BRE FWD), not Thiago Alcântara
    "Virgil":     5140,    # Virgil van Dijk (LIV DEF)
    "Xavi":       69274,   # Xavi Simons (TOT MID)
    "João Pedro": 72371,   # João Pedro (CHE FWD), not Pedro Neto (both "Pedro", both CHE)
}

PLAYER_SS_CONFIG = {
    # Keys are exact FPL web_name values.
    # Values are (sofascore_name_substring, sofascore_team_substring).
    # Add or update entries here whenever the top-15 changes significantly.
    "Watkins":      ("Watkins",    "Aston Villa"),
    "Gibbs-White":  ("Gibbs-White","Nottingham"),
    "Rogers":       ("Rogers",     "Chelsea"),        # transferred from Aston Villa
    "Virgil":       ("Virgil",     "Liverpool"),
    "Thiago":       ("Thiago",     "Brentford"),      # Igor Thiago
    "Mukiele":      ("Mukiele",    "Sunderland"),
    "B.Fernandes":  ("Bruno Fern", "Manchester United"),
    "Xavi":         ("Simons",     "Tottenham"),      # Xavi Simons
    "Cunha":        ("Cunha",      "Manchester United"),
    "Gabriel":      ("Magalh",     "Arsenal"),        # Gabriel Magalhães (not Gabriel Jesus)
    "Cherki":       ("Cherki",     "Manchester City"),
    "Tarkowski":    ("Tarkowski",  "Everton"),
    "Pedro Porro":  ("Porro",      "Tottenham"),
    "Haaland":       ("Haaland",        "Manchester City"),
    "O'Reilly":      ("O'Reilly",       "Manchester City"),
    "Okafor":        ("Okafor",         "Leeds"),
    "Calvert-Lewin": ("Calvert-Lewin",  "Leeds"),
    "Saliba":        ("Saliba",         "Arsenal"),
    "Semenyo":       ("Semenyo",        "Manchester City"),
    "Igor Jesus":    ("Igor Jesus",     "Nottingham"),
    "Rice":          ("Rice",           "Arsenal"),
    "Van Hecke":     ("van Hecke",      "Tottenham"),  # transferred from Brighton
    # Added for GW2 2026/27 top-15 (transferred-in list changed with the new season):
    "De Cuyper":    ("De Cuyper", "Brighton"),
    "M.Sangaré":    ("Sangare",   "Brentford"),        # Mamadou Sangaré, not Ibrahim Sangaré (NFO)
    "João Pedro":   ("João",      "Chelsea"),        # "Pedro" alone also matches Pedro Neto (CHE)
    "Calafiori":    ("Calafiori", "Arsenal"),
    "Kayode":       ("Kayode",    "Brentford"),
    "Palmer":       ("Palmer",    "Chelsea"),
    "Ødegaard":     ("degaard",   "Arsenal"),          # avoids the Ø for source-encoding safety
    "Tzolis":       ("Tzolis",    "Arsenal"),
    "Szoboszlai":   ("Szoboszlai","Liverpool"),
    "Gvardiol":     ("Gvardiol",  "Manchester City"),
    "Havertz":      ("Havertz",   "Arsenal"),
    "Guéhi":        ("Marc",      "Manchester City"),  # avoids the é; unique first name on MCI roster
    "Gakpo":        ("Gakpo",     "Liverpool"),
}


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Generate FPL transfer targets HTML table.")
    parser.add_argument("--top", type=int, default=15, help="Number of players to include (default 15)")
    parser.add_argument("--out", type=str, default=None, help="Output filename (default fpl_gw<N>.html)")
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

    print(f"Fetching top {args.top} transferred-in players…")
    players = top_transferred_in(elements, teams_by_id, args.top)

    print(f"Fetching FPLReview projected points for GW{next_gw}…")
    fplr_proj = fetch_fplreview_projections(next_gw)
    for p in players:
        p["fplr_xp"] = fplr_proj.get(p["id"], 0.0) if fplr_proj is not None else None
    if fplr_proj:
        print(f"  Loaded projections for {len(fplr_proj)} players")
    else:
        print("  xP* unavailable this run — FPLReview free projections are down (see warning above)")

    print(f"Fetching GW{next_gw} fixtures…")
    fixtures    = fetch_next_gw_fixtures(next_gw)
    fix_lookup  = build_fixture_lookup(fixtures)  # team_id -> {opponent_id, home, fdr}

    # Attach fixture info to each player (supports DGW)
    for p in players:
        fixes = fix_lookup.get(p["team_id"], [])
        p["all_fixtures"] = fixes
        if len(fixes) == 0:
            p["fixture_str"] = "BLANK"
            p["fdr"]         = None
        elif len(fixes) == 1:
            opp   = teams_by_id[fixes[0]["opponent_id"]]["short_name"]
            venue = "H" if fixes[0]["home"] else "A"
            p["fixture_str"] = f"{opp} ({venue})"
            p["fdr"]         = fixes[0]["fdr"]
        else:  # DGW
            parts = []
            for f in fixes:
                opp   = teams_by_id[f["opponent_id"]]["short_name"]
                venue = "H" if f["home"] else "A"
                parts.append(f"{opp}({venue})")
            p["fixture_str"] = " & ".join(parts)
            p["fdr"]         = min(f["fdr"] for f in fixes)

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

    print(f"Fetching touches in opposition box from PL Opta API…")
    for i, p in enumerate(players):
        pl_id = find_pl_player_id(p["name"], p["team"], pl_name_id_map)
        if pl_id:
            total_tob = fetch_player_tob(pl_id, pl_fixture_ids, pl_season_id)
            games = p.get("fpl_games", 0)
            p["tob_total"] = total_tob
            p["tob_pg"]    = round(total_tob / games, 1) if games else 0.0
            print(f"  [{i+1}/{len(players)}] {p['name']}: tob={total_tob} over {games}g = {p['tob_pg']}/g")
        else:
            p["tob_total"] = 0
            p["tob_pg"]    = 0.0
            print(f"  [{i+1}/{len(players)}] {p['name']}: ⚠ no PL ID found", file=sys.stderr)
        time.sleep(0.3)

    print("Fetching Sofascore season ID…")
    ss_season_id = fetch_ss_season_id()
    print(f"  Sofascore season ID: {ss_season_id}")

    print(f"Fetching Sofascore events for GW{gw_start}–{gw_end}…")
    ss_events = fetch_ss_events_for_rounds(ss_season_id, gw_start, gw_end)
    print(f"  Found {len(ss_events)} events")

    # Build Sofascore config for each player
    ss_players = []
    for p in players:
        cfg = PLAYER_SS_CONFIG.get(p["name"])
        if cfg:
            ss_players.append({
                "name":        p["name"],
                "ss_name_kw":  cfg[0],
                "ss_team_kw":  cfg[1],
            })
        else:
            # Fallback: use the FPL web_name and team name
            print(f"  ⚠ No Sofascore config for '{p['name']}' — using FPL name/team as fallback")
            ss_players.append({
                "name":       p["name"],
                "ss_name_kw": p["name"],
                "ss_team_kw": teams_by_id[p["team_id"]]["name"],
            })

    print(f"Fetching per-match shot stats from Sofascore for GW{gw_start}–{gw_end}…")
    shot_stats = fetch_player_shots_from_events(ss_players, ss_events)

    # Merge shot stats into player dicts
    for i, p in enumerate(players):
        ss = shot_stats.get(p["name"], {"shots": 0, "sot": 0, "games": 0})
        p["ss_games"] = ss["games"]
        p["shots_pg"] = round(ss["shots"] / ss["games"], 1) if ss["games"] else 0.0
        p["sot_pg"]   = round(ss["sot"]   / ss["games"], 1) if ss["games"] else 0.0
        p["rank"]     = i + 1

    print("Generating player insight bullets…")
    for p in players:
        p["bullets"] = generate_bullets(p, teams_by_id, next_gw)
        if p["bullets"]:
            print(f"  {p['name']}: {[t for _, t in p['bullets']]}")

    print(f"Rendering HTML → {output_file}…")
    render_html(players, next_gw, gw_start, gw_end, output_file)

    # Print summary table to stdout
    print()
    print(f"{'#':<3} {'Player':<14} {'Apps':>4} {'Sh/G':>5} {'SOT/G':>6} {'TOB/G':>6} {'Form':>6} {'xGI/G':>7} {'xP*':>5}  Fixture (FDR)")
    print("-" * 86)
    for p in players:
        apps = f"{p['ss_games']}{'⚠' if p['ss_games'] < 3 else ''}"
        fix  = p.get("fixture_str", "—")
        fdr  = str(p.get("fdr")) if p.get("fdr") is not None else "—"
        xp   = "—" if p.get("fplr_xp") is None else p["fplr_xp"]
        print(f"{p['rank']:<3} {p['name']:<14} {apps:>4} {p['shots_pg']:>5} {p['sot_pg']:>6} "
              f"{p['tob_pg']:>6} {p['form']:>6} {p['xGI_pg']:>7} {xp:>5}  {fix} ({fdr})")


if __name__ == "__main__":
    main()
