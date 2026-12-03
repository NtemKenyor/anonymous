#!/usr/bin/env python3
"""
whisper_card.py — pull a random message from the API and render it as a
single shareable story card (1080x1920 by default), then optionally publish
that card to Facebook as one post + auto-CTA comment.


One message -> one card -> one post -> one comment. Long messages are
auto-shrunk in font size so they always fit on a single card.

Captions are randomized:
  - ~EMPTY_CAPTION_CHANCE of posts have no message body at all
  - 2-5 hashtags are drawn from hashtags.txt (next to this script)
  - If hashtags.txt is absent, hashtags are skipped
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont

# ============================================================
# EDIT ME — server mode
# ============================================================
def env_bool(name: str, default: bool = False) -> bool:
    v = os.environ.get(name)
    if v is None or v.strip() == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "y", "on")

USE_LOCAL_SERVER = env_bool("USE_LOCAL_SERVER", False)

LOCAL_SERVER_URL  = "http://localhost/safedeal/anonymous/web_app/server.php"
REMOTE_SERVER_URL = "https://roynek.com/anonymous/web_app/server.php"

LOCAL_CARDS_BASE_URL  = "http://localhost/safedeal/anonymous/social_engine/cards"
REMOTE_CARDS_BASE_URL = "https://roynek.com/anonymous/social_engine/cards"

SERVER_URL     = LOCAL_SERVER_URL       if USE_LOCAL_SERVER else REMOTE_SERVER_URL
CARDS_BASE_URL = LOCAL_CARDS_BASE_URL   if USE_LOCAL_SERVER else REMOTE_CARDS_BASE_URL

# ============================================================
# EDIT ME — brand identity
# ============================================================
BRAND_TITLE = "WHISPER"
BRAND_TAG   = "Anonymous Messages & Confessions"
BRAND_MARK  = "whisper.roynek.com"

# ============================================================
# EDIT ME — Facebook posting
# ============================================================
POST_TO_FACEBOOK = True
FB_PAGE_NUM      = 14
FB_POST_TO       = None
FB_LINK          = "https://roynek.com/anonymous/web_app/?auth=kensntems"

FB_POST_TEXT = (
    "A whisper from the void.\n\n"
    "Send your own anonymous message or confession -> {link}"
)

FB_CTA_TEXT = (
    "Got a secret, confession, or anonymous message of your own?\n"
    "Drop it here -> {link}"
)

# Timing (seconds)
FB_PRE_DELAY_MIN = 20
FB_PRE_DELAY_MAX = 40
FB_DELAY_MIN     = 6
FB_DELAY_MAX     = 12

# ============================================================
# EDIT ME — caption randomness
# ============================================================
HASHTAGS_FILE        = Path(__file__).with_name("hashtags.txt")
HASHTAG_MIN          = 2
HASHTAG_MAX          = 5
EMPTY_CAPTION_CHANCE = 0.30   # 0.0 = always include caption, 1.0 = never

# ============================================================
# TEXT FITTING
# ============================================================
FONT_SHRINK_STEPS = [
    1.00, 0.94, 0.88, 0.82, 0.76, 0.70, 0.64, 0.58, 0.52, 0.46, 0.42,
]
MIN_FONT_PX = 30

# ============================================================
# PALETTE (white / cream editorial)
# ============================================================
BG_TOP      = (252, 250, 246)
BG_BOTTOM   = (244, 240, 232)
CARD_BG     = (255, 255, 255, 245)
CARD_EDGE   = (0, 0, 0, 14)
INK         = (24, 22, 30)
INK_SOFT    = (60, 56, 72)
MUTED       = (130, 126, 140)
DIM         = (170, 166, 178)

ACCENT      = (124, 92, 255)
ACCENT_2    = (255, 106, 148)
ACCENT_3    = (255, 196, 120)

# ============================================================
# SIZES
# ============================================================
STYLES = {
    "story":  (1080, 1920, 100, 78, 104),
    "square": (1080, 1080,  96, 64,  84),
    "wide":   (1600,  900, 100, 58,  76),
}
STYLE_ALIAS = {
    "story": "story", "reel": "story", "reels": "story",
    "igstory": "story", "tiktok": "story",
    "square": "square", "ig": "square",
    "wide": "wide", "tw": "wide", "twitter": "wide",
}
DEFAULT_STYLE = "story"

# ============================================================
# HASHTAG LOADING
# ============================================================
def load_hashtags(path: Path) -> list[str]:
    """
    Read hashtags from a text file, one per line.
    Accepts lines with or without leading '#', skips blanks and comments.
    Returns a list of normalized strings WITH a leading '#'.
    """
    if not path.is_file():
        return []
    seen = set()
    tags = []
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line:
            continue
        line = line.lstrip("#").strip()
        if not line:
            continue
        line = re.sub(r"\s+", "_", line)
        line = re.sub(r"[^\w]", "", line)
        if not line:
            continue
        tag = "#" + line
        if tag.lower() not in seen:
            seen.add(tag.lower())
            tags.append(tag)
    return tags

HASHTAGS = load_hashtags(HASHTAGS_FILE)

# ============================================================
# SANITIZE — downstream FB server is ASCII-only
# ============================================================
def ascii_safe(text: str) -> str:
    if not text:
        return ""
    replacements = {
        "\u2192": "->", "\u2190": "<-",
        "\u2018": "'", "\u2019": "'",
        "\u201C": '"', "\u201D": '"',
        "\u2013": "-", "\u2014": "-",
        "\u2026": "...", "\u00A0": " ",
    }
    for k, v in replacements.items():
        text = text.replace(k, v)
    return text.encode("ascii", "ignore").decode("ascii")

# ============================================================
# API
# ============================================================
def api_random(server_url: str, author: str, exclude_id: int | None = None) -> dict:
    params = {"action": "random", "author": author}
    if exclude_id:
        params["exclude_id"] = exclude_id
    try:
        r = requests.get(server_url, params=params, timeout=15)
    except requests.RequestException as e:
        sys.exit(f"Network error contacting API: {e}")
    if r.status_code >= 500:
        sys.exit(f"Server error {r.status_code}: {r.text[:300]}")
    try:
        data = r.json()
    except ValueError:
        sys.exit(f"Non-JSON response ({r.status_code}): {r.text[:300]}")
    if not data.get("ok"):
        sys.exit(f"API error: {data.get('error', 'unknown')}")
    return data

# ============================================================
# FONTS
# ============================================================
def resolve_font(explicit: str | None) -> str | None:
    if explicit and Path(explicit).is_file():
        return explicit
    here = Path(__file__).resolve().parent
    for name in ("Inter-Regular.ttf", "inter.ttf", "Inter.ttf"):
        p = here / name
        if p.is_file():
            return str(p)
    for c in [
        "/usr/share/fonts/truetype/inter/Inter-Regular.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
        "/System/Library/Fonts/SFNS.ttf",
        "/System/Library/Fonts/Supplemental/Avenir Next.ttc",
        "C:/Windows/Fonts/segoeui.ttf",
        "C:/Windows/Fonts/arial.ttf",
    ]:
        if Path(c).is_file():
            return c
    return None


def load_font(path: str | None, size: int) -> ImageFont.FreeTypeFont:
    if path:
        try:
            return ImageFont.truetype(path, size=size)
        except OSError:
            pass
    return ImageFont.load_default()


def measure(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont):
    return draw.textbbox((0, 0), text, font=font)

# ============================================================
# BACKGROUND
# ============================================================
def paper_background(w: int, h: int) -> Image.Image:
    base = Image.new("RGB", (w, h), BG_TOP)
    px = base.load()
    for y in range(h):
        t = y / max(1, h - 1)
        c = tuple(int(BG_TOP[i] * (1 - t) + BG_BOTTOM[i] * t) for i in range(3))
        for x in range(w):
            px[x, y] = c

    washes = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    wd = ImageDraw.Draw(washes)
    wd.ellipse(
        [int(-w * 0.35), int(-h * 0.20), int(w * 0.65), int(h * 0.55)],
        fill=ACCENT + (34,),
    )
    wd.ellipse(
        [int(w * 0.55), int(h * 0.55), int(w * 1.40), int(h * 1.30)],
        fill=ACCENT_2 + (28,),
    )
    wd.ellipse(
        [int(w * 0.20), int(h * 0.70), int(w * 0.85), int(h * 1.05)],
        fill=ACCENT_3 + (22,),
    )
    washes = washes.filter(ImageFilter.GaussianBlur(radius=int(min(w, h) * 0.22)))
    return Image.alpha_composite(base.convert("RGBA"), washes)

# ============================================================
# TEXT LAYOUT
# ============================================================
def wrap_text(text: str, font: ImageFont.FreeTypeFont, max_width: int) -> list[str]:
    dummy = Image.new("RGB", (10, 10))
    d = ImageDraw.Draw(dummy)

    def w_of(s: str) -> int:
        return d.textbbox((0, 0), s, font=font)[2]

    lines: list[str] = []
    for paragraph in text.split("\n"):
        if not paragraph.strip():
            lines.append("")
            continue
        words = paragraph.split(" ")
        current = ""
        for word in words:
            candidate = (current + " " + word).strip() if current else word
            if w_of(candidate) <= max_width:
                current = candidate
            else:
                if current:
                    lines.append(current)
                while w_of(word) > max_width and len(word) > 1:
                    lo, hi = 1, len(word)
                    best = 1
                    while lo <= hi:
                        mid = (lo + hi) // 2
                        if w_of(word[:mid]) <= max_width:
                            best = mid
                            lo = mid + 1
                        else:
                            hi = mid - 1
                    lines.append(word[:best])
                    word = word[best:]
                current = word
        if current:
            lines.append(current)
    return lines


def fit_text_to_card(
    text: str,
    font_path: str | None,
    base_font_px: int,
    max_width: int,
    max_height: int,
) -> tuple[list[str], int, bool]:
    for factor in FONT_SHRINK_STEPS:
        size = max(MIN_FONT_PX, int(base_font_px * factor))
        f = load_font(font_path, size)
        lines = wrap_text(text, f, max_width)
        line_h = int(size * 1.4)
        total_h = line_h * len(lines)
        if total_h <= max_height:
            return lines, size, False

    size = MIN_FONT_PX
    f = load_font(font_path, size)
    lines = wrap_text(text, f, max_width)
    line_h = int(size * 1.4)
    max_lines = max(1, max_height // line_h)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        last = lines[-1].rstrip()
        while last and ImageDraw.Draw(Image.new("RGB", (1, 1))).textbbox(
            (0, 0), last + "...", font=f
        )[2] > max_width:
            last = last[:-1]
        lines[-1] = last + "..."
    return lines, size, True

# ============================================================
# CARD SURFACE
# ============================================================
def rounded_card(size: tuple[int, int], radius: int = 48) -> Image.Image:
    w, h = size
    card = Image.new("RGBA", (w, h), CARD_BG)
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, w, h], radius=radius, fill=255)
    card.putalpha(mask)
    return card


def drop_shadow(size: tuple[int, int], radius: int, blur: int,
                alpha: int = 40) -> Image.Image:
    w, h = size
    layer = Image.new("RGBA", (w + blur * 4, h + blur * 4), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    d.rounded_rectangle(
        [blur * 2, blur * 2, blur * 2 + w, blur * 2 + h],
        radius=radius, fill=(40, 30, 60, alpha),
    )
    return layer.filter(ImageFilter.GaussianBlur(radius=blur))

# ============================================================
# BRAND HEADER
# ============================================================
def draw_brand_header(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    cx: int,
    top_y: int,
    font_title: ImageFont.FreeTypeFont,
    font_tag: ImageFont.FreeTypeFont,
) -> int:
    title = BRAND_TITLE
    tag   = BRAND_TAG

    tb = measure(draw, title, font_title)
    _, th = tb[2] - tb[0], tb[3] - tb[1]

    dot_r   = int(font_title.size * 0.20)
    dot_gap = int(font_title.size * 0.40)

    letter_gap = max(3, font_title.size // 18)
    chars = list(title)
    widths = []
    for ch in chars:
        cb = measure(draw, ch, font_title)
        widths.append(cb[2] - cb[0])
    spaced_w = sum(widths) + letter_gap * (len(chars) - 1)

    total_w = dot_r * 2 + dot_gap + spaced_w
    start_x = cx - total_w // 2

    glow_r = dot_r * 5
    glow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse([start_x + dot_r - glow_r, top_y + th // 2 + dot_r - glow_r,
                start_x + dot_r + glow_r, top_y + th // 2 + dot_r + glow_r],
               fill=ACCENT + (90,))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=glow_r // 2))
    img.alpha_composite(glow)

    draw = ImageDraw.Draw(img, "RGBA")

    dot_cy = top_y + th // 2 + dot_r
    draw.ellipse([start_x, dot_cy - dot_r, start_x + dot_r * 2, dot_cy + dot_r],
                 fill=ACCENT)

    x = start_x + dot_r * 2 + dot_gap
    for ch, cw in zip(chars, widths):
        cb = measure(draw, ch, font_title)
        draw.text((x - cb[0], top_y), ch, font=font_title, fill=INK)
        x += cw + letter_gap

    title_bottom = top_y + th

    tag_b = measure(draw, tag, font_tag)
    tag_w = tag_b[2] - tag_b[0]
    tag_y = title_bottom + int(font_title.size * 0.32)
    draw.text((cx - tag_w // 2 - tag_b[0], tag_y), tag, font=font_tag, fill=MUTED)

    return tag_y + (tag_b[3] - tag_b[1])

# ============================================================
# CARD RENDER — single card, no pagination
# ============================================================
def render_card(
    message: str,
    author: str,
    style_key: str,
    font_path: str | None,
) -> Image.Image:
    W, H, margin, font_px, pad = STYLES[style_key]

    font_title  = load_font(font_path, int(font_px * 0.72))
    font_tag    = load_font(font_path, int(font_px * 0.34))
    font_footer = load_font(font_path, int(font_px * 0.34))
    font_page   = load_font(font_path, int(font_px * 0.30))

    img = paper_background(W, H)
    draw = ImageDraw.Draw(img, "RGBA")

    header_bottom = draw_brand_header(
        img, draw,
        cx=W // 2,
        top_y=int(H * 0.075),
        font_title=font_title,
        font_tag=font_tag,
    )
    draw = ImageDraw.Draw(img, "RGBA")

    card_top    = header_bottom + int(H * 0.045)
    card_bottom = H - int(H * 0.095)
    card_left   = margin
    card_right  = W - margin
    card_w      = card_right - card_left
    card_h      = card_bottom - card_top
    radius      = int(min(card_w, card_h) * 0.045)

    shadow = drop_shadow((card_w, card_h), radius=radius, blur=30, alpha=44)
    img.alpha_composite(shadow, (card_left - 60, card_top - 20))
    draw = ImageDraw.Draw(img, "RGBA")

    card = rounded_card((card_w, card_h), radius=radius)
    img.paste(card, (card_left, card_top), card)
    draw = ImageDraw.Draw(img, "RGBA")

    draw.rounded_rectangle(
        [card_left, card_top, card_right - 1, card_bottom - 1],
        radius=radius, outline=CARD_EDGE, width=2,
    )

    inner_w = card_w - pad * 2
    inner_h = card_h - pad * 2
    footer_h = int(font_px * 1.6)
    body_max_h = inner_h - footer_h

    lines, chosen_size, truncated = fit_text_to_card(
        message,
        font_path,
        base_font_px=font_px,
        max_width=inner_w,
        max_height=body_max_h,
    )
    font_main = load_font(font_path, chosen_size)
    line_h = int(chosen_size * 1.4)

    if truncated:
        print(f"  ! message truncated to fit a single card at {chosen_size}px")

    try:
        font_quote = load_font(font_path, int(chosen_size * 2.0))
        draw.text(
            (card_left + pad - int(chosen_size * 0.30),
             card_top + pad - int(chosen_size * 0.75)),
            "\u201C", font=font_quote, fill=(124, 92, 255, 60),
        )
    except Exception:
        pass

    text_h = line_h * len(lines)
    start_y = card_top + pad + max(0, (body_max_h - text_h) // 2)

    y = start_y
    for line in lines:
        if line == "":
            y += int(line_h * 0.6)
            continue
        lb = measure(draw, line, font_main)
        lw = lb[2] - lb[0]
        draw.text(
            (card_left + pad + (inner_w - lw) // 2 - lb[0], y),
            line, font=font_main, fill=INK,
        )
        y += line_h

    footer_y = card_bottom - pad - footer_h + int(font_px * 0.2)
    attr = f"to @{author}  ·  sent anonymously"
    attr_b = measure(draw, attr, font_footer)
    dot_r_small = int(font_footer.size * 0.14)
    fx = card_left + pad
    fcy = footer_y + (attr_b[3] - attr_b[1]) // 2 + dot_r_small // 2
    draw.ellipse(
        [fx, fcy - dot_r_small, fx + dot_r_small * 2, fcy + dot_r_small],
        fill=ACCENT,
    )
    draw.text(
        (fx + dot_r_small * 2 + int(font_footer.size * 0.45), footer_y),
        attr, font=font_footer, fill=INK_SOFT,
    )

    bb = measure(draw, BRAND_MARK, font_page)
    draw.text(
        (W // 2 - (bb[2] - bb[0]) // 2, H - int(H * 0.055)),
        BRAND_MARK, font=font_page, fill=DIM,
    )

    return img.convert("RGB")

# ============================================================
# CAPTION BUILDING — randomized
# ============================================================
def build_caption(post_text: str, link: str) -> str:
    """
    Assemble the final Facebook caption.

    - Rolls EMPTY_CAPTION_CHANCE: if hit, skips the message body entirely.
    - Attaches 2..5 random hashtags from HASHTAGS (if the file was loaded).
    - Result may be "", a single hashtag block, or message + hashtags.
    """
    parts: list[str] = []

    if random.random() >= EMPTY_CAPTION_CHANCE:
        body = post_text.format(link=link or "", brand=BRAND_TITLE).strip()
        if body:
            parts.append(body)

    if HASHTAGS:
        n = random.randint(HASHTAG_MIN, HASHTAG_MAX)
        n = min(n, len(HASHTAGS))
        tags = random.sample(HASHTAGS, n)
        parts.append(" ".join(tags))

    caption = "\n\n".join(parts).strip()
    return ascii_safe(caption)

# ============================================================
# SOCIAL MEDIA HELPERS
# ============================================================
def send_to_social_media_api(platform, link, text, media=None, area=None,
                              x_comm_id=None, fb_post_to=None):
    api_url = f"https://roynek.com/alltrenders/codes/python_API/social-media/{platform}"
    payload = {
        "link_2_post": link,
        "message": text,
        "media": media,
        "pages_ordered_ids": area,
        "comm_id": x_comm_id,
        "post_to": fb_post_to,
    }
    headers = {"Content-Type": "application/json"}
    print(json.dumps(payload, ensure_ascii=True))
    try:
        r = requests.post(api_url, json=payload, headers=headers, timeout=3000)
        if r.status_code >= 400:
            print(f"[facebook] HTTP {r.status_code}: {r.text[:400]}")
            return None
        return r.text
    except Exception as e:
        print("Social Media Error:", e)
        return None


def post_facebook_comment(post_id, comment_text, area=None):
    api_url = "https://roynek.com/alltrenders/codes/python_API/social-media/facebook/comment"
    payload = {
        "post_id": post_id,
        "message": ascii_safe(comment_text),
        "pages_ordered_ids": area,
    }
    headers = {"Content-Type": "application/json"}
    print(f"[facebook] Commenting on {post_id}: {payload['message'][:80]}...")
    try:
        r = requests.post(api_url, json=payload, headers=headers, timeout=3000)
        print(f"[facebook] Status: {r.status_code}")
        if r.status_code != 200:
            print(f"[facebook] Error body: {r.text[:300]}")
            try:
                return r.json()
            except Exception:
                return {"status": "error", "message": r.text}
        return r.json()
    except requests.exceptions.HTTPError as e:
        print(f"[facebook] HTTP Error: {e}")
        return None
    except Exception as e:
        print(f"[facebook] Comment Error: {e}")
        return None


def extract_post_id_from_response(response_text):
    if not response_text:
        return None
    if isinstance(response_text, dict):
        data = response_text
    else:
        try:
            data = json.loads(response_text)
        except (ValueError, TypeError):
            m = re.search(r'"post_id"\s*:\s*"(\d+_\d+)"', str(response_text))
            return m.group(1) if m else None

    summary = data.get("summarised_fb_json")
    if isinstance(summary, dict):
        pid = summary.get("post_id")
        if isinstance(pid, str) and pid:
            return pid
        pub = summary.get("publish_response")
        if isinstance(pub, dict):
            pid = pub.get("post_id") or pub.get("id")
            if isinstance(pid, str) and pid:
                return pid
        for k, v in summary.items():
            if isinstance(v, str) and re.fullmatch(r"\d+_\d+", v):
                return v

    for k in ("post_id", "id", "postId"):
        v = data.get(k)
        if isinstance(v, str) and v:
            return v

    inner = data.get("data")
    if isinstance(inner, dict):
        for k in ("post_id", "id"):
            v = inner.get(k)
            if isinstance(v, str) and v:
                return v

    return None

# ============================================================
# FACEBOOK PUBLISH — one card, one post, one CTA comment
# ============================================================
def post_card_to_facebook(
    card_path: Path,
    *,
    public_base_url: str,
    page_num: int,
    post_to: str | None,
    link: str,
    post_text: str,
    cta_text: str,
    pre_delay: tuple[int, int],
    between_delay: tuple[int, int],
) -> dict:
    base = public_base_url.rstrip("/")
    if not base:
        print("[facebook] X CARDS_BASE_URL is empty - cannot build media URL.")
        return {"card": card_path.name, "post_id": None, "comment": None, "ok": False}

    pre = random.randint(*pre_delay)
    print(f"[facebook] Sleeping {pre}s before posting...")
    time.sleep(pre)

    url = f"{base}/{card_path.name}"
    caption = build_caption(post_text, link or "")

    if caption:
        print(f"[facebook] Caption: {caption[:160]!r}")
    else:
        print("[facebook] Caption: (empty — random no-message post)")

    print(f"\n[facebook] -- Post -- {card_path.name}")
    resp = send_to_social_media_api(
        platform="facebook",
        link="",
        text=caption,
        media=url,
        area=str(page_num),
        fb_post_to=post_to,
    )
    print(f"[facebook] Response: {str(resp)[:300]}")

    post_id = extract_post_id_from_response(resp) if resp else None
    entry = {"card": card_path.name, "post_id": post_id, "comment": None, "ok": bool(post_id)}

    if not post_id:
        print("[facebook] Post did not return a post id - skipping comment.")
        return entry

    print(f"[facebook] OK Post -> {post_id}")

    cd = random.randint(*between_delay)
    print(f"[facebook] Sleeping {cd}s before CTA comment...")
    time.sleep(cd)

    comment_body = cta_text.format(link=link)
    cresp = post_facebook_comment(post_id, comment_body, str(page_num))
    entry["comment"] = cresp
    print(f"[facebook] OK CTA comment posted on {post_id}")

    return entry

# ============================================================
# MAIN
# ============================================================
def main() -> int:
    ap = argparse.ArgumentParser(description="Render a random whisper as a single shareable card.")
    ap.add_argument("--author", default=os.environ.get("AUTHOR", "markup"))
    ap.add_argument("--server", default=SERVER_URL)
    ap.add_argument("--outdir", default="cards")
    ap.add_argument("--style", default=DEFAULT_STYLE)
    ap.add_argument("--font", default=None)
    ap.add_argument("--exclude-id", type=int, default=None)
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--no-social", action="store_true")
    args = ap.parse_args()

    if args.seed is not None:
        random.seed(args.seed)

    style_key = STYLE_ALIAS.get(args.style.lower(), DEFAULT_STYLE)
    font_path = resolve_font(args.font)

    print(f"-> server   : {args.server}")
    print(f"-> cards    : {CARDS_BASE_URL}")
    print(f"-> hashtags : {len(HASHTAGS)} loaded"
          + (f" from {HASHTAGS_FILE.name}" if HASHTAGS_FILE.is_file() else " (file not found, hashtags off)"))
    print(f"-> empty-caption chance : {int(EMPTY_CAPTION_CHANCE * 100)}%")
    print(f"-> social   : {'ON' if (POST_TO_FACEBOOK and not args.no_social) else 'off'}")

    data = api_random(args.server, args.author, args.exclude_id)
    msg = data.get("message")
    if not msg:
        sys.exit(f"No messages found for @{args.author}.")

    text = (msg.get("message") or "").strip()
    if not text:
        sys.exit("Message is empty.")

    outdir = Path(args.outdir)
    if outdir.is_dir() and not args.keep:
        for p in outdir.iterdir():
            try:
                if p.is_file() or p.is_symlink():
                    p.unlink()
                elif p.is_dir():
                    shutil.rmtree(p)
            except OSError as e:
                print(f"  ! could not remove {p}: {e}", file=sys.stderr)
        print(f"  . cleared {outdir}/")
    outdir.mkdir(parents=True, exist_ok=True)

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base = outdir / f"whisper-{msg['id']}-{stamp}"
    path = base.with_name(base.name + ".png")

    print("Rendering card...")
    img = render_card(text, args.author, style_key, font_path)
    img.save(path, "PNG", optimize=True)

    preview = text[:60] + ("..." if len(text) > 60 else "")
    print(f"OK picked whisper #{msg['id']}  (\"{preview}\")")
    print(f"  author : @{args.author}")
    print(f"  style  : {style_key}  ({STYLES[style_key][0]}x{STYLES[style_key][1]})")
    print(f"  card   : {path}")

    if POST_TO_FACEBOOK and not args.no_social:
        print("\n" + "-" * 60)
        print("  FACEBOOK POST")
        print("-" * 60)

        result = post_card_to_facebook(
            path,
            public_base_url=CARDS_BASE_URL,
            page_num=FB_PAGE_NUM,
            post_to=FB_POST_TO,
            link=FB_LINK,
            post_text=FB_POST_TEXT,
            cta_text=FB_CTA_TEXT,
            pre_delay=(FB_PRE_DELAY_MIN, FB_PRE_DELAY_MAX),
            between_delay=(FB_DELAY_MIN, FB_DELAY_MAX),
        )

        tag = "OK" if result["ok"] else "X"
        comment_tag = "with CTA comment" if result["comment"] else "no comment"
        print(f"\n[facebook] {tag} {result['card']}  "
              f"post_id={result['post_id']}  ({comment_tag})")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())