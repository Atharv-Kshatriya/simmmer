"""Site-specific heat relief suggestions, including fixed-deadline protocols.

Many shifts cannot move tasks out of the hottest hours because of rush orders, customer demand,
curing/baking schedules, or hard project deadlines. This module provides practical, low-cost,
workplace-specific cooling, rotation, engineering, and hydration measures grouped by:

* ``fixed_deadline`` — ways to keep critical work moving safely *during* hot hours
* ``engineering``    — site-level passive/low-cost physical heat reductions
* ``recovery``       — fast-acting cooling & hydration protocols during breaks
"""
from __future__ import annotations

SITE_TYPES = {
    "kitchen": "Commercial Kitchen",
    "bakery": "Bakery & Oven Room",
    "laundry": "Laundry & Pressing Unit",
    "workshop": "Workshop, Forge & Foundry",
    "construction": "Construction & Outdoor Site",
    "other": "General Hot Workplace",
}

LEVEL_LABELS = {
    "normal": "Normal heat (< 29 °C WBGT)",
    "caution": "Caution (29–31.9 °C WBGT)",
    "high": "High heat (≥ 32 °C WBGT)",
}

STATION_ROLES = {
    "general": "General floor",
    "cooking": "Hot line / Stove / Tandoor",
    "prep": "Prep / Chopping / Cold zone",
    "oven": "Oven / Hearth / Kiln",
    "dough": "Mixing / Shaping / Packing",
    "press": "Ironing / Steam press / Dryer",
    "sorting": "Sorting / Folding / Dispatch",
    "weld": "Forge / Welding / Grinding",
    "assembly": "Assembly / Inspection / Bench",
    "outdoor": "Slab / Masonry / Lifting",
    "shade_support": "Rigging / Tool & Water support",
}

# Structured site-specific heat-relief library.
RELIEF_GUIDE: dict[str, dict] = {
    "kitchen": {
        "headline": "Cut radiant heat at the line without stopping lunch or dinner service",
        "why_hot": "Open burners, tandoors, fryers, and boiling steam trap both radiant and humid heat right at chest height during fixed meal rushes.",
        "fixed_deadline": [
            {
                "title": "20-minute hot-line relay swap",
                "when": "caution",
                "cost": "Free · Day 1",
                "impact": "−2 to −4 °C effective load per worker",
                "detail": "When lunch/dinner orders cannot wait, pair each stove/tandoor cook with a prep or plating helper. Swap stations every 20–25 minutes so output never drops while core body heat resets.",
            },
            {
                "title": "Ice-bucket forearm dunk behind the pass",
                "when": "high",
                "cost": "Low · < ₹200",
                "impact": "Fastest core cooling in 2–3 min",
                "detail": "Keep a clean basin of cool water (15–20 °C) beside the wash area. Submerging hands and forearms to the elbow during a 2-minute order lull drops heart rate much faster than standing in front of a warm fan.",
            },
            {
                "title": "Directional exhaust-assist airflow (never across flames)",
                "when": "caution",
                "cost": "Low–Moderate",
                "impact": "Faster sweat evaporation & smoke removal",
                "detail": "Place a pedestal fan angled behind cooks toward the hood or open window to push humid air out. Do not blow directly into open burner flames or eyes.",
            },
            {
                "title": "Batch pre-prep & lid discipline during rush",
                "when": "normal",
                "cost": "Free · Day 1",
                "impact": "Lower steam humidity in peak hour",
                "detail": "Keep lids on simmering stockpots and chop/portion garnishes in the cooler zone before burners reach full output. Pre-boil staples once instead of rolling steam all afternoon.",
            },
            {
                "title": "Wet-cotton neck wrap rotation from a cooler box",
                "when": "high",
                "cost": "Low · ~₹100/worker",
                "impact": "Immediate perceived relief on hot line",
                "detail": "Keep two damp cotton cloths per cook inside a small insulated cooler box with chilled water (not ice directly on skin). Swap every 30 minutes without leaving the line.",
            },
        ],
        "engineering": [
            {
                "title": "Reflective foil/stainless baffle beside tandoors & fryers",
                "cost": "Low–Moderate",
                "detail": "A removable sheet metal or foil-backed shield between hot appliances and prep tables cuts radiant heat reaching workers' sides.",
            },
            {
                "title": "Check & clean hood grease filters weekly",
                "cost": "Free · Maintenance",
                "detail": "Clogged mesh filters cut exhaust draw sharply, trapping humid heat inside the kitchen.",
            },
            {
                "title": "Cross-ventilation doorway & make-up air louver",
                "cost": "Moderate",
                "detail": "Exhaust hoods only work if cooler outside air can enter near floor level behind the cooks.",
            },
        ],
        "recovery": [
            "Keep a covered pitcher of cool drinking water (12–15 °C) with pinch of salt/lemon (ORS) within 5 steps of every station — workers drink twice as often when it is visible.",
            "Seat break area away from hot oven walls and dishwasher steam vents; use light cotton shirts instead of heavy polyester aprons where safe.",
            "Buddy check at peak hour: ask the person next to you if they feel dizzy, nauseous, unusually irritable, or stopped sweating.",
        ],
        "station_tips": {
            "cooking": "Swap off the burner for 5–10 min every 20–30 min during rush; use wet neck towel + chilled ORS right behind the pass.",
            "prep": "Stay in the coolest/shaded corner and act as the relay partner so hot-line cooks get rotating micro-breaks without slowing service.",
            "general": "Drink 1 cup (200 mL) of cool water every 20 minutes; keep lids on boiling pots to cut kitchen humidity.",
        },
    },
    "bakery": {
        "headline": "Protect bakers during fixed oven-firing and dawn-to-noon bake runs",
        "why_hot": "Deck and rotary ovens radiate intense infrared heat long after heating elements switch off, and dough schedules cannot always wait.",
        "fixed_deadline": [
            {
                "title": "Batch-load & minimize oven-door open time",
                "when": "normal",
                "cost": "Free · Day 1",
                "impact": "Cuts radiant heat bursts by ~30–40%",
                "detail": "Stage full trays on racks right beside the oven before opening the door so loading takes seconds instead of multiple hot blasts into the baker's face and chest.",
            },
            {
                "title": "Oven-to-packing carousel every 25 minutes",
                "when": "caution",
                "cost": "Free · Day 1",
                "impact": "Continuous bake run with safe recovery",
                "detail": "Rotate bakers between oven loading, dough shaping, and cooling/packing tables every 25–30 minutes so peak radiant exposure is shared across the crew.",
            },
            {
                "title": "Aluminized heat-reflective apron & forearm sleeves",
                "when": "high",
                "cost": "Moderate · Reusable",
                "impact": "Blocks direct radiant heat at the oven door",
                "detail": "Reflects infrared rays away from torso and wrists during unavoidable peak-heat oven unloading while remaining quick to remove during breaks.",
            },
            {
                "title": "Chilled bench-side wrist/forearm cooling tray",
                "when": "high",
                "cost": "Low · < ₹200",
                "impact": "Rapid cool-down between batch timers",
                "detail": "Use the 3-minute wait between oven timers to dip hands/forearms (after brushing off flour) into a clean cool-water basin placed outside the oven zone.",
            },
        ],
        "engineering": [
            {
                "title": "Insulate hot rack exteriors & seal worn oven door gaskets",
                "cost": "Low–Moderate",
                "detail": "Replacing frayed door seals stops superheated steam and air leaking directly into the room all shift.",
            },
            {
                "title": "High-level stack vent / exhaust fan above oven face",
                "cost": "Moderate",
                "detail": "Captures rising convective heat plumes immediately above the deck oven before they fill the whole room.",
            },
            {
                "title": "Separate cooling racks into a shaded ventilated room",
                "cost": "Free–Low",
                "detail": "Freshly baked trays act like room heaters for 45+ minutes; wheeling racks away lowers ambient temperature right at the shaping bench.",
            },
        ],
        "recovery": [
            "Keep sealed cool water bottles (flour-free cap) and ORS at the shaping/packing table, not beside the oven wall.",
            "Wear breathable, loose cotton trousers and short sleeves away from direct oven contact (with insulated mitts for loading).",
            "Schedule heavy flour-sack lifting before ovens reach peak temperature whenever possible.",
        ],
        "station_tips": {
            "oven": "Stage all trays before opening the door; swap with shaping/packing every 25 min and use cool forearm dips between bake cycles.",
            "dough": "Use the cooler bench zone to absorb peak-hour rotation and prepare next-day mixes early before ovens saturate the room.",
            "general": "Move hot cooling racks away from active benches and drink cool water at every batch timer.",
        },
    },
    "laundry": {
        "headline": "Beat high humidity and steam load when hotel or hospital orders are urgent",
        "why_hot": "Commercial laundries combine heat with extreme humidity (steam presses, tumblers, boiling washes), which stops sweat from evaporating effectively.",
        "fixed_deadline": [
            {
                "title": "Press ↔ folding table swap every 25 minutes",
                "when": "caution",
                "cost": "Free · Day 1",
                "impact": "Same daily linen output, half the heat spike",
                "detail": "Urgent hospitality loads rarely allow stopping presses. Rotating steam-press operators with dry folding/sorting tables gives active sweat-evaporation recovery without idling machines.",
            },
            {
                "title": "Exhaust-side cross-breeze (pull steam out, never toward faces)",
                "when": "caution",
                "cost": "Low · Fan placement",
                "impact": "Substantially lowers room humidity",
                "detail": "Position box/pedestal fans pointing OUT of windows or doors near dryers and steam presses to evacuate moisture rapidly. Never blow humid exhaust across another operator.",
            },
            {
                "title": "Micro-break shaded chair just outside steam zone",
                "when": "high",
                "cost": "Free · Day 1",
                "impact": "Real evaporative cooling in 5 min",
                "detail": "In high humidity, resting inside the steam bay barely cools the body. Even 5 minutes on a shaded bench with moving dry outside air drops skin temperature sharply.",
            },
            {
                "title": "Close washer/dryer doors promptly & drain traps away from feet",
                "when": "normal",
                "cost": "Free · Habit",
                "impact": "Cuts standing water evaporation",
                "detail": "Every open hot-water drum or puddle on the floor raises local RH by several percent, pushing WBGT straight into the high-heat zone.",
            },
        ],
        "engineering": [
            {
                "title": "Insulate bare steam & hot-water pipes with foam/foil jackets",
                "cost": "Low–Moderate",
                "detail": "One of the highest-return fixes in any laundry: uninsulated steam pipes radiate waste heat continuously for the whole shift.",
            },
            {
                "title": "Check dryer lint vents & exhaust ducting leaks",
                "cost": "Free · Maintenance",
                "detail": "Leaking dryer ducts dump moist hot air straight back into workers' breathing zone.",
            },
            {
                "title": "Dehumidified or dry-air cooling corner for staggered breaks",
                "cost": "Moderate",
                "detail": "Even a small dry hallway or verandah with a ceiling fan beats standing in a 75% RH press room.",
            },
        ],
        "recovery": [
            "Because humid heat causes silent dehydration, drink cool water with electrolytes (ORS/salted buttermilk) on a clock — every 20 min — even if not thirsty.",
            "Switch synthetic waterproof aprons for lighter cotton aprons when doing dry ironing or folding.",
            "Use cool damp neck cloths swapped from a dry-zone water jug (only effective in moving air outside the steam bay).",
        ],
        "station_tips": {
            "press": "Rotate off the steam press every 25 min onto folding/sorting; take 5-min rests in moving dry outside air.",
            "sorting": "Help run the press rotation relay during urgent afternoon loads so press operators stay cool and steady.",
            "general": "Keep floors dry and machine doors shut; drink salted cool water on a 20-min timer (humidity hides sweat loss).",
        },
    },
    "workshop": {
        "headline": "Manage fierce radiant heat in forges, foundries & welding bays on tight deadlines",
        "why_hot": "Furnaces, molten metal, welding arcs, and hot metal parts create intense directional radiation plus heavy physical exertion and protective clothing.",
        "fixed_deadline": [
            {
                "title": "3-person carousel for 2 hot-bay spots",
                "when": "high",
                "cost": "Free · Shift pairing",
                "impact": "100% deadline uptime, 33% less peak exposure",
                "detail": "When a pour, forge run, or weld deadline cannot slip, assign 3 workers to rotate every 20 min between the 2 hot tasks and 1 cooler bench task (measuring, deburring, tool staging).",
            },
            {
                "title": "Portable reflective heat-shield curtain",
                "when": "caution",
                "cost": "Low–Moderate",
                "impact": "Blocks 50–80% of line-of-sight radiant heat",
                "detail": "Roll a reflective aluminum sheet or heat-resistant curtain between the active furnace/forge and waiting workers or neighboring assembly benches.",
            },
            {
                "title": "Side-on velocity fan (respecting fumes & sparks)",
                "when": "caution",
                "cost": "Low",
                "impact": "Strong cooling without disturbing shielding gas",
                "detail": "Aim airflow across the cooling/rest station or sideways behind grinders so it cools sweat without blowing welding gas or sending sparks toward people.",
            },
            {
                "title": "PPE quick-vent breaks in shaded cool zone",
                "when": "high",
                "cost": "Free · Protocol",
                "impact": "Releases trapped heat under leather/aprons",
                "detail": "Heavy leather aprons, helmets, and gloves trap body heat rapidly. Stepping into a safe shade zone for 5–10 min to open outer layers and dunk forearms cools core heat dramatically.",
            },
        ],
        "engineering": [
            {
                "title": "White reflective roof paint or radiant barrier under tin sheets",
                "cost": "Low–Moderate",
                "detail": "Metal-roofed workshops gain huge indoor heat from sun overhead; reflective coating can drop roof surface temperature dramatically.",
            },
            {
                "title": "Insulate furnace outer doors & store cooling billets outside",
                "cost": "Low",
                "detail": "Moving glowing or hot finished pieces away from the assembly floor cuts background radiant load for hours.",
            },
            {
                "title": "Ridge vents / passive turbine ventilators",
                "cost": "Moderate",
                "detail": "Lets trapped superheated air escape naturally at roof peak with zero electricity cost.",
            },
        ],
        "recovery": [
            "Heavy sweating in forge/weld work loses significant sodium: provide cool ORS, lemon-salt water, or salted chaas right beside the rest bench.",
            "Keep a dedicated wash/cool station with forearm immersion buckets away from grinding dust and electrical outlets.",
            "Never work alone near high-heat furnaces on peak days — enforce a 30-min visual buddy check for confusion, cramps, or stumbling.",
        ],
        "station_tips": {
            "weld": "Step out every 20–25 min to vent apron/helmet and cool forearms; keep a reflective screen between your bench and nearby radiant sources.",
            "assembly": "Serve as the cool-station rotation partner (inspection/staging) so forge/weld crews recover while deadlines keep moving.",
            "general": "Drink cool electrolyte water every 15–20 min and keep hot finished metal clear of walkways.",
        },
    },
    "construction": {
        "headline": "Protect outdoor crews during fixed concrete pours, slab curing & tight milestones",
        "why_hot": "Direct solar radiation, reflected glare from concrete/steel, windless trenches, and hard physical lifting drive heat stress rapidly after 11 AM.",
        "fixed_deadline": [
            {
                "title": "Pop-up shade canopy directly over active slab/rebar zone",
                "when": "caution",
                "cost": "Low · Portable tarp",
                "impact": "−3 to −6 °C lower globe/WBGT instantly",
                "detail": "Even when a concrete pour or masonry wall cannot be postponed, rigging lightweight white/silver tarps on bamboo or scaffold poles blocks direct sun over stationary tying, plastering, or finishing teams.",
            },
            {
                "title": "Split-crew carousel during peak sun (11 AM–4 PM)",
                "when": "high",
                "cost": "Free · Crew scheduling",
                "impact": "Pour continues nonstop with zero collapse risk",
                "detail": "Break heavy lifting crews into small teams rotating 20–30 min on direct-sun work with 10 min under shade drinking chilled water and cooling necks.",
            },
            {
                "title": "Wet cotton hard-hat neck flap + light long sleeves",
                "when": "caution",
                "cost": "Low · ~₹80/worker",
                "impact": "Blocks direct solar burn & boosts cooling",
                "detail": "A dampened cotton neck flap attached under the helmet brim shields the back of the neck (key heat-sensing area) while light-colored cotton sleeves reflect solar radiation.",
            },
            {
                "title": "Water drum within 15 meters of every active floor",
                "when": "normal",
                "cost": "Free · Placement",
                "impact": "Doubles actual hydration intake on site",
                "detail": "If workers have to climb down three floors for water during a deadline push, they simply skip drinking. Move insulated drums up with the crew.",
            },
        ],
        "engineering": [
            {
                "title": "Shaded mist/fan rest tent with seating (not bare concrete)",
                "cost": "Low–Moderate",
                "detail": "Provide a ventilated ground-level or slab-level shade tent with benches so workers rest off sun-baked concrete slabs.",
            },
            {
                "title": "Cover metal rebar stacks & tools in shade/tarps",
                "cost": "Free · Low",
                "detail": "Sun-heated steel radiates intense heat and causes contact burns that slow work and increase stress.",
            },
            {
                "title": "Mechanize peak-hour hoists/wheelbarrows where available",
                "cost": "Moderate",
                "detail": "Reducing manual stair-carrying between 12 PM and 3 PM lowers metabolic heat sharply even when the job stays on schedule.",
            },
        ],
        "recovery": [
            "Enforce a mandatory 250 mL cool water cup every 15–20 minutes during high heat; add ORS packets to the site cooler box.",
            "Keep an emergency cooling kit under the shade tent: ice/cold water buckets, large towels, ORS, shade sheet, and direct ambulance/clinic number.",
            "Watch closely for heat-stroke red flags: confusion, slurred speech, fainting, vomiting, or hot dry skin — stop work IMMEDIATELY, move to shade, soak clothes with cool water, fan vigorously, and call medical help.",
        ],
        "station_tips": {
            "outdoor": "Work under portable tarp shade wherever possible; rotate into shade every 20–30 min and wear a wet cotton neck flap under your helmet.",
            "shade_support": "Keep chilled ORS drums within 15 m of active crews and track the 20-min rotation clock so no one stays in direct sun too long.",
            "general": "Drink 1 cup of cool water every 15–20 min and use the buddy check every 30 min.",
        },
    },
    "other": {
        "headline": "Practical heat relief when critical tasks cannot wait for cooler hours",
        "why_hot": "Enclosed rooms, low airflow, solar gain, and continuous physical pace combine to raise heat strain even when exact site conditions vary.",
        "fixed_deadline": [
            {
                "title": "Short-cycle task rotation (hot ↔ cool spot)",
                "when": "caution",
                "cost": "Free · Day 1",
                "impact": "Maintains deadline pace safely",
                "detail": "Pair demanding or hot-zone jobs with lighter or shaded jobs and rotate every 20–30 minutes so total work finishes on time without overloading any one worker.",
            },
            {
                "title": "Forearm & neck cooling station nearby",
                "when": "high",
                "cost": "Low · < ₹200",
                "impact": "Fast core-temperature drop in 2–3 min",
                "detail": "Keep a shaded bucket of cool water and clean cloths for quick wrist/forearm dipping and damp neck wraps during micro-breaks.",
            },
            {
                "title": "Cross-ventilation & temporary shade",
                "when": "caution",
                "cost": "Low",
                "impact": "Better sweat evaporation & lower radiant load",
                "detail": "Open opposite doors/windows, place fans to exhaust trapped hot air, and shield sunlit openings with light cloth or tarps.",
            },
        ],
        "engineering": [
            {
                "title": "Reflective roof/window shading on west-facing walls",
                "cost": "Low–Moderate",
                "detail": "Blocking afternoon sun before it enters the workspace is far cheaper than cooling the air inside afterwards.",
            },
            {
                "title": "Insulate hot surfaces & pipes near work benches",
                "cost": "Low",
                "detail": "Simple heat shields or insulation lower radiant exposure across the entire shift.",
            },
        ],
        "recovery": [
            "Keep cool drinking water and ORS visibly within arm's reach of every work area.",
            "Use breathable light-colored cotton clothing and allow outer protective layers to be vented during breaks.",
            "Establish a buddy system to spot dizziness, cramps, headache, nausea, or sudden fatigue early.",
        ],
        "station_tips": {
            "general": "Rotate between hot and lighter tasks every 25 min, drink cool water every 20 min, and cool forearms during breaks.",
        },
    },
}


def get_relief_guide(site_type: str, level: str = "high", deadline_locked: bool = False) -> dict:
    """Return site-specific relief advice prioritized for the heat level and deadline mode."""
    key = site_type if site_type in RELIEF_GUIDE else "other"
    data = RELIEF_GUIDE[key]
    order = {"high": 2, "caution": 1, "normal": 0}
    cur = order.get(level, 2)
    fixed = sorted(
        data["fixed_deadline"],
        key=lambda item: (
            0 if deadline_locked and order.get(item["when"], 0) <= cur else 1,
            -order.get(item["when"], 0),
        ),
    )
    return {
        "site_type": key,
        "site_label": SITE_TYPES.get(key, SITE_TYPES["other"]),
        "level": level if level in LEVEL_LABELS else "high",
        "level_label": LEVEL_LABELS.get(level, LEVEL_LABELS["high"]),
        "headline": data["headline"],
        "why_hot": data["why_hot"],
        "deadline_locked": deadline_locked,
        "fixed_deadline": fixed,
        "engineering": data["engineering"],
        "recovery": data["recovery"],
        "station_tips": data["station_tips"],
    }


def station_tip(site_type: str, station_role: str = "general") -> str:
    key = site_type if site_type in RELIEF_GUIDE else "other"
    tips = RELIEF_GUIDE[key]["station_tips"]
    return tips.get(station_role) or tips.get("general") or "Drink cool water every 20 min and take shade breaks during peak heat."
