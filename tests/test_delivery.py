import wave

import pandas as pd
import pytest

from simmmer.board import board_html
from simmmer.chart import plan_chart
from simmmer.plan import fmt_time, language_reviewed, load_messages, make_plan, render_message, render_post_shift
from simmmer.voice import MissingClips, make_placeholders, recording_sheet, required_clips, sequence, stitch

TZ = "Asia/Kolkata"
TH = {"caution": 29.0, "high": 32.0}
LANGS = ("en", "hi", "gu")


def hot_plan():
    idx = pd.date_range("2027-03-02 00:00", periods=24, freq="h", tz=TZ)
    v = [33.0 if 11 <= h <= 13 else 24.0 for h in range(24)]
    fc = pd.DataFrame({"wbgt_p50": [x - 1 for x in v], "wbgt_p80": v}, index=idx)
    return make_plan(fc, "09:00", "18:00", TH)


@pytest.mark.parametrize("lang", LANGS)
def test_every_language_has_every_key(lang):
    en, m = load_messages("en"), load_messages(lang)
    for key in ("title", "level", "lines", "hottest", "ask", "post_shift", "footer", "weekdays", "voice", "board"):
        assert key in m, f"{lang} is missing {key}"
    assert set(m["lines"]) == set(en["lines"]) and set(m["level"]) == set(en["level"])
    assert set(m["board"]) == set(en["board"]) and len(m["weekdays"]) == 7


def test_translations_are_marked_as_drafts():
    assert language_reviewed("en")
    assert not language_reviewed("hi") and not language_reviewed("gu")


def test_local_time_formats():
    t = pd.Timestamp("2027-03-02 11:30")
    assert fmt_time(t, "en") == "11:30 AM"
    assert fmt_time(t, "hi") == "सुबह 11:30 बजे"
    assert fmt_time(pd.Timestamp("2027-03-02 14:00"), "gu") == "બપોરે 2 વાગ્યે"


@pytest.mark.parametrize("lang", LANGS)
def test_message_renders_in_each_language(lang):
    msg = render_message(hot_plan(), "Kitchen K-01", pd.Timestamp("2027-03-02"), lang)
    assert "Kitchen K-01" in msg and "{" not in msg
    assert "Kitchen K-01" in render_post_shift("Kitchen K-01", lang)


def test_voice_sequence_follows_language_word_order():
    p = hot_plan()
    en, hi = sequence(p, "en"), sequence(p, "hi")
    assert en[:6] == ["intro", "level_high", "from", "t_1100", "to", "t_1400"]
    assert hi[:6] == ["intro", "level_high", "t_1100", "se", "t_1400", "tak"]
    assert en[-1] == "water" and "rest_high" in en


def test_recording_sheet_lists_every_clip():
    sheet = recording_sheet("hi")
    for cid, _ in required_clips("hi"):
        assert f"`{cid}.wav`" in sheet
    assert len([c for c, _ in required_clips("en") if c.startswith("t_")]) == 48


def test_stitch_with_placeholders_and_missing_clips(tmp_path):
    with pytest.raises(MissingClips) as e:
        stitch(sequence(hot_plan(), "en"), "en", tmp_path, tmp_path / "out")
    assert "intro" in e.value.missing
    assert make_placeholders("en", tmp_path) == len(required_clips("en"))
    out = stitch(sequence(hot_plan(), "en"), "en", tmp_path, tmp_path / "note")
    assert out.is_file() and out.stat().st_size > 1000
    if out.suffix == ".wav":
        with wave.open(str(out)) as w:
            assert w.getnframes() > 16000


def test_chart_png(tmp_path):
    p = hot_plan()
    out = plan_chart(p["hourly"], TH, tmp_path / "c.png", p["hottest_ts"])
    assert out.read_bytes().startswith(b"\x89PNG")


@pytest.mark.parametrize("lang", LANGS)
def test_board_has_three_shapes_and_language_text(lang):
    html = board_html(lang)
    assert html.count("<svg") == 3 and load_messages(lang)["board"]["high"] in html
    assert "A3 landscape" in html
