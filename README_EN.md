<p align="center">
  <img src="assets/logo.png" width="112" alt="US Stock Crash Monitor logo">
</p>

<h1 align="center">US Stock Crash Monitor</h1>

<p align="center">An explainable dual-axis, six-factor S&amp;P 500 risk dashboard calibrated for long-term DCA.</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square" alt="Python 3.10 or later">
  <img src="https://img.shields.io/badge/Streamlit-1.52%2B-FF4B4B?style=flat-square" alt="Streamlit 1.52 or later">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-65C6B0?style=flat-square" alt="MIT license"></a>
  <img src="https://img.shields.io/badge/Version-2.0-243844?style=flat-square" alt="Version 2.0">
</p>

<p align="center"><a href="README.md">简体中文</a> · <b>English</b> · <a href="docs/UI_REDESIGN.md">UI design</a> · <a href="docs/FEATURE_OPTIONS.md">Roadmap</a></p>

## Overview

US Stock Crash Monitor combines valuation, credit, Treasury, technical, and sentiment indicators into a single 0 to 100 risk score for VOO (S&P 500 ETF). Built with Python, Streamlit, and Plotly, it shows every source, observation date, staleness flag, internal axis reading, and exact arithmetic breakdown in one place.

**Version v2.0 · Dual-axis six-factor model (long-term DCA) · Light UI / VOO only** | [中文](README.md)

The score measures rule-based risk signals, not crash probability. Historical comparisons use approximate scenario parameters, not point-in-time backtests.

## Features

- **Single score with internal dual axes.** The dashboard reports one headline 0 to 100 score built from internal **Fragility** (overheating, 40% default weight) and **Stress** (crisis pressure, 60% default weight) axes. A continuous monotonic scale maps the calibrated internal `45 / 65` thresholds onto `<60` (Low), `60–<80` (Building), and `≥80` (High) for long-term DCA pacing without losing ranking precision.
- **Continuous piecewise-linear scoring.** Every factor maps continuously across breakpoints instead of jumping at hard thresholds.
- **40-year BAA10Y credit history and widening speed.** Credit risk uses FRED `BAA10Y` expanding history from 1986 blended with its 63-trading-day change (65% level, 35% velocity). The 3-year FRED `BAMLH0A0HYM2` high-yield OAS is displayed as a non-scoring reference only.
- **18-month Treasury inversion memory.** FRED `T10Y2Y` history checks whether the curve inverted below `-0.1%` within the past 18 months to separate post-inversion un-inversion from a benign flat curve.
- **Automatic fallbacks and staleness detection.** Buffett indicator falls back from GuruFocus to `^W5000 / FRED GDP`. Shiller CAPE falls back from Multpl to price-scaled scaling anchored to `baseline_history.json`. All items carry ISO `as_of` dates and flag stale readings transparently.
- **Atomic local history and aligned scenarios.** Complete automatic runs save to `risk_history.csv` by market date, model version, weights, and credit method. Historical scenarios align missing factors and evaluate both sides against the 40-year `baseline_history.json` anchor.

## Interface

The application uses a light research dashboard locked to **VOO (S&P 500 ETF)**. The top row displays the 0 to 100 headline score with 60 and 80 markers, weight coverage, and the primary driver card with Fragility, Stress, and 18-month inversion memory. The middle row pairs the price chart with the factor contribution breakdown. The bottom row shows the historical trend (with 60 and 80 reference lines), interpretation notes, and historical scenario comparisons. Weights, connections, and manual overrides live in the top **Model settings** popover, alongside dedicated factor and source views.

![VOO light dashboard with labeled test fixtures](main.png)

The screenshot uses labeled test fixtures. Live runs surface fallback sources, staleness warnings, missing core-factor alerts, demo candles, and provisional scores directly. You can also open the [interactive layout example](docs/ui-proposal.html) with synthetic data.

## Quick start

Requires Python 3.10 or later.

```bash
git clone https://github.com/middletoo/US_Stock_Crash_Monitor.git
cd US_Stock_Crash_Monitor
python -m pip install -r requirements.txt
python -m streamlit run app.py
```

Open [the local dashboard](http://localhost:8501).

Configure `FRED_API_KEY` for full mode by copying `.env.example` to `.env` and adding your free FRED API key. Full mode uses the key for `BAA10Y` 40-year history and 63-day velocity, 18-month `T10Y2Y` inversion memory, the `^W5000 / FRED GDP` Buffett fallback, and Treasury fallbacks. Without a key, `baseline_history.json` provides the offline 40-year `BAA10Y` quantile anchor, Shiller baseline, and yield inversion memory baseline; automatic credit remains missing unless you enter a manual override or set its weight to zero. The app reads `.env` from its own directory, and Git ignores that file.

### Scheduled Telegram report

With `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` in `.env`, `notifier.py` scans once every weekday at 10:00 New York time (change with `NOTIFY_TIME=HH:MM` in `.env`) using the default weights and sends the score with a per-factor breakdown to Telegram. Scores of 80 or higher start with a high-risk warning. Complete readings are also written to the official history.

```powershell
python notifier.py --now   # scan and send once now, for testing
docker compose up -d       # monitor dashboard + notifier scheduler
```

If the host sleeps through the scheduled time by more than 30 minutes, that day is skipped. Market holidays still send the last trading day's data. For a Linux server, see the [deploy guide](docs/DEPLOY.md).

## What changed in v2.0

- **Internal Fragility and Stress axes.** Buffett, Shiller, technical overheating, and sentiment greed feed Fragility (40% default). `BAA10Y` credit, Treasury spread, technical breakdown, and sentiment fear feed Stress (60% default).
- **Monotonic 60 / 80 scale.** Internal calibrated DCA thresholds (`45 / 65`) map monotonically onto familiar `60 / 80` bands and trend reference lines with zero loss in ranking accuracy.
- **Continuous scoring and stress-only floor.** Replaced step cliffs, resonance boosts, and single-factor valuation redlines. A floor (`0.90 × Stress`) applies only when Stress coverage is at least 50% and credit is present. Valuation and greed never trigger a floor.
- **Damped missing-factor handling.** Missing weights converge at 50% damping toward a neutral prior of `35` instead of amplifying remaining factors. Missing `BAA10Y` credit disables the stress floor and displays an explicit warning.
- **40-year `BAA10Y` credit signal.** Replaced FRED's 3-year truncated `BAMLH0A0HYM2` percentile with expanding `BAA10Y` history since 1986 plus 63-day widening velocity. Three-year HY OAS stays visible on the Sources page as a non-scoring reference.
- **18-month `T10Y2Y` inversion memory.** Separates post-inversion un-inversion from benign flat curves.
- **Fallback chain and staleness checks.** Added automatic `^W5000 / FRED GDP` and baseline-scaled Shiller CAPE fallbacks, structured ISO `as_of` dates, and per-source staleness limits (7 days for market, credit, yields, and sentiment; 65 days for Shiller; 180 days for Buffett).
- **Offline baseline refresh script.** Added `scripts/update_baseline.py` to regenerate `baseline_history.json` from FRED and Yale Shiller data.

## Sources and fallbacks

| Reading | Primary source | Fallback chain | Staleness limit |
|---|---|---|---|
| VOO adjusted daily bars and SMA200 | yfinance | Labeled demo chart, excluded from technical scoring and history | 7 days |
| Credit spread (`BAA10Y`) | FRED `BAA10Y` (since 1986) | Missing or manual; short or manual series use `baseline_history.json` 40-year anchor | 7 days |
| 10Y Treasury yield | yfinance `^TNX` | CNBC, Eastmoney, FRED `DGS10`, then missing or manual | 7 days |
| 2Y Treasury yield | CNBC | Eastmoney, FRED `DGS2`, then missing or manual | 7 days |
| 18-month inversion memory | FRED `T10Y2Y` | `baseline_history.json` baseline | None |
| Buffett indicator | GuruFocus | Automatic `^W5000 / FRED GDP`, then missing or manual (`NCBEILQ027S / GDP` is reference only) | 180 days |
| Shiller CAPE | Multpl | Automatic `baseline_history.json` scaled by `^GSPC` close, then missing or manual | 65 days |
| Fear & Greed | CNN dataviz | Missing or manual | 7 days |

Third-party sites may rate-limit requests, block traffic, or change markup. Market bars are adjusted daily closes, not live intraday quotes.

## Use and history rules

Adjust weights in the top **Model settings** popover. Weights normalize automatically, setting a slider to zero disables that factor, and setting all sliders to zero restores defaults.

Default weights: Buffett 10%, Shiller 15%, Credit (`BAA10Y`) 25%, Treasury spread 20%, Technical 20%, Sentiment 10% (25% total valuation; 40% Fragility and 60% Stress). Risk bands are `<60`, `60–<80`, and `≥80` (monotonically mapped from internal `45 / 65` thresholds).

Only runs with live market data, complete enabled factors, and no manual overrides write to `risk_history.csv`. Automatic fallback sources count as valid automatic recovery and still save history; stale readings trigger a warning without blocking the view. Records isolate by asset, observation date, model version, normalized weights, and credit method (`baa10y_expanding` or `baa10y_baseline`).

## Refreshing the offline baseline

The repository ships `baseline_history.json` with a 101-point 40-year `BAA10Y` quantile grid, a Shiller CAPE anchor, and the latest `T10Y2Y` inversion status. With `FRED_API_KEY` set in `.env`, refresh it by running:

```bash
python scripts/update_baseline.py
```

If Yale Shiller cannot be fetched directly, download `ie_data.xls` locally and pass its path:

```bash
python scripts/update_baseline.py --shiller-xls path/to/ie_data.xls
```

## Project layout

| File | Responsibility |
|---|---|
| `app.py` | Navigation, caching, data-quality and staleness alerts, dual-axis UI rendering |
| `risk_model.py` | v2.0 continuous dual-axis scoring, missing-factor damping, stress-only floor, scenarios |
| `data_fetcher.py` | Concurrent fetching, proxy isolation, fallback chains, structured `as_of`, staleness checks |
| `baseline_history.json` | 40-year `BAA10Y` quantile grid, Shiller anchor, and `T10Y2Y` inversion baseline |
| `scripts/update_baseline.py` | Maintenance script to refresh `baseline_history.json` |
| `risk_history.py` | Profile-isolated history persistence, file locks, and atomic writes |
| `charts.py` / `ui_theme.py` | Price chart construction and shared light theme styling |
| `tests/` | Regression suites for model, fetchers, history, charts, and Streamlit UI |

## Verification

```powershell
python -m pip install -r requirements-dev.txt
python -m pytest -v
python -m ruff check .
```

Probe live external sources using the key in `.env`:

```powershell
python data_fetcher.py
```

## Limits

The model outputs rule-based risk signals, not crash probabilities or trading instructions. A low score does not prove market safety, because exogenous shocks can trigger drawdowns from calm conditions. Historical scenario comparisons use approximate inputs evaluated on the 40-year baseline anchor, not point-in-time backtests. Valuation, credit, and sentiment describe broad U.S. market conditions rather than ETF-specific fundamentals. History accumulates while the app runs or the notifier scans with complete readings; the notifier has no trading calendar and still sends on market holidays.

See the Chinese [review](docs/2026-10-10-project-review.md) and [feature options](docs/FEATURE_OPTIONS.md) for background and candidate extensions.

For programming education and quantitative research only. Not investment advice. Licensed under [MIT](LICENSE).

## Roadmap and contributing

Candidate extensions live in [feature options](docs/FEATURE_OPTIONS.md) and [UI design](docs/UI_REDESIGN.md).

Bug reports and pull requests are welcome. Include reproduction steps, expected versus actual behavior, and dependency versions. Run `pytest` and `ruff` before submitting changes, and never put credentials in issues, logs, or commits.

Use your GitHub-provided `noreply` address for commits, and enable email privacy plus private-email push blocking in [GitHub email settings](https://github.com/settings/emails).

## Brand asset

The radar and market-line logo lives at [assets/logo.png](assets/logo.png), with prompt and usage notes in [the brand document](assets/BRAND.md).
