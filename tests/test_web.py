"""The public landing page, shared static files and the security headers on every page."""
import json
import re

import pandas as pd
from fastapi.testclient import TestClient

from helpers import log_in, settings
from simmmer import scoreboard, web
from simmmer.api import create_app

TOKEN = "admin-token-for-tests-0123456789"


def client(engine, tmp_path, **kw):
    return TestClient(create_app(engine, settings=settings(tmp_path, scoreboard_dir=str(tmp_path / "sb"), **kw)))


def test_landing_links_only_to_pages_that_exist(engine, tmp_path):
    full = client(engine, tmp_path, admin_token=TOKEN, single_process=True)
    page = full.get("/")
    assert page.status_code == 200 and "Cooler shifts" in page.text
    for path in ("/admin/login", "/scoreboard"):
        assert f'href="{path}"' in page.text and full.get(path).status_code == 200
    assert full.head("/").status_code == 200
    bare = client(engine, tmp_path).get("/").text
    assert "/admin/login" not in bare and "/scoreboard" not in bare


def test_every_page_runs_only_our_own_scripts(engine, tmp_path):
    c = client(engine, tmp_path, admin_token=TOKEN, single_process=True)
    pages = [c.get("/"), c.get("/admin/login"), c.get("/scoreboard")]
    log_in(c, TOKEN)
    pages += [c.get("/admin/"), c.get("/admin/team"), c.get("/admin/password"), c.get("/admin/setup")]
    for p in pages:
        assert p.headers["content-security-policy"] == web.CSP
        assert not re.search(r"<script(?![^>]*\ssrc=)|\son\w+=|{{|{%", p.text)      # nothing inline
        for tag in re.findall(r"<script[^>]*>", p.text):
            assert re.search(r'src="(/static|static)/(ui|scene)\.js\?v=', tag)
        for spots in re.findall(r'data-smoke="([^"]+)"', p.text):
            assert all(len(spot) == 3 for spot in json.loads(spots))
    assert "script-src 'self';" in web.CSP


def test_every_picture_a_page_asks_for_exists(engine, tmp_path):
    c = client(engine, tmp_path, admin_token=TOKEN, single_process=True)
    for path in ("/", "/admin/login"):
        files = re.findall(r'(?:src|srcset|href|data-sheet)="(/static/[^"]+)"', c.get(path).text)
        assert len(files) >= 4
        for f in files:
            assert c.head(f).status_code == 200, f


def test_the_camera_flight_is_complete():
    tall, wide = re.search(r"N = tall \? (\d+) : (\d+)", (web.STATIC / "scene.js").read_text("utf-8")).groups()
    for name, n in (("tall", int(tall)), ("wide", int(wide))):
        folder = web.STATIC / "flight" / name
        assert sorted(f.stem for f in folder.glob("*.webp")) == [f"{i:03d}" for i in range(n)]
        assert len(json.loads((folder / "vents.json").read_text("utf-8"))) == n


def test_static_files_are_served_with_the_right_type(engine, tmp_path):
    c = client(engine, tmp_path)
    kinds = {"scene.js": "javascript", "photo/kitchen.webp": "image/webp", "ui.js": "javascript", "simmmer.css": "text/css", "icon.svg": "image/svg+xml"}
    for name, kind in kinds.items():
        r = c.get(f"/static/{name}?v={web.VERSION}")
        assert r.status_code == 200 and kind in r.headers["content-type"]
        assert "immutable" in r.headers["cache-control"]
    assert "cache-control" not in c.get("/static/ui.js").headers       # without a version it may change
    assert c.get("/static/../web.py").status_code == 404


def test_scoreboard_folder_works_on_its_own_host(engine, tmp_path):
    with engine.connect() as conn:
        path = scoreboard.render(conn, tmp_path / "sb")
    html = path.read_text("utf-8")
    assert "No results yet" in html
    for src in re.findall(r'(?:src|href)="(static/[^"?]+)', html):
        assert (path.parent / src).is_file()
    assert not (path.parent / "static" / "flight").exists()           # those pictures belong to the landing page


def test_chart_keeps_day_gaps_and_skips_single_days():
    rows = pd.DataFrame({"day": pd.to_datetime(["2027-01-05", "2027-01-01", "2027-01-02"]).date,
                         "obs_max": [33.0, 31.0, 32.0], "fc_p50_max": [32.5, 31.5, 32.2], "public_max": [24.0, 23.0, 25.0]})
    ch = scoreboard._chart(rows)
    xs = [float(p.split(",")[0]) for p in ch["obs"].split()]
    assert xs[2] - xs[1] == 3 * (xs[1] - xs[0])                       # 5 Jan is three days after 2 Jan
    ys = [y for _, y, _, _ in ch["dots"]]
    assert ys[0] > ys[1] > ys[2]                                      # hotter is higher up
    assert scoreboard._chart(rows.head(1)) is None


def test_every_page_carries_the_official_logo(engine, tmp_path):
    c = client(engine, tmp_path, admin_token=TOKEN, single_process=True)
    arches = re.search(r'stroke="#c42a10" d="([^"]+)"', (web.STATIC / "logo.svg").read_text("utf-8")).group(1)
    assert arches in (web.STATIC / "icon.svg").read_text("utf-8")
    for path in ("/", "/admin/login"):
        assert arches in c.get(path).text, path
    for name in ("base.html", "../scoreboard.html"):
        assert "{{ logo() }}" in (web.STATIC.parent / "templates" / "admin" / name).read_text("utf-8")
