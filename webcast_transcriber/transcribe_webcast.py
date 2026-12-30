#!/usr/bin/env python3
"""Lookvest webcast transcriber.

Turns an audio-only investor webcast (kvgo.com / KnowledgeVision, and other
players that load an HLS or MP3 stream), a podcast episode, or a local audio
file into a timestamped transcript.

    python transcribe_webcast.py https://kvgo.com/rbc/coursera-inc-november-2026
    python transcribe_webcast.py https://example.com/episode.mp3 --ticker COUR
    python transcribe_webcast.py recording.m4a

Steps: open the page in headless Chromium, fill the registration form if there
is one, capture the media stream the player requests, download the audio with
ffmpeg, transcribe it locally with faster-whisper.

Registration forms are filled with YOUR details, read from the environment:
    LOOKVEST_REG_NAME, LOOKVEST_REG_EMAIL, LOOKVEST_REG_COMPANY, LOOKVEST_REG_TITLE
The script stops instead of registering when these are not set. Use your real
details: the webcast host passes the registration list to the bank and issuer.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

MEDIA_EXT = re.compile(r"\.(m3u8|mp3|m4a|mp4|aac|wav|ogg|webm|mpd)(\?|$)", re.I)
MEDIA_CT = re.compile(r"(audio/|video/|mpegurl|dash\+xml)", re.I)
# Higher wins when several media requests are seen.
PRIORITY = {"m3u8": 5, "mpd": 4, "mp3": 3, "m4a": 3, "aac": 3, "mp4": 2, "webm": 2, "ogg": 2, "wav": 1}

FIELD_RULES = [  # (regex on name/id/placeholder/label, env key)
    (r"e-?mail", "email"),
    (r"first", "first"),
    (r"last|surname", "last"),
    (r"company|firm|organi[sz]ation|employer", "company"),
    (r"title|position|role", "title"),
    (r"name", "name"),
]
PLAY_SELECTORS = [
    "button[aria-label*='play' i]", "[class*='play' i][role='button']", ".vjs-big-play-button",
    "button[title*='play' i]", "[class*='playButton' i]", "[class*='play-button' i]",
    "button:has-text('Play')", "button:has-text('Listen')", "button:has-text('Launch')",
    "a:has-text('Launch')", "button:has-text('View')", "button:has-text('Watch')",
]


class RegistrationNeeded(SystemExit):
    """The webcast has a registration form and no LOOKVEST_REG_* details are set."""


def log(msg: str) -> None:
    print(f"[lookvest] {msg}", file=sys.stderr, flush=True)


def identity() -> dict[str, str]:
    name = os.environ.get("LOOKVEST_REG_NAME", "").strip()
    ident = {
        "name": name,
        "first": name.split(" ")[0] if name else "",
        "last": name.split(" ")[-1] if name else "",
        "email": os.environ.get("LOOKVEST_REG_EMAIL", "").strip(),
        "company": os.environ.get("LOOKVEST_REG_COMPANY", "").strip(),
        "title": os.environ.get("LOOKVEST_REG_TITLE", "").strip(),
    }
    return ident


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:80] or "webcast"


def media_kind(url: str, content_type: str = "") -> str | None:
    m = MEDIA_EXT.search(urlparse(url).path + "?")
    if m:
        return m.group(1).lower()
    if "mpegurl" in content_type.lower():
        return "m3u8"
    if "dash+xml" in content_type.lower():
        return "mpd"
    if content_type.lower().startswith("audio/"):
        return "mp3"
    if content_type.lower().startswith("video/"):
        return "mp4"
    return None


def fill_registration(frame, ident: dict[str, str]) -> bool:
    """Fill and submit a registration form in this frame. Returns True if submitted."""
    fields = frame.eval_on_selector_all(
        "input:not([type=hidden]):not([type=submit]):not([type=button]), select, textarea",
        """els => els.map((e, i) => {
            const lab = e.labels && e.labels[0] ? e.labels[0].innerText : '';
            const r = e.getBoundingClientRect();
            return {i, tag: e.tagName, type: e.type || '', name: e.name || '', id: e.id || '',
                    ph: e.placeholder || '', label: lab, visible: r.width > 0 && r.height > 0};
        })""",
    )
    fields = [f for f in fields if f["visible"]]
    wanted = [f for f in fields if f["type"] in ("text", "email", "") and f["tag"] == "INPUT"]
    if not any(re.search(r"e-?mail", " ".join([f["name"], f["id"], f["ph"], f["label"]]), re.I) for f in wanted):
        return False  # not a registration form
    if not ident["email"] or not ident["name"]:
        raise RegistrationNeeded(
            "This webcast asks for registration. Set LOOKVEST_REG_NAME, LOOKVEST_REG_EMAIL, "
            "LOOKVEST_REG_COMPANY and LOOKVEST_REG_TITLE (your real details) and run again."
        )
    inputs = frame.locator("input:not([type=hidden]):not([type=submit]):not([type=button]), select, textarea")
    for f in fields:
        hay = " ".join([f["name"], f["id"], f["ph"], f["label"]])
        loc = inputs.nth(f["i"])
        if f["type"] == "checkbox":
            # Tick consent boxes; leave marketing opt-ins alone.
            if re.search(r"agree|terms|consent|accept|disclaimer", hay, re.I) and not re.search(r"market|newsletter|promot", hay, re.I):
                loc.check()
            continue
        if f["tag"] != "INPUT" or f["type"] not in ("text", "email", ""):
            continue
        for pattern, key in FIELD_RULES:
            if re.search(pattern, hay, re.I):
                if ident[key]:
                    loc.fill(ident[key])
                break
    for sel in ("button[type=submit]", "input[type=submit]", "button:has-text('Register')",
                "button:has-text('Submit')", "button:has-text('Continue')", "button:has-text('Enter')"):
        btn = frame.locator(sel).first
        if btn.count() and btn.is_visible():
            btn.click()
            log("registration form submitted")
            return True
    return False


def capture_stream(url: str, wait: int, headed: bool, debug_dir: Path | None, _depth: int = 0) -> dict:
    """Open the page, register if needed, and return the media URL the player loads."""
    from playwright.sync_api import sync_playwright

    ident = identity()
    found: dict[str, dict] = {}

    def on_response(resp):
        try:
            kind = media_kind(resp.url, resp.headers.get("content-type", ""))
        except Exception:
            return
        if kind and resp.url not in found and resp.status < 400:
            found[resp.url] = {"url": resp.url, "kind": kind, "referer": resp.request.headers.get("referer", "")}
            log(f"media request seen: {kind} {resp.url[:110]}")

    with sync_playwright() as pw:
        launch = {"headless": not headed, "args": ["--autoplay-policy=no-user-gesture-required"]}
        exe = os.environ.get("LOOKVEST_CHROMIUM")
        if exe:
            launch["executable_path"] = exe
        browser = pw.chromium.launch(**launch)
        ctx = browser.new_context(user_agent=(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/126.0 Safari/537.36"))
        ctx.on("response", on_response)
        page = ctx.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=60_000)
        except Exception as exc:  # slow players still load enough to continue
            log(f"page load warning: {exc}")
        page.wait_for_timeout(6_000)

        title = page.title()
        text = ""
        registered = False
        deadline = time.time() + wait
        while time.time() < deadline:
            for frame in page.frames:
                try:
                    body = frame.inner_text("body", timeout=2_000)
                except Exception:
                    continue
                if len(body) > len(text):
                    text = body
                if not registered:
                    try:
                        registered = fill_registration(frame, ident)
                    except RegistrationNeeded:
                        browser.close()
                        raise
                    except Exception as exc:
                        log(f"form warning: {exc}")
                    if registered:
                        page.wait_for_timeout(6_000)
                        break
            if any(v["kind"] in ("m3u8", "mpd", "mp3", "m4a", "aac") for v in found.values()):
                page.wait_for_timeout(3_000)  # let the master playlist and variants arrive
                break
            for frame in page.frames:  # nothing yet: press play
                for sel in PLAY_SELECTORS:
                    try:
                        loc = frame.locator(sel).first
                        if loc.count() and loc.is_visible():
                            loc.click(timeout=2_000)
                            break
                    except Exception:
                        continue
                try:
                    frame.evaluate("document.querySelectorAll('video,audio').forEach(m => { m.muted = true; m.play().catch(() => {}); })")
                except Exception:
                    pass
            page.wait_for_timeout(4_000)

        if debug_dir:
            debug_dir.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(debug_dir / "page.png"), full_page=True)
            (debug_dir / "page.txt").write_text(text)
        follow = None
        if not found and _depth == 0:
            # An investor-site event page: the audio sits behind its "Webcast" link.
            from ir_sites import EXTERNAL_WEBCAST
            for frame in page.frames:
                try:
                    hrefs = frame.eval_on_selector_all("a[href]", "els => els.map(e => typeof e.href === 'string' ? e.href : '')")
                except Exception:
                    continue
                follow = next((h for h in hrefs if EXTERNAL_WEBCAST.search(h)), None)
                if follow:
                    break
        cookies = ctx.cookies()
        final_url = page.url
        browser.close()
    if follow:
        log(f"following webcast link: {follow[:100]}")
        return capture_stream(follow, wait, headed, debug_dir, _depth=1)

    if not found:
        raise SystemExit(
            "No media stream was requested by the page. The replay may have expired, the player may "
            "need a click this script does not know, or registration failed. Run with --headed "
            "--debug to see the page."
        )
    best = max(found.values(), key=lambda v: (PRIORITY.get(v["kind"], 0), "master" in v["url"].lower()))
    host = urlparse(best["url"]).hostname or ""
    cookie_header = "; ".join(f"{c['name']}={c['value']}" for c in cookies if c["domain"].lstrip(".") in host)
    return {"media_url": best["url"], "kind": best["kind"], "referer": best["referer"] or final_url,
            "cookies": cookie_header, "page_title": title, "page_text": text[:4000],
            "registered": registered, "all_media": list(found)}


def download_audio(src: str, out: Path, referer: str = "", cookies: str = "") -> Path:
    """Pull the stream (or read a local file) into 16 kHz mono MP3."""
    if not shutil.which("ffmpeg"):
        raise SystemExit("ffmpeg is not installed. Install it (apt-get install ffmpeg / brew install ffmpeg).")
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-nostats"]
    if re.match(r"https?://", src):
        headers = "User-Agent: Mozilla/5.0\r\n"
        if referer:
            headers += f"Referer: {referer}\r\n"
        if cookies:
            headers += f"Cookie: {cookies}\r\n"
        cmd += ["-headers", headers]
    cmd += ["-i", src, "-vn", "-ac", "1", "-ar", "16000", "-b:a", "48k", str(out)]
    log("downloading audio with ffmpeg")
    subprocess.run(cmd, check=True)
    return out


def duration_seconds(path: Path) -> float:
    res = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True)
    try:
        return float(res.stdout.strip())
    except ValueError:
        return 0.0


def transcribe(audio: Path, model_name: str, prompt: str) -> list[dict]:
    from faster_whisper import WhisperModel

    log(f"transcribing with faster-whisper {model_name} (first run downloads the model)")
    model = WhisperModel(model_name, device="auto", compute_type="auto")
    # Decode with ffmpeg ourselves: avoids faster-whisper's dependency on a matching PyAV version.
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(audio), "-f", "s16le",
                          "-ac", "1", "-ar", "16000", "-"], capture_output=True, check=True).stdout
    samples = np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0
    segments, _info = model.transcribe(samples, language="en", vad_filter=True, beam_size=5,
                                       initial_prompt=prompt or None)
    out = []
    for seg in segments:
        out.append({"start": round(seg.start, 1), "end": round(seg.end, 1), "text": seg.text.strip()})
        if len(out) % 50 == 0:
            log(f"  {fmt_ts(seg.end)} transcribed")
    return out


def fmt_ts(sec: float) -> str:
    sec = int(sec)
    return f"{sec // 3600:d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def paragraphs(segments: list[dict], gap: float = 1.2, max_chars: int = 900) -> list[dict]:
    """Group segments into readable paragraphs, breaking on pauses."""
    paras: list[dict] = []
    for seg in segments:
        if paras and seg["start"] - paras[-1]["end"] < gap and len(paras[-1]["text"]) < max_chars:
            paras[-1]["text"] += " " + seg["text"]
            paras[-1]["end"] = seg["end"]
        else:
            paras.append(dict(seg))
    return paras


def process(source: str, out_dir: Path | str = "transcripts", ticker: str = "", company: str = "",
            model: str = "small.en", wait: int = 90, headed: bool = False, debug: bool = False,
            keep_audio: bool = False, audio_only: bool = False, base: str = "") -> dict:
    """Download and transcribe one webcast, episode or file. Returns text, segments and metadata."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    src = source
    is_url = bool(re.match(r"https?://", src))
    meta: dict = {"source": src, "ticker": ticker.upper(),
                  "retrieved_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}

    if not is_url:
        base = base or slugify(Path(src).stem)
        media, referer, cookies = src, "", ""
    elif media_kind(src):
        base = base or slugify(Path(urlparse(src).path).stem)
        media, referer, cookies = src, "", ""
    else:
        base = base or slugify(urlparse(src).path.strip("/").split("/")[-1])
        cap = capture_stream(src, wait, headed, out_dir / f"{base}-debug" if debug else None)
        media, referer, cookies = cap["media_url"], cap["referer"], cap["cookies"]
        meta.update({"page_title": cap["page_title"], "page_text": cap["page_text"], "registered": cap["registered"]})
    meta["media_url"] = media
    if ticker and not base.upper().startswith(ticker.upper() + "-"):
        base = f"{ticker.upper()}-{base}"

    audio = out_dir / f"{base}.mp3"
    download_audio(media, audio, referer, cookies)
    meta["duration"] = fmt_ts(duration_seconds(audio))
    meta["audio_path"] = str(audio)
    log(f"audio saved: {audio} ({meta['duration']})")
    if audio_only:
        return {"meta": meta, "segments": [], "text": "", "txt_path": None}

    prompt = ", ".join(x for x in [company, ticker, meta.get("page_title", "")] if x)
    segments = transcribe(audio, model, prompt)
    paras = paragraphs(segments)
    meta["model"] = model

    txt = out_dir / f"{base}.txt"
    head = ["LOOKVEST WEBCAST TRANSCRIPT", f"Source: {src}"]
    if meta.get("page_title"):
        head.append(f"Page title: {meta['page_title']}")
    first_lines = " | ".join(l.strip() for l in meta.get("page_text", "").splitlines() if l.strip())[:300]
    if first_lines:
        head.append(f"Page text: {first_lines}")
    head += [f"Duration: {meta['duration']}", f"Retrieved (UTC): {meta['retrieved_utc']}",
             f"Machine transcript (faster-whisper {model}). Speakers are not labelled and names and "
             f"figures can be misheard: check any number against the audio before relying on it.", ""]
    body = "\n".join(f"[{fmt_ts(p['start'])}] {p['text']}\n" for p in paras)
    txt.write_text("\n".join(head) + "\n" + body)
    (out_dir / f"{base}.json").write_text(json.dumps({"meta": meta, "segments": segments}, indent=1))
    if not keep_audio:
        audio.unlink(missing_ok=True)
    words = sum(len(p["text"].split()) for p in paras)
    meta["words"] = words
    log(f"transcript saved: {txt} ({words:,} words)")
    return {"meta": meta, "segments": segments, "text": body, "txt_path": str(txt)}


def main() -> None:
    ap = argparse.ArgumentParser(description="Lookvest webcast transcriber")
    ap.add_argument("source", help="webcast page URL, direct audio/stream URL, or local audio file")
    ap.add_argument("--out", default="transcripts", help="output folder (default: transcripts)")
    ap.add_argument("--ticker", default="", help="ticker, used in the file name and metadata")
    ap.add_argument("--company", default="", help="company and speaker names; improves spelling in the transcript")
    ap.add_argument("--model", default="small.en", help="faster-whisper model: tiny.en, base.en, small.en, medium.en, large-v3")
    ap.add_argument("--wait", type=int, default=90, help="seconds to wait for the player to load a stream")
    ap.add_argument("--headed", action="store_true", help="show the browser window")
    ap.add_argument("--debug", action="store_true", help="save a screenshot and the page text")
    ap.add_argument("--keep-audio", action="store_true", help="keep the downloaded MP3")
    ap.add_argument("--audio-only", action="store_true", help="download the audio and stop (no transcription)")
    a = ap.parse_args()
    res = process(a.source, a.out, a.ticker, a.company, a.model, a.wait, a.headed, a.debug, a.keep_audio, a.audio_only)
    if res["txt_path"]:
        print(res["txt_path"])


if __name__ == "__main__":
    main()
