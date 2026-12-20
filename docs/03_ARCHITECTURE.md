# Simmmer: Architecture and Data Flow

> Diagrams use Mermaid and render on GitHub, in VS Code (with a Mermaid extension) and in Obsidian.
> Status legend: ✅ exists (PoC) · 🟡 planned.

---

## 1. System context

```mermaid
flowchart LR
    subgraph SITE["🏭 Workplace (kitchen / bakery / laundry / workshop)"]
        L["🟡 Simmmer logger<br/>ESP32 + SHT31-D + globe DS18B20<br/>microSD + DS3231"]
        B["🟡 Colour board<br/>(set each morning)"]
        W(("Workers"))
        S(("Shift-setter<br/>supervisor / contractor / owner"))
    end

    subgraph PUBLIC["🌐 Free public data"]
        OM["✅ Open-Meteo<br/>DWD ICON forecast"]
        NOAA["✅ NOAA GHCNh<br/>station obs (training)"]
    end

    subgraph CLOUD["☁️ Simmmer server"]
        API["🟡 Ingest API"]
        DB[("🟡 Database")]
        ML["✅/🟡 Correction model<br/>+ site offset"]
        PG["🟡 Plan generator"]
        CH["🟡 Channels<br/>WhatsApp / SMS / voice"]
        SB["🟡 Public scoreboard"]
    end

    CITY(("City heat officer"))

    L -- "Wi-Fi upload<br/>(time-stamped readings)" --> API --> DB
    OM --> ML
    NOAA -. "offline training" .-> ML
    DB --> ML --> PG --> CH
    CH -- "evening message + voice note" --> S
    S -- "one-tap reply" --> CH
    S -- "sets board, plays voice note" --> B --> W
    DB --> SB
    ML --> SB
    SB --> CITY
    SB --> S
```

---

## 2. Data flow, end to end

```mermaid
flowchart TB
    subgraph M["1 · MEASURE (at the site)"]
        direction TB
        s1["Sample every 60 s<br/>Ta, RH (SHT31-D) · Tg (globe)"]
        s2["Append CSV row to microSD<br/>(offline copy, never deleted)"]
        s3["Batch POST every 15–30 min<br/>if Wi-Fi available"]
        s1 --> s2 --> s3
    end

    subgraph P["2 · PROCESS (server)"]
        direction TB
        p1["QC: range checks, spikes,<br/>stuck values, gaps"]
        p2["Hourly aggregate<br/>(mean + max, n_samples)"]
        p3["Psychrometric wet-bulb Tpwb<br/>(Stull 2011)"]
        p4["Natural wet-bulb estimate Tnwb<br/>(calibrated vs reference)"]
        p5["WBGT_obs<br/>indoor: 0.7·Tnwb + 0.3·Tg<br/>sun: 0.7·Tnwb + 0.2·Tg + 0.1·Ta"]
        p1 --> p2 --> p3 --> p4 --> p5
    end

    subgraph F["3 · FORECAST (server, daily)"]
        direction TB
        f1["Fetch ICON hourly forecast<br/>T, Td, RH, wind, radiation, cloud<br/>1–5 days ahead"]
        f2["✅ LightGBM error model<br/>corrects T and Td"]
        f3["Area WBGT<br/>(no radiant load: Tg ≈ Ta)"]
        f4["+ Site offset profile<br/>hour-of-day × day-type<br/>learned from logger"]
        f5["Site WBGT forecast<br/>P50 (central) + P80 (peak-safe)"]
        f1 --> f2 --> f3 --> f4 --> f5
    end

    subgraph D["4 · DELIVER"]
        direction TB
        d1["Plan generator<br/>levels from P80 · hot window ·<br/>move-heavy-tasks · rest · water"]
        d2["Human review (pilot only)"]
        d3["Evening message 18:00<br/>+ voice note + board content"]
        d4["One-tap reply<br/>OK, will do / Not possible<br/>asked again after shift"]
        d1 --> d2 --> d3 --> d4
    end

    subgraph C["5 · CHECK (next day)"]
        direction TB
        c1["Compare yesterday's forecast<br/>vs WBGT_obs"]
        c2["Also score the public baseline"]
        c3["Publish scoreboard row"]
        c4["Update site offset<br/>(unless in hidden-data phase)"]
        c1 --> c2 --> c3 --> c4
    end

    M --> P
    P --> F
    F --> D
    P --> C
    F --> C
    C -. "feedback" .-> F
```

---

## 3. Components

### 3.1 Logger (edge) 🟡

| Part | Interface | Role |
|---|---|---|
| ESP32 DevKit | — | MCU, Wi-Fi, deep sleep |
| SHT31-D | I²C `0x44` | Air temperature Ta (±0.3 °C typ.), RH (±2% typ.) |
| DS18B20 (in 50 mm black globe) | 1-Wire | Globe temperature Tg |
| DS3231 | I²C `0x68` | Real-time clock, time stamp when offline |
| microSD | SPI | Offline log (source of truth if uploads fail) |
| 18650 + TP4056 + LDO | — | Power (mains USB where available, battery as backup) |

**Record format (one row per sample):**
```
device_id,seq,ts_utc,ta_c,rh_pct,tg_c,vbat_v,fw
SIM-07,104233,2027-01-21T07:31:00Z,31.42,48.1,36.88,3.97,1.0.2
```

### 3.2 Ingest API 🟡

- `POST /v1/readings`: a JSON batch, with `Authorization: Bearer <device-token>` over HTTPS.
- **Idempotent**: primary key `(device_id, ts_utc)`, so a re-sent batch is ignored, not duplicated.
- Returns `{"accepted": n, "last_ts": "..."}`. The firmware advances its upload cursor only on 2xx.
- `GET /v1/devices/{id}/status`: last seen and battery (team-only).

### 3.3 Processing 🟡

1. **QC flags:** Ta outside −5…60 °C, RH outside 1…100%, Tg outside −5…80 °C, a jump of more than 5 °C/min, ≥30 identical values in a row, Tg < Ta − 2 °C indoors (suspicious).
2. **Hourly aggregation:** mean and max per hour. An hour is valid if it has ≥45 samples.
3. **WBGT estimate:** see [BUILD_GUIDE §6](BUILD_GUIDE.md#6-wbgt-estimation). The natural wet-bulb term (weight 0.7) is **estimated, not measured**, so it is calibrated against the reference meter during co-location, and its error is reported.

### 3.4 Area correction model ✅ (PoC) → 🟡 (live)

- **Input:** ICON hourly forecast for the site's lat/lon (Open-Meteo), with lead time and calendar features.
- **Model:** LightGBM regressors on **forecast error** of T and Td, which is the PoC design.
- **Output:** corrected hourly T and Td, then RH, then area WBGT and heat index.
- **Important:** live forecasts must use **the same ICON model ID** the PoC was trained on. The PoC fixed ICON because Open-Meteo's default model for India changed in Oct 2025.

### 3.5 Site offset model 🟡

Indoor heat is driven mostly by **process heat** (stoves, ovens, dryers) on a **schedule**, so the gap between site and area follows the clock and the day type.

```
residual(t)       = WBGT_obs(t) − WBGT_area(t)
offset[h, dtype]  = shrunk mean of residual over the learning window
                    (h = hour of day, dtype = working day / off day)
                    shrink: n·mean / (n + k), k ≈ 3   → stable after ~1 week
WBGT_site_P50(t)  = WBGT_area(t) + offset[h(t), dtype(t)]
WBGT_site_P80(t)  = WBGT_site_P50(t) + q80(residual − offset)[h]
```

- **Why P80:** the PoC found that hourly correction **smooths the daily peak** (hit rate 53% vs 79% on 40 °C+ days). Levels are set from P80 so the plan errs toward safety. Both P50 and P80 are published.
- **Hidden-data phase:** after week 3–4 the offset is **frozen** and new logger data is **withheld from the model** but still scored. This is the *weeks, not forever* test.
- **Later:** a pooled LightGBM across sites with site-type features, once there are enough sites.

### 3.6 Plan generator 🟡

```
for each hour in tomorrow's shift:
    level = Normal | Caution | High heat   (from WBGT_site_P80 vs thresholds)
hot_window   = longest contiguous run at the day's max level
plan lines   = [ "Heavy <task> before <hot_window.start>",
                 "<hot_window>: <rest rule> ",
                 "Keep cool drinking water within reach" ]
never        = shorten the shift / cut hours   (do-no-harm rule)
```

Thresholds live in **config** as *screening values with their source*. Example only: High heat at WBGT ≥ 32 °C, from Singapore MOM's rule for outdoor work. The Caution value is **to be set with the occupational-health adviser**.

### 3.7 Channels 🟡

| Channel | Pilot approach | Later |
|---|---|---|
| Evening message | **Assisted:** server renders the text and image, a team member forwards it on WhatsApp | WhatsApp Business Cloud API template with quick-reply buttons |
| Voice note | **Pre-recorded phrase clips** per language, stitched (`"Aaj" + "gyaarah se do" + "bahut garmi" + …`) | Same, or Indic TTS where the quality is good enough |
| Board | Printable A3 PDF, laminated, write-in hours | Same |
| Reply | WhatsApp button or a typed `1`/`2`, logged by the team or the webhook | Webhook to the `replies` table |
| SMS fallback | Only if needed. Indian commercial SMS needs **TRAI DLT** registration (entity, header, templates) | — |

### 3.8 Scoreboard 🟡

A public, read-only page. One row per **site alias × day**: forecast max WBGT (P50/P80), measured max, public-baseline max, error, and level hit or miss. **No names, no phone numbers, no exact addresses**, only city and site type.

---

## 4. Daily timeline (IST)

```mermaid
sequenceDiagram
    autonumber
    participant LG as Logger
    participant SV as Server
    participant OM as Open-Meteo
    participant TM as Team (pilot review)
    participant SS as Shift-setter
    participant WK as Workers
    participant SB as Scoreboard

    loop every 15–30 min
        LG->>SV: POST batch of readings
    end
    Note over SV: 16:30
    SV->>OM: fetch latest ICON run (1–5 days)
    OM-->>SV: hourly forecast
    Note over SV: 17:00 correct → site offset → P50/P80
    Note over SV: 17:15 plan + voice note + board PDF
    SV->>TM: review queue
    TM-->>SV: approve (or edit)
    Note over SV,SS: 18:00
    SV->>SS: evening message + voice note
    SS-->>SV: "OK, will do" / "Not possible"
    Note over SS,WK: Next morning
    SS->>WK: set board, play voice note
    Note over SS: After shift
    SV->>SS: "Could the plan be followed?"
    SS-->>SV: reply
    Note over SV: 01:00 next night
    SV->>SV: score yesterday (site vs measured vs public)
    SV->>SB: publish row
    SV->>SV: update offsets (unless hidden phase)
```

ICON runs at 00/06/12/18 UTC. Use the **latest run available by 16:30 IST**, and check Open-Meteo's update times when you build the fetcher.

---

## 5. Data model

```mermaid
erDiagram
    DEVICE ||--o{ DEPLOYMENT : "placed via"
    SITE   ||--o{ DEPLOYMENT : "hosts"
    DEVICE ||--o{ READING_RAW : "produces"
    SITE   ||--o{ READING_HOURLY : "has"
    SITE   ||--o{ AREA_FORECAST : "has"
    SITE   ||--o{ SITE_FORECAST : "has"
    SITE   ||--o{ PLAN : "receives"
    PLAN   ||--o{ REPLY : "gets"
    SITE   ||--o{ SCORE : "scored"
    SITE   ||--o{ CONTACT : "private"

    DEVICE {
        text device_id PK
        text token_hash
        text fw
        json calibration
    }
    SITE {
        text site_id PK
        text alias
        float lat
        float lon
        text site_type
        bool indoor
        text language
        time shift_start
        time shift_end
        text threshold_profile
    }
    DEPLOYMENT {
        int id PK
        text device_id FK
        text site_id FK
        timestamptz start_ts
        timestamptz end_ts
        float height_m
        timestamptz hide_after
        text photo_ref
    }
    READING_RAW {
        text device_id PK
        timestamptz ts_utc PK
        float ta
        float rh
        float tg
        float vbat
        text fw
        int seq
    }
    READING_HOURLY {
        text site_id PK
        timestamptz hour_ts PK
        float ta
        float rh
        float tg
        float tpwb
        float tnwb
        float wbgt
        int n
        text qc
    }
    AREA_FORECAST {
        text site_id PK
        timestamptz run_ts PK
        timestamptz valid_ts PK
        text model
        float t
        float td
        float wind
        float swrad
        float cloud
    }
    SITE_FORECAST {
        text site_id PK
        timestamptz issued_ts PK
        timestamptz valid_ts PK
        float wbgt_p50
        float wbgt_p80
        text level
        bool used_logger
        text model_ver
    }
    PLAN {
        int id PK
        text site_id FK
        date for_date
        text level_max
        text hot_window
        json lines
        text audio_ref
        timestamptz sent_ts
    }
    REPLY {
        int id PK
        int plan_id FK
        text phase
        text value
        text reason
        timestamptz ts
    }
    SCORE {
        text site_id PK
        date day PK
        int lead_d PK
        float fc_max
        float obs_max
        float public_max
        float abs_err
        float public_abs_err
    }
    CONTACT {
        int id PK
        text site_id FK
        text role
        bytea phone_enc
        text language
        timestamptz consent_ts
    }
```

**Privacy by design:** `CONTACT` is the only table with personal data. It is encrypted at rest, never exposed by any public endpoint, and deleted at the end of the pilot unless consent says otherwise. Survey answers are stored **without names**.

---

## 6. Deployment

```mermaid
flowchart LR
    subgraph VM["Single small VM (Docker Compose)"]
        CADDY["caddy<br/>TLS + reverse proxy"]
        API["api<br/>FastAPI"]
        WK["worker<br/>scheduler + models"]
        PG[("postgres")]
        STATIC["scoreboard<br/>static HTML (regenerated nightly)"]
    end
    LOG["Loggers"] -- HTTPS --> CADDY --> API --> PG
    WK --> PG
    WK --> STATIC
    CADDY --> STATIC
    PUB(("Public")) -- HTTPS --> CADDY
    WK -- "nightly pg_dump" --> BK[("Off-site backup")]
```

**Why so simple:** 15 loggers × 1 sample/min is about 21,600 rows/day, tiny for Postgres. Keep the stack boring until the pilot proves the idea.

### Security checklist
- A per-device bearer token (hashed server-side), HTTPS only. Pin the Let's Encrypt root (ISRG Root X1) in the firmware.
- Rate-limit ingest per device. Reject timestamps more than 5 min in the future.
- Keep secrets in env vars, never in the repo. Encrypt the `CONTACT` table with a key held outside the DB.
- The scoreboard is static and read-only, so there is no admin surface on the public URL.

---

## 7. Repository layout (proposed)

```
simmmer/
├── prototype/              ✅ existing PoC (RESULTS.md, training code)
├── hardware/
│   ├── bom/BOM.md          ✅ existing parts list
│   ├── wiring/             🟡 schematic, pinout
│   └── enclosure/          🟡 drill templates, shield drawings
├── firmware/               🟡 PlatformIO project (ESP32)
├── server/
│   ├── api/                🟡 FastAPI ingest + status
│   ├── worker/             🟡 jobs: fetch, predict, plan, send, score
│   ├── db/                 🟡 schema.sql, migrations
│   └── docker-compose.yml
├── models/                 🟡 wbgt.py, area_correction/, site_offset/
├── delivery/
│   ├── templates/          🟡 message text per language
│   ├── voice/              🟡 recorded phrase clips per language
│   └── board/              🟡 printable board PDF generator
├── scoreboard/             🟡 static site generator
└── docs/                   these documents
```
