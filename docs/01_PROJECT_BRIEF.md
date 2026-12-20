# Simmmer: Project Brief

**Team SunriseCollector** · Global Sustainability Challenge 2026–27 · Phase 1 (Ignite)
**Theme:** Adaptation & Resilience · **Focus area:** Heat resilience
**Status (20 Dec 2026):** Planned, not built. Only the forecast-correction proof of concept is done.

---

## One line

> **Workers get a heat forecast for the district. Simmmer forecasts the workplace.**

Simmmer puts a low-cost heat logger (about ₹2,761 in parts) at a hot workplace for a few weeks. It learns how that site differs from the free public weather forecast. Then, every evening, it sends whoever sets tomorrow's shift a site forecast for the next 1 to 5 days with a work-rest plan. The next day the logger reading is used to check the forecast, and the result goes on a public scoreboard.

---

## The problem

| Fact | Source |
|---|---|
| India lost an estimated **247 billion potential labour hours** to heat in 2024 (modelled) | Lancet Countdown 2025 |
| **82%** of workers measured were above the recommended WBGT limit in the hotter season, **42%** in the cooler season | Venugopal et al. 2015 (442 workers, 18 workplaces) |
| Hotels (34.8 °C WBGT) and bakeries (34.0 °C) read **hotter than construction sites** (31.9 °C) | Venugopal et al. 2015 |
| **64.4%** of indoor and **54.2%** of outdoor workers never change their working hours, because employers set the schedule | IIED 2026 |
| Only **3 of 37** Indian heat action plans explicitly mention indoor workers | CPR 2023 |

**Root cause:** heat warnings stop at the **district** level and assume **outdoor sun**. No one routinely measures heat **where the work happens**. So the person who plans tomorrow's shift (supervisor, contractor or owner) has **no number for their own workplace**.

**Pain point:** *Whoever sets tomorrow's shift does not know how hot their own workplace will be.*

---

## The solution: three pillars

| # | Pillar | What it does | Status |
|---|---|---|---|
| 1 | **Measure** | An ESP32 logger reads air temperature, humidity and black-globe temperature all shift, and estimates **WBGT** (wet-bulb globe temperature, the standard measure of heat stress at work) | Planned |
| 2 | **Correct** | A LightGBM model corrects the free public forecast (DWD ICON via Open-Meteo), and a **site offset** learned from the logger turns it into a forecast for that site | **PoC done** |
| 3 | **Deliver** | An evening message to the shift-setter (forecast, work-rest plan and one-tap reply), a **colour board** at the site and a **voice note** in the site's language | Mockups |

### The loop at each site

```
1. Measure at the workplace  →  2. Learn the site gap  →  3. Forecast and plan
          ↑                                                      ↓
5. Move the logger on   ←   4. Check every day (public scoreboard)
```

**"Weeks, not forever":** once a site's pattern has been learned, the logger moves to the next site. The learned offset is meant to keep that site's forecast going.

---

## Who it serves

| Role | Who | What they get |
|---|---|---|
| **Primary user** | The shift-setter: supervisor, contractor or owner | A 1–5 day site forecast, a work-rest plan and a one-tap reply |
| **Beneficiaries** | Workers in kitchens, bakeries, laundries, workshops and construction | A colour-and-shape board and a voice note. They need no phone and no reading |
| **Data user** | City heat officers | Checked site-level data on a public scoreboard. No names |
| **Knowledge** | Researchers and policy-makers | An open dataset of measured workplace heat, and evidence toward a numeric limit |

**Persona:** Ramesh K. (alias), a kitchen supervisor in Ahmedabad with 14 cooks and 3 tandoors. *"The TV says Ahmedabad is 44 degrees. Near my tandoor at 1 o'clock it feels like 55."*

---

## Proof so far: the proof of concept on public data

Tested at 27 Indian weather stations. The model was trained on 2024–25 and tested on 1 Mar–30 Jun 2026, a season it never saw.

| Result | Number |
|---|---|
| Error of the daily maximum heat-index forecast | **18–22% lower**, 1 to 5 days ahead (95% CI excludes zero at all leads) |
| Unseen station, after **1 week** of local data | Error **2.42 → 2.09 °C** (6 weeks: 1.95 °C) |
| Danger days caught (HI ≥ 41 °C), 2 days ahead | **71%** vs 67% for the public forecast; false alarms **17%** vs 24% |
| Chennai case study | 84 of 85 danger days caught (public forecast: 73) |

**Limits the team states itself:** these are stations, not workplaces, and the heat index is not WBGT. Only one hot season was tested. One day ahead, persistence wins. On days of 40 °C or more, the correction **smooths the peak** (hit rate 53% vs 79%). A site with no local data gains little.

---

## What makes it different

1. **Works at the workplace.** None of the 8 Indian and global approaches reviewed measures heat at an indoor worksite.
2. **Covers indoor and winter-hot sites,** which clock rules ("no outdoor work 12–3") miss.
3. **Checks every forecast** against the logger and publishes the score.
4. **A logger for weeks, not forever.** At ₹2,761 in parts versus ₹59,849 for an imported Kestrel WBGT meter, 15 loggers cost less than one meter.

---

## Cost

| Item | ₹ |
|---|---|
| One logger, parts only (10 parts) | 2,761 |
| 15 loggers + 15% shipping and contingency | 47,619 |
| Reference WBGT meter (low-cost) | 2,354–5,939 |
| Imported Kestrel 5400, for comparison | 59,849 |
| Not priced yet | stand, server, message channel, boards, field visits |

---

## Biggest risks

1. **Rest becomes unpaid time.** This is the main risk of doing harm. Response: move heavy tasks to cooler hours instead of cutting hours, and record pay.
2. **Cheap sensors read low,** which gives false safety. Response: a 50 mm metal globe, one week beside a reference meter, and the error published.
3. **Supervisors may not act on the plan.** Response: test the message, and track use with the one-tap reply and site visits.
4. **Data used against workers.** Response: site-level data only, no names, and data use agreed with workers first.

---

## Timeline

| Date | Milestone |
|---|---|
| Mid-Dec 2026 | Phase 1 results |
| Dec 2026 – Feb 2027 | Winter pilot: about 15 sites, 10–20 loggers |
| **22 Feb 2027** | **Phase 2 due** |
| Mar 2027 | South Asia final, Mumbai |
| 20–21 May 2027 | Global Finale |

> **Note:** the deck put "build and check loggers" in early December 2026. As of 20 Dec no step has started, so the plan is re-baselined in [02_IMPLEMENTATION_PLAN.md](02_IMPLEMENTATION_PLAN.md).

## Team

Atharv Kshatriya · Atharva Sharma · Pritesh Beladiya · Jeet Gondaliya · Shlok Khandelwal · Anand Madan
