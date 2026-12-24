"""Turn tomorrow's hourly site forecast into heat levels and a short work-rest plan.

Do-no-harm rule: a plan only MOVES heavy work and ADDS rest and water. It never shortens the
shift or cuts hours, because for daily-wage workers unpaid rest is the main risk of harm.
"""
from __future__ import annotations

from functools import lru_cache
from importlib import resources

import pandas as pd
import yaml

LEVELS = ("normal", "caution", "high")
FORBIDDEN_LINE_PREFIXES = ("cut", "shorten", "send_home", "reduce_hours")


@lru_cache
def load_thresholds(profile: str = "screening_v0") -> dict:
    data = yaml.safe_load(resources.files("simmmer").joinpath("thresholds.yaml").read_text("utf-8"))
    th = data[profile]
    if not th["caution"] < th["high"]:
        raise ValueError(f"threshold profile {profile}: caution must be below high")
    return th


@lru_cache
def load_messages(lang: str) -> dict:
    path = resources.files("simmmer").joinpath("messages", f"{lang}.yaml")
    if not path.is_file():
        path = resources.files("simmmer").joinpath("messages", "en.yaml")
    return yaml.safe_load(path.read_text("utf-8"))


def level_of(value: float, th: dict) -> str:
    if value >= th["high"]:
        return "high"
    if value >= th["caution"]:
        return "caution"
    return "normal"


def shift_slice(fc_local: pd.DataFrame, shift_start: str, shift_end: str) -> pd.DataFrame:
    """Hours whose interval overlaps the shift (hour blocks are [ts, ts+1h))."""
    day = fc_local.index[0].normalize()
    s = day + pd.Timedelta(shift_start + ":00")
    e = day + pd.Timedelta(shift_end + ":00")
    starts = fc_local.index
    return fc_local[(starts + pd.Timedelta(hours=1) > s) & (starts < e)]


def make_plan(fc_local: pd.DataFrame, shift_start: str, shift_end: str, th: dict) -> dict:
    """fc_local: one local day of hourly forecast (tz-aware local index), column wbgt_p80
    (and optionally wbgt_p50). Returns plan codes, the hot window and hourly levels."""
    shift = shift_slice(fc_local, shift_start, shift_end)
    if shift.empty:
        return {"level_max": "normal", "window": None, "lines": ["water"], "hourly": []}
    levels = shift["wbgt_p80"].apply(level_of, th=th)
    top = max(levels, key=LEVELS.index)
    window = None
    lines: list[str] = []
    if top != "normal":
        hot = (levels == top).to_numpy()
        best, cur_start, best_len = None, None, 0
        for i, flag in enumerate(list(hot) + [False]):
            if flag and cur_start is None:
                cur_start = i
            if not flag and cur_start is not None:
                if i - cur_start > best_len:
                    best, best_len = (cur_start, i - 1), i - cur_start
                cur_start = None
        w0 = shift.index[best[0]]
        w1 = shift.index[best[1]] + pd.Timedelta(hours=1)
        window = (w0, w1)
        if w0 > shift.index[0]:
            lines.append("heavy_before")
        lines.append(f"rest_{top}")
    lines.append("water")
    assert not any(l.startswith(FORBIDDEN_LINE_PREFIXES) for l in lines), "plan must never cut hours"
    peak_col = "wbgt_p50" if "wbgt_p50" in shift else "wbgt_p80"
    hottest_ts = shift[peak_col].idxmax()
    return {
        "level_max": top,
        "window": window,
        "lines": lines,
        "hottest": float(shift[peak_col].max()),
        "hottest_ts": hottest_ts,
        "hourly": [(ts, lvl, float(v)) for (ts, lvl), v in zip(levels.items(), shift["wbgt_p80"])],
    }


def fmt_time(ts: pd.Timestamp, lang: str = "en") -> str:
    """Local clock time in the language's style: "11:30 AM" (en), "सुबह 11:30 बजे" (hi)."""
    tf = load_messages(lang).get("time")
    if not tf:
        hour12 = ts.hour % 12 or 12
        suffix = "AM" if ts.hour < 12 else "PM"
        return f"{hour12}:{ts.minute:02d} {suffix}" if ts.minute else f"{hour12} {suffix}"
    period = ""
    for start_hour, word in tf["periods"]:          # sorted by start hour
        if ts.hour >= start_hour:
            period = word
    if ts.hour < tf["periods"][0][0]:
        period = tf["periods"][-1][1]               # small hours belong to "night"
    hour12 = ts.hour % 12 or 12
    hm = f"{hour12}:{ts.minute:02d}" if ts.minute else f"{hour12}"
    return tf["format"].format(period=period, hm=hm).strip()


def message_parts(plan: dict, alias: str, for_date: pd.Timestamp, lang: str = "en") -> dict:
    """Rendered pieces of the evening message. Used for plain text (assisted sending) and for
    template parameters (WhatsApp Cloud API, which forbids newlines inside parameters)."""
    m = load_messages(lang)
    ctx = {"alias": alias, "weekday": m["weekdays"][for_date.day_of_week]}
    if plan.get("window"):
        ctx["start"], ctx["end"] = fmt_time(plan["window"][0], lang), fmt_time(plan["window"][1], lang)
    hottest = None
    if plan.get("hottest_ts") is not None:
        hottest = m["hottest"].format(hottest=f"{plan['hottest']:.0f}",
                                      hottest_time=fmt_time(plan["hottest_ts"], lang))
    return {
        "title": m["title"].format(**ctx),
        "site": m["site"].format(**ctx),
        "level": m["level"][plan["level_max"]].format(**ctx),
        "hottest": hottest,
        "lines": [m["lines"][code].format(**ctx) for code in plan["lines"]],
        "ask": m["ask"],
        "footer": m["footer"],
    }


def render_message(plan: dict, alias: str, for_date: pd.Timestamp, lang: str = "en") -> str:
    p = message_parts(plan, alias, for_date, lang)
    out = [p["title"], p["site"], "", p["level"]]
    if p["hottest"]:
        out.append(p["hottest"])
    out.append("")
    out += ["• " + line for line in p["lines"]]
    out += ["", p["ask"], "", p["footer"]]
    return "\n".join(out)


def render_post_shift(alias: str, lang: str = "en") -> str:
    m = load_messages(lang)
    return m["post_shift"].format(alias=alias)


def language_reviewed(lang: str) -> bool:
    """Translations ship as drafts (reviewed: false) until a native speaker signs them off."""
    return bool(load_messages(lang).get("reviewed", False))


# ----------------------------------------------------------------- supervisor choices & alternatives

DENY_REASONS = {
    "deadline": "Fixed deadline / rush order — work cannot wait",
    "morning_busy": "Morning hours are busy with deliveries or prep",
    "too_few_staff": "Cannot rest the whole crew at the same time",
    "customer_hours": "Peak customer / service hours require full line",
    "shift_timing": "Need different start/end shift hours",
    "other": "Other operational reason",
}

SUPERVISOR_MODES = {
    "balanced": {
        "label": "Balanced model plan",
        "desc": "Move heavy work before peak heat and add rest during hot hours.",
    },
    "early_start": {
        "label": "Early start (same hours)",
        "desc": "Shift the whole workday earlier into cooler morning air without cutting hours.",
    },
    "split_shift": {
        "label": "Split heavy blocks",
        "desc": "Put heavy work in cool morning and late-afternoon blocks; light work + breaks in peak heat.",
    },
    "deadline_locked": {
        "label": "Fixed-deadline heat relief",
        "desc": "Keep work on deadline during hot hours using staggered rotation, micro-breaks & cooling.",
    },
}

BREAK_STYLES = {
    "hourly_10": "10 min rest every hour in shade",
    "half_hourly_5": "5 min micro-break every 30 min",
    "staggered_15": "15 min staggered crew rotation (zero downtime)",
}

HEAVY_PREFS = {
    "before_peak": "Heavy work before hottest hours",
    "split_cool": "Heavy work split: morning + late afternoon",
    "fixed_window": "Heavy work cannot move (use active relief)",
}

SHIFT_OFFSETS = [
    (-2, "Start 2 hours earlier (same length)"),
    (-1, "Start 1 hour earlier (same length)"),
    (0, "Keep normal shift hours"),
    (1, "Start 1 hour later (same length)"),
]


def _parse_hhmm(s: str) -> pd.Timedelta:
    h, m = (int(x) for x in s.split(":"))
    return pd.Timedelta(hours=h, minutes=m)


def _fmt_hhmm(td: pd.Timedelta) -> str:
    total = int(td.total_seconds() // 60) % (24 * 60)
    return f"{total // 60:02d}:{total % 60:02d}"


def _build_hourly_frame(hourly_rows: list, fc_day: pd.DataFrame | None = None) -> pd.DataFrame:
    """Return a clean tz-aware DataFrame with wbgt_p80 from either full forecast or plan detail."""
    if fc_day is not None and not fc_day.empty and "wbgt_p80" in fc_day:
        return fc_day.sort_index()
    if not hourly_rows:
        return pd.DataFrame(columns=["wbgt_p50", "wbgt_p80"])
    idx = [pd.Timestamp(ts) for ts, _, _ in hourly_rows]
    vals = [float(v) for _, _, v in hourly_rows]
    return pd.DataFrame({"wbgt_p50": vals, "wbgt_p80": vals}, index=pd.DatetimeIndex(idx))


def _estimate_hour_wbgt(fc: pd.DataFrame, ts: pd.Timestamp) -> float:
    """Pick exact forecast hour if present; otherwise estimate cool/warm edge from nearest hour."""
    if ts in fc.index:
        return float(fc.at[ts, "wbgt_p80"])
    if fc.empty:
        return 27.0
    nearest = min(fc.index, key=lambda idx: abs((idx - ts).total_seconds()))
    diff_h = (ts - nearest).total_seconds() / 3600.0
    base = float(fc.at[nearest, "wbgt_p80"])
    # Earlier morning hours are typically cooler; late evening slightly cooler after peak.
    if ts.hour < 10:
        return round(max(18.0, base - min(4.0, abs(diff_h) * 1.1)), 1)
    if ts.hour >= 18:
        return round(max(18.0, base - min(3.0, abs(diff_h) * 0.9)), 1)
    return round(base, 1)


def _break_text(level: str, break_style: str, groups: int) -> str:
    if level == "normal":
        return "Normal pace · water every 30 min"
    if break_style == "staggered_15":
        return f"Staggered 15 min shade break ({groups} rotating crews — line stays running)"
    if break_style == "half_hourly_5":
        return "5 min cool-down every 30 min + cool water"
    return "10 min rest in shade every hour" if level == "high" else "Short shade rest breaks every hour"


def build_custom_plan(
    hourly_rows: list,
    shift_start: str,
    shift_end: str,
    th: dict,
    site_type: str = "kitchen",
    prefs: dict | None = None,
    *,
    alias: str = "Site",
    for_date: pd.Timestamp | None = None,
    lang: str = "en",
    fc_day: pd.DataFrame | None = None,
    title_override: str | None = None,
    tag: str | None = None,
    why: str | None = None,
) -> dict:
    """Organize a shift per supervisor choices while avoiding hot hours and never cutting hours."""
    from . import relief

    prefs = prefs or {}
    mode = prefs.get("mode") if prefs.get("mode") in SUPERVISOR_MODES else "balanced"
    offset_h = int(prefs.get("shift_offset_h", 0) or 0)
    offset_h = max(-2, min(1, offset_h))
    break_style = prefs.get("break_style") if prefs.get("break_style") in BREAK_STYLES else "hourly_10"
    heavy_pref = prefs.get("heavy_pref") if prefs.get("heavy_pref") in HEAVY_PREFS else "before_peak"
    groups = max(2, min(4, int(prefs.get("rotation_groups", 2) or 2)))

    if mode == "early_start" and offset_h == 0:
        offset_h = -1
    if mode == "split_shift" and heavy_pref == "before_peak":
        heavy_pref = "split_cool"
    if mode == "deadline_locked":
        heavy_pref = "fixed_window"
        if break_style == "hourly_10":
            break_style = "staggered_15"

    fc = _build_hourly_frame(hourly_rows, fc_day)
    day0 = (for_date.normalize() if for_date is not None else (
        fc.index[0].normalize() if not fc.empty else pd.Timestamp.today().normalize()
    ))
    if not fc.empty and fc.index.tz is not None and day0.tzinfo is None:
        day0 = day0.tz_localize(fc.index.tz)

    base_s = _parse_hhmm(shift_start)
    base_e = _parse_hhmm(shift_end)
    dur_h = max(1, int(round((base_e - base_s).total_seconds() / 3600.0)))
    new_s = max(pd.Timedelta(hours=5), base_s + pd.Timedelta(hours=offset_h))
    new_e = new_s + pd.Timedelta(hours=dur_h)  # Do-no-harm: exact same shift duration!
    new_start_str, new_end_str = _fmt_hhmm(new_s), _fmt_hhmm(new_e)

    # Original peak for comparison.
    orig_peak = max((float(v) for _, _, v in hourly_rows), default=0.0)

    # Build hourly slots across the organized shift window.
    slot_hours: list[tuple[pd.Timestamp, str, float]] = []
    for i in range(dur_h):
        ts = day0 + new_s + pd.Timedelta(hours=i)
        wbgt = _estimate_hour_wbgt(fc, ts)
        slot_hours.append((ts, level_of(wbgt, th), wbgt))

    # Determine hot window (contiguous stretch of top level if above normal).
    top = max((lvl for _, lvl, _ in slot_hours), key=LEVELS.index) if slot_hours else "normal"
    new_peak = max((v for _, _, v in slot_hours), default=0.0)
    window = None
    hottest_ts = max(slot_hours, key=lambda x: x[2])[0] if slot_hours else None
    if top != "normal" and slot_hours:
        hot_flags = [lvl == top for _, lvl, _ in slot_hours]
        best, cur, best_len = None, None, 0
        for i, flag in enumerate(hot_flags + [False]):
            if flag and cur is None:
                cur = i
            if not flag and cur is not None:
                if i - cur > best_len:
                    best, best_len = (cur, i - 1), i - cur
                cur = None
        if best is not None:
            window = (slot_hours[best[0]][0], slot_hours[best[1]][0] + pd.Timedelta(hours=1))

    # Assign task type to every hour following the supervisor preference + model safety.
    slots = []
    sorted_by_cool = sorted(range(len(slot_hours)), key=lambda i: slot_hours[i][2])
    heavy_quota = max(1, min(3, len(slot_hours) // 3))
    cool_set = set(sorted_by_cool[:heavy_quota])
    if heavy_pref == "split_cool" and len(slot_hours) >= 4:
        # Take coolest morning slots and coolest late slot.
        cool_set = {0, 1, len(slot_hours) - 1}
        if len(slot_hours) >= 7:
            cool_set.add(len(slot_hours) - 2)
    elif heavy_pref == "before_peak" and window is not None:
        cool_set = {i for i, (ts, lvl, _) in enumerate(slot_hours) if ts < window[0] and lvl != "high"}
        if not cool_set:
            cool_set = {sorted_by_cool[0]}

    for i, (ts, lvl, wbgt) in enumerate(slot_hours):
        end_ts = ts + pd.Timedelta(hours=1)
        if heavy_pref == "fixed_window":
            if lvl == "high":
                task, kind = f"Fixed task · {groups}-crew relay + cooling", "rotate"
            elif lvl == "caution":
                task, kind = "Fixed task · micro-break & shade swap", "rotate"
            else:
                task, kind = "Full task pace (cool hour)", "heavy"
        elif i in cool_set and lvl != "high":
            task, kind = "Heavy / high-effort work", "heavy"
        elif lvl == "high":
            task, kind = "Light tasks + mandatory shade rest", "rest"
        elif lvl == "caution":
            task, kind = "Moderate / light tasks + shade breaks", "light"
        else:
            task, kind = "Regular work", "normal"
        slots.append({
            "time": f"{ts:%H:%M}–{end_ts:%H:%M}",
            "ts_iso": ts.isoformat(),
            "level": lvl,
            "wbgt": round(wbgt, 1),
            "task": task,
            "kind": kind,
            "break_note": _break_text(lvl, break_style, groups),
        })

    # Construct plan lines adhering strictly to do-no-harm rule.
    lines: list[str] = []
    if window:
        w0s, w1s = fmt_time(window[0], lang), fmt_time(window[1], lang)
        if heavy_pref == "split_cool":
            lines.append("heavy_before")
        elif heavy_pref != "fixed_window" and window[0] > slot_hours[0][0]:
            lines.append("heavy_before")
        lines.append(f"rest_{top}")
    else:
        w0s, w1s = "", ""
    lines.append("water")
    assert not any(l.startswith(FORBIDDEN_LINE_PREFIXES) for l in lines), "plan must never cut hours"

    guide = relief.get_relief_guide(site_type, top, deadline_locked=(mode == "deadline_locked"))
    top_tip = guide["fixed_deadline"][0]["title"] if guide["fixed_deadline"] else "Keep cool water within reach"

    # Build human-readable message text (for review & WhatsApp sharing).
    date_label = day0.strftime("%A, %d %B")
    msg_lines = [
        f"Heat plan for {date_label}",
        f"{alias} · Shift {new_start_str}–{new_end_str} (same {dur_h} h shift)",
        "",
    ]
    if window:
        lvl_label = "High heat" if top == "high" else "Caution"
        msg_lines.append(f"{lvl_label}: {w0s}–{w1s} (peak ~{new_peak:.1f} °C WBGT)")
    else:
        msg_lines.append(f"Normal heat all shift (peak ~{new_peak:.1f} °C WBGT)")
    msg_lines.append(f"Plan style: {SUPERVISOR_MODES[mode]['label']}")
    msg_lines.append("")
    if offset_h != 0:
        msg_lines.append(f"• Shift moved to {new_start_str}–{new_end_str} (no hours cut)")
    if heavy_pref == "fixed_window":
        msg_lines.append(f"• Fixed deadline: rotate {groups} crews every 20–25 min during hot hours")
        msg_lines.append(f"• Heat relief: {top_tip}")
    elif heavy_pref == "split_cool":
        msg_lines.append("• Split heavy work into cool morning & late-afternoon blocks")
    elif window and window[0] > slot_hours[0][0]:
        msg_lines.append(f"• Heavy work before {w0s}")
    msg_lines.append(f"• Breaks: {_break_text(top, break_style, groups)}")
    msg_lines.append("• Keep cool drinking water & ORS within reach all shift")
    msg_lines.append("")
    msg_lines.append("Can you follow this plan? Reply 1 = OK, will do · 2 = Not possible")
    msg_lines.append("Forecast for this workplace by Simmmer.")

    hot_window_str = f"{window[0].isoformat()}/{window[1].isoformat()}" if window else None
    detail_patch = {
        "window": [window[0].isoformat(), window[1].isoformat()] if window else None,
        "hottest": round(new_peak, 1),
        "hottest_ts": hottest_ts.isoformat() if hottest_ts is not None else None,
        "hourly": [[ts.isoformat(), lvl, round(v, 1)] for ts, lvl, v in slot_hours],
        "shift_start": new_start_str,
        "shift_end": new_end_str,
        "shift_hours": dur_h,
        "supervisor_choice": {
            "mode": mode,
            "shift_offset_h": offset_h,
            "break_style": break_style,
            "heavy_pref": heavy_pref,
            "rotation_groups": groups,
            "strategy_label": title_override or SUPERVISOR_MODES[mode]["label"],
            "peak_delta": round(new_peak - orig_peak, 1),
        },
        "schedule_slots": slots,
        "relief_highlight": top_tip,
    }

    return {
        "title": title_override or SUPERVISOR_MODES[mode]["label"],
        "tag": tag or "",
        "why": why or SUPERVISOR_MODES[mode]["desc"],
        "mode": mode,
        "shift_start": new_start_str,
        "shift_end": new_end_str,
        "shift_hours": dur_h,
        "offset_h": offset_h,
        "break_style": break_style,
        "heavy_pref": heavy_pref,
        "rotation_groups": groups,
        "level_max": top,
        "peak_wbgt": round(new_peak, 1),
        "orig_peak": round(orig_peak, 1),
        "peak_delta": round(new_peak - orig_peak, 1),
        "hot_window": hot_window_str,
        "window_label": f"{w0s}–{w1s}" if window else "None",
        "lines": lines,
        "slots": slots,
        "relief_highlight": top_tip,
        "message_text": "\n".join(msg_lines),
        "detail": detail_patch,
        "do_no_harm_ok": True,
    }


def suggest_alternatives(
    hourly_rows: list,
    shift_start: str,
    shift_end: str,
    th: dict,
    site_type: str = "kitchen",
    deny_reason: str | None = None,
    *,
    alias: str = "Site",
    for_date: pd.Timestamp | None = None,
    lang: str = "en",
    fc_day: pd.DataFrame | None = None,
) -> list[dict]:
    """Generate 3 distinct, model-organized alternative plans tailored to why a plan was denied."""
    candidates = [
        (
            "early",
            "Early-start cool shift",
            "Coolest exposure",
            "Shifts the same-length shift 2 hours earlier so heavy work finishes before peak heat.",
            {"mode": "early_start", "shift_offset_h": -2, "heavy_pref": "before_peak",
             "break_style": "hourly_10", "rotation_groups": 2},
        ),
        (
            "split",
            "Split cool-block shift",
            "Morning + late afternoon",
            "Keeps normal start/end hours; splits heavy work into cooler morning and late-afternoon blocks.",
            {"mode": "split_shift", "shift_offset_h": 0, "heavy_pref": "split_cool",
             "break_style": "half_hourly_5", "rotation_groups": 2},
        ),
        (
            "deadline",
            "Staggered fixed-deadline plan",
            "Zero downtime",
            "For rush orders or unshiftable work: 3-crew 15-min staggered rotation + active cooling keeps output steady.",
            {"mode": "deadline_locked", "shift_offset_h": 0, "heavy_pref": "fixed_window",
             "break_style": "staggered_15", "rotation_groups": 3},
        ),
        (
            "early_1",
            "1-hour earlier + staggered breaks",
            "Gentle shift change",
            "Modest 1-hour earlier start with rotating 15-minute breaks so peak service stays staffed.",
            {"mode": "early_start", "shift_offset_h": -1, "heavy_pref": "before_peak",
             "break_style": "staggered_15", "rotation_groups": 3},
        ),
    ]

    # Pick the best 3 ordered for the supervisor's stated reason.
    priority = {
        "deadline": ["deadline", "split", "early_1"],
        "morning_busy": ["split", "deadline", "early_1"],
        "too_few_staff": ["deadline", "early_1", "split"],
        "customer_hours": ["deadline", "early_1", "split"],
        "shift_timing": ["early", "early_1", "split"],
    }.get(deny_reason or "", ["early", "split", "deadline"])

    lookup = {c[0]: c for c in candidates}
    chosen = [lookup[k] for k in priority]
    out = []
    for i, (_, title, tag, why, prefs) in enumerate(chosen):
        badge = f"Recommended · {tag}" if i == 0 and deny_reason else tag
        plan_opt = build_custom_plan(
            hourly_rows, shift_start, shift_end, th, site_type, prefs,
            alias=alias, for_date=for_date, lang=lang, fc_day=fc_day,
            title_override=title, tag=badge, why=why,
        )
        out.append(plan_opt)
    return out
