"""Shift-setter contacts. The phone number is the only personal data Simmmer holds.

It is stored encrypted (Fernet) with a key kept outside the database (``SIMMMER_CONTACT_KEY``),
plus a keyed hash (HMAC-SHA256 with the same key) so an incoming WhatsApp message can be matched
without decrypting every row. Losing the key makes the numbers unreadable: back it up separately.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re

import sqlalchemy as sa
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.engine import Connection

from . import db


class ContactKeyMissing(RuntimeError):
    pass


def generate_key() -> str:
    return Fernet.generate_key().decode()


def _fernet(key: str | None) -> Fernet:
    if not key:
        raise ContactKeyMissing("SIMMMER_CONTACT_KEY is not set (create one with `simmmer contact-key`)")
    return Fernet(key.encode())


def normalize_phone(raw: str, default_country: str = "91") -> str:
    """→ E.164 (+919812345678). A bare 10-digit number is taken as Indian."""
    digits = re.sub(r"\D", "", raw)
    if raw.strip().startswith("+"):
        number = digits
    elif len(digits) == 10:
        number = default_country + digits
    elif len(digits) == 11 and digits.startswith("0"):
        number = default_country + digits[1:]
    else:
        number = digits
    if not 8 <= len(number) <= 15:
        raise ValueError(f"not a valid phone number: {raw!r}")
    return "+" + number


def phone_hash(key: str, phone: str) -> str:
    k = base64.urlsafe_b64decode(key.encode())
    return hmac.new(k, normalize_phone(phone).encode(), hashlib.sha256).hexdigest()


def encrypt(key: str | None, phone: str) -> str:
    return _fernet(key).encrypt(normalize_phone(phone).encode()).decode()


def decrypt(key: str | None, token: str) -> str:
    try:
        return _fernet(key).decrypt(token.encode()).decode()
    except InvalidToken as e:
        raise ContactKeyMissing("contact key does not match the stored numbers") from e


def add_contact(conn: Connection, key: str | None, site_id: str, phone: str, consent_ts,
                language: str | None = None, role: str = "shift_setter") -> int:
    """Add (or re-activate) a contact. Call only after the data-use agreement is signed."""
    h = phone_hash(_require(key), phone)
    existing = conn.execute(sa.select(db.contact.c.id).where(db.contact.c.phone_hash == h)).scalar()
    values = dict(site_id=site_id, role=role, phone_enc=encrypt(key, phone), phone_hash=h,
                  language=language, consent_ts=db.to_utc_naive(consent_ts), active=True)
    if existing:
        conn.execute(sa.update(db.contact).where(db.contact.c.id == existing).values(**values))
        return existing
    return conn.execute(sa.insert(db.contact).values(**values)).inserted_primary_key[0]


def _require(key):
    if not key:
        raise ContactKeyMissing("SIMMMER_CONTACT_KEY is not set (create one with `simmmer contact-key`)")
    return key


def site_contact(conn: Connection, site_id: str):
    return conn.execute(
        sa.select(db.contact).where(db.contact.c.site_id == site_id)
        .where(db.contact.c.active.is_(True)).where(db.contact.c.role == "shift_setter")
        .order_by(db.contact.c.id.desc()).limit(1)).mappings().first()


def find_by_phone(conn: Connection, key: str | None, phone: str):
    try:
        h = phone_hash(_require(key), phone)
    except ValueError:
        return None
    return conn.execute(sa.select(db.contact).where(db.contact.c.phone_hash == h)).mappings().first()


def deactivate(conn: Connection, contact_id: int) -> None:
    """Consent withdrawn: stop messaging and wipe the number (keeps the row for message history)."""
    conn.execute(sa.update(db.contact).where(db.contact.c.id == contact_id)
                 .values(active=False, phone_enc="", phone_hash=f"deleted:{contact_id}"))
