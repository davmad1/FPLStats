#!/usr/bin/env python3
"""
FPL Transfer Targets Table Generator
-------------------------------------
Fetches the top 15 most-transferred-in players for the current gameweek,
then builds an HTML table with:
  - GW[next] fixture + difficulty rating (FPL / Premier League Opta API)
  - Shots per game over the last 5 gameweeks (Sofascore)
  - Shots on target per game over the last 5 gameweeks (Sofascore)
  - Form (FPL — rolling last-5-GW average)
  - xGI per game over the last 5 gameweeks (FPL / Opta)

Run:
    python3 fpl_table.py            # writes fpl_gw<next>.html
    python3 fpl_table.py --top 20  # change number of players

No API keys required. All data is from public endpoints.
"""

import argparse
import json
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
            "id":           el["id"],
            "name":         el["web_name"],
            "team_id":      el["team"],
            "team":         teams_by_id[el["team"]]["short_name"],
            "pos":          pos_map.get(el["element_type"], "?"),
            "price":        el["now_cost"] / 10,
            "transfers_in": el.get("transfers_in_event", 0),
            "form":         el.get("form", "0.0"),
            "xGI_season":   float(el.get("expected_goal_involvements", 0)),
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
    """Return dict: team_id -> {opponent_short, home, fdr}."""
    # We need team short names — caller must pass teams_by_id separately
    lookup = {}
    for f in fixtures:
        h, a = f["team_h"], f["team_a"]
        lookup[h] = {"opponent_id": a, "home": True,  "fdr": f["team_h_difficulty"]}
        lookup[a] = {"opponent_id": h, "home": False, "fdr": f["team_a_difficulty"]}
    return lookup


def fetch_element_xgi_gw_range(element_id, gw_start, gw_end):
    """Return (xGI_total, games_count) for rounds in [gw_start, gw_end]."""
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
    return round(xGI, 2), games


# ---------------------------------------------------------------------------
# Premier League Opta API  (team short names for fixture display)
# ---------------------------------------------------------------------------

PL_SEASON_LABEL = "2025/26"


def fetch_pl_season_id():
    data = get(
        "https://footballapi.pulselive.com/football/competitions/1/compseasons?page=0&pageSize=10",
        PL_HEADERS,
    )
    for s in data.get("content", []):
        if s.get("label") == PL_SEASON_LABEL:
            return int(s["id"])
    raise RuntimeError(f"PL season '{PL_SEASON_LABEL}' not found — update PL_SEASON_LABEL.")


# ---------------------------------------------------------------------------
# Sofascore API
# ---------------------------------------------------------------------------

SS_TOURNAMENT_ID = 17  # Premier League
SS_SEASON_LABEL  = "25/26"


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
    totalShots and onTargetScoringAttempt across gw_start..gw_end.

    players: list of dicts with keys 'name', 'team' (short), 'ss_search' (substring to match in Sofascore name)
    Returns dict: player_name -> {shots, sot, games}
    """
    # Build a coarse team-keyword -> list of players mapping so we only
    # fetch lineups for events that could contain one of our players.
    team_to_players = {}
    for p in players:
        tk = p["ss_team_kw"]
        team_to_players.setdefault(tk, []).append(p)

    results = {p["name"]: {"shots": 0, "sot": 0, "games": 0} for p in players}

    for event in ss_events:
        # Which of our players' teams are in this event?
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
# HTML output
# ---------------------------------------------------------------------------

FDR_BG   = {1:"#00ff85", 2:"#01f9a7", 3:"#e7e7e7", 4:"#ff8060", 5:"#cc0000"}
FDR_FG   = {1:"#333",    2:"#333",    3:"#333",    4:"#fff",    5:"#fff"}


def render_html(players_data, next_gw_id, gw_start, gw_end, output_path):
    rows = ""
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
        form_val = float(p.get("form", 0))
        form_cls = "hi" if form_val >= 8 else ("md" if form_val >= 5 else "lo")
        apps     = p["ss_games"]
        apps_str = f'{apps}{"⚠" if apps < 3 else ""}'

        pos_cls = p["pos"]
        rows += f"""
    <tr>
      <td class="l rank">{p['rank']}</td>
      <td class="l">
        <span class="player">{p['name']}</span><br>
        <span class="meta">{p['team']} · <span class="pos {pos_cls}">{p['pos']}</span></span>
      </td>
      <td class="price">£{p['price']:.1f}m</td>
      <td class="green">+{p['transfers_in']:,}</td>
      <td>{fix_html}</td>
      <td>{fdr_html}</td>
      <td>{apps_str}</td>
      <td>{p['shots_pg']}</td>
      <td>{p['sot_pg']}</td>
      <td><span class="form {form_cls}">{p['form']}</span></td>
      <td>{p['xGI_pg']}</td>
    </tr>"""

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
          text-align: center; font-size: 12px; white-space: nowrap; }}
  th.l {{ text-align: left; }}
  td   {{ padding: 9px 12px; border-bottom: 1px solid #f0f0f0;
          font-size: 13px; text-align: center; white-space: nowrap; }}
  td.l {{ text-align: left; }}
  tr:last-child td {{ border-bottom: none; }}
  tr:hover td {{ background: #fafafa; }}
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
</style>
</head>
<body>
<h1>FPL GW{next_gw_id} — Most Transferred In</h1>
<p class="sub">
  Stats cover GW{gw_start}–{gw_end} only ·
  Shots &amp; SOT: Sofascore (actual per match) ·
  xGI: FPL/Opta (actual) ·
  Form: FPL rolling last-5 average
</p>
<table>
  <thead>
    <tr>
      <th class="l">#</th>
      <th class="l">Player</th>
      <th>£</th>
      <th>Transfers ▲</th>
      <th>GW{next_gw_id} Fixture</th>
      <th>FDR</th>
      <th>Apps<br><span style="font-weight:400;font-size:10px">GW{gw_start}–{gw_end}</span></th>
      <th>Shots/G</th>
      <th>SOT/G</th>
      <th>Form</th>
      <th>xGI/G</th>
    </tr>
  </thead>
  <tbody>{rows}
  </tbody>
</table>
<p class="footer">
  Sources: FPL API · Sofascore · Premier League Opta API ·
  ⚠ = fewer than 3 appearances in window, small sample
</p>
</body>
</html>"""

    Path(output_path).write_text(html, encoding="utf-8")
    print(f"Written → {output_path}")


# ---------------------------------------------------------------------------
# Player config: Sofascore name/team keywords for matching
# ---------------------------------------------------------------------------
# These map an FPL web_name to the search keywords needed to find the player
# in Sofascore lineup data.  Add new entries here if players are missing.

PLAYER_SS_CONFIG = {
    # Keys are exact FPL web_name values.
    # Values are (sofascore_name_substring, sofascore_team_substring).
    # Add or update entries here whenever the top-15 changes significantly.
    "Watkins":      ("Watkins",    "Aston Villa"),
    "Gibbs-White":  ("Gibbs-White","Nottingham"),
    "Bowen":        ("Bowen",      "West Ham"),
    "Rogers":       ("Rogers",     "Aston Villa"),
    "Virgil":       ("Virgil",     "Liverpool"),
    "Thiago":       ("Thiago",     "Brentford"),      # Igor Thiago
    "Mukiele":      ("Mukiele",    "Sunderland"),
    "B.Fernandes":  ("Bruno Fern", "Manchester United"),
    "Xavi":         ("Simons",     "Tottenham"),      # Xavi Simons
    "Cunha":        ("Cunha",      "Manchester United"),
    "Gabriel":      ("Magalh",     "Arsenal"),        # Gabriel Magalhães (not Gabriel Jesus)
    "Cherki":       ("Cherki",     "Manchester City"),
    "Mavropanos":   ("Mavropanos", "West Ham"),
    "Tarkowski":    ("Tarkowski",  "Everton"),
    "Pedro Porro":  ("Porro",      "Tottenham"),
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

    print(f"Fetching GW{next_gw} fixtures…")
    fixtures    = fetch_next_gw_fixtures(next_gw)
    fix_lookup  = build_fixture_lookup(fixtures)  # team_id -> {opponent_id, home, fdr}

    # Attach fixture info to each player
    for p in players:
        info = fix_lookup.get(p["team_id"])
        if info:
            opp_short = teams_by_id[info["opponent_id"]]["short_name"]
            venue     = "H" if info["home"] else "A"
            p["fixture_str"] = f"{opp_short} ({venue})"
            p["fdr"]         = info["fdr"]
        else:
            p["fixture_str"] = "BLANK"
            p["fdr"]         = None

    print(f"Fetching xGI for GW{gw_start}–{gw_end} from FPL…")
    for i, p in enumerate(players):
        xGI, games = fetch_element_xgi_gw_range(p["id"], gw_start, gw_end)
        p["xGI_l5"]    = xGI
        p["fpl_games"]  = games
        p["xGI_pg"]    = round(xGI / games, 2) if games else 0.0
        print(f"  [{i+1}/{len(players)}] {p['name']}: {games} games, xGI={xGI}")
        time.sleep(0.25)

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
        p["ss_games"]  = ss["games"]
        p["shots_pg"]  = round(ss["shots"] / ss["games"], 1) if ss["games"] else 0.0
        p["sot_pg"]    = round(ss["sot"]   / ss["games"], 1) if ss["games"] else 0.0
        p["rank"]      = i + 1

    print(f"Rendering HTML → {output_file}…")
    render_html(players, next_gw, gw_start, gw_end, output_file)

    # Print summary table to stdout
    print()
    print(f"{'#':<3} {'Player':<14} {'Apps':>4} {'Sh/G':>5} {'SOT/G':>6} {'Form':>6} {'xGI/G':>7}  Fixture (FDR)")
    print("-" * 68)
    for p in players:
        apps = f"{p['ss_games']}{'⚠' if p['ss_games'] < 3 else ''}"
        fix  = p.get("fixture_str", "—")
        fdr  = str(p.get("fdr")) if p.get("fdr") is not None else "—"
        print(f"{p['rank']:<3} {p['name']:<14} {apps:>4} {p['shots_pg']:>5} {p['sot_pg']:>6} "
              f"{p['form']:>6} {p['xGI_pg']:>7}  {fix} ({fdr})")


if __name__ == "__main__":
    main()
