"""Voice note for workers, stitched from short clips recorded once per language.

Why stitching rather than text-to-speech: it works for Bhojpuri and other languages TTS does not
cover, it sounds like a person the workers know, and the wording is reviewed once.

Clips live in ``<voice_dir>/<lang>/<clip_id>.wav`` (16-bit PCM, mono, one sample rate per
language). ``recording_sheet`` lists every clip and what to say. Time clips are ``t_HHMM``.
The output is OGG/Opus (WhatsApp's voice-note format) when ffmpeg is available, else WAV.
"""
from __future__ import annotations

import math
import shutil
import struct
import subprocess
import wave
from pathlib import Path

import pandas as pd

from .plan import fmt_time, load_messages

GAP_MS = 250
TIME_FIRST, TIME_LAST = (0, 0), (23, 30)   # half-hour clips round the clock (night shifts too)


class MissingClips(RuntimeError):
    def __init__(self, lang: str, missing: list[str]):
        super().__init__(f"{len(missing)} voice clip(s) missing for '{lang}': {', '.join(missing[:8])}"
                         + (" …" if len(missing) > 8 else ""))
        self.lang, self.missing = lang, missing


def time_clip_id(ts: pd.Timestamp) -> str:
    return f"t_{ts.hour:02d}{ts.minute:02d}"


def _time_slots():
    h, m = TIME_FIRST
    while (h, m) <= TIME_LAST:
        yield pd.Timestamp(2027, 1, 1, h, m)
        h, m = (h, 30) if m == 0 else (h + 1, 0)


def required_clips(lang: str) -> list[tuple[str, str]]:
    """[(clip_id, text to record)] for this language."""
    v = load_messages(lang)["voice"]
    clips = list(v["clips"].items())
    clips += [(time_clip_id(ts), fmt_time(ts, lang)) for ts in _time_slots()]
    return clips


def recording_sheet(lang: str) -> str:
    rows = "\n".join(f"| `{cid}.wav` | {text} |" for cid, text in required_clips(lang))
    return (f"# Voice clips to record: {lang}\n\n"
            "Record each line once, in a quiet room, by a native speaker the workers trust.\n"
            "Save as WAV, 16-bit, mono, 16 000 Hz (or any one rate used for all clips).\n"
            "Leave about 0.1 s of silence at the start and end of each clip.\n"
            "Time clips: say the time naturally (for example 'saadhe gyaarah' for 11:30).\n\n"
            "| File | Say |\n|---|---|\n" + rows + "\n")


def sequence(plan: dict, lang: str) -> list[str]:
    """Clip ids for one plan, in speaking order."""
    v = load_messages(lang)["voice"]
    ctx = {}
    if plan.get("window"):
        ctx = {"{start}": time_clip_id(plan["window"][0]), "{end}": time_clip_id(plan["window"][1])}

    def expand(tokens):
        return [ctx.get(t, t) for t in tokens]

    out = ["intro"]
    if plan["level_max"] == "normal" or not plan.get("window"):
        out.append("level_normal")
    else:
        out.append(f"level_{plan['level_max']}")
        out += expand(v["window"])
    for code in plan["lines"]:
        if code == "heavy_before":
            out += expand(v["heavy_before"])
        elif code.startswith("rest_"):
            out.append(code)
        elif code == "water":
            out.append("water")
    return out


def _read(path: Path):
    with wave.open(str(path), "rb") as w:
        return w.getparams(), w.readframes(w.getnframes())


def stitch(clip_ids: list[str], lang: str, voice_dir: str | Path, out_path: str | Path) -> Path:
    """Concatenate clips with short gaps. Returns the written file (.ogg if ffmpeg, else .wav)."""
    folder = Path(voice_dir) / lang
    missing = sorted({c for c in clip_ids if not (folder / f"{c}.wav").is_file()})
    if missing:
        raise MissingClips(lang, missing)
    params, chunks = None, []
    for cid in clip_ids:
        p, frames = _read(folder / f"{cid}.wav")
        if params is None:
            params = p
        elif (p.nchannels, p.sampwidth, p.framerate) != (params.nchannels, params.sampwidth, params.framerate):
            raise ValueError(f"clip {cid}.wav has a different format from the first clip")
        chunks.append(frames)
    gap = b"\x00" * int(params.framerate * GAP_MS / 1000) * params.sampwidth * params.nchannels
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    wav_path = out_path.with_suffix(".wav")
    with wave.open(str(wav_path), "wb") as w:
        w.setnchannels(params.nchannels)
        w.setsampwidth(params.sampwidth)
        w.setframerate(params.framerate)
        w.writeframes(gap.join(chunks))
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return wav_path
    ogg_path = out_path.with_suffix(".ogg")
    res = subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-i", str(wav_path),
                          "-c:a", "libopus", "-b:a", "24k", "-ac", "1", str(ogg_path)],
                         capture_output=True, text=True)
    if res.returncode != 0:
        return wav_path
    wav_path.unlink(missing_ok=True)
    return ogg_path


def make_placeholders(lang: str, voice_dir: str | Path, rate: int = 16000) -> int:
    """Write beep clips for every required clip, so the pipeline can run before recording.
    They are NOT speech: never send them to a site."""
    folder = Path(voice_dir) / lang
    folder.mkdir(parents=True, exist_ok=True)
    n = 0
    for i, (cid, _) in enumerate(required_clips(lang)):
        path = folder / f"{cid}.wav"
        if path.exists():
            continue
        freq, dur = 440 + 20 * (i % 30), 0.35
        frames = b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * freq * k / rate)))
                          for k in range(int(rate * dur)))
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(frames)
        n += 1
    (folder / "PLACEHOLDER.txt").write_text(
        "These clips are beeps generated by `simmmer voice placeholders`. They are not speech.\n"
        "Replace every file with a real recording (see `simmmer voice sheet`) before use.\n",
        encoding="utf-8")
    return n


def is_placeholder_set(lang: str, voice_dir: str | Path) -> bool:
    return (Path(voice_dir) / lang / "PLACEHOLDER.txt").is_file()
