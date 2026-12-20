# Simmmer: Physical Prototype Build Guide

Step-by-step guide to building, testing, calibrating and installing the **Simmmer heat logger** and the **workplace colour board**.

Software (firmware, server, models) is in [BUILD_GUIDE.md](BUILD_GUIDE.md).

> **Status:** concept, not built. The parts list and prices follow the deck (a one-day snapshot of Indian online prices, 24 Nov 2026, from `hardware/bom/BOM.md`). Items marked **ADD** are gaps found while writing this guide, and their prices are **estimates to verify**.

---

## Contents
1. [What you are building](#1-what-you-are-building)
2. [Bill of materials](#2-bill-of-materials)
3. [Tools and workspace](#3-tools-and-workspace)
4. [Safety first](#4-safety-first)
5. [Electronics: wiring and power](#5-electronics-wiring-and-power)
6. [The black globe](#6-the-black-globe)
7. [The radiation shield](#7-the-radiation-shield)
8. [Enclosure and stand assembly](#8-enclosure-and-stand-assembly)
9. [The colour board](#9-the-colour-board)
10. [Bench tests (every logger)](#10-bench-tests-every-logger)
11. [Co-location calibration week](#11-co-location-calibration-week)
12. [Site installation](#12-site-installation)
13. [Maintenance and retrieval](#13-maintenance-and-retrieval)
14. [Building 15+ units: assembly line](#14-building-15-units-assembly-line)
15. [Troubleshooting](#15-troubleshooting)
16. [Checklists and templates](#16-checklists-and-templates)

---

## 1. What you are building

```
                    ┌─────────── 1.1 m above floor (standing work) ───────────┐
                    │                                                          │
     ① BLACK GLOBE  ●  ← 50 mm hollow steel ball, matte black,               │
       (Tg)         │     DS18B20 probe tip at the centre                     │
                    │                                                          │
                    │        ② RADIATION SHIELD  ≡≡≡  ← stacked white plates, │
                    │          (Ta, RH)           ≡≡≡    SHT31-D inside        │
                    │                             ≡≡≡                          │
                    │   ~25 cm apart, so the shield never shades the globe     │
                    │                                                          │
     ③ IP65 BOX  ┌──┴──┐ ← ESP32 + microSD + DS3231 + 18650 + charger + LDO   │
                 │ ▣▣▣ │   (mounted lower, shaded, away from heat)           │
                 └──┬──┘                                                       │
     ④ STAND        │   ← tripod / PVC pole / wall bracket                     │
                ────┴────                                                      │
```

Three readings every minute: **air temperature, humidity and black-globe temperature**. The server turns them into an **estimate of WBGT**.

**Accuracy targets** (Singapore MOM figures for workplace WBGT meters):

| Quantity | Target |
|---|---|
| Air temperature | ±1 °C |
| Humidity | ±5% RH |
| Globe temperature | ±2 °C |
| Natural wet-bulb (estimated) | ±1 °C |
| **WBGT (result)** | **±2 °C** |

---

## 2. Bill of materials

### 2.1 Per logger: deck BOM (10 parts, ₹2,761)

| # | Part | Role | ₹ |
|---|---|---|---|
| 1 | ESP32 development board (DevKit V1, 30/38-pin) | Reads sensors, logs, uploads over Wi-Fi | 375 |
| 2 | SHT31-D sensor module (I²C breakout) | Air temperature and humidity | 399 |
| 3 | DS18B20 waterproof probe (stainless sheath, ~1 m cable) | Temperature at the globe centre | 59 |
| 4 | 50 mm **hollow** stainless ball + matte black paint | The black globe | 478 |
| 5 | microSD module + 16 GB card | Stores readings offline | 548 |
| 6 | 18650 cell + holder + TP4056 charger | Power | 214 |
| 7 | DS3231 real-time clock module | Time stamp for each reading | 164 |
| 8 | IP65 ABS box | Keeps electronics dry | 110 |
| 9 | DIY radiation shield | Shades the air sensor | 327 |
| 10 | Wires, perfboard, cable glands | Assembly | 86 |
| | **Total** | | **2,761** |

### 2.2 ADD: required fixes (≈ ₹100–200 per logger, estimates)

These close real gaps in the deck BOM. Without them the logger is unreliable on battery.

| Part | Why it is needed | Est. ₹ |
|---|---|---|
| **LDO regulator, ≥500 mA, low dropout**, e.g. MCP1825S-3302 (TO-220) or AP2112K-3.3 | The DevKit's AMS1117 regulator needs ~4.3 V+ in. An 18650 gives 3.0–4.2 V, so the board browns out as the cell drains. Wi-Fi bursts draw 300–500 mA, so tiny LDOs (MCP1700, HT7333, 250 mA) are **too weak** | 60–120 |
| 470–1000 µF electrolytic + 10 µF ceramic capacitor | Buffers Wi-Fi current spikes on the 3.3 V rail | 10 |
| **3.3 V microSD adapter (no on-board regulator)** | The common "Micro SD Card Module" has an AMS1117 and needs 5 V. On 3.3 V it fails or behaves erratically | 40–80 (swap) |
| **4.7 kΩ resistor** | Required pull-up on the DS18B20 data line | 1 |
| 2 × 100 kΩ resistors + 0.1 µF capacitor | Battery-voltage divider into GPIO34 | 2 |
| **TP4056 *with protection*** (DW01 + 8205, often marked "03962A") | Over-discharge and short protection for the cell. Buy this variant | (same price) |
| **CR2032 coin cell** | Keeps the DS3231 time when power is lost | 15 |
| Slide switch (SPST) | Cuts the battery before USB flashing (avoids back-feed) | 5 |
| Female header strips | So the ESP32 plugs in and can be swapped | 15 |

**Alternative:** an *ESP32 + 18650 battery-shield board* (charger, holder and a decent regulator on one PCB, about ₹600–800, estimate) replaces parts 1 and 6 and the LDO. It is fewer solder joints for a 15-unit build. Check that its regulator is rated ≥500 mA before buying.

### 2.3 Per logger: not priced in the deck

| Part | Options | Est. ₹ |
|---|---|---|
| Stand | Camera tripod (₹500–800), DIY 25 mm PVC pole on a weighted base (₹250–350), or an L-bracket wall mount (₹100–150) | 150–800 |
| Globe support arm | 6–8 mm nylon/PVC rod, 15–20 cm | 20 |
| High-temp silicone sealant (shared) | Seals the probe into the globe | — |
| Cable ties, velcro, "DO NOT MOVE" label | Anti-tamper | 20 |
| 5 V USB phone charger + 2 m cable | Mains power where an outlet exists (recommended) | 100–200 |

### 2.4 Shared equipment (one for the whole pilot)

| Item | Why | Est. ₹ |
|---|---|---|
| **Reference WBGT meter** (preferably with data logging) | Co-location week | 2,354–5,939 (deck range) |
| Multimeter (with mA range) | Wiring checks, sleep-current measurement | 500–900 |
| Thermometer for the ice-point test (or use a known-good DS18B20) | Bench test | — |
| Table salt + small airtight jar | 75% RH humidity check | 50 |
| 2–3 spare loggers (built) | Swap-in when a unit fails at a site | — |

---

## 3. Tools and workspace

- Soldering iron (temperature-controlled, 25–60 W), solder (0.8 mm, rosin core), flux, desoldering wick
- Wire strippers, flush cutters, small pliers, screwdriver set
- **Drill** + HSS or cobalt bits: 3 mm (pilot), 6.5 mm (probe hole), step bit or 12 mm for PG7 glands
- Centre punch, **bench vise with wooden jaw pads** (a ball spins and slips)
- Cutting oil or a drop of engine oil (for drilling stainless)
- Hot glue gun, heat-shrink tubing + heat gun or lighter
- Matte black spray paint (heat-resistant "matt black" preferred), masking tape
- Laptop with VS Code + PlatformIO, and a USB data cable (not charge-only)
- Labels or label printer: device ID on box, globe, shield and SD card

---

## 4. Safety first

### Lithium-ion cells in hot workplaces ⚠️
Kitchens and bakeries are hot, and an 18650 cell is a fire risk if it is abused.
- Use **branded, protected** 18650 cells from a reputable seller. Avoid "9900 mAh" fakes.
- **Never charge above 45 °C**, and don't let the cell exceed **60 °C**. Mount the box **low, shaded and ≥1 m from flames, ovens and hot metal**. Only the globe goes near the heat.
- Prefer **mains USB power** with the cell as backup, so the cell sits at a steady charge instead of cycling.
- Inspect at every visit. A swollen, hot or leaking cell gets removed immediately.
- Transport cells in a fire-safe pouch or tin with the terminals taped.

### Building
- Drill stainless with the ball **clamped in a vise**, at slow speed, with oil and eye protection.
- Spray paint outdoors or in a ventilated space.
- Solder in a ventilated space, and wash your hands after handling solder.

### At the site
- Nothing should hang over food-prep surfaces. Use no glass parts. Choose a wipeable enclosure.
- Route cables away from walkways and flames. Secure the stand so it can't tip.
- Get the owner's permission and a signed placement log **before** installing.

---

## 5. Electronics: wiring and power

### 5.1 Block diagram

```
 5V USB charger ──► TP4056 (protected) ──► 18650
   (optional,          IN        BAT±
    recommended)           OUT+ ──► [switch] ──┬──► LDO 3.3V ──┬──► ESP32 3V3 pin
                           OUT− ───────────────┼───────────────┼──► GND (common)
                                               │               ├──► SHT31-D VIN
                                       100k    │               ├──► DS3231 VCC
                                        ├──────┘               ├──► microSD VCC (3.3V type)
                                GPIO34 ─┤                      └──► DS18B20 VDD (+4.7k to DATA)
                                        100k
                                        └── GND
```

**Do not** feed the battery into the DevKit's `VIN`/`5V` pin. Feed the **external LDO's output into the `3V3` pin**. When flashing over USB, **switch the battery off**.

### 5.2 Wiring table

| From (module pin) | To (ESP32) | Notes |
|---|---|---|
| SHT31-D VIN | 3V3 | |
| SHT31-D GND | GND | |
| SHT31-D SDA | **GPIO21** | Breakout has pull-ups; I²C address 0x44 (ADR pin low) |
| SHT31-D SCL | **GPIO22** | Keep cable ≤50 cm, 4-core, twisted pairs if possible |
| DS3231 VCC / GND | 3V3 / GND | |
| DS3231 SDA / SCL | GPIO21 / GPIO22 | Shares the I²C bus (0x68; 0x57 is its EEPROM) |
| DS18B20 red (VDD) | 3V3 | |
| DS18B20 black (GND) | GND | |
| DS18B20 yellow (DATA) | **GPIO4** | **4.7 kΩ from DATA to 3V3** |
| microSD VCC / GND | 3V3 / GND | 3.3 V adapter only |
| microSD CS | **GPIO5** | |
| microSD SCK | **GPIO18** | |
| microSD MISO | **GPIO19** | |
| microSD MOSI | **GPIO23** | |
| Battery divider midpoint | **GPIO34** | 100 k from BAT+ (after the switch), 100 k to GND, 0.1 µF to GND |
| LDO in | TP4056 OUT+ (via switch) | 470–1000 µF + 10 µF on the LDO **output** |
| LDO out | 3V3 | |

### 5.3 Module-specific fixes

- **DS3231 "ZS-042" module:** it has a charging circuit meant for a *rechargeable* LIR2032. With a normal **CR2032**, remove the small resistor (often 200 Ω) or diode next to the battery holder, so it doesn't try to charge a non-rechargeable cell.
- **microSD module with an AMS1117 on it** (if you already bought it): on 3.3 V, bridge the regulator's input and output pads, or replace it with a 3.3 V adapter.
- **Power LED on the DevKit:** it draws a few mA all the time. On battery-only units, desolder it or cut its trace to extend runtime.

### 5.4 Perfboard layout tips

- Mount the ESP32 on **female headers** so it can be swapped.
- Make one **ground bus** and one **3.3 V bus** strip. Run all modules from them.
- Use **JST/Dupont connectors** for the external SHT31 and DS18B20 cables, so the globe and shield can be detached for transport.
- Label every connector.

### 5.5 Power budget (measure it, don't trust estimates)

DevKit boards are **not low-power** in deep sleep: the USB-UART chip, LED and regulator leakage add up to several mA. During the 48 h soak test (§10.6), measure the real average current with the multimeter in series:

```
runtime_days ≈ (cell_mAh × 0.8) / (average_mA × 24)
e.g. 2,500 mAh, 10 mA average → ≈ 8 days
```

So **use mains USB power wherever there is an outlet**, and plan a weekly battery swap for battery-only sites.

---

## 6. The black globe

The globe catches radiant heat from stoves, ovens, hot roofs and the sun. A 50 mm matte-black **metal** globe was the best of 17 small globes in a published one-day test (0.95 K mean radiant temperature error). Table-tennis-ball globes read **1.84–3.24 K low** (Sulzer et al. 2022). **Do not substitute a ping-pong ball.**

### 6.1 Parts
- 50 mm **hollow**, thin-walled (≈0.5–1 mm) stainless steel ball. Shake it and check it isn't solid. Hollow balls are sold as railing or decor balls.
- DS18B20 waterproof probe (6 mm × ~50 mm stainless sheath)
- High-temp silicone, matte black paint, a 15–20 cm nylon or PVC rod

### 6.2 Steps

1. **Mark the hole.** If the ball has a seam or an existing hole, use it. Otherwise centre-punch a dimple.
2. **Clamp** the ball in the vise between wooden pads.
3. **Drill** a 3 mm pilot hole, then open it to **6.5 mm**. Use slow speed, light pressure and a drop of oil. Deburr.
4. **Clean** the ball inside and out with soap and water, then alcohol. Dry it completely.
5. **Mark the probe depth:** ball radius (25 mm) + wall thickness, so the probe tip sits at the **centre**. Wrap tape on the sheath at that mark.
6. **Insert the probe** to the tape mark. Seal the gap with **high-temp silicone**, which holds it and keeps water out. Let it cure for 24 h.
7. **Mount** the globe on the nylon/PVC rod with silicone or a small clamp. The **rod, not the probe cable, carries the weight**. Plastic, not metal, keeps heat from conducting along the support.
8. **Paint:** mask the probe cable and rod. Apply **2–3 thin coats** of matte black, letting each dry. Even coverage matters more than thickness. No gloss.
9. **Label** it with the device ID (on the rod, not on the globe surface).

**Equilibration:** a 50 mm globe settles in roughly 5–10 minutes. After placing or moving it, ignore the first 15 minutes of data.

---

## 7. The radiation shield

The SHT31-D must measure **air**, not radiant heat. A white, ventilated, stacked-plate shield shades it while letting air flow through.

### 7.1 Parts (DIY, within the ₹327 budget)
- 6–8 white plastic plates or plant-pot saucers, ~12–15 cm diameter
- 3 × M5 threaded rods (~15 cm) + nuts + washers, **or** 3 long bolts
- Spacers: 15–20 mm lengths of plastic tube or stacked nuts
- One plate with no centre hole for the **top** (a rain and drip cap)

### 7.2 Steps

1. Drill **3 holes at 120°** near the rim of every plate, using a paper template so they line up.
2. Cut a **~5 cm centre hole** in all plates **except the top one**, for airflow and to fit the sensor.
3. Stack the plates on the rods with **15–20 mm spacers**, top cap uppermost, concave sides facing down (like a stack of umbrellas).
4. Hang the **SHT31-D in the middle** of the stack, on its cable, with the sensor chip **not touching** any plate.
5. Attach the shield to the stand with one rod extended as a mounting arm.
6. **Kitchen note:** oily vapour can foul the humidity sensor. If the site has heavy frying, consider an SHT31 variant with a **PTFE/mesh filter cap** (optional upgrade). Inspect and clean at every visit.

---

## 8. Enclosure and stand assembly

### 8.1 Box preparation
1. Drill holes for **3 PG7 cable glands** on the **bottom** face (so water can't run in): SHT31 cable, DS18B20 cable, USB power.
2. Drill 2–4 mounting holes on the back for screws or cable ties to the stand.
3. Fix the perfboard on standoffs or with double-sided foam tape. Fix the 18650 holder with a cable tie.
4. Leave the microSD card **reachable** without unscrewing everything, because you'll pull it weekly.
5. Stick a label outside: device ID, team contact, "Heat logger · student research project · please do not move".

### 8.2 Mounting geometry

| Element | Height | Placement |
|---|---|---|
| Globe | **1.1 m** (standing work) or 0.6 m (seated work) | At the **worker's position**, with a clear "view" of the heat source the worker faces |
| Shield (air sensor) | Same height as the globe | 20–30 cm to the side, **never between the globe and the heat source** |
| Box | 0.5–0.8 m | Below, shaded, away from heat; the cell must stay cool |

### 8.3 Final assembly
1. Route the cables through the glands and tighten them. Leave a **drip loop** (a U-bend below the gland) on every cable.
2. Connect the external sensors via the labelled connectors.
3. Close the box, switch on, and watch the status LED or serial for the first reading.
4. Cable-tie the box, the shield arm and the globe arm to the stand.

---

## 9. The colour board

Workers need **no phone and no reading**. The board shows **shape plus colour**, so it never relies on colour alone.

### 9.1 Design (A3, landscape)

```
┌──────────────────────────────────────────────────────────────────────┐
│  TODAY · आज · આજે                                                      │
│                                                                        │
│   ●  NORMAL        ▲  CAUTION        ■  HIGH HEAT                      │
│  (green circle)   (amber triangle)  (white square on red)              │
│        [ movable frame / clip marks today's level ]                   │
│                                                                        │
│   HOT HOURS:   ____  to  ____      ← write with dry-erase marker      │
│                (largest type on the board)                             │
│                                                                        │
│   [pictogram: person resting + clock]   [pictogram: glass of water]   │
│    "10 min rest every hour"              "Drink water often"           │
└──────────────────────────────────────────────────────────────────────┘
```

The deck specifies only the High-heat symbol (a white square on red). The circle and triangle shown for the other levels are a suggestion. Test them in user testing.

### 9.2 Build
1. Make the print master per language (see BUILD_GUIDE §10.3). Keep words minimal and in the site's chosen language.
2. Print in A3 colour at a local print shop and **laminate** it (thick, matte to reduce glare).
3. Make the **level marker**: a coloured clip, a magnet on a steel-backed board, or a cut-out frame on velcro.
4. Mount it where **every worker passes**: the kitchen entrance or beside the water pot, at eye height.
5. Hand the shift-setter **dry-erase markers + a cloth**, and show them how to set it each morning from the evening message.

---

## 10. Bench tests (every logger)

Record results in the **unit test sheet** (§16.2). A logger that fails any test does not leave the bench.

### 10.1 Power-on and wiring
- Before inserting the ESP32: check the 3V3 bus reads **3.25–3.35 V**, and that there is **no short** between 3V3 and GND.
- Insert the ESP32 and flash the firmware (BUILD_GUIDE §3.5). Serial must print one CSV row every 60 s.

### 10.2 Sensor sanity (5 min)
- Ta and RH are plausible room values. Tg is within ~1 °C of Ta in a room with no heat source.
- Breathe on the SHT31: RH rises quickly and recovers. Hold the globe in your palm: Tg rises.

### 10.3 Ice-point check: globe probe (DS18B20)
Do this **before** the probe is sealed into the globe, or with a spare probe from the same batch.
1. Fill a glass with **crushed ice**, top it up with cold water and stir for 2 min.
2. Insert the probe tip into the middle, not touching the glass. Wait 3 min.
3. Expect **0.0 ± 0.5 °C** (DS18B20 spec). Outside ±0.5 °C, replace the probe.

### 10.4 Salt check: humidity (SHT31-D)
1. Put a few spoons of **table salt** in a small cup and add water drop by drop until it is a **damp slurry** with undissolved salt.
2. Put the cup and the SHT31 (powered, logging) in an **airtight jar**, with the sensor not touching the salt.
3. Wait **6–12 h** at a steady room temperature.
4. Expect **≈75% RH** (saturated NaCl). Within **±3%** passes. A larger offset is recorded as a correction or means a replacement.

### 10.5 Side-by-side inter-comparison
Put **all built loggers together** in one room for 2–3 h. All Ta should agree within ~0.5 °C, RH within ~3%, and Tg within ~1 °C. An outlier means a bad sensor or a wiring fault.

### 10.6 48-hour soak (the first 2 prototypes, then a 12 h soak per unit)
- Leave it running unattended on **battery only**. Check: no resets (`seq` continuous), uploads succeed, SD rows are complete, and the time stamps are correct.
- **Measure the average current** (multimeter in series on the battery lead) and calculate the runtime (§5.5).
- Pull the Wi-Fi for 2 h, then restore it: the backlog uploads with no duplicates.

### 10.7 Globe response
Place the logger 1 m from a heat source (a room heater, a sunny window or a kitchen stove) for 30 min. Tg should rise clearly above Ta, while the shielded Ta rises much less. **If Ta rises as much as Tg, the shield is leaking radiation.** Fix the shield.

---

## 11. Co-location calibration week

**Purpose:** each logger's WBGT is compared with the **reference meter**, the natural wet-bulb estimate is fitted (`k`, `c`), and the errors are **published**. This is gate G2 (target: within ±2 °C WBGT).

### 11.1 Setup
1. Choose a location with a **range of heat**: ideally both a **sunny outdoor spot** (January sun drives globe temperatures well above air) and an **indoor hot spot** (a friendly kitchen or bakery near the oven, with permission).
2. Arrange all loggers in an **arc**, at **equal distance** from the heat source, **same height** (1.1 m), 30+ cm apart, **not shading each other**. Put the reference meter in the arc too.
3. **Rotate positions daily** (shift every unit one place along), so position effects average out.
4. Sync all clocks (NTP via Wi-Fi), and set the reference meter clock to the same time.

### 11.2 Run
- **7 days.** Hot hours matter most: make sure you capture the midday sun and the kitchen rush hours.
- If the reference meter has **no data logger**, record its readings **every 15 min** during hot hours (WBGT, Ta, RH, Tg if shown) on the sheet, with the exact time.
- Photograph the setup every day.

### 11.3 Analyse and publish
Run the calibration script (BUILD_GUIDE §13). For each logger, report bias, MAE, max error, % within ±2 °C, and pass/fail.

> ⚠️ Most low-cost WBGT meters **compute** natural wet-bulb from Ta, RH and Tg rather than using a wetted wick. If you can borrow a **wet-wick (ISO 7243) WBGT instrument** for even one day, do so, and state which reference you used.

---

## 12. Site installation

### 12.1 Before you go
- [ ] The host has agreed. The **placement log** and **data-use agreement** are ready to sign (site-level data only, no names, agreed with workers)
- [ ] The logger passed the bench tests and co-location. Device ID registered on the server
- [ ] Wi-Fi details for the site, or the shift-setter's hotspot, are in the firmware, or plan for SD-only
- [ ] Board printed in the site's language, plus markers
- [ ] Installation kit packed (§16.3)

### 12.2 Choosing the exact spot
1. **Ask:** "Where do people work in the most heat, for the longest?" (for example the tandoor operator's position, or the oven-loading spot).
2. Place the globe **where that worker stands**, at 1.1 m, with the same **view of the heat source** the worker has.
3. **Avoid:** touching or being within ~0.5 m of hot metal or flame (damage, conduction), blocking a walkway, being right under an exhaust hood or in a fan's jet (unless the worker stands there too), and being above food prep.
4. Make sure **nothing shades the globe** from the heat source: not the box, not the shield, not shelves.
5. Keep the **box low and shaded**, far from the heat.

### 12.3 Install
1. Set up the stand, then attach the globe, shield and box. Cable-tie everything.
2. Connect power (mains USB preferred). Switch on.
3. Confirm the **first upload** on the server status page, or by phone.
4. **Photograph** from two angles, and one close-up showing the distance to the heat source.
5. Measure and record the height, the distance to the heat source and the orientation.
6. Fill in the **placement log** (§16.4). The host signs.
7. Put up the **board**. Brief the shift-setter (5 min): what the evening message is, how to set the board, how to play the voice note, and how to reply.
8. Tell the workers, in their language, what the logger measures (**the place, not the person**) and who to ask if they have concerns.

### 12.4 After installing
- Ignore the first 15 minutes of data.
- The site runs in **shadow mode** (forecasts made, not sent) until it has **≥7 days** of data. Then the evening messages start.

---

## 13. Maintenance and retrieval

### Weekly visit (≈20 min per site)
- [ ] The logger is in **the same position** (compare with the placement photo)
- [ ] The globe is clean: wipe off grease or dust, check the paint isn't scratched off
- [ ] Shield plates are clean, and the sensor is not touching any plate
- [ ] The cell is not swollen or hot. Swap or charge it (battery-only sites)
- [ ] Copy the SD card to a laptop (backup), then reinsert it
- [ ] The board is being used: is the level set today, and are the hours written?
- [ ] Ask the shift-setter: any problems? Was a plan "not possible", and why?
- [ ] Note everything in the visit log

### Retrieval (end of pilot)
1. Do a final SD copy, then power off.
2. Photograph the position before removing anything.
3. Remove it, clean up and thank the host. Leave the board if they want it.
4. Agree how they'll see their site's results (the scoreboard link).

---

## 14. Building 15+ units: assembly line

Build the **2 prototypes first** (gate G1). Only after their 48 h soak passes, build the rest in **batches of 4–6**.

| Station | Task | Est. time per unit (batch) |
|---|---|---|
| A | Prep: label all parts with the device ID, cut and strip wires, crimp connectors | 15 min |
| B | Perfboard: headers, buses, LDO + caps, pull-up, divider | 30 min |
| C | Module wiring: SHT31, DS3231 (CR2032 fix), SD, battery, switch | 20 min |
| D | Globe: drill, clean, seal probe (24 h cure), paint (separate day) | 20 min active |
| E | Shield: drill plates (template), stack, mount sensor | 20 min |
| F | Box: glands, mounting, final assembly | 15 min |
| G | Flash, bench tests §10.1–10.5 | 20 min + 6–12 h salt test (parallel) |

Two people working as a line can finish about **4–6 units per day** once the globes are pre-made (these are estimates). Do **globes and shields in bulk first**, because silicone and paint need curing time.

---

## 15. Troubleshooting

| Symptom | Check | Fix |
|---|---|---|
| Nothing on serial | USB cable is data-capable? Correct COM port and driver? | Change cable; install the CP210x/CH340 driver; hold BOOT while uploading |
| Random resets when Wi-Fi starts | 3.3 V droops on transmit | Bigger capacitor on the 3V3 rail; LDO rated ≥500 mA; fresh cell |
| Tg = −127 °C | 1-Wire wiring / no pull-up | Reseat the connector; fit the 4.7 kΩ DATA→3V3 |
| SHT31 values NaN | I²C wiring/address | Run an I²C scanner sketch; expect 0x44 and 0x68; shorten the cable |
| SD writes fail | 5 V-type module / card format | Use the 3.3 V adapter; FAT32; reseat the card |
| Time stamps 2000-01-01 | RTC never set or battery dead | Fit a CR2032 (and remove the charge resistor); do one Wi-Fi sync |
| Ta reads hot near the stove | Shield leaking radiation, or the sensor touching a plate | Re-centre the sensor; add plates; move the shield to the side |
| Tg ≈ Ta at a hot station | Globe shaded or turned away | Re-check placement against the photo |
| Battery lasts only 2–3 days | DevKit sleep current, power LED | Mains power; remove the LED; check that firmware deep sleep works |
| Box hot inside | Mounted too close to heat or in sun | Lower and shade the box; only the globe goes near the heat |

---

## 16. Checklists and templates

### 16.1 Unit identity
Every logger gets an ID, `SIM-01` … `SIM-18`. Label the **box, globe rod, shield, SD card and charger cable** with it.

### 16.2 Unit test sheet (one per logger)

```
Device ID: ______   Firmware: ______   Builder: ______   Date: ______
[ ] 3V3 rail: ____ V        [ ] No 3V3–GND short
[ ] Serial rows every 60 s  [ ] I²C scan: 0x44 ☐ 0x68 ☐
[ ] Ice point: ____ °C (pass 0.0 ± 0.5)
[ ] Salt test: ____ % RH (pass 75 ± 3)
[ ] Inter-comparison: ΔTa ____  ΔRH ____  ΔTg ____
[ ] 12 h soak OK, avg current ____ mA, est. runtime ____ days
[ ] Offline → online backlog OK, no duplicates
[ ] Globe response: Tg − Ta at 1 m from heat = ____ °C
Co-location: bias ____ MAE ____ max ____ %within±2 ____   PASS / FAIL
```

### 16.3 Installation kit
Logger (globe, shield, box) · stand · cable ties · velcro · USB charger + 2 m cable · spare charged 18650 · spare SD card · small screwdriver set · measuring tape · phone (photos, hotspot) · printed placement log + data-use agreement · board + level marker + dry-erase markers + cloth · team contact cards in the site language.

### 16.4 Placement log (signed by the host)

```
Site alias (public): __________   Site type: kitchen / bakery / laundry / workshop / other
City: __________   Host name & signature (kept private): __________
Device ID: ______   Installed (date, time): ______   Installer: ______
Shift times: ______   Off days: ______   Workers on shift (count only): ____
Logger position: what task/heat source? ________________
Globe height: ____ m   Distance to heat source: ____ m   Facing: ____
Fans / exhaust on during shift? Y/N   Doors/windows: ______   Sun on the spot? Y/N
Power: mains USB / battery only     Wi-Fi: site / hotspot / none (SD only)
Photos taken: [ ] wide #1  [ ] wide #2  [ ] distance close-up
Data use agreed with workers: [ ] yes, date ____   Site-level data only, no names: [ ]
Language for message / voice / board: ______
Removed (date): ______
```

### 16.5 Visit log

```
Date | Site alias | Device | Position unchanged? | Globe/shield clean? | Battery/power |
SD copied? | Board set today? | "Not possible" reasons | Notes | Visitor
```
