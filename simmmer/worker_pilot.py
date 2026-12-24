"""WhatsApp pilot: individual worker shift-plan dispatch when a supervisor accepts a shift.

How the pilot works:
1. Enroll pilot workers per site (with consent) under ``/admin/workers``.
2. When the supervisor clicks **Accept & send to workers** on a shift plan, this module generates
   a detailed, role- and rotation-aware shift plan for each active worker at that site.
3. In ``assisted`` (pilot default) mode, each message is saved to the database and outbox folder
   with a one-click ``https://wa.me/...`` share link so the supervisor can send it directly on
   WhatsApp (and mark it sent). When ``SIMMMER_CHANNEL=whatsapp_cloud`` is configured, messages
   are also posted straight to the WhatsApp Business Cloud API.
"""
from __future__ import annotations

import base64
import hashlib
import logging
import re
from pathlib import Path
from urllib.parse import quote

import pandas as pd
import requests
import sqlalchemy as sa
from sqlalchemy.engine import Connection

from . import contacts, db, relief
from .config import Settings

log = logging.getLogger("simmmer.worker_pilot")

_PILOT_PREFIX = "pilot:"
_GROUP_MINUTES = {"A": 0, "B": 15, "C": 30, "D": 45}


def _store_phone(key: str | None, phone_e164: str) -> tuple[str, str, bool]:
    """Return (phone_enc, phone_hash, encrypted_flag)."""
    if key:
        return contacts.encrypt(key, phone_e164), contacts.phone_hash(key, phone_e164), True
    # Local pilot fallback when SIMMMER_CONTACT_KEY is not configured.
    enc = _PILOT_PREFIX + base64.urlsafe_b64encode(phone_e164.encode("utf-8")).decode("ascii")
    h = hashlib.sha256(f"simmmer-pilot:{phone_e164}".encode("utf-8")).hexdigest()
    return enc, h, False


def reveal_phone(settings: Settings, worker: dict) -> str | None:
    raw = worker.get("phone_enc") or ""
    if not raw:
        return None
    if raw.startswith(_PILOT_PREFIX):
        try:
            return base64.urlsafe_b64decode(raw[len(_PILOT_PREFIX):].encode("ascii")).decode("utf-8")
        except Exception:
            return None
    if not worker.get("encrypted", True):
        return raw if raw.startswith("+") else None
    try:
        return contacts.decrypt(settings.contact_key, raw)
    except Exception:
        return None


def add_worker(
    conn: Connection,
    settings: Settings,
    site_id: str,
    worker_code: str,
    phone: str,
    consent_ts,
    *,
    display_name: str | None = None,
    station_role: str = "general",
    rotation_group: str = "A",
    shift_start: str = "09:00",
    shift_end: str = "18:00",
    language: str = "en",
) -> int:
    clean_code = re.sub(r"[^A-Za-z0-9_-]", "", (worker_code or "").strip())[:24] or "W-01"
    phone_e164 = contacts.normalize_phone(phone)
    enc, h, is_enc = _store_phone(settings.contact_key, phone_e164)
    role = station_role if station_role in relief.STATION_ROLES else "general"
    group = rotation_group.upper() if rotation_group.upper() in _GROUP_MINUTES else "A"
    lang = language if language in ("en", "hi", "gu") else "en"
    ss = shift_start if re.fullmatch(r"\d{2}:\d{2}", (shift_start or "").strip()) else "09:00"
    se = shift_end if re.fullmatch(r"\d{2}:\d{2}", (shift_end or "").strip()) else "18:00"
    name = " ".join((display_name or "").split())[:40] or None
    last4 = re.sub(r"\D", "", phone_e164)[-4:]

    existing = conn.execute(
        sa.select(db.pilot_worker.c.id)
        .where(db.pilot_worker.c.site_id == site_id)
        .where(db.pilot_worker.c.phone_hash == h)
    ).scalar()
    values = dict(
        site_id=site_id,
        worker_code=clean_code,
        display_name=name,
        station_role=role,
        rotation_group=group,
        shift_start=ss,
        shift_end=se,
        language=lang,
        phone_enc=enc,
        phone_hash=h,
        phone_last4=last4,
        encrypted=is_enc,
        consent_ts=db.to_utc_naive(consent_ts),
        active=True,
    )
    if existing:
        conn.execute(sa.update(db.pilot_worker).where(db.pilot_worker.c.id == existing).values(**values))
        return int(existing)
    return int(conn.execute(sa.insert(db.pilot_worker).values(**values)).inserted_primary_key[0])


def list_workers(conn: Connection, site_id: str | None = None, active_only: bool = True) -> list[dict]:
    q = (
        sa.select(db.pilot_worker, db.site.c.alias, db.site.c.site_type)
        .join(db.site, db.site.c.site_id == db.pilot_worker.c.site_id)
        .order_by(db.site.c.alias, db.pilot_worker.c.rotation_group, db.pilot_worker.c.worker_code)
    )
    if site_id:
        q = q.where(db.pilot_worker.c.site_id == site_id)
    if active_only:
        q = q.where(db.pilot_worker.c.active.is_(True))
    return [dict(r) for r in conn.execute(q).mappings().all()]


def deactivate_worker(conn: Connection, worker_id: int) -> None:
    conn.execute(
        sa.update(db.pilot_worker)
        .where(db.pilot_worker.c.id == worker_id)
        .values(active=False, phone_enc="", phone_hash=f"deleted:{worker_id}", phone_last4="")
    )


def whatsapp_share_url(phone_e164: str | None, text: str) -> str | None:
    if not phone_e164:
        return None
    digits = re.sub(r"\D", "", phone_e164)
    if not digits:
        return None
    return f"https://wa.me/{digits}?text={quote(text, safe='')}"


def _build_default_slots(plan_row: dict) -> list[dict]:
    detail = plan_row.get("detail") or {}
    if detail.get("schedule_slots"):
        return list(detail["schedule_slots"])
    hourly = detail.get("hourly") or []
    slots = []
    for ts_raw, lvl, v in hourly:
        ts = pd.Timestamp(ts_raw)
        end_ts = ts + pd.Timedelta(hours=1)
        if lvl == "high":
            task = "Light work + 10 min rest in shade"
        elif lvl == "caution":
            task = "Moderate pace + short shade breaks"
        else:
            task = "Heavy / regular work (cool hour)"
        slots.append({
            "time": f"{ts:%H:%M}–{end_ts:%H:%M}",
            "level": lvl,
            "wbgt": round(float(v), 1),
            "task": task,
        })
    return slots


def _worker_shift_slots(
    plan_row: dict,
    worker_row: dict,
    site_row: dict,
    fc_day: pd.DataFrame | None = None,
) -> tuple[str, str, list[dict], str, float | None]:
    """Slice hourly heat forecast to this worker's own regular shift (with supervisor offset)."""
    from .plan import level_of, load_thresholds

    detail = plan_row.get("detail") or {}
    choice = detail.get("supervisor_choice") or {}
    offset_h = int(choice.get("shift_offset_h", 0) or 0)
    w_start = worker_row.get("shift_start") or detail.get("shift_start") or site_row.get("shift_start") or "09:00"
    w_end = worker_row.get("shift_end") or detail.get("shift_end") or site_row.get("shift_end") or "18:00"
    th = load_thresholds(site_row.get("threshold_profile") or "screening_v0")

    def _to_td(s: str) -> pd.Timedelta:
        hh, mm = (int(x) for x in s.split(":"))
        return pd.Timedelta(hours=hh, minutes=mm)

    def _fmt_td(td: pd.Timedelta) -> str:
        mins = int(td.total_seconds() // 60) % (24 * 60)
        return f"{mins // 60:02d}:{mins % 60:02d}"

    s_td = _to_td(w_start) + pd.Timedelta(hours=offset_h)
    e_td = _to_td(w_end) + pd.Timedelta(hours=offset_h)
    if s_td < pd.Timedelta(hours=0):
        dur = e_td - s_td
        s_td, e_td = pd.Timedelta(hours=0), dur
    shift_start_str, shift_end_str = _fmt_td(s_td), _fmt_td(e_td)

    if fc_day is not None and not fc_day.empty:
        day0 = fc_day.index[0].normalize()
        sl = fc_day[(fc_day.index + pd.Timedelta(hours=1) > day0 + s_td) & (fc_day.index < day0 + e_td)]
        if not sl.empty:
            slots = []
            peak_val = float(sl["wbgt_p80"].max())
            top = "normal"
            for ts, row in sl.iterrows():
                val = float(row["wbgt_p80"])
                lvl = level_of(val, th)
                if lvl == "high":
                    top = "high"
                    task = "Light work + 10 min rest in shade"
                elif lvl == "caution":
                    if top != "high":
                        top = "caution"
                    task = "Moderate pace + short shade breaks"
                else:
                    task = "Heavy / regular work (cool hour)"
                slots.append({
                    "time": f"{ts:%H:%M}–{(ts + pd.Timedelta(hours=1)):%H:%M}",
                    "level": lvl,
                    "wbgt": round(val, 1),
                    "task": task,
                })
            return shift_start_str, shift_end_str, slots, top, round(peak_val, 1)

    fallback = _build_default_slots(plan_row)
    peak_val = detail.get("hottest")
    return shift_start_str, shift_end_str, fallback, (plan_row.get("level_max") or "normal"), peak_val


def render_worker_message(
    plan_row: dict,
    worker_row: dict,
    site_row: dict,
    fc_day: pd.DataFrame | None = None,
) -> str:
    """Build the detailed, shift-wise personalized plan sent to a worker 24 h before their shift."""
    detail = plan_row.get("detail") or {}
    choice = detail.get("supervisor_choice") or {}
    shift_start, shift_end, slots, level_max, hottest = _worker_shift_slots(plan_row, worker_row, site_row, fc_day)
    level_upper = (level_max or "normal").upper()
    level_tag = {"HIGH": "HIGH HEAT", "CAUTION": "CAUTION", "NORMAL": "NORMAL HEAT"}.get(level_upper, level_upper)
    for_date = pd.Timestamp(plan_row["for_date"])
    date_label = for_date.strftime("%a, %d %b %Y")
    label = worker_row.get("display_name") or worker_row.get("worker_code") or "Team member"
    group = worker_row.get("rotation_group") or "A"
    role = worker_row.get("station_role") or "general"
    role_label = relief.STATION_ROLES.get(role, "General floor")
    offset_min = _GROUP_MINUTES.get(group, 0)
    guide = relief.get_relief_guide(site_row.get("site_type", "other"), level_max or "normal", deadline_locked=True)

    lines = [
        f"Hello {label} ({worker_row.get('worker_code', '')})",
        f"*SIMMMER TOMORROW'S SHIFT PLAN — {date_label}*",
        "(Sent 24 hours before your shift)",
        f"Site: {site_row.get('alias', plan_row.get('site_id', ''))}",
        f"Heat Level (your shift): *{level_tag}*" + (f" (peak ~{hottest:.1f} °C WBGT)" if hottest is not None else ""),
        f"Your Shift: *{shift_start}–{shift_end}* (full shift — no hours cut)",
        f"Your Role: {role_label} · Rotation Group *{group}*",
    ]

    if choice.get("strategy_label"):
        lines.append(f"Plan Mode: {choice['strategy_label']}")

    hot_slots = [s for s in slots if s.get("level") in ("high", "caution")]
    if hot_slots:
        lines.append(f"Hot Hours in Your Shift: *{hot_slots[0]['time'].split('–')[0]}–{hot_slots[-1]['time'].split('–')[1]}*")
        lines.append(
            f"Your Break Slot: every hour at *:{offset_min:02d}* (Group {group} staggered shade break)"
        )

    lines.append("")
    lines.append("*Your hour-by-hour shift plan:*")
    for s in slots[:12]:
        lines.append(f"• {s['time']} — {s['task']} ({s['wbgt']:.1f}°C)")

    lines.append("")
    lines.append(f"*Safety precautions ({role_label}):*")
    lines.append(f"• {relief.station_tip(site_row.get('site_type', 'other'), role)}")
    if detail.get("relief_highlight"):
        lines.append(f"• Site focus: {detail['relief_highlight']}")
    for tip in guide["recovery"][:2]:
        lines.append(f"• {tip}")
    lines.append("")
    lines.append("Emergency sign: dizziness, nausea, confusion, or stopped sweating — STOP immediately, cool down in shade & tell your supervisor.")
    lines.append("Reply *OK* to confirm you received tomorrow's shift plan.")
    return "\n".join(lines)


def _send_via_cloud_text(settings: Settings, phone_e164: str, text: str) -> tuple[bool, str, str | None, str | None]:
    url = f"https://graph.facebook.com/{settings.whatsapp_api_version}/{settings.whatsapp_phone_number_id}/messages"
    headers = {"Authorization": f"Bearer {settings.whatsapp_token}"}
    body = {
        "messaging_product": "whatsapp",
        "to": phone_e164.lstrip("+"),
        "type": "text",
        "text": {"body": text[:4096]},
    }
    try:
        r = requests.post(url, json=body, headers=headers, timeout=20)
    except requests.RequestException as e:
        return False, "failed", None, str(e)
    if r.status_code >= 300:
        return False, "failed", None, f"HTTP {r.status_code}: {r.text[:250]}"
    msg_id = (r.json().get("messages") or [{}])[0].get("id")
    return True, "sent", msg_id, None


def dispatch_plan_to_workers(
    conn: Connection,
    settings: Settings,
    plan_id: int,
    now,
    *,
    force: bool = False,
) -> dict:
    """Create (and optionally Cloud-send) personalized shift plans for all active workers at the site."""
    now_naive = db.to_utc_naive(now)
    row = conn.execute(
        sa.select(db.plan, db.site.c.alias, db.site.c.site_type, db.site.c.shift_start,
                  db.site.c.shift_end, db.site.c.threshold_profile)
        .join(db.site, db.site.c.site_id == db.plan.c.site_id)
        .where(db.plan.c.id == plan_id)
    ).mappings().first()
    if row is None:
        return {"ok": False, "count": 0, "sent": 0, "ready": 0, "failed": 0, "error": "plan not found"}

    plan_row = dict(row)
    site_row = {
        "alias": plan_row["alias"],
        "site_type": plan_row["site_type"],
        "shift_start": plan_row["shift_start"],
        "shift_end": plan_row["shift_end"],
        "threshold_profile": plan_row.get("threshold_profile") or "screening_v0",
    }
    # Load full-day site forecast so each worker's personal shift hours (even 06:00–14:00 or 13:00–21:00) get exact predictions.
    fc_day = None
    if plan_row.get("issued_ts"):
        day0 = pd.Timestamp(plan_row["for_date"]).tz_localize(settings.tz)
        f_rows = conn.execute(
            sa.select(db.site_forecast.c.valid_ts, db.site_forecast.c.wbgt_p50, db.site_forecast.c.wbgt_p80)
            .where(db.site_forecast.c.site_id == plan_row["site_id"])
            .where(db.site_forecast.c.issued_ts == plan_row["issued_ts"])
            .where(db.site_forecast.c.valid_ts >= db.to_utc_naive(day0))
            .where(db.site_forecast.c.valid_ts < db.to_utc_naive(day0 + pd.Timedelta(days=1)))
            .order_by(db.site_forecast.c.valid_ts)
        ).all()
        if f_rows:
            fc_day = pd.DataFrame(f_rows, columns=["valid_ts", "wbgt_p50", "wbgt_p80"])
            fc_day.index = db.utc_index(fc_day.pop("valid_ts")).tz_convert(settings.tz)
    workers = list_workers(conn, site_id=plan_row["site_id"], active_only=True)
    if not workers:
        return {"ok": True, "count": 0, "sent": 0, "ready": 0, "failed": 0, "no_workers": True}

    out_dir = Path(settings.outbox_dir) / str(plan_row["for_date"]) / plan_row["site_id"] / "workers"
    out_dir.mkdir(parents=True, exist_ok=True)
    use_cloud = bool(
        settings.channel == "whatsapp_cloud"
        and settings.whatsapp_token
        and settings.whatsapp_phone_number_id
    )

    counts = {"sent": 0, "ready": 0, "failed": 0, "skipped": 0}
    for w in workers:
        existing = conn.execute(
            sa.select(db.worker_dispatch.c.id)
            .where(db.worker_dispatch.c.plan_id == plan_id)
            .where(db.worker_dispatch.c.worker_id == w["id"])
        ).scalar()
        if existing and not force:
            counts["skipped"] += 1
            continue
        if existing and force:
            conn.execute(sa.delete(db.worker_dispatch).where(db.worker_dispatch.c.id == existing))

        msg_text = render_worker_message(plan_row, w, site_row, fc_day=fc_day)
        (out_dir / f"{w['worker_code']}.txt").write_text(msg_text, encoding="utf-8")

        channel = "whatsapp_cloud" if use_cloud else "pilot_whatsapp"
        status, provider_id, error, sent_ts = "ready", None, None, None
        if use_cloud:
            phone_e164 = reveal_phone(settings, w)
            if phone_e164:
                ok, status, provider_id, error = _send_via_cloud_text(settings, phone_e164, msg_text)
                if ok:
                    sent_ts = now_naive
            else:
                status, error = "failed", "could not decrypt phone number"

        conn.execute(
            sa.insert(db.worker_dispatch).values(
                plan_id=plan_id,
                worker_id=w["id"],
                channel=channel,
                status=status,
                message_text=msg_text,
                provider_id=provider_id,
                error=error,
                created_ts=now_naive,
                sent_ts=sent_ts,
            )
        )
        counts[status] += 1

    return {"ok": True, "count": len(workers), **counts, "channel": "whatsapp_cloud" if use_cloud else "pilot_whatsapp"}


def mark_dispatch_sent(conn: Connection, dispatch_id: int, now) -> bool:
    res = conn.execute(
        sa.update(db.worker_dispatch)
        .where(db.worker_dispatch.c.id == dispatch_id)
        .values(status="sent", sent_ts=db.to_utc_naive(now))
    )
    return bool(res.rowcount)


def mark_all_dispatches_sent(conn: Connection, plan_id: int, now) -> int:
    res = conn.execute(
        sa.update(db.worker_dispatch)
        .where(db.worker_dispatch.c.plan_id == plan_id)
        .where(db.worker_dispatch.c.status == "ready")
        .values(status="sent", sent_ts=db.to_utc_naive(now))
    )
    return int(res.rowcount or 0)


def list_dispatches(conn: Connection, settings: Settings, plan_id: int) -> list[dict]:
    rows = conn.execute(
        sa.select(
            db.worker_dispatch,
            db.pilot_worker.c.worker_code,
            db.pilot_worker.c.display_name,
            db.pilot_worker.c.station_role,
            db.pilot_worker.c.rotation_group,
            db.pilot_worker.c.phone_enc,
            db.pilot_worker.c.phone_last4,
            db.pilot_worker.c.encrypted,
        )
        .join(db.pilot_worker, db.pilot_worker.c.id == db.worker_dispatch.c.worker_id)
        .where(db.worker_dispatch.c.plan_id == plan_id)
        .order_by(db.pilot_worker.c.rotation_group, db.pilot_worker.c.worker_code)
    ).mappings().all()
    out = []
    for r in rows:
        d = dict(r)
        phone = reveal_phone(settings, d)
        d["wa_url"] = whatsapp_share_url(phone, d["message_text"])
        d["role_label"] = relief.STATION_ROLES.get(d["station_role"], "General floor")
        out.append(d)
    return out
