# Simmmer: Implementation Plan

**Re-baselined:** 20 Dec 2026 · **Hard deadline:** Phase 2 submission, **Mon 22 Feb 2027**
**Scope:** take Simmmer from "PoC done" to a reported winter pilot at about 15 hot workplaces.

---

## 0. Read this first: the schedule has slipped

The deck's suggested plan had loggers **built and checked in early December 2026**. As of 20 Dec nothing has started, so only **9 weeks** remain before Phase 2. That changes three things:

| Deck plan | Realistic now | Why |
|---|---|---|
| 6 weeks of readings at each site | **4–5 weeks** per site | Loggers cannot be at sites before about 12 Jan |
| Build, *then* check, *then* deploy, in sequence | **Overlap**: order everything now, build 2 prototypes first, then batches | Shipping is the bottleneck, not parts cost |
| "Move the logger away" to test *weeks, not forever* | **Keep the logger recording but hide its data** from the model after week 3 | Lets you score the "logger gone" forecast against real measurements |

The last change matters: if a logger is actually removed, nothing is left to score the forecast against. Withholding its data from the model simulates removal, and the ground truth is still recorded. (The PoC did the same thing at stations.)

---

## 1. Goals and pass/fail checks (from deck slide 36)

| # | Check | Pass criterion | Measured by |
|---|---|---|---|
| 1 | **Instrument** | Each logger within **±2 °C WBGT** of the reference meter | One-week co-location |
| 2 | **Forecast** | Site forecast error **lower than the public forecast** at the pilot sites | Daily scoreboard |
| 3 | **Weeks, not forever** | The learned offset still beats the public forecast after logger data is withheld | Hidden-data test, weeks 4–5 |
| 4 | **Action** | Shift plan changes on high-heat days | One-tap reply plus site visits |
| 5 | **Do no harm** | No worker loses pay because of rest | Short voice survey on hot days |
| 6 | **Openness** | A scoreboard row exists for every logger-day | Scoreboard completeness |

No percentage targets are invented. The pilot produces the first measured values.

---

## 2. Team roles (6 people, 6 roles)

Assign one owner per role. Everyone helps on build days and site visits.

| Role | Owns | Key deliverables |
|---|---|---|
| **R1 Hardware lead** | BOM, ordering, assembly line, enclosures, globe and shield | 15+ working loggers, assembly SOP |
| **R2 Firmware** | ESP32 code: sampling, SD logging, upload, RTC/NTP, power | `firmware/` v1.0, flashing guide |
| **R3 Data and ML** | WBGT pipeline, area correction model, site-offset model, scoring | `models/`, daily forecasts, evaluation notebook |
| **R4 Backend and infra** | Ingest API, database, scheduler, scoreboard, messaging integration | Live server, scoreboard URL |
| **R5 Field lead (sites)** | City and site selection, host agreements, placement logs, installs | 15 signed sites, placement log |
| **R6 Field lead (people)** | Interviews, user testing, voice and board content, consent, surveys | 5+ interviews, 20–30 user tests, survey data |

The occupational-health adviser and the civic contact are external. R6 recruits them.

---

## 3. Work breakdown structure

### WS1: Hardware (R1, R2)
1. Freeze BOM v1, including the gaps found in review (see the [Physical Prototype Guide §2](PHYSICAL_PROTOTYPE_GUIDE.md#2-bill-of-materials)): an LDO regulator, a 3.3 V microSD adapter, pull-up resistors and an RTC cell.
2. Order parts for **18 loggers** (15 plus 3 spares) and **1 reference WBGT meter**.
3. Build **2 prototypes**, run a 48-hour soak test, fix the design.
4. Build the rest in batches of 4–6 on an assembly line.
5. Run the **co-location week**: all loggers beside the reference meter, and publish each logger's error.

### WS2: Firmware (R2)
1. Read the sensors (SHT31-D, DS18B20, DS3231) and write CSV to microSD.
2. Batch upload over Wi-Fi with a device token, keep an upload cursor, retry with backoff.
3. NTP-sync the RTC when online, and add a battery-voltage telemetry field.
4. Deep sleep between samples, and a watchdog.
5. OTA or USB update path, plus a version tag in every record.

### WS3: Data platform (R4)
1. Server, database and ingest API (`POST /v1/readings`).
2. QC and hourly aggregation, then the WBGT estimate (R3 provides the function).
3. A scheduler for daily jobs: fetch forecast → predict → plan → send → score.
4. A public scoreboard: site alias, forecast against measured, rolling error.
5. Backups, monitoring, and an alert when a logger goes silent for more than 3 hours.

### WS4: Models (R3)
1. Package the PoC area-correction model (LightGBM on T and Td errors) for **live** forecasts.
2. Implement **WBGT estimation** from logger readings: psychrometric wet-bulb, natural wet-bulb approximation, OSHA weights. Calibrate it during the co-location week.
3. Build the **site-offset model**: per-site hour-of-day × day-type residual profile with shrinkage, learned from the first N weeks.
4. Add **peak protection**: forecast an upper quantile (for example P80) for plan levels, because the PoC showed correction smooths peaks.
5. Write the evaluation scripts: MAE versus public forecast, high-heat hit rate and false alarms, and the hidden-data test.

### WS5: Delivery (R4, R6)
1. Message template (shift-setter): forecast bars, level, plan lines, reply buttons.
2. Voice note: **pre-recorded phrase stitching** per language (works for Bhojpuri and other dialects that TTS lacks).
3. Printable board: A3 laminated, with level shape and colour, and write-in hours.
4. Channel: start with **assisted sending** (the system generates the message and audio, a team member sends it on WhatsApp), and move to the WhatsApp Business Cloud API once the templates are approved.
5. Reply capture: buttons or a typed "1/2" reply, logged against site and date.

### WS6: Field and research (R5, R6)
1. Choose the city (the deck suggests Ahmedabad) and the site types (kitchens, bakeries, laundries, workshops).
2. Approach about 25 candidates to sign about 15 hosts. Get a signed placement log and data-use agreement.
3. Run 5+ interviews (the hypotheses on deck slide 14).
4. Run user tests with 20–30 workers, 2–3 supervisors and 1 civic contact.
5. On high-heat days: spot checks (rest, water) and a voice survey (symptoms, pay).
6. Get the occupational-health adviser to review the thresholds.

### WS7: Phase 2 package (all)
1. Results write-up (scoreboard export, the six checks, honest limits).
2. A 2-minute video (unlisted YouTube).
3. AI-use statement.
4. Fill the deck's yellow boxes with real interview data.

---

## 4. Week-by-week schedule

```
Week  Dates          WS1 Hardware        WS2-4 Software/Models      WS5-6 Field/Delivery
────  ─────────────  ──────────────────  ─────────────────────────  ───────────────────────────
W0    21–27 Dec      Order all parts +   Repo, server skeleton,     Pick city; approach first
                     reference meter     firmware on dev board      5 sites; start interviews
W1    28 Dec–3 Jan   Build 2 protos,     Ingest API live; WBGT fn;  Consent + placement forms;
                     48h soak test       live area-forecast fetch   interviews #1–5
W2    4–10 Jan       Build batch 1–3;    Plan generator; message +  Sign 15 sites; record voice
                     CO-LOCATION WEEK    board templates            phrases; adviser review
W3    11–17 Jan      Deploy waves 1–2    Shadow mode: forecasts     Install at sites; train
                     (all sites)         run, not sent              shift-setters
W4    18–24 Jan      Field maintenance   Site offsets after ≥7 d;   MESSAGES ON; boards + voice;
                                         scoreboard public          user testing starts
W5    25–31 Jan      Field maintenance   Daily scoring; retrain     Site visits; replies;
                                                                    hot-day surveys
W6    1–7 Feb        Field maintenance   Freeze offsets (wk 3–4);   User testing continues
                                         HIDE logger data
W7    8–14 Feb       Field maintenance   Hidden-data scoring        User testing wrap-up
W8    15–21 Feb      Retrieve loggers    Final analysis, exports    Write-up, video, deck update
───── 22 Feb (Mon)   ══════════════════  PHASE 2 SUBMISSION  ═══════════════════════════════════
```

### Gates (go/no-go)

| Gate | Date | Criterion | If it fails |
|---|---|---|---|
| **G0** Parts ordered | Sun 27 Dec | All BOM lines ordered, reference meter ordered | Buy locally (Relief Road, Ahmedabad / Lamington Road, Mumbai) |
| **G1** Prototype works | Sun 3 Jan | 2 loggers log 48 h unattended, upload OK, no resets | Cut scope to SD-only logging plus manual collection |
| **G2** Instrument check | Sun 10 Jan | Every deployed logger within ±2 °C WBGT of the reference | Apply a per-logger linear correction, re-test, or drop the unit |
| **G3** Deployment | Sun 17 Jan | ≥10 sites live with data flowing | Run with fewer sites. Do not delay messages past 24 Jan |
| **G4** Pilot data | Sun 14 Feb | ≥3 weeks of data at ≥10 sites, plus the hidden-data test done | Report with what exists and state the limits |

---

## 5. Milestones (matching deck M1–M5)

| ID | Milestone | Re-baselined date | Output to publish or record |
|---|---|---|---|
| M1 | Loggers built and checked | **10 Jan 2027** | Error of each logger versus the reference |
| M2 | 4–5 weeks of readings at about 15 sites | **14 Feb 2027** | Daily scoreboard |
| M3 | *Weeks, not forever* tested at real sites | **14 Feb 2027** | Error with logger data withheld |
| M4 | User testing recorded | **14 Feb 2027** | Replies, visit notes, quotes in their words |
| M5 | Phase 2 submitted | **22 Feb 2027** | Report, video, updated deck |

---

## 6. Budget

| Item | Qty | Unit ₹ | Total ₹ | Status |
|---|---|---|---|---|
| Logger parts (deck BOM) | 18 | 2,761 | 49,698 | Priced in the deck |
| BOM gap fixes (LDO, 3.3 V SD adapter, resistors, CR2032) | 18 | ~80 | ~1,440 | Estimate, verify |
| Shipping and contingency (15%) | | | ~7,670 | Assumption |
| Reference WBGT meter | 1 | 2,354–5,939 | ~5,000 | Listed price range |
| Stand (tripod or PVC) | 15 | ~300 | ~4,500 | Estimate, verify |
| Boards: A3 print plus lamination | 20 | ~120 | ~2,400 | Estimate, verify |
| Server (small VPS or free tier) | 3 months | 0–800 | 0–2,400 | Estimate |
| WhatsApp Business API messages | about 1,500 | small per-message fee | check Meta's current India pricing | Verify |
| Field travel | | | team budget | Not priced |

**Indicative total: about ₹70,000–75,000** before travel. This is an estimate. Verify every "estimate" line before you quote it anywhere.

---

## 7. Risk register

| # | Risk | Likelihood | Impact | Response | Owner |
|---|---|---|---|---|---|
| 1 | **Rest becomes unpaid time** (main harm risk) | Med | High | Plan *moves* heavy tasks, never cuts hours; pay recorded in the voice survey | R6 |
| 2 | Cheap sensors read low (false safety) | Med | High | 50 mm metal globe, co-location week, error published, P80 forecast for levels | R1/R3 |
| 3 | **Timeline slip** (already happening) | High | High | Order everything in W0, overlap build and test, gates with fallbacks | All |
| 4 | Winter pilot sees too few hot hours | Med | Med | Choose sites hot *now* (tandoors, ovens, dryers, tin roofs); replay 2024–26 station seasons | R5 |
| 5 | Supervisors don't act on the plan | High | Med | Test the wording; one-tap reply plus visits; record "Not possible" reasons | R6 |
| 6 | Data used against workers | Low | High | Site-level only, no names, data-use agreement before install | R5 |
| 7 | **Li-ion cell in a hot kitchen** | Med | High | Protected cell, keep it ≥1 m from flame, shaded, never charge above 45 °C, mains-powered where possible | R1 |
| 8 | No Wi-Fi at the site | High | Med | SD card always logs; upload via the shift-setter's hotspot or weekly manual collection | R2/R5 |
| 9 | WhatsApp template approval delay | Med | Med | Start assisted sending on day 1; submit templates in W1 | R4 |
| 10 | Logger tampered with, moved or stolen | Med | Med | Placement photo, cable-tie to the stand, "do not move" label, daily silence alert | R5 |
| 11 | Open-Meteo rate limits or terms | Low | Med | Few calls/day (15 sites × 1 location); cache; non-commercial use is fine for a student pilot | R4 |
| 12 | Thresholds not suited to Indian workers | Med | Med | Shown as screening values with source; adviser review | R6 |

---

## 8. Definition of done (pilot)

- [ ] ≥10 sites with ≥3 weeks of continuous logger data
- [ ] Co-location error of every deployed logger published
- [ ] Daily scoreboard row for every logger-day, including the public-forecast baseline
- [ ] Hidden-data (*weeks, not forever*) result computed for every site with ≥4 weeks
- [ ] Reply log: share of high-heat days with "OK, will do", plus "Not possible" reasons
- [ ] Voice-survey records on symptoms and pay for high-heat days
- [ ] ≥5 interviews and 20–30 user tests written up in participants' own words
- [ ] All claims in the Phase 2 deck labelled *measured*, *estimate* or *planned*
