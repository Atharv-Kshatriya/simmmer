# Simmmer: server pipeline

Workplace heat forecasts for indoor workplaces such as kitchens, bakeries and laundries. Team SunriseCollector, GSC 2026–27.

A cheap logger (air temperature, humidity and a black globe) measures WBGT on site for a few weeks. The server learns how this site differs from the public ICON forecast. Each evening it drafts a work-rest plan for the shift-setter, and the next day it checks the forecast in public on a scoreboard.

Planning documents are in [`docs/`](docs/README.md): brief, implementation plan, architecture, build guide and physical prototype guide.

## What this repo does today

| Stage | Module | Status |
|---|---|---|
| Logger upload API (token auth, idempotent, rejects bad clocks) | `simmmer/api.py` | ✅ |
| QC of minute data → hourly WBGT (calibrated k, c, bias) | `simmmer/qc.py`, `simmmer/wbgt.py` | ✅ |
| ICON fetch from Open-Meteo plus a **pluggable correction** | `simmmer/area.py` | ✅ (`NoCorrection` for now) |
| Site offset per (day type, hour), P50 and P80, hidden-data phase | `simmmer/site_offset.py`, `simmmer/jobs.py` | ✅ |
| Work-rest plan (moves heavy work only, never cuts hours) and message | `simmmer/plan.py`, `simmmer/messages/en.yaml` | ✅ English |
| Next-day scoring vs logger and vs public forecast | `simmmer/score.py` | ✅ |
| Static public scoreboard | `simmmer/scoreboard.py` | ✅ |
| LightGBM correction from the PoC | not done | ⏳ needs the PoC repo |
| Sending (WhatsApp/SMS), reply capture, voice notes, Gujarati/Hindi text | not done | ⏳ |
| Scheduler and Postgres deployment | not done | ⏳ SQLite works; Postgres driver is optional |

## Setup (Windows, PowerShell)

The venv is kept outside OneDrive so that sync does not lock files.

```powershell
uv venv $HOME\.venvs\simmmer --python 3.12
$env:VIRTUAL_ENV = "$HOME\.venvs\simmmer"; uv pip install -e ".[dev]"
& $HOME\.venvs\simmmer\Scripts\Activate.ps1
```

Copy `.env.example` to `.env` and edit it if needed. The defaults use SQLite (`simmmer.db`).

## Try it without hardware

```powershell
simmmer demo
```

This simulates one kitchen for 35 days. The logger uploads through the real API; the model is cut off from the logger after week 3. Each evening the full pipeline runs. The command prints the last evening message and the score, and writes `out/demo/scoreboard/index.html`. **All numbers come from the simulator and test the software only.**

## Run the tests

```powershell
python -m pytest
```

## Real deployment flow

```powershell
simmmer init-db
simmmer add-site --site-id K-03 --alias "Kitchen K-03" --city Ahmedabad --type kitchen --lat 23.02 --lon 72.57 --shift 09:00-18:00 --off-days 6
simmmer add-device --device-id SIM-03
simmmer deploy --device-id SIM-03 --site-id K-03 --start 2027-02-22T10:00+05:30 --hide-after 2027-03-15T00:00+05:30
simmmer serve --host 0.0.0.0 --port 8000
simmmer daily
simmmer score
```

- `add-device` prints the logger's token once; it goes in `firmware/include/config.h`, which is git-ignored.
- `daily` runs at about 16:30 IST. It fetches ICON, forecasts every active site and drafts tomorrow's plans as `pending_review`.
- `score` runs after midnight. It scores yesterday and rebuilds the scoreboard.

**A person approves every plan before it is sent.**

## Design rules the code enforces

- **Do no harm.** A plan only moves heavy work and adds rest and water. Lines that cut or shorten hours are rejected by an assertion.
- **Peak-safe levels.** Heat levels use P80, because correcting each hour smooths the daily peak.
- **Honest scoring.** After `hide_after` the model stops learning from the logger, but the logger keeps measuring, so the "logger gone" forecast is still checked.
- **Thresholds are screening values with a source.**
  - The high-heat line (WBGT 32) is an example from Singapore MOM's rule for outdoor work.
  - Caution (29) is a placeholder until the occupational-health adviser sets it.
  - See `simmmer/thresholds.yaml`.
- **Timestamps** are stored in UTC; local time (`SIMMMER_TZ`) is used only for shifts, plans and day boundaries.
