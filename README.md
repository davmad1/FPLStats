# FPL Stats

Generates an interactive HTML table of the top transferred-in players each gameweek, with stats pulled from the last 5 gameweeks.

## Output columns

| Column | Source | Notes |
|--------|--------|-------|
| Transfers ▲ | FPL API | Transfers in during the current GW deadline window |
| GW Fixture | FPL API | Next gameweek opponent and venue (H/A) |
| FDR | Premier League Opta API | Fixture difficulty 1 (easiest) → 5 (hardest) |
| Apps | Sofascore | Appearances with >0 minutes in the last 5 GWs |
| Shots/G | Sofascore | Total shots per game, last 5 GWs |
| SOT/G | Sofascore | Shots on target per game, last 5 GWs |
| TOB/G | Premier League Opta API | Touches in opposition box per game, last 5 GWs |
| Form | FPL API | FPL rolling last-5-GW average |
| xGI/G | FPL / Opta | Expected goal involvements per game, last 5 GWs |
| xP* | FPLReview | Projected points for the next gameweek (pts90 × expected mins / 90) |

Each player also shows up to **3 insight pills** beneath their name — auto-generated from live data:
- 🔵 **DGW** — double gameweek detected (team has 2 fixtures)
- 🟡 **Injury/doubt** — FPL news field or sub-100% chance of playing
- 🟢 **Goals / assists / clean sheets / hauls** — from the stats window
- ⬜ **Price rising** — cost increased this GW

The table also shows a pinned **averages row** across all listed players, and all columns are **sortable** (click any header). A **position filter** (GKP / DEF / MID / FWD) and **player search** are available above the table.

## Usage

No API keys or dependencies required — uses only Python standard library.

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

At the start of each season, update two constants near the top of `fpl_table.py`:

```python
PL_SEASON_LABEL = "2025/26"   # Premier League Opta API season label
SS_SEASON_LABEL = "25/26"     # Sofascore season label
```

## Player name config

### Sofascore (Shots / SOT)

Sofascore player names don't always match FPL web names. The `PLAYER_SS_CONFIG` dictionary maps FPL web names to the substrings used to find each player in Sofascore lineup data:

```python
PLAYER_SS_CONFIG = {
    # "fpl_web_name": ("sofascore_name_substring", "sofascore_team_substring"),
    "Watkins": ("Watkins", "Aston Villa"),
    "Gabriel": ("Magalh",  "Arsenal"),   # distinguishes Magalhães from Jesus
    ...
}
```

If a player is missing the script falls back to their FPL name and team — a warning is printed. Add missing players to `PLAYER_SS_CONFIG` to get Shots/G and SOT/G data for them.

### Premier League Opta API (TOB/G)

TOB/G is fetched from the official PL API using per-fixture filtering. Most players are matched automatically by name and team. `PLAYER_PL_CONFIG` holds numeric PL player IDs for cases where auto-matching is ambiguous (multiple players sharing a surname at the same club):

```python
PLAYER_PL_CONFIG = {
    "Gabriel": 50234,   # Gabriel Magalhães, not Martinelli or Jesus
    "Thiago":  124052,  # Igor Thiago, not Thiago Alcântara
    "Virgil":  5140,    # Virgil van Dijk
    "Xavi":    69274,   # Xavi Simons
}
```

Add an entry here if a player's TOB/G shows 0 unexpectedly.

## Data sources

- **FPL API** — `https://fantasy.premierleague.com/api/` (unofficial, no auth required)
- **Premier League Opta API** — `https://footballapi.pulselive.com/football/` (no auth required)
- **Sofascore** — `https://api.sofascore.com/api/v1/` (no auth required)
- **FPLReview** — `https://fplreview.com/free-planner/` (no auth required; projections are server-rendered into the page HTML)
