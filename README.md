# FPL Stats

Generates an interactive HTML page with **two top-25 leaderboards** each gameweek — most
transferred-in, and highest Effective Ownership — with stats pulled from the last 5 gameweeks.

## Live dashboard

**https://davmad1.github.io/FPLStats/** — always the latest version. A GitHub Action
([`refresh-dashboard.yml`](.github/workflows/refresh-dashboard.yml)) regenerates it every 3 hours
and publishes it to GitHub Pages; the header shows when it was last updated. To refresh on demand,
open the workflow in the Actions tab and click **Run workflow**.

## Output columns

| Column | Source | Notes |
|--------|--------|-------|
| Chance (Rise/Fall) | FPL API | FPL's own official price-change projection (`price_change_percent`); ▲ = trending toward a rise, ▼ = trending toward a fall; hover for the 3-day outlook |
| Transfers | FPL API | Transfers in during the current GW deadline window |
| EO% | Sampled from FPL API | Effective Ownership — see **Effective Ownership** below |
| GW Fixture | FPL API | Next gameweek opponent and venue (H/A) |
| FDR | FPL API | Next 5 GWs' fixture difficulty, 1 (easiest) → 5 (hardest); hover a box for the opponent (CAPS = home, lowercase = away) |
| Apps | FPL API | Appearances with >0 minutes in the stats window |
| Shots/G | Premier League Opta API | Total shots per game, stats window |
| SOT/G | Premier League Opta API | Shots on target per game, stats window |
| TOB/G | Premier League Opta API | Touches in opposition box per game, stats window |
| Form | FPL API | FPL rolling last-5-GW average |
| xGI/G | FPL / Opta | Expected goal involvements per game, stats window |

Shots/G, SOT/G and TOB/G all come from a single per-player PL Opta API call — no extra requests
per stat. "Stats window" is normally the last 5 gameweeks, but see **New season setup** below for
why it's smaller early in a season. Hovering a player's name shows their actual points in each GW
of the stats window.

Each player also shows up to **3 insight pills** beneath their name — auto-generated from live data:
- 🔵 **DGW** — double gameweek detected (team has 2 fixtures)
- 🟡 **Injury/doubt** — FPL news field or sub-100% chance of playing
- 🟢 **Goals / assists / clean sheets / hauls** — from the stats window
- ⬜ **Price rising** — cost increased this GW

The page has a **toggle** between the two top-25 lists (Most Transferred In / Highest Effective
Ownership) — these are genuinely different player sets, not just a re-sort. Each list has its own
pinned **averages row** (frozen under the header while scrolling), **pagination** (10 rows/page),
and all columns are **sortable** (click any header). A **position filter** (GKP / DEF / MID / FWD)
and **player search** are available above the table.

## Effective Ownership (EO)

FPL's public API doesn't expose captaincy data directly, so EO is estimated the same way trackers
like LiveFPL/FotPrem do: sample the picks of the top-ranked managers in FPL's global "Overall"
classic league (id 314) for the current (already-locked) gameweek, and tally:

```
EO% = (managers who own the player + who captained them + who triple-captained them)
      ÷ sampled managers × 100
```

A pick's `multiplier` is 2 for a normal captain and 3 for a triple captain, so no separate chip
lookup is needed. Accuracy scales with sample size — see `--eo-sample` below — at the cost of
runtime (~10-15s per 300 managers sampled, fetched concurrently).

## Usage

No API keys or third-party dependencies required — uses only the Python standard library
(`urllib`, `concurrent.futures`) to call the FPL and Premier League Opta JSON APIs directly. No
browser automation or page scraping.

```bash
python3 fpl_table.py
```

This auto-detects the current and next gameweek from the FPL API and writes `fpl_gw<N>.html` to the current directory.

### Options

```
--top N          Number of players per list (default: 25)
--out FILE       Output filename (default: fpl_gw<N>.html)
--eo-sample N    Managers sampled from FPL's 'Overall' league for Effective Ownership
                 (default: 300; higher = slower but more accurate)
```

Examples:

```bash
python3 fpl_table.py --top 20
python3 fpl_table.py --out my_table.html
python3 fpl_table.py --eo-sample 500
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
filtering, in a single call per player. Players are matched by Opta code, which FPL (`opta_code`)
and the PL API (`altIds.opta`) share. `PLAYER_PL_CONFIG` and then accent-insensitive name matching
are fallbacks for players missing from that list. The config holds numeric PL player IDs for
ambiguous names:

```python
PLAYER_PL_CONFIG = {
    "Gabriel":    50234,   # Gabriel Magalhães, not Martinelli or Jesus
    "Thiago":     124052,  # Igor Thiago, not Thiago Alcântara
    "Virgil":     5140,    # Virgil van Dijk
    "Xavi":       69274,   # Xavi Simons
    "João Pedro": 72371,   # not Pedro Neto — both "Pedro", both Chelsea
}
```

A player with no match shows "—" (and is left out of the averages) rather than 0, and the console
warns `⚠ no PL ID found` — add an entry here if that happens.

## Data sources

- **FPL API** — `https://fantasy.premierleague.com/api/` (unofficial, no auth required)
- **Premier League Opta API** — `https://footballapi.pulselive.com/football/` (no auth required)

Earlier versions of this script pulled Shots/SOT from Sofascore and xP from FPLReview's free
planner. Both were dropped in favor of first-party data already covered above:
Sofascore blocks plain scripted HTTP clients (confirmed 403 with full browser headers over both
IPv4/IPv6 on a residential connection — client fingerprinting, not an IP or header issue) while the
same PL Opta endpoint already used for TOB/G turns out to also carry `total_scoring_att` and
`ontarget_scoring_att` per fixture, so Shots/SOT ride along for free. The FPLReview xP column
was later replaced with FPL's `ep_next`, then removed: for most players it just equals Form.
