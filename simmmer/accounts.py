"""Team accounts for the review screen: one login per person.

* Passwords are stored as scrypt hashes, never in a form anyone can read.
* Sessions live in the database (only a hash of the cookie), so removing a person or changing a
  password logs their devices out at once.
* An owner adds people with a temporary password, shown once; the person must replace it at the
  first login. The team token (``SIMMMER_ADMIN_TOKEN``) only creates the first owner and lets an
  owner who forgot the password back in.
* People are never deleted, only switched off, so old records keep a name.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import re
import secrets
import threading
import time
from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from . import db

ROLES = ("owner", "member")
SESSION_HOURS = 12
TEMP_DAYS = 7
MIN_PASSWORD, MAX_PASSWORD = 10, 128
N, R, P = 2 ** 14, 8, 5                          # OWASP's 16 MB setting: the free server has 512 MB
_hashing = threading.Semaphore(2)                # so many logins at once cannot use up its memory
_queue = threading.Semaphore(8)                  # the rest are turned away, leaving threads for the loggers
WRONG = "Wrong username or password."
_COMMON = {"password", "passw0rd", "simmmer", "simmer", "qwertyuiop", "letmein", "welcome", "admin", "iloveyou"}


class AccountError(ValueError):
    """Something the person can fix; the message is shown to them."""


class Busy(AccountError):
    """Too many password checks at once. The try was not checked."""

    def __init__(self):
        super().__init__("Too many people are logging in. Try again in a minute.")


@dataclass(frozen=True)
class Member:
    id: int
    username: str
    name: str
    role: str
    temporary: bool             # logged in with a temporary password: may only replace it

    @property
    def owner(self) -> bool:
        return self.role == "owner"


# --------------------------------------------------------------------------- passwords

def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    if not _queue.acquire(blocking=False):
        raise Busy()
    try:
        with _hashing:
            return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, dklen=32, maxmem=256 * n * r)
    finally:
        _queue.release()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    key = _scrypt(password, salt, N, R, P)
    return f"scrypt${N}${R}${P}${base64.b64encode(salt).decode()}${base64.b64encode(key).decode()}"


def verify_password(password: str, stored: str) -> bool:
    _, n, r, p, salt, key = stored.split("$")
    got = _scrypt(password[:MAX_PASSWORD + 1], base64.b64decode(salt), int(n), int(r), int(p))
    return hmac.compare_digest(got, base64.b64decode(key))


_NOBODY = hash_password(secrets.token_hex(16))   # checked for unknown usernames, so both take as long


def check_password_rules(password: str, username: str) -> None:
    if len(password) < MIN_PASSWORD:
        raise AccountError(f"Use at least {MIN_PASSWORD} characters.")
    if len(password) > MAX_PASSWORD:
        raise AccountError(f"Use at most {MAX_PASSWORD} characters.")
    low = password.lower()
    if (len(username) > 3 and username in low) or len(set(low)) < 5 or re.sub(r"[^a-z]+$", "", low) in _COMMON:
        raise AccountError("That password is easy to guess. Try three or four unrelated words.")


def temporary_password() -> str:
    letters = "abcdefghjkmnpqrstuvwxyz23456789"          # nothing that looks like something else
    return "-".join("".join(secrets.choice(letters) for _ in range(4)) for _ in range(3))


# --------------------------------------------------------------------------- people

def clean_username(username: str) -> str:
    return username.strip().lower()


def _clean_new(conn: Connection, name: str, username: str) -> tuple[str, str]:
    name, username = " ".join(name.split()), clean_username(username)
    if not 1 <= len(name) <= 40:
        raise AccountError("Enter a name of up to 40 characters.")
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{1,29}", username):
        raise AccountError("Use 2 to 30 letters, numbers, dots or dashes for the username.")
    for other in conn.execute(sa.select(db.member.c.username, db.member.c.name)):
        if other.username == username:
            raise AccountError("That username is taken.")
        if other.name.casefold() == name.casefold():      # records show the name, so it must be one person
            raise AccountError("Someone already has that name. Add a surname or initial.")
    return name, username


def any_member(conn: Connection) -> bool:
    return conn.execute(sa.select(db.member.c.id).limit(1)).first() is not None


def create(conn: Connection, name: str, username: str, role: str, now: dt.datetime,
           password: str | None = None) -> tuple[int, str]:
    """Add a person. Without a password they get a temporary one. Returns their id and password."""
    if role not in ROLES:
        raise AccountError("Choose owner or member.")
    name, username = _clean_new(conn, name, username)
    temp_until = None
    if password is None:
        password, temp_until = temporary_password(), now + dt.timedelta(days=TEMP_DAYS)
    else:
        check_password_rules(password, username)
    try:
        mid = conn.execute(sa.insert(db.member).values(
            username=username, name=name, role=role, active=True, password_hash=hash_password(password),
            temp_until=temp_until, created_ts=now)).inserted_primary_key[0]
    except sa.exc.IntegrityError:                         # two people added at the same moment
        raise AccountError("That username is taken.") from None
    return mid, password


def get(conn: Connection, member_id: int):
    return conn.execute(sa.select(db.member).where(db.member.c.id == member_id)).mappings().first()


def everyone(conn: Connection):
    return conn.execute(sa.select(db.member.c.id, db.member.c.username, db.member.c.name, db.member.c.role,
                                  db.member.c.active, db.member.c.temp_until, db.member.c.last_login_ts)
                        .order_by(db.member.c.active.desc(), db.member.c.name)).mappings().all()


def set_password(conn: Connection, member_id: int, password: str, was: str | None = None) -> None:
    """The person's own choice. Logs out every device. ``was``: the hash their old password was
    checked against; if an owner has reset it since, or removed them, nothing changes."""
    check_password_rules(password, get(conn, member_id)["username"])
    change_it = sa.update(db.member).where(db.member.c.id == member_id).where(db.member.c.active)
    if was is not None:
        change_it = change_it.where(db.member.c.password_hash == was)
    if not conn.execute(change_it.values(password_hash=hash_password(password), temp_until=None)).rowcount:
        raise AccountError("Your password was reset meanwhile. Log in again with the new one.")
    end_sessions(conn, member_id)


def reset_password(conn: Connection, member_id: int, now: dt.datetime) -> str:
    """A new temporary password, for someone who forgot theirs. Logs out every device."""
    password = temporary_password()
    conn.execute(sa.update(db.member).where(db.member.c.id == member_id)
                 .values(password_hash=hash_password(password), temp_until=now + dt.timedelta(days=TEMP_DAYS)))
    end_sessions(conn, member_id)
    return password


def change(conn: Connection, member_id: int, *, role: str | None = None, active: bool | None = None) -> None:
    """Change what a person may do. One working owner must always be left."""
    if role is not None and role not in ROLES:
        raise AccountError("Choose owner or member.")
    owners = conn.execute(sa.select(db.member.c.id).where(db.member.c.role == "owner")
                          .where(db.member.c.active).with_for_update()).scalars().all()
    if owners == [member_id] and (role == "member" or active is False):
        raise AccountError("This is the only owner. Make someone else an owner first.")
    values = {k: v for k, v in (("role", role), ("active", active)) if v is not None}
    conn.execute(sa.update(db.member).where(db.member.c.id == member_id).values(**values))
    if active is False:
        end_sessions(conn, member_id)


# --------------------------------------------------------------------------- login and sessions

def log_in(engine: sa.Engine, username: str, password: str, now: dt.datetime) -> str:
    """Check a login and start a session. The slow password check holds no database connection, so
    a flood of logins cannot take them all from the loggers."""
    with engine.connect() as conn:
        row = conn.execute(sa.select(db.member).where(db.member.c.username == clean_username(username))).mappings().first()
    ok = verify_password(password, row["password_hash"] if row else _NOBODY)
    if not (row and ok and row["active"]):
        raise AccountError(WRONG)
    if row["temp_until"] and row["temp_until"] < now:
        raise AccountError("This temporary password has expired. Ask an owner for a new one.")
    with engine.begin() as conn:
        # Only if nothing changed meanwhile: a reset or removal must also stop a login under way.
        res = conn.execute(sa.update(db.member).where(db.member.c.id == row["id"]).where(db.member.c.active)
                           .where(db.member.c.password_hash == row["password_hash"]).values(last_login_ts=now))
        if not res.rowcount:
            raise AccountError(WRONG)
        return start_session(conn, row["id"], now)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def start_session(conn: Connection, member_id: int, now: dt.datetime) -> str:
    token = secrets.token_urlsafe(32)
    conn.execute(sa.delete(db.member_session).where(db.member_session.c.expires_ts < now))
    conn.execute(sa.insert(db.member_session).values(token_hash=_hash_token(token), member_id=member_id, created_ts=now,
                                                     expires_ts=now + dt.timedelta(hours=SESSION_HOURS)))
    conn.execute(sa.update(db.member).where(db.member.c.id == member_id).values(last_login_ts=now))
    return token


def find_session(conn: Connection, token: str, now: dt.datetime) -> Member | None:
    if not token:
        return None
    m = conn.execute(sa.select(db.member).join(db.member_session, db.member_session.c.member_id == db.member.c.id)
                     .where(db.member_session.c.token_hash == _hash_token(token))
                     .where(db.member_session.c.expires_ts > now)
                     .where(db.member.c.active)).mappings().first()
    return Member(m["id"], m["username"], m["name"], m["role"], m["temp_until"] is not None) if m else None


def end_session(conn: Connection, token: str) -> None:
    conn.execute(sa.delete(db.member_session).where(db.member_session.c.token_hash == _hash_token(token)))


def end_sessions(conn: Connection, member_id: int) -> None:
    conn.execute(sa.delete(db.member_session).where(db.member_session.c.member_id == member_id))


# --------------------------------------------------------------------------- who did what

def record(conn: Connection, who: Member | None, action: str, now: dt.datetime, *, plan=None,
           note: str | None = None) -> None:
    """``plan`` is kept as its site and date: a redrafted plan gets a new id but is the same plan."""
    conn.execute(sa.insert(db.activity).values(ts=now, member_id=who.id if who else None, who=who.name if who else "Team token",
                                               action=action, site_id=plan and plan["site_id"],
                                               for_date=plan and plan["for_date"], note=(note or None) and note[:500]))


def history(conn: Connection, plan=None, limit: int = 30):
    """What happened to one plan, or (without a plan) to accounts and alerts. Newest first."""
    return conn.execute(sa.select(db.activity).where(db.activity.c.site_id == (plan and plan["site_id"]))
                        .where(db.activity.c.for_date == (plan and plan["for_date"]))
                        .order_by(db.activity.c.id.desc()).limit(limit)).mappings().all()


class Throttle:
    """At most ``limit`` tries per key in ``window`` seconds. Each try counts before it is checked,
    so many at once cannot slip through."""

    def __init__(self, limit: int, window: float = 15 * 60):
        self.limit, self.window = limit, window
        self._tries: dict[str, list[float]] = {}
        self._lock = threading.Lock()
        self._tidy_at = 5000

    def allow(self, key: str) -> bool:
        with self._lock:
            old = time.time() - self.window
            if len(self._tries) > self._tidy_at:
                self._tries = {k: v for k, v in self._tries.items() if v[-1] > old}
                self._tidy_at = max(5000, 2 * len(self._tries))
            tries = [t for t in self._tries.get(key, []) if t > old]
            ok = len(tries) < self.limit
            if ok:
                tries.append(time.time())
            self._tries[key] = tries
            return ok

    def forgive(self, key: str, everything: bool = False) -> None:
        """The try was right: do not count it."""
        with self._lock:
            tries = [] if everything else self._tries.get(key, [])[:-1]
            if tries:
                self._tries[key] = tries
            else:
                self._tries.pop(key, None)
