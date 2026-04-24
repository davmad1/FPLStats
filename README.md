# FPL Stats

Generates an HTML table of the top transferred-in players each gameweek, with stats pulled from the last 5 gameweeks.

## Output columns

| Column | Source | Notes |
|--------|--------|-------|
| Transfers ▲ | FPL API | Transfers in during the current GW deadline window |
| GW Fixture | FPL API | Next gameweek opponent and venue (H/A) |
| FDR | Premier League Opta API | Fixture difficulty 1 (easiest) → 5 (hardest) |
| Apps | Sofascore | Appearances with >0 minutes in the last 5 GWs |
| Shots/G | Sofascore | Total shots per game, last 5 GWs |
| SOT/G | Sofascore | Shots on target per game, last 5 GWs |
| Form | FPL API | FPL rolling last-5-GW average |
| xGI/G | FPL / Opta | Expected goal involvements per game, last 5 GWs |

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

Sofascore player names don't always match FPL web names. The `PLAYER_SS_CONFIG` dictionary at the bottom of `fpl_table.py` maps FPL web names to the substrings used to find each player in Sofascore lineup data:

```python
PLAYER_SS_CONFIG = {
    # "fpl_web_name": ("sofascore_name_substring", "sofascore_team_substring"),
    "Watkins": ("Watkins", "Aston Villa"),
    "Gabriel": ("Magalh",  "Arsenal"),   # distinguishes Magalhães from Jesus
    ...
}
```

If a player is missing from `PLAYER_SS_CONFIG` the script falls back to their FPL name and team, which works for most players but may fail for those with common surnames or name differences between the two platforms. A warning is printed when the fallback is used.

## Data sources

- **FPL API** — `https://fantasy.premierleague.com/api/` (unofficial, no auth required)
- **Premier League Opta API** — `https://footballapi.pulselive.com/football/` (no auth required)
- **Sofascore** — `https://api.sofascore.com/api/v1/` (no auth required)
