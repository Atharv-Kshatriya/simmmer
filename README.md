# Simmmer: server

Workplace heat forecasts for indoor workplaces such as kitchens, bakeries and laundries. Team SunriseCollector, GSC 2026–27.

A cheap logger (air temperature, humidity and a black globe) measures WBGT on site for a few weeks. The server learns how this site differs from the public ICON forecast. Each evening it drafts a work-rest plan for the shift-setter, and the next day it checks the forecast in public on a scoreboard.

Planning documents are in [`docs/`](docs/README.md): brief, implementation plan, architecture, build guide and physical prototype guide.

## What this repo does today

Everything on the server side is built, and the logger firmware is in [`firmware/`](firmware/README.md). Still missing: the physical loggers.

| Stage | Module | Status |
|---|---|---|
| Logger upload API (token auth, idempotent, rejects bad clocks, rate limit) | `api.py` | ✅ |
| QC of minute data → hourly WBGT (calibrated k, c, bias) | `qc.py`, `wbgt.py` | ✅ |
| ICON fetch, with fallback to the last run (≤ 30 h) and an alert | `area.py`, `jobs.py` | ✅ |
| LightGBM ICON correction: training, checks, serving | `correction.py` | ✅ code; ⏳ PoC numbers not yet compared |
| Site offset per (day type, hour), P50 and P80, hidden-data phase | `site_offset.py`, `jobs.py` | ✅ |
| Work-rest plan (moves heavy work only), holidays and off days | `plan.py`, `jobs.py` | ✅ |
| Messages in English, Hindi and Gujarati | `messages/*.yaml` | ✅ English; ⚠️ Hindi and Gujarati are **drafts** |
| Chart image and voice note from pre-recorded clips | `chart.py`, `voice.py` | ✅ code; ⏳ clips not recorded |
| Review screen: approve, edit, reject, mark forwarded, log replies | `admin.py`, `templates/admin/` | ✅ |
| Team accounts: one login per person, owners and members, record of who did what | `accounts.py`, `admin.py` | ✅ |
| Sending: assisted outbox, or WhatsApp Cloud API with buttons and webhook | `messaging.py` | ✅ code; ⏳ templates need Meta approval |
| Encrypted contacts with consent date and withdrawal | `contacts.py` | ✅ |
| Next-day scoring, public scoreboard, CSV export | `score.py`, `scoreboard.py` | ✅ |
| Logger health alerts (silent, battery, gaps, stuck globe) | `health.py`, `alerts.py` | ✅ |
| Logger calibration against a reference meter (leave-one-out) | `calibration.py` | ✅ |
| Scheduler, backups, Docker + Caddy + Postgres | `scheduler.py`, `backup.py`, `Dockerfile` | ✅ files; ⏳ not run in Docker yet |
| Printable worker colour board (A3) | `board.py` | ✅ |
| ESP32 logger firmware (SD log, upload queue, NTP, watchdog) | `firmware/` | ✅ compiles, unit-tested; ⏳ not run on a board yet |

## Setup (Windows, PowerShell)

The venv is kept outside OneDrive so that sync does not lock files.

```powershell
uv venv $HOME\.venvs\simmmer --python 3.12
$env:VIRTUAL_ENV = "$HOME\.venvs\simmmer"; uv pip install -e ".[dev,model]"
& $HOME\.venvs\simmmer\Scripts\Activate.ps1
```

Copy `.env.example` to `.env` and edit it if needed. The defaults use SQLite (`simmmer.db`).

## Try it without hardware

```powershell
simmmer demo
```

This simulates one kitchen for 35 days. The logger uploads through the real API; the model is cut off from the logger after week 3. Each evening the full pipeline runs: forecast, plan, chart, voice note (placeholder beeps), approval, assisted outbox and a reply. It writes the scoreboard, outbox, media, board and CSV export under `out/demo/`. **All numbers come from the simulator and test the software only.**

To look at the review screen on the demo data:

```powershell
$env:SIMMMER_DATABASE_URL = "sqlite:///out/demo/demo.db"
$env:SIMMMER_ADMIN_TOKEN = python -c "import secrets; print(secrets.token_urlsafe(32))"
$env:SIMMMER_ADMIN_TOKEN   # copy it: it creates the first account
simmmer serve
```

Then open http://127.0.0.1:8000/admin.

## Team accounts

- **First time:** the login page asks for the team token (`SIMMMER_ADMIN_TOKEN`) and creates your owner account. After that the token logs nobody in.
- **Add people:** *Team* → *Add a person*. Pass on the temporary password shown once; they choose their own at the first login, within 7 days.
- **Members** review plans. **Owners** also add people, give new passwords, change roles and remove access. Removing access logs the person out at once; their name stays on past plans.
- **Forgot a password:** an owner gives a new temporary one. An owner who is locked out uses the team token at `/admin/setup`, so keep the token safe and private.
- Five wrong passwords lock that account for 15 minutes. A login lasts 12 hours.

## Logger simulators in the browser

`simulator/3d/index.html` is the 3D site view: a hotel kitchen, bakery, laundry and forging workshop, each with a logger you can open up. `simulator/index.html` is the engineering view of one logger. Neither needs a build step; they follow firmware 1.0.0 and show simulated readings only. The 3D page loads its rooms from `simulator/3d/rooms`, so open it through a web server: `python -m http.server 8124` in `simulator/3d`, then http://127.0.0.1:8124.

They are live at https://simmmer-site.vercel.app (3D view) and https://simmmer-site.vercel.app/engineering. To deploy a change, from the `simulator` folder:

```powershell
vercel deploy          # preview URL, live site unchanged
vercel deploy --prod   # update https://simmmer-site.vercel.app
```

`simulator/vercel.json` makes Vercel serve the 3D page at `/` and the engineering view at `/engineering`. The first time on a new machine, install the CLI (`npm i -g vercel`), run `vercel login`, then `vercel link --project simmmer-site` in `simulator`.

## Run the tests

```powershell
python -m pytest
```

## Real deployment flow

One-off setup per site:

```powershell
simmmer init-db
simmmer contact-key                      # put the printed key in .env and keep a copy elsewhere
simmmer add-site --site-id K-03 --alias "Kitchen K-03" --city Ahmedabad --type kitchen --lat 23.02 --lon 72.57 --shift 09:00-18:00 --off-days 6 --lang gu
simmmer add-contact --site-id K-03 --phone 98XXXXXXXX --consent-date 2027-02-20
simmmer add-device --device-id SIM-03
simmmer deploy --device-id SIM-03 --site-id K-03 --start 2027-02-22T10:00+05:30 --hide-after 2027-03-15T00:00+05:30
simmmer add-closure --site-id K-03 2027-03-14 --reason Holi
```

- `add-device` prints the logger's token once; it goes in `firmware/include/simmmer_config.h`, which is git-ignored.
- Phone numbers are stored encrypted. `remove-contact` wipes a number when consent is withdrawn.

Running:

```powershell
simmmer serve        # API, WhatsApp webhook, review screen at /admin
simmmer worker       # scheduler: all the jobs below, in local time
```

| Time (IST) | Job | What it does |
|---|---|---|
| :05 every hour | `hourly_qc` | minute data → hourly WBGT |
| 16:30 | `daily` | ICON → forecast → draft plans, chart and voice note (`pending_review`) |
| 16:30–18:00 | people | review and approve at `/admin` |
| 18:00 | `send` | sends **approved** plans only; alerts on plans not approved |
| every 30 min | `post_shift` | "did you follow the plan?" 30 min after shift end |
| 01:00 | `score` | scores yesterday and rebuilds the scoreboard |
| 02:30 | `backup` | database backup, 14 days kept |
| every 30 min | `health` | logger alerts |

Run one job by hand with `simmmer run-job <name>`.

**A person approves every plan before it is sent.** With `SIMMMER_CHANNEL=assisted` (the default) the team copies the message from the review screen or `out/outbox/` and forwards it, then clicks *Mark forwarded*. With `whatsapp_cloud` the server sends it with OK / Not possible buttons and records replies from the webhook. Sending automatically is refused for draft translations and placeholder voice clips.

### Before the pilot

- **Voice clips:** `simmmer voice sheet --lang gu --out recording_gu.md` lists every clip to record (WAV, mono, 16 kHz). Put them in `voice/gu/`, then run `simmmer voice check --lang gu`. Clips are personal data and are git-ignored.
- **Translations:** a native speaker checks `messages/hi.yaml` and `gu.yaml`, then sets `reviewed: true`.
- **Correction model:** `simmmer train-correction --lat 23.02 --lon 72.57 --start 2024-03-01 --end 2026-10-31 --obs station.csv`, then set `SIMMMER_CORRECTOR=lightgbm`. Without station data it trains on ERA5, which is weaker.
- **Calibration:** after co-location, `simmmer calibrate --ref kestrel.csv --devices SIM-01,SIM-02,SIM-03 --reference-name "Kestrel 5400"`.
- **Board:** `simmmer board --lang gu hi en` writes the A3 masters; print them to PDF from a browser.
- **WhatsApp:** create the `heat_plan` and `heat_plan_followup` utility templates in Meta Business Manager (image header, body parameters, two quick-reply buttons). Point the webhook at `https://<API_DOMAIN>/v1/whatsapp/webhook`.

### Server (free, no card: Render + Supabase)

One free web service runs the API and the scheduler together, with the database on Supabase. Step by step: [`deploy/RENDER.md`](deploy/RENDER.md).

### Server (Docker)

On a cloud VM, `bash deploy/push.sh <ip>` does all of this for you: see [`deploy/README.md`](deploy/README.md) (Azure for Students). By hand:

```powershell
copy .env.example .env      # fill in POSTGRES_PASSWORD, domains, tokens, keys
docker compose up -d --build
docker compose exec api simmmer init-db
```

Caddy gets TLS certificates for `API_DOMAIN` (loggers, webhook, `/admin`) and `SCOREBOARD_DOMAIN` (static scoreboard only).

## Design rules the code enforces

- **Do no harm.** A plan only moves heavy work and adds rest and water. Lines that cut or shorten hours are rejected by an assertion.
- **Peak-safe levels.** Heat levels use P80, because correcting each hour smooths the daily peak.
- **Honest scoring.** After `hide_after` the model stops learning from the logger, but the logger keeps measuring, so the "logger gone" forecast is still checked.
- **Thresholds are screening values with a source.**
  - The high-heat line (WBGT 32) is an example from Singapore MOM's rule for outdoor work.
  - Caution (29) is a placeholder until the occupational-health adviser sets it.
  - See `simmmer/thresholds.yaml`.
- **Timestamps** are stored in UTC; local time (`SIMMMER_TZ`) is used only for shifts, plans and day boundaries.
