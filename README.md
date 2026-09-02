# FPL Stats

Generates an interactive HTML table of the top transferred-in players each gameweek, with stats pulled from the last 5 gameweeks.

## Output columns

| Column | Source | Notes |
|--------|--------|-------|
| Transfers ▲ | FPL API | Transfers in during the current GW deadline window |
| GW Fixture | FPL API | Next gameweek opponent and venue (H/A) |
| FDR | FPL API | Next 5 GWs' fixture difficulty, 1 (easiest) → 5 (hardest); hover a box for the opponent (CAPS = home, lowercase = away) |
| Apps | FPL API | Appearances with >0 minutes in the stats window |
| Shots/G | Premier League Opta API | Total shots per game, stats window |
| SOT/G | Premier League Opta API | Shots on target per game, stats window |
| TOB/G | Premier League Opta API | Touches in opposition box per game, stats window |
| Form | FPL API | FPL rolling last-5-GW average |
| xGI/G | FPL / Opta | Expected goal involvements per game, stats window |
| xP* | FPL API | FPL's own official next-gameweek point projection (`ep_next`) |

Shots/G, SOT/G and TOB/G all come from a single per-player PL Opta API call — no extra requests
per stat. "Stats window" is normally the last 5 gameweeks, but see **New season setup** below for
why it's smaller early in a season.

Each player also shows up to **3 insight pills** beneath their name — auto-generated from live data:
- 🔵 **DGW** — double gameweek detected (team has 2 fixtures)
- 🟡 **Injury/doubt** — FPL news field or sub-100% chance of playing
- 🟢 **Goals / assists / clean sheets / hauls** — from the stats window
- ⬜ **Price rising** — cost increased this GW

The table also shows a pinned **averages row** across all listed players, and all columns are **sortable** (click any header). A **position filter** (GKP / DEF / MID / FWD) and **player search** are available above the table.

## Usage

No API keys, third-party dependencies, or browser automation required — uses only the Python
standard library to call the FPL and Premier League Opta JSON APIs directly.

```bash
python3 fpl_table.py
```

This auto-detects the current and next gameweek from the FPL API and writes `fpl_gw<N>.html` to the current directory.

### Options

```
--top N      Number of players to include (default: 15)
--out FILE   Output filename (default: fpl_gw<N>.html)
```

Examples:

```bash
python3 fpl_table.py --top 20
python3 fpl_table.py --out my_table.html
```

## New season setup

At the start of each season, update the constant near the top of `fpl_table.py`:

```python
PL_SEASON_LABEL = "English Premier League Season 2026/2027"   # Premier League Opta API season label
```

Don't assume the label format carries over from last season — check the actual API response each
time (`GET .../competitions/1/compseasons?page=0&pageSize=10`, matched on the exact `label` string).
The newest PL Opta season has shown up with a verbose label (`"English Premier League Season
2026/2027"`) while every prior season used the short form (`"2025/26"`). `fetch_pl_season_id` only
reads the first 10 rows — confirm the new season is on that page before relying on it.

At GW2 (and any early gameweek), `gw_start = max(1, current_gw - 4)` collapses the "last 5 GWs"
window to just 1–2 real gameweeks. The HTML output already surfaces this (an amber banner plus the
sub-header and Apps column header spell out the actual window) — don't read the early-season table
as a 5-game trend.

## Player name config

Shots/G, SOT/G and TOB/G are all fetched from the official PL Opta API using per-fixture
filtering, in a single call per player. Most players are matched automatically by name and team.
`PLAYER_PL_CONFIG` holds numeric PL player IDs for cases where auto-matching is ambiguous (multiple
players sharing a surname, or even just a shared name token like "Pedro", at the same club):

```python
PLAYER_PL_CONFIG = {
    "Gabriel":    50234,   # Gabriel Magalhães, not Martinelli or Jesus
    "Thiago":     124052,  # Igor Thiago, not Thiago Alcântara
    "Virgil":     5140,    # Virgil van Dijk
    "Xavi":       69274,   # Xavi Simons
    "João Pedro": 72371,   # not Pedro Neto — both "Pedro", both Chelsea
}
```

Add an entry here if a player's Shots/G, SOT/G or TOB/G show 0 unexpectedly, or the console warns
`⚠ no PL ID found`.

## Data sources

- **FPL API** — `https://fantasy.premierleague.com/api/` (unofficial, no auth required)
- **Premier League Opta API** — `https://footballapi.pulselive.com/football/` (no auth required)

Earlier versions of this script pulled Shots/SOT from Sofascore and xP from FPLReview's free
planner. Both were dropped in favor of first-party data already covered above:
Sofascore blocks plain scripted HTTP clients (confirmed 403 with full browser headers over both
IPv4/IPv6 on a residential connection — client fingerprinting, not an IP or header issue) while the
same PL Opta endpoint already used for TOB/G turns out to also carry `total_scoring_att` and
`ontarget_scoring_att` per fixture, so Shots/SOT ride along for free. FPLReview's free planner
became a Patreon-gated client-rendered app; FPL's own bootstrap API already ships `ep_next` — its
official next-gameweek point projection — for every player, so no scraping is needed there either.
