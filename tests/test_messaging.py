import datetime as dt
import hashlib
import hmac
import json

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from helpers import KEY, TZ, add_plan, add_site, settings
from simmmer import contacts, db, messaging
from simmmer.api import create_app

NOW = dt.datetime(2027, 3, 1, 12, 30)        # 18:00 IST on 1 Mar; plans are for 2 Mar
PHONE = "+919812345678"


class FakeHTTP:
    """Records Graph API calls and answers like WhatsApp does."""

    def __init__(self, fail=False):
        self.calls, self.fail, self.n = [], fail, 0

    def post(self, url, json=None, data=None, files=None, headers=None, timeout=None):
        self.calls.append({"url": url, "json": json, "data": data})
        self.n += 1

        class R:
            status_code = 500 if self.fail else 200
            text = "boom"

            def __init__(s, body):
                s._b = body

            def json(s):
                return s._b

            def raise_for_status(s):
                if s.status_code >= 300:
                    raise RuntimeError("http")
        if url.endswith("/media"):
            return R({"id": f"media{self.n}"})
        return R({"messages": [{"id": f"wamid.{self.n}"}]})


def cloud(tmp_path, http):
    s = settings(tmp_path, channel="whatsapp_cloud", whatsapp_token="t", whatsapp_phone_number_id="123",
                 whatsapp_app_secret="secret", whatsapp_verify_token="verify")
    return s, messaging.WhatsAppCloudChannel(s, session=http)


@pytest.fixture
def site(engine):
    with engine.begin() as conn:
        add_site(conn)
        contacts.add_contact(conn, KEY, "K-01", "98123 45678", "2027-02-20")
    return engine


# ----------------------------------------------------------------------------- contacts

def test_phone_normalisation_and_encryption(engine):
    assert contacts.normalize_phone("098123 45678") == PHONE
    assert contacts.normalize_phone("+91 98123-45678") == PHONE
    with pytest.raises(ValueError):
        contacts.normalize_phone("12")
    token = contacts.encrypt(KEY, "9812345678")
    assert PHONE not in token and contacts.decrypt(KEY, token) == PHONE


def test_contact_lookup_and_withdrawal(site):
    with site.begin() as conn:
        c = contacts.find_by_phone(conn, KEY, PHONE)
        assert c and c["site_id"] == "K-01"
        stored = conn.execute(sa.select(db.contact.c.phone_enc)).scalar()
        assert "98123" not in stored                         # never stored in clear
        contacts.deactivate(conn, c["id"])
        assert contacts.find_by_phone(conn, KEY, PHONE) is None
        assert contacts.site_contact(conn, "K-01") is None


# ----------------------------------------------------------------------------- assisted

def test_only_approved_plans_are_sent(site, tmp_path):
    s = settings(tmp_path)
    with site.begin() as conn:
        pid = add_plan(conn, status="pending_review")
        res = messaging.send_approved(conn, s, NOW, TZ)
        assert res == []
        alerts = conn.execute(sa.select(db.alert.c.kind)).scalars().all()
    assert alerts == ["send"]                                # team told it was not approved in time


def test_assisted_flow_writes_outbox_and_waits_for_forwarding(site, tmp_path):
    s = settings(tmp_path)
    with site.begin() as conn:
        pid = add_plan(conn)
        [r] = messaging.send_approved(conn, s, NOW, TZ)
        assert r["status"] == "ready"
        assert conn.execute(sa.select(db.plan.c.status)).scalar() == "approved"
        assert (tmp_path / "outbox" / "2027-03-02" / "K-01" / "message.txt").is_file()
        assert messaging.send_approved(conn, s, NOW, TZ)[0]["status"] == "already"   # idempotent
        messaging.mark_forwarded(conn, pid, "plan", NOW, "AK")
        assert conn.execute(sa.select(db.plan.c.status)).scalar() == "sent"


# ----------------------------------------------------------------------------- cloud API

def test_cloud_sends_template_with_buttons(site, tmp_path):
    http = FakeHTTP()
    s, ch = cloud(tmp_path, http)
    with site.begin() as conn:
        pid = add_plan(conn)
        r = messaging.send_plan(conn, s, pid, NOW, ch)
        assert r == {"plan_id": pid, "ok": True, "status": "sent"}
        assert conn.execute(sa.select(db.plan.c.status)).scalar() == "sent"
    body = http.calls[-1]["json"]
    assert body["to"] == "919812345678" and body["template"]["name"] == "heat_plan"
    comps = body["template"]["components"]
    params = [p["text"] for c in comps if c["type"] == "body" for p in c["parameters"]]
    assert all("\n" not in p and p for p in params)          # WhatsApp rejects newlines
    payloads = [c["parameters"][0]["payload"] for c in comps if c["type"] == "button"]
    assert payloads == [f"PRE_OK:{pid}", f"PRE_NO:{pid}"]


def test_cloud_refuses_draft_translation(site, tmp_path):
    http = FakeHTTP()
    s, ch = cloud(tmp_path, http)
    with site.begin() as conn:
        pid = add_plan(conn, lang="hi")
        r = messaging.send_plan(conn, s, pid, NOW, ch)
    assert not r["ok"] and r["error"] == "draft translation" and http.calls == []


def test_cloud_failure_raises_alert_and_keeps_plan_approved(site, tmp_path):
    s, ch = cloud(tmp_path, FakeHTTP(fail=True))
    with site.begin() as conn:
        pid = add_plan(conn)
        assert not messaging.send_plan(conn, s, pid, NOW, ch)["ok"]
        assert conn.execute(sa.select(db.plan.c.status)).scalar() == "approved"
        assert conn.execute(sa.select(db.alert.c.kind)).scalar() == "send"


# ----------------------------------------------------------------------------- webhook

def _wa(msg):
    return {"entry": [{"changes": [{"value": {"messages": [{"from": "919812345678", **msg}]}}]}]}


def test_button_reply_and_reason(site, tmp_path):
    s, ch = cloud(tmp_path, FakeHTTP())
    with site.begin() as conn:
        pid = add_plan(conn)
        messaging.send_plan(conn, s, pid, NOW, ch)
        later = NOW + dt.timedelta(minutes=10)
        st = messaging.handle_webhook(conn, s, _wa({"type": "button", "button": {"payload": f"PRE_NO:{pid}", "text": "Not possible"}}), later, ch)
        assert st["replies"] == 1
        st = messaging.handle_webhook(conn, s, _wa({"type": "text", "text": {"body": "big order that day"}}), later, ch)
        assert st["reasons"] == 1
        row = conn.execute(sa.select(db.reply)).mappings().one()
    assert (row["phase"], row["value"], row["reason"], row["source"]) == ("pre", "not_possible", "big order that day", "whatsapp")


def test_typed_reply_matches_last_message(site, tmp_path):
    s, ch = cloud(tmp_path, FakeHTTP())
    with site.begin() as conn:
        pid = add_plan(conn)
        messaging.send_plan(conn, s, pid, NOW, ch)
        messaging.handle_webhook(conn, s, _wa({"type": "text", "text": {"body": "1"}}), NOW, ch)
        assert conn.execute(sa.select(db.reply.c.value)).scalar() == "ok"


def test_voice_note_waits_for_the_service_window(site, tmp_path):
    http = FakeHTTP()
    s, ch = cloud(tmp_path, http)
    s = s.__class__(**{**s.__dict__, "voice_dir": str(tmp_path / "voice")})
    voice = tmp_path / "v.ogg"
    voice.write_bytes(b"OggS")
    with site.begin() as conn:
        pid = add_plan(conn, voice_path=str(voice))
        messaging.send_plan(conn, s, pid, NOW, ch)
        kinds = lambda: conn.execute(sa.select(db.outbound_message.c.kind)).scalars().all()
        assert kinds() == ["plan"]                           # window closed: no free-form audio yet
        messaging.handle_webhook(conn, s, _wa({"type": "text", "text": {"body": "1"}}), NOW + dt.timedelta(minutes=5), ch)
        assert kinds() == ["plan", "voice"]                  # reply opened the window


def test_unknown_numbers_are_ignored(site, tmp_path):
    s, ch = cloud(tmp_path, FakeHTTP())
    payload = {"entry": [{"changes": [{"value": {"messages": [{"from": "15550001111", "type": "text", "text": {"body": "1"}}]}}]}]}
    with site.begin() as conn:
        assert messaging.handle_webhook(conn, s, payload, NOW, ch)["unmatched"] == 1


def test_webhook_endpoint_checks_signature(site, tmp_path):
    s, _ = cloud(tmp_path, FakeHTTP())
    client = TestClient(create_app(site, clock=lambda: NOW, settings=s))
    assert client.get("/v1/whatsapp/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "verify",
                                                       "hub.challenge": "42"}).text == "42"
    assert client.get("/v1/whatsapp/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "x"}).status_code == 403
    body = json.dumps({"entry": []}).encode()
    assert client.post("/v1/whatsapp/webhook", content=body).status_code == 403
    sig = "sha256=" + hmac.new(b"secret", body, hashlib.sha256).hexdigest()
    r = client.post("/v1/whatsapp/webhook", content=body, headers={"X-Hub-Signature-256": sig})
    assert r.status_code == 200
