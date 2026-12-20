# Simmmer: BUILD_GUIDE.md

How to build the Simmmer software stack from zero: **firmware → ingest server → WBGT pipeline → forecast models → plan and delivery → scoreboard**.

For the hardware build (soldering, globe, shield, enclosure, calibration rig), see [PHYSICAL_PROTOTYPE_GUIDE.md](PHYSICAL_PROTOTYPE_GUIDE.md). For how the pieces fit, see [03_ARCHITECTURE.md](03_ARCHITECTURE.md).

> **Status:** everything here is the *planned* build. The code below is a working starting skeleton, not tested production code. Run it, test it and adapt it.

---

## Contents

1. [Prerequisites](#1-prerequisites)
2. [Repository setup](#2-repository-setup)
3. [Firmware (ESP32)](#3-firmware-esp32)
4. [Server: database and ingest API](#4-server-database-and-ingest-api)
5. [Processing and QC](#5-processing-and-qc)
6. [WBGT estimation](#6-wbgt-estimation)
7. [Area forecast: live correction](#7-area-forecast-live-correction)
8. [Site offset model](#8-site-offset-model)
9. [Plan generator](#9-plan-generator)
10. [Delivery: message, voice note, board](#10-delivery-message-voice-note-board)
11. [Scoring and scoreboard](#11-scoring-and-scoreboard)
12. [Scheduler](#12-scheduler)
13. [Calibration workflow (software side)](#13-calibration-workflow-software-side)
14. [Testing](#14-testing)
15. [Deployment and operations runbook](#15-deployment-and-operations-runbook)

---

## 1. Prerequisites

| Tool | Version | Used for |
|---|---|---|
| Git | any | Version control |
| Python | 3.11+ | Server, models, scripts |
| VS Code + **PlatformIO** extension | latest | ESP32 firmware |
| CP210x or CH340 USB driver | — | Flashing the ESP32 (which one depends on the board's USB chip) |
| Docker + Docker Compose | latest | Running the server stack |
| ffmpeg | any | Voice-note stitching |
| A small VM | 1 vCPU / 1–2 GB RAM | Hosting (any provider; a free tier is fine for the pilot) |
| A domain or subdomain | — | HTTPS for logger uploads and the scoreboard |

Python packages (in `requirements.txt`):
```
fastapi uvicorn[standard] psycopg[binary] pydantic
pandas numpy scipy lightgbm requests
pydub jinja2 pyyaml
pytest
```

---

## 2. Repository setup

Start from the existing repo, which already has `prototype/` and `hardware/bom/BOM.md`.

```bash
git checkout -b pilot-build
mkdir -p firmware server/{api,worker,db} models delivery/{templates,voice,board} scoreboard docs
cp path/to/simmmer-docs/*.md docs/
python -m venv .venv && source .venv/bin/activate    # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

**Rule:** never commit secrets. Add to `.gitignore`:
```
.env
firmware/include/config.h
*.pem
```

---

## 3. Firmware (ESP32)

> **The working firmware is now in [`firmware/`](../firmware/README.md).** This section is the original design sketch. The real code adds: clock sync before logging after a power loss, a row counter that survives power loss, a cap on rows sent per wake, HTTP timeouts, a low-battery Wi-Fi guard, a watchdog, a no-sensor test build and laptop unit tests. Flash from `firmware/`, not from the code below. The settings file is now `firmware/include/simmmer_config.h` (a plain `config.h` clashes with headers inside the ESP32 framework).

### 3.1 PlatformIO project

`firmware/platformio.ini`
```ini
[env:esp32dev]
platform = espressif32
board = esp32dev
framework = arduino
monitor_speed = 115200
lib_deps =
    adafruit/Adafruit SHT31 Library
    paulstoffregen/OneWire
    milesburton/DallasTemperature
    adafruit/RTClib
build_flags =
    -DFW_VERSION=\"1.0.0\"
```

### 3.2 Secrets file (not committed)

`firmware/include/config.h`. Keep a `config.example.h` in git with dummy values.
```cpp
#pragma once
#define DEVICE_ID     "SIM-07"
#define DEVICE_TOKEN  "replace-with-32+-random-chars"
#define WIFI_SSID     "site-or-hotspot-ssid"
#define WIFI_PASS     "password"
#define API_URL       "https://api.your-domain.example/v1/readings"
// ISRG Root X1 (Let's Encrypt root), paste the PEM between the quotes
static const char ROOT_CA[] = R"(-----BEGIN CERTIFICATE-----
...
-----END CERTIFICATE-----)";
```

Generate a token per device: `python -c "import secrets; print(secrets.token_urlsafe(32))"`.

### 3.3 Pin map (must match the hardware guide)

| Signal | ESP32 GPIO | Notes |
|---|---|---|
| I²C SDA (SHT31-D, DS3231) | 21 | Shared bus |
| I²C SCL | 22 | |
| 1-Wire (DS18B20 globe probe) | 4 | **4.7 kΩ pull-up to 3.3 V** |
| SD CS | 5 | VSPI |
| SD SCK / MISO / MOSI | 18 / 19 / 23 | VSPI |
| Battery sense | 34 | 100 k / 100 k divider (ADC1, input only) |

### 3.4 Firmware logic

```
wake (timer, every 60 s)
 ├─ read DS18B20 (globe), SHT31-D (air, RH), DS3231 (time), battery voltage
 ├─ append one CSV row to /YYYYMMDD.csv   (permanent log)
 ├─ append the same row to /outbox.csv    (upload queue)
 ├─ every 15th wake: connect Wi-Fi (10 s timeout)
 │     ├─ NTP → correct the DS3231
 │     └─ POST the outbox in chunks of 200 rows; advance /outbox.pos on 2xx only
 └─ deep sleep for (60 s − time spent)
```

`firmware/src/main.cpp`
```cpp
#include <Arduino.h>
#include <Wire.h>
#include <SPI.h>
#include <SD.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <Adafruit_SHT31.h>
#include <OneWire.h>
#include <DallasTemperature.h>
#include <RTClib.h>
#include <time.h>
#include "config.h"

#define PIN_ONEWIRE   4
#define PIN_SD_CS     5
#define PIN_VBAT      34
#define SAMPLE_S      60
#define UPLOAD_EVERY  15
#define CHUNK_ROWS    200

RTC_DATA_ATTR uint32_t seq = 0;          // survives deep sleep, resets on power loss

Adafruit_SHT31 sht;
OneWire ow(PIN_ONEWIRE);
DallasTemperature globe(&ow);
RTC_DS3231 rtc;

static String iso(const DateTime& t) {
  char b[21];
  snprintf(b, sizeof b, "%04d-%02d-%02dT%02d:%02d:%02dZ",
           t.year(), t.month(), t.day(), t.hour(), t.minute(), t.second());
  return String(b);
}

static float readVbat() {                 // 100k/100k divider → ×2
  return analogReadMilliVolts(PIN_VBAT) * 2.0f / 1000.0f;
}

static void appendLine(const char* path, const String& line) {
  File f = SD.open(path, FILE_APPEND);
  if (f) { f.println(line); f.close(); }
}

static size_t readPos() {
  File p = SD.open("/outbox.pos", FILE_READ);
  if (!p) return 0;
  size_t v = p.readStringUntil('\n').toInt();
  p.close();
  return v;
}

static void writePos(size_t v) {
  File p = SD.open("/outbox.pos", FILE_WRITE);   // FILE_WRITE truncates on ESP32
  if (p) { p.println(v); p.close(); }
}

static bool wifiConnect(uint32_t timeoutMs) {
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  uint32_t t0 = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t0 < timeoutMs) delay(200);
  return WiFi.status() == WL_CONNECTED;
}

static void syncRtc() {
  configTime(0, 0, "pool.ntp.org", "time.google.com");
  struct tm tmv;
  if (getLocalTime(&tmv, 5000)) {
    rtc.adjust(DateTime(tmv.tm_year + 1900, tmv.tm_mon + 1, tmv.tm_mday,
                        tmv.tm_hour, tmv.tm_min, tmv.tm_sec));
  }
}

static bool uploadOutbox() {
  File f = SD.open("/outbox.csv", FILE_READ);
  if (!f) return true;                      // nothing queued
  f.seek(readPos());
  WiFiClientSecure cli;
  cli.setCACert(ROOT_CA);
  while (f.available()) {
    String body = "{\"device_id\":\"" DEVICE_ID "\",\"rows\":[";
    int n = 0;
    while (f.available() && n < CHUNK_ROWS) {
      String l = f.readStringUntil('\n'); l.trim();
      if (!l.length()) continue;
      if (n++) body += ',';
      body += '"'; body += l; body += '"';
    }
    body += "]}";
    HTTPClient http;
    http.begin(cli, API_URL);
    http.addHeader("Content-Type", "application/json");
    http.addHeader("Authorization", "Bearer " DEVICE_TOKEN);
    int code = http.POST(body);
    http.end();
    if (code < 200 || code >= 300) { f.close(); return false; }   // retry next cycle
    writePos(f.position());
  }
  f.close();
  SD.remove("/outbox.csv");
  SD.remove("/outbox.pos");
  return true;
}

void setup() {
  uint32_t t0 = millis();
  Serial.begin(115200);
  Wire.begin(21, 22);
  bool shtOk = sht.begin(0x44);
  globe.begin();
  globe.setResolution(12);
  bool rtcOk = rtc.begin();
  bool sdOk  = SD.begin(PIN_SD_CS);

  globe.requestTemperatures();             // ~750 ms at 12-bit
  float tg = globe.getTempCByIndex(0);
  if (tg == DEVICE_DISCONNECTED_C) tg = NAN;
  float ta = shtOk ? sht.readTemperature() : NAN;
  float rh = shtOk ? sht.readHumidity()    : NAN;
  DateTime now = rtcOk ? rtc.now() : DateTime((uint32_t)0);

  String row = String(DEVICE_ID) + "," + String(seq) + "," + iso(now) + "," +
               String(ta, 2) + "," + String(rh, 1) + "," + String(tg, 2) + "," +
               String(readVbat(), 2) + "," + FW_VERSION;
  Serial.println(row);

  if (sdOk) {
    char daily[16];
    snprintf(daily, sizeof daily, "/%04d%02d%02d.csv", now.year(), now.month(), now.day());
    appendLine(daily, row);
    appendLine("/outbox.csv", row);
  }
  seq++;

  if (sdOk && seq % UPLOAD_EVERY == 0) {
    if (wifiConnect(10000)) { syncRtc(); uploadOutbox(); }
    WiFi.disconnect(true);
    WiFi.mode(WIFI_OFF);
  }

  uint32_t spentMs = millis() - t0;
  uint64_t sleepUs = (spentMs < SAMPLE_S * 1000UL)
                         ? (uint64_t)(SAMPLE_S * 1000UL - spentMs) * 1000ULL
                         : 1000000ULL;
  esp_sleep_enable_timer_wakeup(sleepUs);
  esp_deep_sleep_start();
}

void loop() {}
```

### 3.5 Build, flash, verify

```bash
cd firmware
pio run                     # compile
pio run -t upload           # flash (hold BOOT if upload stalls on "Connecting...")
pio device monitor          # expect one CSV row every 60 s
```

**Bench check:** the rows show sensible Ta/RH (room values), Tg close to Ta indoors, vbat 3.6–4.2 V, and the time stamp in **UTC**. Pull the SD card after an hour and confirm ~60 rows in today's file.

### 3.6 Known firmware gotchas
- **First boot time:** a new DS3231 starts at 2000-01-01. Run one upload cycle on Wi-Fi to NTP-sync it before deployment.
- **The SD card must be FAT32.** 16 GB cards are fine. Format with the SD Association formatter.
- **Wi-Fi at the site:** if there's none, the logger still logs to SD. Collect weekly, or connect through the shift-setter's phone hotspot (save that SSID in `config.h`).
- Version every flash (`FW_VERSION`). It is recorded in every row.

---

## 4. Server: database and ingest API

### 4.1 Schema

`server/db/schema.sql`
```sql
create table device (
  device_id   text primary key,
  token_hash  text not null,
  fw          text,
  calibration jsonb default '{}'::jsonb
);

create table site (
  site_id      text primary key,
  alias        text not null,           -- public name, e.g. "Kitchen K-03"
  city         text not null,
  site_type    text not null,           -- kitchen | bakery | laundry | workshop | construction
  indoor       boolean not null default true,
  lat          double precision not null,
  lon          double precision not null,
  language     text not null,           -- e.g. gu, hi, bho
  shift_start  time not null,
  shift_end    time not null,
  off_days     int[] default '{}',      -- 0=Mon … 6=Sun
  threshold_profile text not null default 'screening_v0'
);

create table deployment (
  id          serial primary key,
  device_id   text references device,
  site_id     text references site,
  start_ts    timestamptz not null,
  end_ts      timestamptz,
  height_m    real,
  hide_after  timestamptz,              -- weeks-not-forever: model stops seeing data after this
  photo_ref   text
);

create table reading_raw (
  device_id text references device,
  ts_utc    timestamptz,
  seq       int,
  ta real, rh real, tg real, vbat real,
  fw text,
  primary key (device_id, ts_utc)
);

create table reading_hourly (
  site_id text references site,
  hour_ts timestamptz,
  ta real, rh real, tg real, tg_max real,
  tpwb real, tnwb real, wbgt real, wbgt_max real,
  n int, qc text,
  primary key (site_id, hour_ts)
);

create table area_forecast (
  site_id text references site,
  run_ts timestamptz, valid_ts timestamptz,
  model text,
  t real, td real, rh real, wind real, swrad real, cloud real,
  t_corr real, td_corr real, wbgt_area real,
  primary key (site_id, run_ts, valid_ts)
);

create table site_forecast (
  site_id text references site,
  issued_ts timestamptz, valid_ts timestamptz,
  wbgt_p50 real, wbgt_p80 real, level text,
  used_logger boolean, model_ver text,
  primary key (site_id, issued_ts, valid_ts)
);

create table plan (
  id serial primary key,
  site_id text references site,
  for_date date not null,
  level_max text, hot_window text,
  lines jsonb, message_text text, audio_ref text,
  approved_by text, sent_ts timestamptz,
  unique (site_id, for_date)
);

create table reply (
  id serial primary key,
  plan_id int references plan,
  phase text check (phase in ('pre','post')),
  value text check (value in ('ok','not_possible')),
  reason text,
  ts timestamptz default now()
);

create table score (
  site_id text references site,
  day date, lead_d int,
  fc_p50_max real, fc_p80_max real, obs_max real, public_max real,
  abs_err real, public_abs_err real,
  high_fc boolean, high_obs boolean,
  primary key (site_id, day, lead_d)
);

-- personal data: kept apart, encrypted at application level, never exposed publicly
create table contact (
  id serial primary key,
  site_id text references site,
  role text,                -- shift_setter
  phone_enc bytea not null,
  language text,
  consent_ts timestamptz not null
);
```

### 4.2 Ingest API

`server/api/main.py`
```python
import csv, io, os, hashlib, math, datetime as dt
import psycopg
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

app = FastAPI(title="Simmmer ingest")
DB = os.environ["DATABASE_URL"]

class Batch(BaseModel):
    device_id: str
    rows: list[str]          # CSV lines exactly as written to the SD card

def _num(x: str):
    try:
        v = float(x)
        return None if math.isnan(v) else v
    except ValueError:
        return None

def _auth(cur, device_id: str, authorization: str | None):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "missing token")
    h = hashlib.sha256(authorization[7:].encode()).hexdigest()
    cur.execute("select 1 from device where device_id=%s and token_hash=%s", (device_id, h))
    if cur.fetchone() is None:
        raise HTTPException(403, "bad token")

@app.post("/v1/readings")
def ingest(batch: Batch, authorization: str | None = Header(None)):
    now = dt.datetime.now(dt.timezone.utc)
    accepted = 0
    with psycopg.connect(DB) as con, con.cursor() as cur:
        _auth(cur, batch.device_id, authorization)
        for rec in csv.reader(io.StringIO("\n".join(batch.rows))):
            if len(rec) != 8 or rec[0] != batch.device_id:
                continue
            dev, seq, ts, ta, rh, tg, vbat, fw = rec
            t = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
            if t > now + dt.timedelta(minutes=5) or t.year < 2026:   # future or unsynced RTC
                continue
            cur.execute(
                """insert into reading_raw (device_id, ts_utc, seq, ta, rh, tg, vbat, fw)
                   values (%s,%s,%s,%s,%s,%s,%s,%s) on conflict do nothing""",
                (dev, t, int(seq), _num(ta), _num(rh), _num(tg), _num(vbat), fw))
            accepted += cur.rowcount
    return {"accepted": accepted}

@app.get("/healthz")
def health():
    return {"ok": True}
```

Register a device:
```bash
TOKEN=$(python -c "import secrets;print(secrets.token_urlsafe(32))")
HASH=$(python -c "import hashlib,sys;print(hashlib.sha256(sys.argv[1].encode()).hexdigest())" "$TOKEN")
psql "$DATABASE_URL" -c "insert into device(device_id, token_hash) values ('SIM-07', '$HASH')"
echo "put this in config.h: $TOKEN"
```

Test without hardware:
```bash
curl -X POST https://api.your-domain.example/v1/readings \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"device_id":"SIM-07","rows":["SIM-07,1,2027-01-05T06:00:00Z,29.1,45.0,33.2,3.98,1.0.0"]}'
# → {"accepted":1}   (send again → {"accepted":0}: idempotent)
```

### 4.3 Docker Compose

`server/docker-compose.yml`
```yaml
services:
  db:
    image: postgres:16
    environment:
      POSTGRES_PASSWORD: ${PGPASSWORD}
      POSTGRES_DB: simmmer
    volumes: [pgdata:/var/lib/postgresql/data, ./db/schema.sql:/docker-entrypoint-initdb.d/01.sql]
    restart: unless-stopped
  api:
    build: ./api
    environment:
      DATABASE_URL: postgresql://postgres:${PGPASSWORD}@db/simmmer
    depends_on: [db]
    restart: unless-stopped
  worker:
    build: ./worker
    environment:
      DATABASE_URL: postgresql://postgres:${PGPASSWORD}@db/simmmer
      TZ: Asia/Kolkata
    volumes: [../models:/app/models, ../delivery:/app/delivery, ../scoreboard/out:/app/out]
    depends_on: [db]
    restart: unless-stopped
  caddy:
    image: caddy:2
    ports: ["80:80", "443:443"]
    volumes: [./Caddyfile:/etc/caddy/Caddyfile, ../scoreboard/out:/srv/scoreboard, caddy:/data]
    restart: unless-stopped
volumes: { pgdata: {}, caddy: {} }
```

`server/Caddyfile`
```
api.your-domain.example {
    reverse_proxy api:8000
}
heat.your-domain.example {
    root * /srv/scoreboard
    file_server
}
```

`server/api/Dockerfile`
```dockerfile
FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir fastapi "uvicorn[standard]" "psycopg[binary]" pydantic
COPY main.py .
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
```

---

## 5. Processing and QC

`models/qc.py`: runs hourly. It turns raw minute rows into hourly site rows.
```python
import numpy as np, pandas as pd

LIMITS = {"ta": (-5, 60), "rh": (1, 100), "tg": (-5, 80)}

def qc_minutes(df: pd.DataFrame) -> pd.DataFrame:
    """df: index ts_utc (minute), cols ta, rh, tg. Bad values → NaN."""
    out = df.copy()
    for col, (lo, hi) in LIMITS.items():
        out.loc[(out[col] < lo) | (out[col] > hi), col] = np.nan
        out.loc[out[col].diff().abs() > 5, col] = np.nan                 # >5 units per minute = spike
        stuck = out[col].groupby((out[col] != out[col].shift()).cumsum()).transform("size") >= 30
        out.loc[stuck, col] = np.nan                                      # 30 identical in a row
    return out

def to_hourly(df: pd.DataFrame) -> pd.DataFrame:
    g = df.resample("1h")
    h = g.mean()
    h["tg_max"] = g["tg"].max()
    h["n"] = g["ta"].count()
    h["qc"] = np.where(h["n"] >= 45, "ok", "sparse")
    return h
```
Map device to site through the `deployment` row that is active at each timestamp.

---

## 6. WBGT estimation

WBGT formulas (US OSHA Technical Manual, Sec. III Ch. 4):

- **Indoors / no sun:** `WBGT = 0.7·Tnwb + 0.3·Tg`
- **Outdoors in sun:** `WBGT = 0.7·Tnwb + 0.2·Tg + 0.1·Ta`

The logger does **not** measure the natural wet-bulb temperature `Tnwb`, the term with the 0.7 weight. We estimate it in two steps:

1. **Psychrometric wet-bulb `Tpwb`** from Ta and RH (Stull 2011). This is a *lower bound*: in still air and under radiant heat, a real natural wet-bulb reads **higher**, so using `Tpwb` alone **under-reads WBGT**, which gives false safety.
2. **Correction** `Tnwb ≈ Tpwb + k·(Tg − Ta) + c`, with `k` and `c` **fitted against the reference meter** in the co-location week (§13). Report the fit error. This is the error the deck promises to publish.

`models/wbgt.py`
```python
import numpy as np

def wet_bulb_stull(ta, rh):
    """Psychrometric wet-bulb (°C). Stull 2011, J. Appl. Meteor. Climatol.
    Valid for RH 5–99 %, Ta −20…50 °C, near sea-level pressure. Error ~±1 °C."""
    ta, rh = np.asarray(ta, float), np.asarray(rh, float)
    return (ta * np.arctan(0.151977 * np.sqrt(rh + 8.313659))
            + np.arctan(ta + rh) - np.arctan(rh - 1.676331)
            + 0.00391838 * rh ** 1.5 * np.arctan(0.023101 * rh)
            - 4.686035)

def natural_wet_bulb(ta, rh, tg, k=0.0, c=0.0):
    """Approximate natural wet-bulb. k, c come from co-location calibration.
    k=c=0 returns the psychrometric wet-bulb (known to under-read)."""
    return wet_bulb_stull(ta, rh) + k * (np.asarray(tg) - np.asarray(ta)) + c

def wbgt(ta, rh, tg, indoor=True, k=0.0, c=0.0):
    tnwb = natural_wet_bulb(ta, rh, tg, k, c)
    if indoor:
        return 0.7 * tnwb + 0.3 * np.asarray(tg)
    return 0.7 * tnwb + 0.2 * np.asarray(tg) + 0.1 * np.asarray(ta)

def rh_from_dewpoint(t, td):
    """Magnus formula (Alduchov & Eskridge coefficients)."""
    a, b = 17.625, 243.04
    return 100 * np.exp(a * td / (b + td)) / np.exp(a * t / (b + t))
```

### 6.1 Optional: convert the 50 mm globe to a standard 150 mm globe

WBGT limits assume a **150 mm** globe. A 50 mm globe responds faster but couples more to the air. ISO 7726 links the globe reading to mean radiant temperature (MRT), so you can convert:

```python
from scipy.optimize import brentq

def mrt_from_globe(tg, ta, v, d, eps=0.95):
    """ISO 7726 forced convection. v = air speed (m/s), d = globe diameter (m)."""
    return ((tg + 273.15) ** 4 + 1.1e8 * v ** 0.6 / (eps * d ** 0.4) * (tg - ta)) ** 0.25 - 273.15

def globe_equivalent(tg_small, ta, v=0.2, d_small=0.05, d_std=0.15, eps=0.95):
    mrt = mrt_from_globe(tg_small, ta, v, d_small, eps)
    f = lambda tg: mrt_from_globe(tg, ta, v, d_std, eps) - mrt
    return brentq(f, ta - 20, ta + 80)
```

Indoors there is no wind sensor, so `v` is an assumption (0.1–0.3 m/s). Treat this as an option to **compare** during calibration. Keep it only if it lowers the error against the reference.

### 6.2 Better model for v2

The **Liljegren et al. (2008)** model is the standard way to compute Tnwb and WBGT from meteorological inputs. Open implementations exist, for example the code released with Kong & Huber (2022). It needs wind speed and, outdoors, solar radiation. Use it for outdoor sites (pilot Stage 2), where the area forecast supplies wind and radiation.

---

## 7. Area forecast: live correction

The PoC model was trained on **Open-Meteo Previous Runs** (DWD ICON). Live, fetch the current ICON forecast from the regular forecast endpoint **with the same model ID** the PoC used. Check the PoC config for the exact ID.

`models/area_forecast.py`
```python
import requests, pandas as pd, numpy as np, lightgbm as lgb
from .wbgt import rh_from_dewpoint, wbgt

HOURLY = "temperature_2m,dew_point_2m,relative_humidity_2m,wind_speed_10m,shortwave_radiation,cloud_cover"
ICON_MODEL = "icon_global"     # ← MUST equal the model used to train the PoC (see prototype config)

def fetch_icon(lat, lon, days=6):
    r = requests.get("https://api.open-meteo.com/v1/forecast", params={
        "latitude": lat, "longitude": lon, "hourly": HOURLY,
        "models": ICON_MODEL, "forecast_days": days, "timezone": "UTC",
    }, timeout=30)
    r.raise_for_status()
    df = pd.DataFrame(r.json()["hourly"])
    df["time"] = pd.to_datetime(df["time"], utc=True)
    return df.set_index("time")          # wind_speed_10m is km/h by default

# Reuse the PoC's own feature builder. Do NOT re-implement it, or train and serve will drift.
from prototype.features import build_features          # adjust to the PoC's actual module

BOOST_T  = lgb.Booster(model_file="models/area/t_error.txt")
BOOST_TD = lgb.Booster(model_file="models/area/td_error.txt")

def corrected_area(lat, lon, run_ts):
    raw = fetch_icon(lat, lon)
    X = build_features(raw, run_ts=run_ts)               # lead time, hour, doy, etc.
    raw["t_corr"]  = raw["temperature_2m"] + BOOST_T.predict(X)
    raw["td_corr"] = np.minimum(raw["dew_point_2m"] + BOOST_TD.predict(X), raw["t_corr"])
    raw["rh_corr"] = rh_from_dewpoint(raw["t_corr"], raw["td_corr"])
    # Area WBGT with no radiant load (Tg ≈ Ta). This is also the PUBLIC baseline, computed from the raw forecast.
    raw["wbgt_area"]   = wbgt(raw["t_corr"], raw["rh_corr"], raw["t_corr"], indoor=True)
    raw["wbgt_public"] = wbgt(raw["temperature_2m"], raw["relative_humidity_2m"],
                              raw["temperature_2m"], indoor=True)
    return raw
```

Check the sign convention: if the PoC's target was `obs − forecast`, add the prediction (as above). If it was `forecast − obs`, subtract it.

**Public baseline definition (for the scoreboard):** the uncorrected ICON forecast converted to WBGT with no radiant load. That is the best a shift-setter could get from public data alone. Write this definition on the scoreboard page.

**Rate limits:** 15 sites × 1 call/day is trivial. Cache responses, and don't refetch the same run.

---

## 8. Site offset model

`models/site_offset.py`
```python
import numpy as np, pandas as pd

IST = "Asia/Kolkata"

def _keys(idx, off_days):
    local = idx.tz_convert(IST)
    dtype = np.where(np.isin(local.dayofweek, off_days), "off", "work")
    return pd.MultiIndex.from_arrays([dtype, local.hour], names=["dtype", "h"])

def learn(obs_wbgt: pd.Series, area_wbgt: pd.Series, off_days=(), k=3.0):
    """obs_wbgt, area_wbgt: hourly, tz-aware UTC index. Returns the offset table and residual quantiles."""
    df = pd.concat({"obs": obs_wbgt, "area": area_wbgt}, axis=1).dropna()
    r = df["obs"] - df["area"]
    r.index = _keys(df.index, off_days)
    st = r.groupby(level=[0, 1]).agg(["mean", "count"])
    st["offset"] = st["count"] * st["mean"] / (st["count"] + k)       # shrink toward 0 when n is small
    resid = r - st["offset"].reindex(r.index).to_numpy()
    q80_global = float(np.nanquantile(resid, 0.8))
    q80_h = resid.groupby(level=1).agg(lambda s: np.nanquantile(s, 0.8) if len(s) >= 10 else np.nan)
    return {"offset": st["offset"], "q80_h": q80_h.fillna(q80_global), "q80": q80_global}

def predict(model, area_wbgt: pd.Series, off_days=()):
    keys = _keys(area_wbgt.index, off_days)
    off = model["offset"].reindex(keys).fillna(0.0).to_numpy()
    q80 = model["q80_h"].reindex(keys.get_level_values("h")).fillna(model["q80"]).to_numpy()
    p50 = area_wbgt.to_numpy() + off
    return pd.DataFrame({"wbgt_p50": p50, "wbgt_p80": p50 + q80}, index=area_wbgt.index)
```

**Rules:**
- Learn only from hours with `qc == "ok"`.
- **Hidden-data phase:** when `now > deployment.hide_after`, stop calling `learn()` for that site. Keep predicting with the frozen model and keep scoring against the logger.
- Retrain nightly at 01:00 for sites not in the hidden phase.
- Publish both P50 and P80. **Levels use P80**, because the PoC showed correction smooths peaks.

---

## 9. Plan generator

`delivery/thresholds.yaml`
```yaml
screening_v0:
  source: >
    EXAMPLE ONLY. High heat at WBGT ≥ 32 °C, with ≥10 min rest every hour for heavy work, comes from
    Singapore Ministry of Manpower's rule for OUTDOOR work. It is not an Indian rule and was not written
    for kitchens. The Caution value is a placeholder until the occupational-health adviser reviews it.
  caution: 29.0      # PLACEHOLDER, set with the adviser
  high: 32.0
```

`delivery/plan.py`
```python
import pandas as pd, yaml

LEVELS = ["normal", "caution", "high"]

def level_of(w, th):
    return "high" if w >= th["high"] else "caution" if w >= th["caution"] else "normal"

def make_plan(site, fc_day: pd.DataFrame, th):
    """fc_day: tomorrow's hourly site forecast in local time, cols wbgt_p50, wbgt_p80."""
    shift = fc_day.between_time(site["shift_start"], site["shift_end"])
    lv = shift["wbgt_p80"].apply(level_of, th=th)
    top = max(lv, key=LEVELS.index) if len(lv) else "normal"
    window = None
    if top != "normal":
        hot = (lv == top).astype(int)
        runs = (hot.diff() != 0).cumsum()[hot == 1]
        longest = runs.value_counts().idxmax()
        hrs = runs[runs == longest].index
        window = (hrs[0].hour, hrs[-1].hour + 1)
    lines = []
    if window:
        lines.append(f"heavy_before:{window[0]}")          # "Heavy prep work before 11 AM"
        lines.append(f"rest_during:{window[0]}-{window[1]}:{top}")
    lines.append("water")                                   # always
    # DO-NO-HARM: the plan only MOVES work. It never shortens the shift or cuts hours.
    assert not any(l.startswith(("cut", "shorten")) for l in lines)
    return {"level_max": top, "hot_window": window, "hourly_levels": lv.tolist(), "lines": lines}
```

Plan lines are **codes**, not text. Each language renders them from its own template (§10), so one plan works in Gujarati, Hindi or Bhojpuri.

---

## 10. Delivery: message, voice note, board

### 10.1 Message templates

`delivery/templates/hi.yaml` (one file per language; English shown for clarity)
```yaml
title: "Heat plan for tomorrow ({weekday})"
site: "{alias}"
level:
  normal: "Normal"
  caution: "Caution, {start}–{end}"
  high: "High heat, {start}–{end}"
heavy_before: "Heavy work before {h}"
rest_during:
  high: "{start}–{end}: 10 minutes of rest every hour"
  caution: "{start}–{end}: short rest breaks in the shade"
water: "Keep cool drinking water within reach"
ask: "Can you follow this plan? Reply 1 = OK, will do · 2 = Not possible"
```

Render it to text, plus a **bar-chart image** (matplotlib, coloured by level, labelled "hottest"), like the deck slide 18 mockup.

### 10.2 Voice note: phrase stitching

Record **short clips once per language** with a native speaker, ideally someone the workers trust: `today.wav`, `hours_11.wav`, `to.wav`, `hours_2.wav`, `high_heat.wav`, `rest_10min.wav`, `drink_water.wav` and so on. Stitch them per plan:

```python
from pydub import AudioSegment
def stitch(clip_names, lang, out_path):
    gap = AudioSegment.silent(250)
    audio = AudioSegment.empty()
    for n in clip_names:
        audio += AudioSegment.from_file(f"delivery/voice/{lang}/{n}.wav") + gap
    audio.export(out_path, format="ogg", codec="libopus")    # WhatsApp voice-note format
    return out_path
```

Why stitching rather than TTS: it works for **Bhojpuri** and other languages TTS doesn't cover, it sounds human, and the wording is reviewed once, not generated every day.

### 10.3 Board

The board is a **physical, reusable laminated A3** (see the hardware guide §9). The shift-setter moves the level marker and writes the hours each morning. Software only generates the **print master per language** once (an SVG/HTML template, then print to PDF).

### 10.4 Sending

| Phase | How |
|---|---|
| **Pilot start (day 1)** | Assisted: the 17:30 review screen shows each site's text, image and audio, and a team member forwards them on WhatsApp from a team number. Replies are logged in the review screen. |
| **Once approved** | WhatsApp Business **Cloud API**: an approved *utility* template with two **quick-reply buttons**, plus an audio message. Replies come in through a webhook into `reply`. Submit templates in week 1, because approval can take time. |
| SMS fallback | Only if needed. Indian commercial SMS requires **TRAI DLT** registration first. |

Pilot safety: **a human approves every message** before 18:00.

---

## 11. Scoring and scoreboard

`models/score.py`. It runs at 01:00 for the previous day.
```python
def score_day(site, day, obs_hourly, site_fc, public_fc, th, lead_d):
    sh = lambda s: s.between_time(site["shift_start"], site["shift_end"])
    obs = sh(obs_hourly["wbgt"]).max()
    p50 = sh(site_fc["wbgt_p50"]).max()
    p80 = sh(site_fc["wbgt_p80"]).max()
    pub = sh(public_fc["wbgt_public"]).max()
    return dict(site_id=site["site_id"], day=day, lead_d=lead_d,
                fc_p50_max=p50, fc_p80_max=p80, obs_max=obs, public_max=pub,
                abs_err=abs(p50 - obs), public_abs_err=abs(pub - obs),
                high_fc=p80 >= th["high"], high_obs=obs >= th["high"])
```

Scoreboard (static HTML, regenerated nightly):
- One table per site **alias**: date, forecast P50/P80, measured, public baseline, error, ✓/✗ high-heat call.
- Rolling summary: MAE (site) vs MAE (public); high-heat hit rate and false alarms; days with logger data hidden (shown separately).
- A methods box: the WBGT formula, the Tnwb estimate and its calibration error, the threshold source, and the *public baseline* definition.
- **No names, phones or addresses.** Only city and site type.

---

## 12. Scheduler

Worker container crontab (TZ = Asia/Kolkata):
```cron
5  *  * * *   python -m jobs.hourly_qc          # raw → hourly → WBGT
30 16 * * *   python -m jobs.fetch_forecast     # ICON for all active sites
0  17 * * *   python -m jobs.predict            # area correction → site offset → P50/P80
15 17 * * *   python -m jobs.make_plans         # plan + text + image + audio → review queue
0  18 * * *   python -m jobs.send_approved      # only approved plans
0  20 * * *   python -m jobs.post_shift_ask     # "Could the plan be followed?"
0  1  * * *   python -m jobs.score_and_publish  # score yesterday, rebuild scoreboard, retrain offsets
30 2  * * *   python -m jobs.backup             # pg_dump → off-site
*/30 * * * *  python -m jobs.silence_alert      # any device silent > 3 h → alert the team
```

Set `post_shift_ask` per site from `shift_end` if shifts differ a lot.

---

## 13. Calibration workflow (software side)

**Goal:** for each logger, measure the error against the reference meter, fit `k` and `c` for the Tnwb estimate, and publish the result.

1. During the co-location week, log the **reference meter** to CSV: `ts_local, wbgt_ref, ta_ref, rh_ref, tg_ref`. If the meter has no logger, take readings every 15 min across the hot hours.
2. Align with the logger minute data (nearest minute, ±1 min), then average over 15 min to smooth timing mismatch.
3. Fit k and c by least squares (WBGT is linear in them):

```python
import numpy as np
from models.wbgt import wet_bulb_stull

def fit_k_c(ta, rh, tg, wbgt_ref):
    tp = wet_bulb_stull(ta, rh)
    # wbgt_ref ≈ 0.7*(tp + k*(tg-ta) + c) + 0.3*tg
    y = wbgt_ref - 0.7 * tp - 0.3 * tg
    A = np.column_stack([0.7 * (tg - ta), 0.7 * np.ones_like(ta)])
    (k, c), *_ = np.linalg.lstsq(A, y, rcond=None)
    return k, c

def report(wbgt_logger, wbgt_ref):
    e = wbgt_logger - wbgt_ref
    return dict(bias=e.mean(), mae=np.abs(e).mean(), max_abs=np.abs(e).max(),
                within_2C=float((np.abs(e) <= 2).mean()))
```

4. Fit **one global (k, c)** across all loggers, then check each logger's residual bias. Do this with **leave-one-logger-out**, so the reported error is honest rather than fitted to itself.
5. A logger passes if its WBGT error is within **±2 °C**. Store `{k, c, bias}` in `device.calibration`.
6. Publish the table: device, bias, MAE, max error, % within ±2 °C, pass/fail.

> ⚠️ **Honesty note:** most low-cost WBGT meters, and even the Kestrel, *compute* the natural wet-bulb from Ta, RH and Tg rather than measuring it with a wetted wick. Calibrating against such a meter calibrates against **another estimate**. If at all possible, borrow an **ISO 7243 wet-wick WBGT instrument** (university occupational-health lab, industrial hygiene firm) for at least one session, and state which reference you used.

---

## 14. Testing

`tests/test_wbgt.py`
```python
import numpy as np
from models.wbgt import wet_bulb_stull, wbgt

def test_stull_reference_point():
    # Stull (2011) example: 20 °C, 50 % RH → 13.7 °C
    assert abs(wet_bulb_stull(20, 50) - 13.7) < 0.1

def test_wbgt_indoor_weights():
    # Saturated air, no radiant load: Tw = Ta = Tg → WBGT = Ta
    assert abs(wbgt(30, 99, 30) - 30) < 0.5

def test_higher_globe_raises_wbgt():
    assert wbgt(30, 50, 40) > wbgt(30, 50, 30)
```

Also test:
- **Ingest idempotency:** post the same batch twice; the second call returns `accepted: 0`.
- **Plan do-no-harm:** no generated plan contains a cut or shorten line, and the `water` line is always present.
- **Hidden phase:** after `hide_after`, `learn()` is never called for that site (assert in the job).
- **Firmware offline:** run without Wi-Fi for 2 h, then turn Wi-Fi on. All 120 rows arrive, with no duplicates.
- **Power loss:** pull power mid-write. The SD file is still readable and the logger resumes.

---

## 15. Deployment and operations runbook

### First deploy
```bash
ssh you@vm
git clone <repo> && cd simmmer/server
cp .env.example .env    # set PGPASSWORD; never commit
docker compose up -d --build
curl https://api.your-domain.example/healthz   # {"ok":true}
```
Point DNS A-records for `api.` and `heat.` at the VM before starting Caddy, so it can get TLS certificates.

### Daily operations (pilot)

| Time | Who | Check |
|---|---|---|
| 09:00 | R4 | Silence alerts overnight? Any battery < 3.5 V? Any QC "sparse" hours? |
| 17:30 | R3 + R6 | **Review queue:** forecast sanity, plan wording, audio plays. Approve. |
| 18:05 | R4 | All approved messages sent? |
| 21:00 | R6 | Replies logged; "Not possible" reasons noted |
| Weekly | R5 | Site visit: logger position unchanged (compare with the placement photo), globe clean, battery swapped or charged, SD backup copied |

### Incident playbook

| Symptom | Likely cause | Fix |
|---|---|---|
| Device silent > 3 h | No Wi-Fi / battery / crash | Data is still on SD; ask the site to check power; visit |
| Tg reads −127 or NaN | Probe disconnected | Reseat the 1-Wire connector; check the 4.7 kΩ pull-up |
| Timestamps in 2000 | RTC lost time | Upload cycle on Wi-Fi to NTP-sync; check the CR2032 |
| Tg ≈ Ta all day at a stove line | Globe shaded or the logger was moved | Compare with the placement photo; reposition |
| Forecast way off on one site | Offset learned from a closed day | Check `off_days`; exclude holidays from learning |
| Ingest 403 | Token mismatch | Re-flash `config.h` or re-register the device |
