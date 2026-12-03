#!/usr/bin/env python3
"""
whisper_video.py - random whisper -> African-accented voice (ElevenLabs) ->
animated 1080x1920 video with word-by-word highlight -> Facebook (reel or
normal post) + CTA comment.

Needs:  pip install requests pillow python-dotenv   and ffmpeg (./ffmpeg next to this script, or on PATH)

.env (next to this script):
  ELEVENLABS_API_KEY=sk_...
  ELEVENLABS_VOICE_IDS=voiceId1,voiceId2        # one is picked at random
  # optional
  ELEVENLABS_MODEL=eleven_multilingual_v2       # or eleven_v3
  FB_PAGE_NUM=14
  FB_POST_TO=random                             # random | reels | feed
  USE_LOCAL_SERVER=false

Voices:
  python whisper_video.py --find-voices                 # list + preview links
  python whisper_video.py --add-voice OWNER_ID:VOICE_ID # add to your account
Test:
  python whisper_video.py --no-social
"""

from __future__ import annotations

import argparse
import array
import base64
import json
import math
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unicodedata
from datetime import datetime
from pathlib import Path

import requests
from dotenv import load_dotenv
from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = Path(__file__).resolve().parent
load_dotenv(HERE / ".env")


def env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or "").strip() or default


# ============================================================
# SERVER
# ============================================================
USE_LOCAL_SERVER = env("USE_LOCAL_SERVER", "false").lower() in ("1", "true", "yes", "y", "on")

if USE_LOCAL_SERVER:
    SERVER_URL      = "http://localhost/safedeal/anonymous/web_app/server.php"
    VIDEOS_BASE_URL = "http://localhost/safedeal/anonymous/social_engine/videos"
else:
    SERVER_URL      = "https://roynek.com/anonymous/web_app/server.php"
    VIDEOS_BASE_URL = "https://roynek.com/anonymous/social_engine/videos"

VIDEOS_DIR = HERE / "videos"


def find_ffmpeg() -> str | None:
    """FFMPEG_PATH from .env, then ./ffmpeg (file or folder), then system PATH."""
    local = HERE / "ffmpeg"
    candidates = [Path(env("FFMPEG_PATH"))] if env("FFMPEG_PATH") else []
    candidates.append(local)
    if local.is_dir():
        candidates += sorted(local.rglob("ffmpeg"))
    for c in candidates:
        if c.is_file():
            if not os.access(c, os.X_OK):
                sys.exit(f"ffmpeg found but not executable. Run: chmod +x {c}")
            return str(c.resolve())
    return shutil.which("ffmpeg")


FFMPEG = find_ffmpeg()
# low defaults suit shared hosting; if still killed try ultrafast + 1 thread
FFMPEG_PRESET  = env("FFMPEG_PRESET", "veryfast")
FFMPEG_THREADS = env("FFMPEG_THREADS", "2")
LAST_DIR = HERE / "last_voice"   # saved speech, re-render with --reuse

# ============================================================
# BRAND
# ============================================================
BRAND_TITLE = "WHISPER"
BRAND_TAG   = "Anonymous Messages & Confessions"
BRAND_MARK  = "whisper.roynek.com"

# ============================================================
# VOICE
# ============================================================
ELEVEN_API   = "https://api.elevenlabs.io"
ELEVEN_KEY   = env("ELEVENLABS_API_KEY")
VOICE_IDS    = [v.strip() for v in env("ELEVENLABS_VOICE_IDS").split(",") if v.strip()]
ELEVEN_MODEL = env("ELEVENLABS_MODEL", "eleven_multilingual_v2")

# Lower stability = more emotion/variation (less robotic).
VOICE_SETTINGS = {
    "stability": 0.42,
    "similarity_boost": 0.80,
    "style": 0.20,
    "use_speaker_boost": True,
}

# Spoken before the message (not shown on the card). Empty list = none.
SPOKEN_INTROS = [
    "Someone whispered this...",
    "Listen to this one...",
    "Hmm. Somebody wrote...",
    "An anonymous message says...",
]
INTRO_CHANCE = 0.6

MAX_MESSAGE_CHARS = 900    # protects your ElevenLabs credits
PICK_ATTEMPTS     = 5

# Optional: put royalty-free tracks in ./music for a soft background bed
MUSIC_DIR    = HERE / "music"
MUSIC_VOLUME = 0.08

# ============================================================
# VIDEO
# ============================================================
W, H     = 1080, 1920
FPS      = 30
LEAD_IN  = 0.6     # seconds before the voice starts
TAIL     = 1.8     # seconds after the voice ends
BARS     = 41

REELS_MAX_SECONDS = 90

# ============================================================
# FACEBOOK
# ============================================================
POST_TO_FACEBOOK = True
FB_PAGE_NUM = int(env("FB_PAGE_NUM", "14"))
FB_POST_TO  = env("FB_POST_TO", "random").lower()   # random | reels | feed
REELS_CHANCE = 0.6
FB_LINK     = "https://roynek.com/anonymous/web_app/?auth=kensntems"

FB_POST_TEXT = (
    "A whisper from the void. Turn your sound on.\n\n"
    "Send your own anonymous message or confession -> {link}"
)
FB_CTA_TEXT = (
    "Got a secret, confession, or anonymous message of your own?\n"
    "Drop it here -> {link}"
)

FB_PRE_DELAY     = (20, 40)
FB_COMMENT_DELAY = (30, 60)   # videos need processing time
COMMENT_ATTEMPTS = 3

HASHTAGS_FILE        = HERE / "hashtags.txt"
HASHTAG_MIN          = 2
HASHTAG_MAX          = 5
EMPTY_CAPTION_CHANCE = 0.30

# ============================================================
# PALETTE
# ============================================================
BG_TOP    = (252, 250, 246)
BG_BOTTOM = (244, 240, 232)
INK       = (24, 22, 30)
INK_SOFT  = (60, 56, 72)
MUTED     = (130, 126, 140)
DIM       = (150, 146, 160)
FAINT     = (196, 192, 204)
ACCENT    = (124, 92, 255)
ACCENT_2  = (255, 106, 148)
ACCENT_3  = (255, 196, 120)


# ============================================================
# TEXT HELPERS
# ============================================================
def load_hashtags(path: Path) -> list[str]:
    if not path.is_file():
        return []
    seen, tags = set(), []
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = re.sub(r"\s+", "_", raw.strip().lstrip("#").strip())
        line = re.sub(r"[^\w]", "", line)
        if line and line.lower() not in seen:
            seen.add(line.lower())
            tags.append("#" + line)
    return tags


HASHTAGS = load_hashtags(HASHTAGS_FILE)


def ascii_safe(text: str) -> str:
    """Downstream FB server is ASCII-only."""
    if not text:
        return ""
    for k, v in {
        "\u2192": "->", "\u2190": "<-", "\u2018": "'", "\u2019": "'",
        "\u201C": '"', "\u201D": '"', "\u2013": "-", "\u2014": "-",
        "\u2026": "...", "\u00A0": " ",
    }.items():
        text = text.replace(k, v)
    return text.encode("ascii", "ignore").decode("ascii")


def clean_message(text: str) -> str:
    """Same text is shown and spoken: drop links, emojis, [audio tags]."""
    text = re.sub(r"https?://\S+|www\.\S+", "", text)
    text = re.sub(r"[\[\]<>]", "", text)
    text = "".join(c for c in text
                   if unicodedata.category(c) not in ("So", "Cs", "Co", "Cf"))
    text = text.replace("\ufe0f", "")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\s*\n\s*", "\n", text)
    return text.strip()


def build_caption(post_text: str, link: str) -> str:
    parts: list[str] = []
    if random.random() >= EMPTY_CAPTION_CHANCE:
        parts.append(post_text.format(link=link, brand=BRAND_TITLE).strip())
    if HASHTAGS:
        n = min(random.randint(HASHTAG_MIN, HASHTAG_MAX), len(HASHTAGS))
        parts.append(" ".join(random.sample(HASHTAGS, n)))
    return ascii_safe("\n\n".join(parts).strip())


# ============================================================
# MESSAGE API
# ============================================================
def api_random(server_url: str, author: str, exclude_id=None) -> dict:
    params = {"action": "random", "author": author}
    if exclude_id:
        params["exclude_id"] = exclude_id
    try:
        r = requests.get(server_url, params=params, timeout=15)
    except requests.RequestException as e:
        sys.exit(f"Network error contacting API: {e}")
    try:
        data = r.json()
    except ValueError:
        sys.exit(f"Non-JSON response ({r.status_code}): {r.text[:300]}")
    if r.status_code >= 500 or not data.get("ok"):
        sys.exit(f"API error ({r.status_code}): {data.get('error', 'unknown')}")
    return data


def pick_message(server_url: str, author: str, exclude_id=None) -> tuple[dict, str]:
    for _ in range(PICK_ATTEMPTS):
        msg = api_random(server_url, author, exclude_id).get("message")
        if not msg:
            sys.exit(f"No messages found for @{author}.")
        text = clean_message(msg.get("message") or "")
        if text and len(text) <= MAX_MESSAGE_CHARS:
            return msg, text
        exclude_id = msg.get("id")
    sys.exit(f"No usable message (1-{MAX_MESSAGE_CHARS} chars) after {PICK_ATTEMPTS} tries.")


# ============================================================
# ELEVENLABS
# ============================================================
def eleven_request(method: str, path: str, **kwargs) -> dict:
    if not ELEVEN_KEY:
        sys.exit("ELEVENLABS_API_KEY is missing from .env")
    try:
        r = requests.request(method, ELEVEN_API + path,
                             headers={"xi-api-key": ELEVEN_KEY}, timeout=180, **kwargs)
    except requests.RequestException as e:
        sys.exit(f"ElevenLabs network error: {e}")
    if r.status_code >= 400:
        hint = ""
        if r.status_code == 402:
            hint = "\n(Voice Library voices need a paid ElevenLabs plan to use via API.)"
        sys.exit(f"ElevenLabs error {r.status_code}: {r.text[:400]}{hint}")
    return r.json()


def synthesize(text: str, voice_id: str, out_mp3: Path) -> list[tuple[float, float]]:
    """Generate speech; return (start, end) seconds for every spoken word."""
    settings = {"stability": 0.5} if ELEVEN_MODEL == "eleven_v3" else VOICE_SETTINGS
    data = eleven_request(
        "POST", f"/v1/text-to-speech/{voice_id}/with-timestamps",
        params={"output_format": "mp3_44100_128"},
        json={"text": text, "model_id": ELEVEN_MODEL, "voice_settings": settings},
    )
    out_mp3.write_bytes(base64.b64decode(data["audio_base64"]))

    al = data.get("alignment") or {}
    words, start, end = [], None, 0.0
    for ch, s, e in zip(al.get("characters", []),
                        al.get("character_start_times_seconds", []),
                        al.get("character_end_times_seconds", [])):
        if ch.isspace():
            if start is not None:
                words.append((start, end))
                start = None
        else:
            start = s if start is None else start
            end = e
    if start is not None:
        words.append((start, end))
    return words


def find_voices() -> None:
    seen = set()
    for term in ("nigerian", "african", "ghanaian", "kenyan", "south african"):
        data = eleven_request("GET", "/v1/shared-voices",
                              params={"search": term, "page_size": 10, "language": "en"})
        for v in data.get("voices", []):
            if v.get("voice_id") in seen:
                continue
            seen.add(v.get("voice_id"))
            print(f"\n{v.get('name')}  [{v.get('gender')}, {v.get('age')}, {v.get('accent')}]")
            print(f"  listen : {v.get('preview_url')}")
            print(f"  add    : python whisper_video.py --add-voice "
                  f"{v.get('public_owner_id')}:{v.get('voice_id')}")
    print(f"\n{len(seen)} voices. Listen, add the ones you like, then put the IDs in .env")


def add_voice(spec: str) -> None:
    owner, _, vid = spec.partition(":")
    if not vid:
        sys.exit("Use --add-voice OWNER_ID:VOICE_ID")
    data = eleven_request("POST", f"/v1/voices/add/{owner}/{vid}",
                          json={"new_name": f"whisper-{vid[:6]}"})
    print(f"Added. Put this in ELEVENLABS_VOICE_IDS: {data.get('voice_id', vid)}")


# ============================================================
# AUDIO ANALYSIS
# ============================================================
def read_envelope(audio: Path) -> tuple[float, list[float]]:
    """Return (duration_seconds, loudness per video frame scaled 0..1)."""
    rate = 8000
    raw = subprocess.run(
        [FFMPEG, "-v", "error", "-i", str(audio), "-ac", "1", "-ar", str(rate),
         "-f", "s16le", "-"], capture_output=True, check=True).stdout
    pcm = array.array("h")
    pcm.frombytes(raw[: len(raw) // 2 * 2])
    if not pcm:
        sys.exit("Generated audio is empty.")
    step = rate // FPS
    env_ = []
    for i in range(0, len(pcm), step):
        chunk = pcm[i:i + step]
        env_.append(math.sqrt(sum(x * x for x in chunk) / len(chunk)))
    peak = max(env_) or 1.0
    return len(pcm) / rate, [(v / peak) ** 0.7 for v in env_]


# ============================================================
# DRAWING
# ============================================================
def resolve_font(explicit=None):
    candidates = [explicit,
                  HERE / "Inter-Regular.ttf", HERE / "inter.ttf", HERE / "Inter.ttf",
                  "/usr/share/fonts/truetype/inter/Inter-Regular.ttf",
                  "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                  "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
                  "/System/Library/Fonts/SFNS.ttf",
                  "C:/Windows/Fonts/segoeui.ttf", "C:/Windows/Fonts/arial.ttf"]
    for c in candidates:
        if c and Path(c).is_file():
            return str(c)
    sys.exit("No .ttf font found - put Inter-Regular.ttf next to this script.")


def font(path: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size=size)


def make_background() -> Image.Image:
    """Oversized so it can drift slowly behind the card."""
    bw, bh = W + 240, H + 240
    grad = Image.new("RGB", (1, bh))
    for y in range(bh):
        t = y / (bh - 1)
        grad.putpixel((0, y), tuple(int(BG_TOP[i] * (1 - t) + BG_BOTTOM[i] * t) for i in range(3)))
    base = grad.resize((bw, bh)).convert("RGBA")

    # blur at 1/4 size: much faster, looks identical
    sw, sh = bw // 4, bh // 4
    washes = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    d = ImageDraw.Draw(washes)
    d.ellipse([-sw * .35, -sh * .18, sw * .70, sh * .52], fill=ACCENT + (75,))
    d.ellipse([sw * .50, sh * .52, sw * 1.40, sh * 1.25], fill=ACCENT_2 + (65,))
    d.ellipse([sw * .05, sh * .70, sw * .80, sh * 1.08], fill=ACCENT_3 + (70,))
    washes = washes.filter(ImageFilter.GaussianBlur(radius=int(sw * .16)))
    base.alpha_composite(washes.resize((bw, bh), Image.BICUBIC))
    return base.convert("RGB")


def centered(d, y, text, f, fill):
    d.text((W // 2, y), text, font=f, fill=fill, anchor="ma")


def make_header(font_path: str) -> Image.Image:
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    ft, fs = font(font_path, 62), font(font_path, 28)
    title = " ".join(BRAND_TITLE)
    centered(d, 140, title, ft, INK)
    x = W // 2 - d.textlength(title, font=ft) // 2 - 40
    d.ellipse([x - 12, 162, x + 12, 186], fill=ACCENT)
    centered(d, 228, BRAND_TAG, fs, MUTED)
    centered(d, H - 110, BRAND_MARK, font(font_path, 32), DIM)
    return layer


CARD_X, CARD_Y, CARD_W, CARD_H, PAD = 90, 320, 900, 1370, 84
TEXT_H = 940   # space for the message inside the card


def make_card(author: str, font_path: str) -> Image.Image:
    m = 80   # room for the shadow
    layer = Image.new("RGBA", (CARD_W + m * 2, CARD_H + m * 2), (0, 0, 0, 0))
    ImageDraw.Draw(layer).rounded_rectangle(
        [m, m + 18, m + CARD_W, m + CARD_H + 18], radius=48, fill=(40, 30, 60, 55))
    layer = layer.filter(ImageFilter.GaussianBlur(radius=30))
    d = ImageDraw.Draw(layer)
    d.rounded_rectangle([m, m, m + CARD_W, m + CARD_H], radius=48,
                        fill=(255, 255, 255, 250), outline=(228, 224, 236, 255), width=2)
    d.text((m + PAD - 12, m + 30), "\u201C", font=font(font_path, 150), fill=(200, 186, 255, 255))
    fy = m + CARD_H - 90
    d.ellipse([m + PAD, fy + 11, m + PAD + 12, fy + 23], fill=ACCENT)
    d.text((m + PAD + 28, fy), f"to @{author}  \u00b7  sent anonymously",
           font=font(font_path, 30), fill=INK_SOFT)
    return layer


def layout_words(text: str, font_path: str):
    """
    Fit the message and return (pages, font). Each page is a list of
    (word_index, string, x, y) relative to the card. Long text gets pages.
    """
    max_w = CARD_W - PAD * 2

    def flow(size):
        f = font(font_path, size)
        space = f.getlength(" ")
        lines, idx = [], 0
        for para in text.split("\n"):
            line, width = [], 0.0
            for word in para.split():
                pieces, rest = [], word
                while f.getlength(rest) > max_w and len(rest) > 1:
                    cut = len(rest) - 1
                    while cut > 1 and f.getlength(rest[:cut]) > max_w:
                        cut -= 1
                    pieces.append(rest[:cut])
                    rest = rest[cut:]
                pieces.append(rest)
                for piece in pieces:
                    pw = f.getlength(piece)
                    if line and width + space + pw > max_w:
                        lines.append((line, width))
                        line, width = [], 0.0
                    if line:
                        width += space
                    line.append((idx, piece, width, pw))
                    width += pw
                idx += 1
            if line:
                lines.append((line, width))
        return f, lines

    for size in (84, 76, 68, 60, 54, 48):
        f, lines = flow(size)
        line_h = int(size * 1.45)
        if len(lines) * line_h <= TEXT_H:
            break
    per_page = TEXT_H // line_h

    pages = []
    for p in range(0, len(lines), per_page):
        chunk = lines[p:p + per_page]
        top = 190 + (TEXT_H - len(chunk) * line_h) // 2
        page = []
        for row, (line, width) in enumerate(chunk):
            left = (CARD_W - width) / 2
            for idx, s, x, _ in line:
                page.append((idx, s, int(left + x), top + row * line_h))
        pages.append(page)
    return pages, f


# ============================================================
# VIDEO RENDER
# ============================================================
def render_video(text, author, audio: Path, word_times, intro_words: int,
                 out_path: Path, font_path: str) -> float:
    voice_len, envelope = read_envelope(audio)
    total = max(4.0, LEAD_IN + voice_len + TAIL)

    n_words = len(text.split())
    if len(word_times) >= intro_words + n_words:
        times = word_times[-n_words:]
    else:   # no alignment: spread words evenly
        step = voice_len / n_words
        times = [(i * step, (i + 1) * step) for i in range(n_words)]

    background = make_background()
    header = make_header(font_path)
    card = make_card(author, font_path)
    pages, fmain = layout_words(text, font_path)
    page_starts = [times[p[0][0]][0] for p in pages]

    music = []
    if MUSIC_DIR.is_dir():
        music = [p for p in MUSIC_DIR.iterdir() if p.suffix.lower() in (".mp3", ".wav", ".m4a")]

    cmd = [FFMPEG, "-y", "-v", "error", "-filter_threads", "1", "-filter_complex_threads", "1",
           "-threads", "1",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
           "-threads", "1", "-i", str(audio)]
    delay = int(LEAD_IN * 1000)
    voice = f"[1:a]aresample=48000,loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000,adelay={delay}:all=1,apad[v]"
    if music:
        cmd += ["-stream_loop", "-1", "-i", str(random.choice(music))]
        graph = (voice + f";[2:a]aresample=48000,volume={MUSIC_VOLUME},"
                 f"afade=t=out:st={total - 1.5:.2f}:d=1.5[m];"
                 "[v][m]amix=inputs=2:duration=first:normalize=0[a]")
    else:
        graph = voice.replace("[v]", "[a]")
    cmd += ["-filter_complex", graph, "-map", "0:v", "-map", "[a]",
            "-c:v", "libx264", "-preset", FFMPEG_PRESET, "-crf", "21", "-pix_fmt", "yuv420p",
            "-threads", FFMPEG_THREADS,
            "-g", str(FPS * 2), "-flags", "+cgop",
            "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
            "-t", f"{total:.3f}", "-movflags", "+faststart", str(out_path)]

    errlog = tempfile.TemporaryFile()
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=errlog)
    levels = [0.0] * BARS
    n_frames = int(total * FPS)
    n_done = 0
    try:
        for n in range(n_frames):
            t = n / FPS
            at = t - LEAD_IN                      # position in the voice track

            dx = int(120 + 110 * math.sin(t * 0.35))
            dy = int(120 + 110 * math.cos(t * 0.27))
            frame = background.crop((dx, dy, dx + W, dy + H))
            frame.paste(header, (0, 0), header)

            ease = 1 - (1 - min(1.0, t / 0.8)) ** 3          # card slides in
            lift = int((1 - ease) * 140 + math.sin(t * 1.3) * 7)

            sheet = card.copy()
            d = ImageDraw.Draw(sheet)
            m = 80

            page_i = 0
            for i, start in enumerate(page_starts):
                if at >= start - 0.15:
                    page_i = i
            for idx, s, x, y in pages[page_i]:
                start, end = times[idx]
                x, y = x + m, y + m
                if at < start:
                    d.text((x, y), s, font=fmain, fill=FAINT)
                elif at < end + 0.08:
                    box = d.textbbox((x, y), s, font=fmain)
                    d.rounded_rectangle([box[0] - 10, box[1] - 10, box[2] + 10, box[3] + 10],
                                        radius=16, fill=ACCENT)
                    d.text((x, y), s, font=fmain, fill=(255, 255, 255))
                else:
                    d.text((x, y), s, font=fmain, fill=INK)

            # voice-reactive waveform
            i_env = int(at * FPS)
            amp = envelope[i_env] if 0 <= i_env < len(envelope) else 0.0
            base_x, mid_y = m + (CARD_W - BARS * 16) // 2, m + CARD_H - 170
            for b in range(BARS):
                shape = math.sin(math.pi * (b + 1) / (BARS + 1))
                wobble = 0.55 + 0.45 * math.sin(t * 9 + b * 1.7)
                levels[b] += (amp * shape * wobble - levels[b]) * 0.45
                hh = 4 + int(levels[b] * 46)
                mix = b / (BARS - 1)
                colour = tuple(int(ACCENT[k] * (1 - mix) + ACCENT_2[k] * mix) for k in range(3))
                x = base_x + b * 16
                d.rounded_rectangle([x, mid_y - hh, x + 8, mid_y + hh], radius=4, fill=colour)

            frame.paste(sheet, (CARD_X - m, CARD_Y - m + lift), sheet)

            fd = ImageDraw.Draw(frame)
            fd.rectangle([0, H - 12, int(W * (n + 1) / n_frames), H], fill=ACCENT)
            proc.stdin.write(frame.tobytes())
            n_done += 1
    except BrokenPipeError:
        pass
    finally:
        try:
            proc.stdin.close()
        except BrokenPipeError:
            pass

    code = proc.wait()
    if code != 0:
        out_path.unlink(missing_ok=True)
        errlog.seek(0)
        detail = errlog.read().decode(errors="replace").strip()[-2000:]
        if code < 0:
            reason = f"killed by signal {signal.Signals(-code).name}"
        else:
            reason = f"exit code {code}"
        sys.exit(f"ffmpeg failed ({reason}) after {n_done} of {n_frames} frames.\n"
                 f"{detail or '(ffmpeg printed nothing)'}\n"
                 "Retry without using credits: python whisper_video.py --reuse --no-social")
    return total


# ============================================================
# FACEBOOK
# ============================================================
SOCIAL_API = "https://roynek.com/alltrenders/codes/python_API/social-media/facebook"


def choose_post_to(duration: float) -> str:
    """'reels' or '' (normal video post). Too long for reels -> ''."""
    if duration > REELS_MAX_SECONDS or FB_POST_TO == "feed":
        return ""
    if FB_POST_TO == "reels":
        return "reels"
    return "reels" if random.random() < REELS_CHANCE else ""


def extract_post_id(response_text):
    if not response_text:
        return None
    try:
        data = json.loads(response_text)
    except (ValueError, TypeError):
        m = re.search(r'"(?:post_id|video_id)"\s*:\s*"(\d+(?:_\d+)?)"', str(response_text))
        return m.group(1) if m else None
    if not isinstance(data, dict):
        return None
    summary = data.get("summarised_fb_json")
    nests = [summary, (summary or {}).get("publish_response") if isinstance(summary, dict) else None,
             data, data.get("data")]
    for key in ("post_id", "postId", "video_id", "id"):
        for node in nests:
            if isinstance(node, dict) and isinstance(node.get(key), str) and node[key]:
                return node[key]
    return None


def url_is_public(url: str) -> bool:
    try:
        r = requests.head(url, timeout=30, allow_redirects=True)
        return r.status_code == 200
    except requests.RequestException:
        return False


def post_video_to_facebook(video: Path, duration: float) -> bool:
    url = f"{VIDEOS_BASE_URL.rstrip('/')}/{video.name}"
    if not url_is_public(url):
        print(f"[facebook] X video URL is not reachable: {url}\n"
              f"           Make sure {VIDEOS_DIR} is what that URL serves.")
        return False

    pre = random.randint(*FB_PRE_DELAY)
    print(f"[facebook] Sleeping {pre}s before posting...")
    time.sleep(pre)

    post_to = choose_post_to(duration)
    payload = {
        "link_2_post": "",
        "message": build_caption(FB_POST_TEXT, FB_LINK),
        "media": url,
        "pages_ordered_ids": str(FB_PAGE_NUM),
        "comm_id": None,
        "post_to": post_to,
    }
    print(json.dumps(payload))
    try:
        r = requests.post(SOCIAL_API, json=payload, timeout=3000)
    except requests.RequestException as e:
        print("[facebook] Post error:", e)
        return False
    print(f"[facebook] {r.status_code}: {r.text[:400]}")
    post_id = extract_post_id(r.text) if r.status_code < 400 else None
    if not post_id:
        print("[facebook] No post id returned - skipping comment.")
        return False
    print(f"[facebook] OK posted as {post_to or 'feed video'} -> {post_id}")

    comment = {"post_id": post_id,
               "message": ascii_safe(FB_CTA_TEXT.format(link=FB_LINK)),
               "pages_ordered_ids": str(FB_PAGE_NUM)}
    for attempt in range(1, COMMENT_ATTEMPTS + 1):
        wait = random.randint(*FB_COMMENT_DELAY)
        print(f"[facebook] Sleeping {wait}s before CTA comment (try {attempt})...")
        time.sleep(wait)
        try:
            c = requests.post(f"{SOCIAL_API}/comment", json=comment, timeout=3000)
        except requests.RequestException as e:
            # not retried: the comment may already have gone through
            print("[facebook] Comment error:", e)
            break
        print(f"[facebook] Comment {c.status_code}: {c.text[:300]}")
        if c.status_code == 200:
            break
    return True


# ============================================================
# MAIN
# ============================================================
def clear_old(outdir: Path) -> None:
    for p in outdir.glob("whisper-*.mp4"):
        try:
            p.unlink()
        except OSError as e:
            print(f"  ! could not remove {p}: {e}", file=sys.stderr)


def main() -> int:
    ap = argparse.ArgumentParser(description="Turn a random whisper into a voiced video.")
    ap.add_argument("--author", default=env("AUTHOR", "markup"))
    ap.add_argument("--server", default=SERVER_URL)
    ap.add_argument("--outdir", default=str(VIDEOS_DIR))
    ap.add_argument("--font", default=None)
    ap.add_argument("--exclude-id", type=int, default=None)
    ap.add_argument("--keep", action="store_true", help="keep older videos")
    ap.add_argument("--no-social", action="store_true")
    ap.add_argument("--reuse", action="store_true", help="re-render the last saved speech")
    ap.add_argument("--find-voices", action="store_true")
    ap.add_argument("--add-voice", metavar="OWNER_ID:VOICE_ID")
    args = ap.parse_args()

    if args.find_voices:
        find_voices()
        return 0
    if args.add_voice:
        add_voice(args.add_voice)
        return 0

    if not FFMPEG:
        sys.exit(f"ffmpeg not found in {HERE} or on PATH.")
    check = subprocess.run([FFMPEG, "-hide_banner", "-encoders"], capture_output=True, text=True)
    if check.returncode != 0 or "libx264" not in check.stdout:
        sys.exit(f"{FFMPEG} cannot run or has no libx264 encoder. {check.stderr[:300]}")
    print(f"-> ffmpeg   : {FFMPEG}")
    font_path = resolve_font(args.font)
    audio, meta_file = LAST_DIR / "voice.mp3", LAST_DIR / "meta.json"

    if args.reuse:
        if not (audio.is_file() and meta_file.is_file()):
            sys.exit("Nothing saved yet - run once without --reuse.")
        job = json.loads(meta_file.read_text(encoding="utf-8"))
        print(f"-> reusing speech for whisper #{job['id']} (no credits used)")
    else:
        if not VOICE_IDS:
            sys.exit("ELEVENLABS_VOICE_IDS is empty. Run --find-voices first.")
        msg, text = pick_message(args.server, args.author, args.exclude_id)
        print(f"OK picked whisper #{msg['id']}  \"{text[:60]}\"")
        intro = random.choice(SPOKEN_INTROS) if SPOKEN_INTROS and random.random() < INTRO_CHANCE else ""
        spoken = f"{intro}\n\n{text}" if intro else text
        voice_id = random.choice(VOICE_IDS)
        print(f"Generating speech (voice {voice_id}, {ELEVEN_MODEL})...")
        LAST_DIR.mkdir(exist_ok=True)
        meta_file.unlink(missing_ok=True)
        word_times = synthesize(spoken, voice_id, audio)
        job = {"id": int(msg["id"]), "author": args.author, "text": text,
               "intro_words": len(intro.split()), "word_times": word_times}
        meta_file.write_text(json.dumps(job), encoding="utf-8")

    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    video = outdir / f"whisper-{job['id']}-{datetime.now():%Y%m%d-%H%M%S}.mp4"
    if not args.keep:
        clear_old(outdir)
    print("Rendering video...")
    duration = render_video(job["text"], job["author"], audio, job["word_times"],
                            job["intro_words"], video, font_path)
    video.chmod(0o644)
    print(f"OK video: {video}  ({duration:.1f}s)")

    if POST_TO_FACEBOOK and not args.no_social:
        if USE_LOCAL_SERVER:
            print("[facebook] Skipped: Facebook cannot fetch a localhost URL.")
        elif not post_video_to_facebook(video, duration):
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())