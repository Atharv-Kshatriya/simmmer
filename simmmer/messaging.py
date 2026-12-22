"""Sending plans to shift-setters and capturing their replies.

Channels
--------
* ``assisted`` (pilot default): the server prepares text, chart and voice note in the outbox and
  the review screen; a team member forwards them on WhatsApp and clicks "Forwarded". Replies are
  logged in the review screen.
* ``whatsapp_cloud``: WhatsApp Business Cloud API. The evening message is an approved *utility*
  template (image header + body parameters + two quick-reply buttons). Free-form messages such as
  the voice note are only allowed inside the 24 h window that opens when the contact writes to
  us, so the voice note goes out as soon as the shift-setter replies (or at once, if the window
  is already open).

Safety rules enforced here: only ``approved`` plans are sent; a translation still marked
``reviewed: false`` and placeholder voice clips are never sent automatically.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import logging
import mimetypes
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
import requests
import sqlalchemy as sa
from sqlalchemy.engine import Connection

from . import contacts, db
from .alerts import raise_alert
from .config import Settings
from .jobs import ensure_media
from .plan import language_reviewed, load_messages, message_parts, render_post_shift
from .voice import is_placeholder_set

log = logging.getLogger("simmmer.messaging")
WINDOW_HOURS = 23          # stay safely inside WhatsApp's 24 h customer-service window
REPLY_MATCH_HOURS = 36     # a typed "1"/"2" belongs to the last message within this time


@dataclass
class SendResult:
    ok: bool
    status: str                 # ready | sent | failed
    provider_id: str | None = None
    error: str | None = None


# ----------------------------------------------------------------------------- channels

class AssistedChannel:
    name = "assisted"

    def __init__(self, settings: Settings):
        self.outbox = Path(settings.outbox_dir)

    def _folder(self, plan) -> Path:
        f = self.outbox / str(plan["for_date"]) / plan["site_id"]
        f.mkdir(parents=True, exist_ok=True)
        return f

    def send_plan(self, plan, phone, parts) -> SendResult:
        f = self._folder(plan)
        (f / "message.txt").write_text(plan["message_text"], encoding="utf-8")
        for key in ("chart_path", "voice_path"):
            if plan.get(key) and Path(plan[key]).is_file():
                shutil.copy(plan[key], f / Path(plan[key]).name)
        return SendResult(True, "ready")

    def send_voice(self, plan, phone) -> SendResult:
        return SendResult(True, "ready")      # copied with the plan; forwarded by hand

    def send_post_shift(self, plan, phone, text, lang) -> SendResult:
        (self._folder(plan) / "post_shift.txt").write_text(text, encoding="utf-8")
        return SendResult(True, "ready")


class WhatsAppCloudChannel:
    name = "whatsapp_cloud"

    def __init__(self, settings: Settings, session: requests.Session | None = None):
        if not (settings.whatsapp_token and settings.whatsapp_phone_number_id):
            raise RuntimeError("WHATSAPP_TOKEN and WHATSAPP_PHONE_NUMBER_ID must be set")
        self.s = settings
        self.http = session or requests.Session()
        self.base = (f"https://graph.facebook.com/{settings.whatsapp_api_version}/"
                     f"{settings.whatsapp_phone_number_id}")
        self.headers = {"Authorization": f"Bearer {settings.whatsapp_token}"}

    def _post_message(self, body: dict) -> SendResult:
        body = {"messaging_product": "whatsapp", **body}
        try:
            r = self.http.post(f"{self.base}/messages", json=body, headers=self.headers, timeout=30)
        except requests.RequestException as e:
            return SendResult(False, "failed", error=str(e))
        if r.status_code >= 300:
            return SendResult(False, "failed", error=f"HTTP {r.status_code}: {r.text[:300]}")
        msg_id = (r.json().get("messages") or [{}])[0].get("id")
        return SendResult(True, "sent", provider_id=msg_id)

    def _upload(self, path: str) -> str:
        mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
        if path.endswith(".ogg"):
            mime = "audio/ogg"
        with open(path, "rb") as fh:
            r = self.http.post(f"{self.base}/media", headers=self.headers, timeout=60,
                               data={"messaging_product": "whatsapp", "type": mime},
                               files={"file": (Path(path).name, fh, mime)})
        r.raise_for_status()
        return r.json()["id"]

    @staticmethod
    def _param(text: str) -> dict:
        # Template parameters may not contain newlines, tabs or 4+ spaces, and may not be empty.
        clean = re.sub(r"\s{2,}", " ", text.replace("\n", " · ").replace("\t", " ")).strip()
        return {"type": "text", "text": clean or "-"}

    def send_plan(self, plan, phone, parts) -> SendResult:
        components = []
        if plan.get("chart_path") and Path(plan["chart_path"]).is_file():
            try:
                media_id = self._upload(plan["chart_path"])
                components.append({"type": "header", "parameters": [
                    {"type": "image", "image": {"id": media_id}}]})
            except requests.RequestException as e:
                return SendResult(False, "failed", error=f"chart upload: {e}")
        if plan.get("edited"):
            # The reviewer rewrote the text: send their words as the body, as written.
            lines = plan["message_text"].split("\n")
            body = [lines[0], " ".join(lines[1:3]), " · ".join(l.strip("• ") for l in lines[3:] if l.strip()), "-"]
        else:
            body = [parts["title"], parts["level"], " · ".join(parts["lines"]), parts["hottest"] or "-"]
        components.append({"type": "body", "parameters": [self._param(t) for t in body]})
        for i, payload in enumerate((f"PRE_OK:{plan['id']}", f"PRE_NO:{plan['id']}")):
            components.append({"type": "button", "sub_type": "quick_reply", "index": str(i),
                               "parameters": [{"type": "payload", "payload": payload}]})
        return self._post_message({"to": phone.lstrip("+"), "type": "template", "template": {
            "name": self.s.whatsapp_plan_template, "language": {"code": plan["language"] or "en"},
            "components": components}})

    def send_voice(self, plan, phone) -> SendResult:
        try:
            media_id = self._upload(plan["voice_path"])
        except (requests.RequestException, OSError) as e:
            return SendResult(False, "failed", error=f"voice upload: {e}")
        return self._post_message({"to": phone.lstrip("+"), "type": "audio", "audio": {"id": media_id}})

    def send_post_shift(self, plan, phone, text, lang) -> SendResult:
        components = [{"type": "body", "parameters": [self._param(text)]}]
        for i, payload in enumerate((f"POST_OK:{plan['id']}", f"POST_NO:{plan['id']}")):
            components.append({"type": "button", "sub_type": "quick_reply", "index": str(i),
                               "parameters": [{"type": "payload", "payload": payload}]})
        return self._post_message({"to": phone.lstrip("+"), "type": "template", "template": {
            "name": self.s.whatsapp_followup_template, "language": {"code": lang or "en"},
            "components": components}})


def make_channel(settings: Settings, session=None):
    if settings.channel == "whatsapp_cloud":
        return WhatsAppCloudChannel(settings, session)
    if settings.channel == "assisted":
        return AssistedChannel(settings)
    raise ValueError(f"unknown SIMMMER_CHANNEL: {settings.channel}")


# ----------------------------------------------------------------------------- helpers

def _log(conn, plan_id, contact_id, kind, channel, res: SendResult, now) -> int:
    return conn.execute(sa.insert(db.outbound_message).values(
        plan_id=plan_id, contact_id=contact_id, kind=kind, channel=channel, status=res.status,
        provider_id=res.provider_id, error=res.error, created_ts=now,
        sent_ts=now if res.status == "sent" else None)).inserted_primary_key[0]


def _plan_row(conn, plan_id):
    return conn.execute(sa.select(db.plan, db.site.c.alias, db.site.c.language.label("site_language"))
                        .join(db.site, db.site.c.site_id == db.plan.c.site_id)
                        .where(db.plan.c.id == plan_id)).mappings().one()


def _parts(plan) -> dict:
    d = plan["detail"] or {}
    p = {"level_max": plan["level_max"], "lines": plan["lines"],
         "window": [pd.Timestamp(x) for x in d["window"]] if d.get("window") else None,
         "hottest": d.get("hottest"),
         "hottest_ts": pd.Timestamp(d["hottest_ts"]) if d.get("hottest_ts") else None}
    return message_parts(p, plan["alias"], pd.Timestamp(plan["for_date"]), plan["language"] or "en")


def _already(conn, plan_id, kind) -> bool:
    return conn.execute(sa.select(db.outbound_message.c.id)
                        .where(db.outbound_message.c.plan_id == plan_id)
                        .where(db.outbound_message.c.kind == kind)
                        .where(db.outbound_message.c.status.in_(("ready", "sent", "delivered", "read")))
                        ).first() is not None


def _window_open(contact, now) -> bool:
    last = contact["last_inbound_ts"] if contact else None
    return bool(last and now - last < dt.timedelta(hours=WINDOW_HOURS))


# ----------------------------------------------------------------------------- jobs

def send_approved(conn: Connection, settings: Settings, now, tz: str, channel=None) -> list[dict]:
    """18:00 job: send every approved, unsent plan for tomorrow (local date)."""
    now = db.to_utc_naive(now)
    tomorrow = (pd.Timestamp(now).tz_localize("UTC").tz_convert(tz).normalize() + pd.Timedelta(days=1)).date()
    channel = channel or make_channel(settings)
    ids = conn.execute(sa.select(db.plan.c.id).where(db.plan.c.status == "approved")
                       .where(db.plan.c.for_date == tomorrow)).scalars().all()
    results = []
    for pid in ids:
        results.append(send_plan(conn, settings, pid, now, channel))
    pending = conn.execute(sa.select(db.plan.c.id, db.site.c.alias)
                           .join(db.site, db.site.c.site_id == db.plan.c.site_id)
                           .where(db.plan.c.status == "pending_review")
                           .where(db.plan.c.for_date == tomorrow)).all()
    for p in pending:
        raise_alert(conn, f"unreviewed:{p.id}", "send",
                    f"Plan for {p.alias} ({tomorrow}) was not approved by send time, so it was not sent.",
                    now, severity="error")
    return results


def send_plan(conn: Connection, settings: Settings, plan_id: int, now, channel=None) -> dict:
    now = db.to_utc_naive(now)
    channel = channel or make_channel(settings)
    plan = dict(_plan_row(conn, plan_id))
    if plan["status"] != "approved":
        return {"plan_id": plan_id, "ok": False, "error": f"plan is {plan['status']}, not approved"}
    if _already(conn, plan_id, "plan"):
        return {"plan_id": plan_id, "ok": True, "status": "already"}
    lang = plan["language"] or "en"
    contact = contacts.site_contact(conn, plan["site_id"])
    automatic = channel.name != "assisted"
    if automatic and not language_reviewed(lang):
        raise_alert(conn, f"unreviewed_lang:{plan_id}", "send",
                    f"Plan {plan_id} is in '{lang}', which is still a draft translation. "
                    "Send it by hand (assisted) or get the text reviewed.", now, severity="error")
        return {"plan_id": plan_id, "ok": False, "error": "draft translation"}
    if automatic and contact is None:
        raise_alert(conn, f"no_contact:{plan['site_id']}", "send",
                    f"{plan['alias']} has no active shift-setter contact; plan {plan_id} not sent.",
                    now, severity="error")
        return {"plan_id": plan_id, "ok": False, "error": "no contact"}
    phone = contacts.decrypt(settings.contact_key, contact["phone_enc"]) if automatic else None
    plan |= ensure_media(conn, plan_id, settings.media_dir, settings.voice_dir)
    res = channel.send_plan(plan, phone, _parts(plan))
    _log(conn, plan_id, contact["id"] if contact else None, "plan", channel.name, res, now)
    if not res.ok:
        raise_alert(conn, f"send_failed:{plan_id}", "send",
                    f"Sending plan {plan_id} to {plan['alias']} failed: {res.error}", now, severity="error")
        return {"plan_id": plan_id, "ok": False, "error": res.error}
    if res.status == "sent":
        conn.execute(sa.update(db.plan).where(db.plan.c.id == plan_id).values(status="sent", sent_ts=now))
        if _window_open(contact, now):
            send_voice(conn, settings, plan_id, now, channel)
    return {"plan_id": plan_id, "ok": True, "status": res.status}


def send_voice(conn: Connection, settings: Settings, plan_id: int, now, channel=None) -> bool:
    channel = channel or make_channel(settings)
    plan = dict(_plan_row(conn, plan_id))
    plan |= ensure_media(conn, plan_id, settings.media_dir, settings.voice_dir)
    if not plan.get("voice_path") or not Path(plan["voice_path"]).is_file() or _already(conn, plan_id, "voice"):
        return False
    lang = plan["language"] or "en"
    if channel.name != "assisted" and (is_placeholder_set(lang, settings.voice_dir) or not language_reviewed(lang)):
        return False
    contact = contacts.site_contact(conn, plan["site_id"])
    if contact is None:
        return False
    phone = contacts.decrypt(settings.contact_key, contact["phone_enc"]) if channel.name != "assisted" else None
    res = channel.send_voice(plan, phone)
    _log(conn, plan_id, contact["id"], "voice", channel.name, res, db.to_utc_naive(now))
    return res.ok


def post_shift_ask(conn: Connection, settings: Settings, now, tz: str, channel=None) -> int:
    """Ask "Could the plan be followed?" once each site's shift has ended (run every 30 min)."""
    now = db.to_utc_naive(now)
    local = pd.Timestamp(now).tz_localize("UTC").tz_convert(tz)
    channel = channel or make_channel(settings)
    rows = conn.execute(sa.select(db.plan.c.id, db.plan.c.site_id, db.plan.c.language,
                                  db.site.c.alias, db.site.c.shift_end)
                        .join(db.site, db.site.c.site_id == db.plan.c.site_id)
                        .where(db.plan.c.for_date == local.date())
                        .where(db.plan.c.status == "sent")).all()
    n = 0
    for r in rows:
        if local < local.normalize() + pd.Timedelta(r.shift_end + ":00") + pd.Timedelta(minutes=30):
            continue
        if _already(conn, r.id, "post_shift"):
            continue
        contact = contacts.site_contact(conn, r.site_id)
        lang = r.language or "en"
        automatic = channel.name != "assisted"
        if automatic and (contact is None or not language_reviewed(lang)):
            continue
        phone = contacts.decrypt(settings.contact_key, contact["phone_enc"]) if automatic else None
        plan = dict(_plan_row(conn, r.id))
        res = channel.send_post_shift(plan, phone, render_post_shift(r.alias, lang), lang)
        _log(conn, r.id, contact["id"] if contact else None, "post_shift", channel.name, res, now)
        n += res.ok
    return n


def mark_forwarded(conn: Connection, plan_id: int, kind: str, now, who: str) -> None:
    """Assisted channel: a team member forwarded the message by hand."""
    now = db.to_utc_naive(now)
    msg = conn.execute(sa.select(db.outbound_message.c.id).where(db.outbound_message.c.plan_id == plan_id)
                       .where(db.outbound_message.c.kind == kind)
                       .order_by(db.outbound_message.c.id.desc()).limit(1)).scalar()
    if msg is None:
        msg = _log(conn, plan_id, None, kind, "assisted", SendResult(True, "ready"), now)
    conn.execute(sa.update(db.outbound_message).where(db.outbound_message.c.id == msg)
                 .values(status="sent", sent_ts=now, error=f"forwarded by {who[:40]}"))
    if kind == "plan":
        conn.execute(sa.update(db.plan).where(db.plan.c.id == plan_id)
                     .where(db.plan.c.status == "approved").values(status="sent", sent_ts=now))


def record_reply(conn: Connection, plan_id: int, phase: str, value: str, now, *,
                 reason: str | None = None, source: str = "manual") -> None:
    """One answer per plan and phase; a later answer replaces an earlier one."""
    if phase not in ("pre", "post") or value not in ("ok", "not_possible"):
        raise ValueError("phase must be pre|post and value ok|not_possible")
    conn.execute(sa.delete(db.reply).where(db.reply.c.plan_id == plan_id).where(db.reply.c.phase == phase))
    conn.execute(sa.insert(db.reply).values(plan_id=plan_id, phase=phase, value=value,
                                            reason=(reason or None) and reason[:500], source=source,
                                            ts=db.to_utc_naive(now)))


# ----------------------------------------------------------------------------- webhook

def verify_signature(app_secret: str | None, body: bytes, header: str | None) -> bool:
    if not app_secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header[7:])


_PAYLOAD = re.compile(r"^(PRE|POST)_(OK|NO):(\d+)$")


def handle_webhook(conn: Connection, settings: Settings, payload: dict, now, channel=None) -> dict:
    """Process a WhatsApp Cloud API webhook: replies, free-text reasons and delivery statuses."""
    now = db.to_utc_naive(now)
    stats = {"replies": 0, "reasons": 0, "statuses": 0, "unmatched": 0}
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            for st in value.get("statuses", []):
                conn.execute(sa.update(db.outbound_message)
                             .where(db.outbound_message.c.provider_id == st.get("id"))
                             .values(status=st.get("status", "sent")[:20],
                                     error=json.dumps(st.get("errors"))[:500] if st.get("errors") else None))
                stats["statuses"] += 1
            for m in value.get("messages", []):
                _handle_message(conn, settings, m, now, stats, channel)
    return stats


def _handle_message(conn, settings, m, now, stats, channel):
    contact = contacts.find_by_phone(conn, settings.contact_key, "+" + str(m.get("from", "")))
    if contact is None:
        stats["unmatched"] += 1
        return
    conn.execute(sa.update(db.contact).where(db.contact.c.id == contact["id"]).values(last_inbound_ts=now))
    payload, text = None, None
    if m.get("type") == "button":
        payload = m["button"].get("payload")
        text = m["button"].get("text")
    elif m.get("type") == "interactive":
        payload = (m["interactive"].get("button_reply") or {}).get("id")
    elif m.get("type") == "text":
        text = m["text"].get("body", "").strip()

    match = _PAYLOAD.match(payload or "")
    if match:
        phase, val, pid = match.group(1).lower(), match.group(2), int(match.group(3))
        record_reply(conn, pid, phase, "ok" if val == "OK" else "not_possible", now, source="whatsapp")
        stats["replies"] += 1
    elif text in ("1", "2"):
        last = conn.execute(
            sa.select(db.outbound_message.c.plan_id, db.outbound_message.c.kind)
            .where(db.outbound_message.c.contact_id == contact["id"])
            .where(db.outbound_message.c.kind.in_(("plan", "post_shift")))
            .where(db.outbound_message.c.created_ts > now - dt.timedelta(hours=REPLY_MATCH_HOURS))
            .order_by(db.outbound_message.c.id.desc()).limit(1)).first()
        if last is None:
            stats["unmatched"] += 1
        else:
            record_reply(conn, last.plan_id, "pre" if last.kind == "plan" else "post",
                         "ok" if text == "1" else "not_possible", now, source="whatsapp")
            stats["replies"] += 1
    elif text:
        # Free text right after "Not possible" is taken as the reason.
        prev = conn.execute(
            sa.select(db.reply.c.id).join(db.plan, db.plan.c.id == db.reply.c.plan_id)
            .where(db.plan.c.site_id == contact["site_id"]).where(db.reply.c.value == "not_possible")
            .where(db.reply.c.reason.is_(None)).where(db.reply.c.ts > now - dt.timedelta(hours=6))
            .order_by(db.reply.c.id.desc()).limit(1)).scalar()
        if prev:
            conn.execute(sa.update(db.reply).where(db.reply.c.id == prev).values(reason=text[:500]))
            stats["reasons"] += 1
        else:
            stats["unmatched"] += 1

    # The contact just opened the 24 h window: send any voice note still waiting.
    waiting = conn.execute(
        sa.select(db.plan.c.id).where(db.plan.c.site_id == contact["site_id"])
        .where(db.plan.c.status == "sent")
        .where(db.plan.c.sent_ts > now - dt.timedelta(hours=24))).scalars().all()
    for pid in waiting:
        if not _already(conn, pid, "voice"):
            send_voice(conn, settings, pid, now, channel)
