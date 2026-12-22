"""Team accounts: first owner, adding people, roles, sessions, lockout and the record of who did what."""
import datetime as dt
import re
import threading

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from helpers import PASSWORD, add_plan, add_site, log_in, settings
from simmmer import accounts, db
from simmmer.api import create_app

TOKEN = "admin-token-for-tests-0123456789"
START = dt.datetime(2027, 3, 1, 11, 0)
NEW = "brass ladle by the window"


class Site:
    """One server with a clock the test can move, and as many browsers as it needs."""

    def __init__(self, engine, tmp_path):
        self.engine, self.now = engine, START
        with engine.begin() as conn:
            add_site(conn)
            self.pid = add_plan(conn, status="pending_review")
        self.app = create_app(engine, clock=lambda: self.now, settings=settings(tmp_path, admin_token=TOKEN))

    def browser(self):
        return TestClient(self.app)

    def rows(self, table):
        with self.engine.connect() as conn:
            return conn.execute(sa.select(table)).mappings().all()

    def member(self, username):
        return next(m for m in self.rows(db.member) if m["username"] == username)


@pytest.fixture
def site(engine, tmp_path):
    return Site(engine, tmp_path)


def csrf_of(client, path="/admin/"):
    return re.search(r'name="csrf" value="([0-9a-f]+)"', client.get(path).text).group(1)


def sign_in(client, username, password):
    return client.post("/admin/login", data={"username": username, "password": password}, follow_redirects=False)


def add(owner, csrf, name="Kiran Shah", username="kiran", role="member"):
    page = owner.post("/admin/team", data={"csrf": csrf, "name": name, "username": username, "role": role})
    return re.search(r"Temporary password: <span>(\S+)</span>", page.text).group(1)


def join(site, owner, csrf, **kw):
    """Add a person who then logs in and chooses a password. Returns their browser and CSRF token."""
    temp, c = add(owner, csrf, **kw), site.browser()
    username = kw.get("username", "kiran")
    assert sign_in(c, username, temp).status_code == 303
    c.post("/admin/password", data={"csrf": csrf_of(c, "/admin/password"), "current": temp, "password": NEW})
    return c, csrf_of(c)


def test_first_owner_needs_the_team_token(site):
    c = site.browser()
    assert c.get("/admin/login", follow_redirects=False).headers["location"] == "/admin/setup"
    form = {"name": "Asha Rao", "username": "Asha", "password": PASSWORD}
    assert "Wrong team token" in c.post("/admin/setup", data={**form, "admin_token": "nope"}).text
    assert not site.rows(db.member)
    r = c.post("/admin/setup", data={**form, "admin_token": TOKEN}, follow_redirects=False)
    assert r.status_code == 303 and site.member("asha")["role"] == "owner"
    assert site.member("asha")["last_login_ts"] == START
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    # The token no longer logs anyone in, nor makes a second account.
    d = site.browser()
    assert "Wrong username" in sign_in(d, "asha", TOKEN).text
    r = d.post("/admin/setup", data={**form, "username": "eve", "admin_token": TOKEN})
    assert "No owner has that username" in r.text and len(site.rows(db.member)) == 1


def test_nothing_secret_is_stored_readably(site):
    c = site.browser()
    csrf = log_in(c, TOKEN)
    temp = add(c, csrf)
    stored = str(site.rows(db.member)) + str(site.rows(db.member_session)) + str(site.rows(db.activity))
    for secret in (PASSWORD, temp, TOKEN, c.cookies.get("simmmer_admin")):
        assert secret and secret not in stored


@pytest.mark.real_hashing
def test_passwords_are_hashed_slowly_and_with_their_own_salt():
    a, b = accounts.hash_password(PASSWORD), accounts.hash_password(PASSWORD)
    assert a != b and a.startswith("scrypt$16384$8$5$")
    assert accounts.verify_password(PASSWORD, a) and not accounts.verify_password(PASSWORD + "x", a)


def test_wrong_login_never_says_which_part_was_wrong(site):
    log_in(site.browser(), TOKEN)
    c = site.browser()
    a, b = sign_in(c, "asha", "not her password"), sign_in(c, "nobody", "not her password")
    assert a.text.replace("asha", "") == b.text.replace("nobody", "") and "Wrong username or password" in a.text


def test_lockout_is_per_account(site):
    owner = site.browser()
    _, _ = join(site, owner, log_in(owner, TOKEN))
    c = site.browser()
    for _ in range(5):
        sign_in(c, "ASHA ", "nope")
    assert "Too many attempts" in sign_in(c, "asha", PASSWORD).text
    assert sign_in(c, "kiran", NEW).status_code == 303                     # others can still get in


def test_guessing_the_team_token_is_locked_out(site):
    c = site.browser()
    form = {"name": "Eve", "username": "eve", "password": NEW}
    for _ in range(20):
        c.post("/admin/setup", data={**form, "admin_token": "nope"})
    assert "Too many attempts" in c.post("/admin/setup", data={**form, "admin_token": TOKEN}).text


def test_temporary_password_must_be_replaced(site):
    owner = site.browser()
    temp, c = add(owner, log_in(owner, TOKEN)), site.browser()
    sign_in(c, "kiran", temp)
    for path in ("/admin/", f"/admin/plans/{site.pid}", "/admin/team"):
        r = c.get(path, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/admin/password"
    csrf = csrf_of(c, "/admin/password")
    c.post(f"/admin/plans/{site.pid}/approve", data={"csrf": csrf})
    assert site.rows(db.plan)[0]["status"] == "pending_review"
    form = {"csrf": csrf, "current": temp}
    for bad in ("short", "kiran12345678", "password2027", "aaaaaaaaaaaaa", temp):
        assert 'role="alert"' in c.post("/admin/password", data={**form, "password": bad}).text, bad
    assert c.post("/admin/password", data={**form, "password": NEW}).url.path == "/admin/"
    assert "Wrong username" in sign_in(site.browser(), "kiran", temp).text
    assert sign_in(site.browser(), "kiran", NEW).status_code == 303


def test_temporary_password_expires(site):
    owner = site.browser()
    temp = add(owner, log_in(owner, TOKEN))
    site.now += dt.timedelta(days=8)
    assert "has expired" in sign_in(site.browser(), "kiran", temp).text


def test_members_review_plans_but_cannot_touch_the_team(site):
    owner = site.browser()
    c, csrf = join(site, owner, log_in(owner, TOKEN))
    assert 'href="/admin/team"' not in c.get("/admin/").text
    asha = site.member("asha")["id"]
    before = site.rows(db.member)
    assert c.get("/admin/team").status_code == 404
    for path, data in (("", {"name": "Eve", "username": "eve", "role": "owner"}), (f"/{asha}/reset", {}),
                       (f"/{asha}/access", {"active": "0"}), (f"/{site.member('kiran')['id']}/role", {"role": "owner"})):
        assert c.post(f"/admin/team{path}", data={"csrf": csrf, **data}).status_code == 404
    assert site.rows(db.member) == before
    # A member approves in their own name, whatever the form claims.
    c.post(f"/admin/plans/{site.pid}/approve", data={"csrf": csrf, "who": "Asha Rao", "approved_by": "Asha Rao"})
    assert site.rows(db.plan)[0]["approved_by"] == "Kiran Shah"
    page = c.get(f"/admin/plans/{site.pid}").text
    assert "<strong>Kiran Shah</strong> approved" in page


def test_every_team_action_needs_its_form_token(site):
    owner = site.browser()
    c, _ = join(site, owner, log_in(owner, TOKEN))
    other = csrf_of(c)                                                    # valid, but another person's
    kiran = site.member("kiran")["id"]
    before = site.rows(db.member)
    for path, data in (("/team", {"name": "Eve", "username": "eve"}), (f"/team/{kiran}/reset", {}),
                       (f"/team/{kiran}/access", {"active": "0"}), (f"/team/{kiran}/role", {"role": "owner"}),
                       ("/password", {"current": PASSWORD, "password": NEW}), ("/logout", {})):
        assert owner.post(f"/admin{path}", data={**data, "csrf": other}).status_code == 403, path
        assert owner.post(f"/admin{path}", data=data).status_code == 422, path
    assert site.rows(db.member) == before


def test_removed_people_are_out_at_once_and_stay_in_the_records(site):
    owner = site.browser()
    ocsrf = log_in(owner, TOKEN)
    c, csrf = join(site, owner, ocsrf)
    c.post(f"/admin/plans/{site.pid}/approve", data={"csrf": csrf})
    kiran = site.member("kiran")["id"]
    assert "no longer log in" in owner.post(f"/admin/team/{kiran}/access", data={"csrf": ocsrf, "active": "0"}).text
    assert c.get("/admin/", follow_redirects=False).headers["location"] == "/admin/login"
    assert "Wrong username" in sign_in(site.browser(), "kiran", NEW).text
    assert "Kiran Shah" in owner.get(f"/admin/plans/{site.pid}").text
    owner.post(f"/admin/team/{kiran}/access", data={"csrf": ocsrf, "active": "1"})
    assert c.get("/admin/", follow_redirects=False).status_code == 303     # the old session stays dead
    assert sign_in(site.browser(), "kiran", NEW).status_code == 303


def test_a_role_change_counts_from_the_next_click(site):
    owner = site.browser()
    ocsrf = log_in(owner, TOKEN)
    c, _ = join(site, owner, ocsrf)
    kiran = site.member("kiran")["id"]
    owner.post(f"/admin/team/{kiran}/role", data={"csrf": ocsrf, "role": "owner"})
    assert c.get("/admin/team").status_code == 200
    owner.post(f"/admin/team/{kiran}/role", data={"csrf": ocsrf, "role": "member"})
    assert c.get("/admin/team").status_code == 404
    owner.post(f"/admin/team/{kiran}/role", data={"csrf": ocsrf, "role": "root"})
    assert site.member("kiran")["role"] == "member"


def test_one_owner_is_always_left(site):
    owner = site.browser()
    csrf = log_in(owner, TOKEN)
    asha = site.member("asha")["id"]
    assert "only owner" in owner.post(f"/admin/team/{asha}/role", data={"csrf": csrf, "role": "member"}).text
    assert "your own access" in owner.post(f"/admin/team/{asha}/access", data={"csrf": csrf, "active": "0"}).text
    with pytest.raises(accounts.AccountError), site.engine.begin() as conn:
        accounts.change(conn, asha, active=False)
    assert site.member("asha")["active"] and site.member("asha")["role"] == "owner"


def test_logout_and_time_end_the_session_on_the_server(site):
    c = site.browser()
    csrf = log_in(c, TOKEN)
    copied = c.cookies.get("simmmer_admin")
    c.post("/admin/logout", data={"csrf": csrf})
    thief = site.browser()
    thief.cookies.set("simmmer_admin", copied, path="/admin")
    assert thief.get("/admin/", follow_redirects=False).status_code == 303
    sign_in(c, "asha", PASSWORD)
    assert c.get("/admin/", follow_redirects=False).status_code == 200
    site.now += dt.timedelta(hours=accounts.SESSION_HOURS, minutes=1)
    assert c.get("/admin/", follow_redirects=False).status_code == 303


def test_changing_a_password_logs_out_other_devices(site):
    a, b = site.browser(), site.browser()
    csrf = log_in(a, TOKEN)
    sign_in(b, "asha", PASSWORD)
    assert "not your current" in a.post("/admin/password", data={"csrf": csrf, "current": "x", "password": NEW}).text
    assert a.post("/admin/password", data={"csrf": csrf, "current": PASSWORD, "password": NEW}).url.path == "/admin/"
    assert b.get("/admin/", follow_redirects=False).status_code == 303


def test_owner_can_get_back_in_with_the_team_token(site):
    owner = site.browser()
    join(site, owner, log_in(owner, TOKEN))
    c = site.browser()
    form = {"admin_token": TOKEN, "password": "iron pan under stairs"}
    assert "No owner" in c.post("/admin/setup", data={**form, "username": "kiran"}).text      # members ask an owner
    assert c.post("/admin/setup", data={**form, "username": "asha"}).url.path == "/admin/"
    assert owner.get("/admin/", follow_redirects=False).status_code == 303
    assert site.rows(db.activity)[-1]["who"] == "Team token"


def test_new_password_for_someone_who_forgot(site):
    owner = site.browser()
    ocsrf = log_in(owner, TOKEN)
    c, _ = join(site, owner, ocsrf)
    page = owner.post(f"/admin/team/{site.member('kiran')['id']}/reset", data={"csrf": ocsrf}).text
    temp = re.search(r"Temporary password: <span>(\S+)</span>", page).group(1)
    assert c.get("/admin/", follow_redirects=False).status_code == 303
    assert "Wrong username" in sign_in(site.browser(), "kiran", NEW).text
    assert sign_in(site.browser(), "kiran", temp).status_code == 303
    assert temp not in owner.get("/admin/team").text                       # shown once


def test_names_and_usernames_are_one_person_each(site):
    c = site.browser()
    csrf = log_in(c, TOKEN)
    add(c, csrf, name="<b>Kiran</b>", username="kiran")
    for name, username in (("Other", "KIRAN"), ("asha  rao", "asha2"), ("", "x1"), ("A", "has space"), ("B" * 41, "long")):
        page = c.post("/admin/team", data={"csrf": csrf, "name": name, "username": username}).text
        assert 'role="alert"' in page, (name, username)
    assert len(site.rows(db.member)) == 2
    assert "<b>Kiran" not in c.get("/admin/team").text


def test_a_redrafted_plan_keeps_its_history(site):
    c = site.browser()
    csrf = log_in(c, TOKEN)
    c.post(f"/admin/plans/{site.pid}/text", data={"csrf": csrf, "message_text": "Shorter text"})
    with site.engine.begin() as conn:                                      # what the 16:30 job does
        conn.execute(sa.delete(db.plan))
        pid = add_plan(conn, status="pending_review")
        add_site(conn, "K-02")
        other = add_plan(conn, site_id="K-02", status="pending_review")
    assert "edited the message" in c.get(f"/admin/plans/{pid}").text
    assert "edited the message" not in c.get(f"/admin/plans/{other}").text


def test_a_reset_also_stops_a_login_under_way(site, monkeypatch):
    owner = site.browser()
    ocsrf = log_in(owner, TOKEN)
    c, csrf = join(site, owner, ocsrf)
    kiran, real = site.member("kiran")["id"], accounts.verify_password

    def slow_check(password, stored):                                      # the reset lands during the check
        ok = real(password, stored)
        with site.engine.begin() as conn:
            accounts.reset_password(conn, kiran, site.now)
        return ok
    monkeypatch.setattr(accounts, "verify_password", slow_check)
    assert "Wrong username" in sign_in(site.browser(), "kiran", NEW).text
    assert not [s for s in site.rows(db.member_session) if s["member_id"] == kiran]


def test_a_flood_of_logins_leaves_room_for_the_loggers(site, monkeypatch):
    log_in(site.browser(), TOKEN)
    go, inside, real = threading.Event(), threading.Semaphore(0), accounts.hashlib.scrypt

    def stuck(*a, **kw):
        inside.release()
        go.wait(20)
        return real(*a, **kw)
    monkeypatch.setattr(accounts.hashlib, "scrypt", stuck)
    crowd = [threading.Thread(target=sign_in, args=(site.browser(), f"user{i}", "nope")) for i in range(12)]
    try:
        for t in crowd:
            t.start()
        assert inside.acquire(timeout=10) and inside.acquire(timeout=10)
        while sum(t.is_alive() for t in crowd) > 8:                        # 8 wait, the others are turned away
            crowd[0].join(0.02)
        c = site.browser()
        assert c.get("/healthz").status_code == 200
        assert c.get("/admin/login").status_code == 200                    # needs the database
        for _ in range(6):
            assert "Too many people" in sign_in(c, "asha", PASSWORD).text   # and is not counted as a wrong try
        assert inside.acquire(blocking=False) is False                     # never more than two at work
    finally:
        go.set()
        for t in crowd:
            t.join()
    assert sign_in(site.browser(), "asha", PASSWORD).status_code == 303


def test_visitors_cannot_fake_their_address(site, monkeypatch):
    form = {"admin_token": "nope", "name": "Eve", "username": "eve", "password": NEW}

    def last_answer(headers):
        c = site.browser()
        return [c.post("/admin/setup", data=form, headers=headers(i)).text for i in range(21)][-1]
    assert "Too many attempts" in last_answer(lambda i: {"cf-connecting-ip": f"10.0.0.{i}"})       # not on Render
    monkeypatch.setenv("RENDER", "true")
    assert "Too many attempts" in last_answer(lambda i: {"cf-connecting-ip": "203.0.113.9", "x-forwarded-for": f"10.0.0.{i}"})
    assert "Wrong team token" in site.browser().post("/admin/setup", data=form, headers={"cf-connecting-ip": "203.0.113.10"}).text


def test_someone_locked_out_by_others_can_still_change_their_password(site):
    c = site.browser()
    csrf = log_in(c, TOKEN)
    for _ in range(6):
        sign_in(site.browser(), "asha", "nope")
    assert c.post("/admin/password", data={"csrf": csrf, "current": PASSWORD, "password": NEW}).url.path == "/admin/"
