#!/usr/bin/env python3
"""
whisper_card.py — pull a random message from the API and render it as
shareable story cards (1080x1920 by default), then optionally publish each
card to Facebook as its own post + auto-CTA comment.

Usage:
    python whisper_card.py
    python whisper_card.py --author markup
    python whisper_card.py --style square
    python whisper_card.py --exclude-id 42
    python whisper_card.py --keep           # don't wipe cards/ before writing
    python whisper_card.py --no-social      # skip FB even if enabled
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

LOCAL_CARDS_BASE_URL  = "http://localhost/safedeal/anonymous/web_app/cards"
REMOTE_CARDS_BASE_URL = "https://roynek.com/anonymous/web_app/cards"

SERVER_URL     = LOCAL_SERVER_URL       if USE_LOCAL_SERVER else REMOTE_SERVER_URL
CARDS_BASE_URL = LOCAL_CARDS_BASE_URL   if USE_LOCAL_SERVER else REMOTE_CARDS_BASE_URL

# ============================================================
# EDIT ME — brand identity
# ============================================================
BRAND_TITLE = "WHISPER"
BRAND_TAG   = "Anonymous Messages & Confessions"
BRAND_MARK  = "whisper.app"

# ============================================================
# EDIT ME — Facebook posting
# ============================================================
POST_TO_FACEBOOK = True
FB_PAGE_NUM      = 14
# FB_POST_TO       = "photos"        # "photos" | "feed" | "reels"
FB_POST_TO       = None

FB_LINK = "https://roynek.com/anonymous/web_app/"

# NOTE: keep these ASCII-only. The downstream FB API rejects non-ASCII
# on some servers (UnicodeEncodeError on print()). ascii_safe() also
# protects us, but ASCII here documents the intent.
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
# SANITIZE — downstream FB server is ASCII-only
# ============================================================
def ascii_safe(text: str) -> str:
    """
    Replace common typography with ASCII equivalents, then drop anything
    that is still non-ASCII (emojis). Never raises.
    """
    if not text:
        return ""
    replacements = {
        "\u2192": "->",     # right arrow
        "\u2190": "<-",     # left arrow
        "\u2018": "'", "\u2019": "'",   # curly single quotes
        "\u201C": '"', "\u201D": '"',   # curly double quotes
        "\u2013": "-", "\u2014": "-",   # en/em dash
        "\u2026": "...",                # ellipsis
        "\u00A0": " ",                  # non-breaking space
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


def paginate(text: str, font: ImageFont.FreeTypeFont, max_width: int,
             max_height: int) -> list[str]:
    lines = wrap_text(text, font, max_width)
    line_h = int(font.size * 1.4)

    pages: list[list[str]] = []
    current: list[str] = []
    h_used = 0
    for line in lines:
        step = line_h if line else int(line_h * 0.6)
        if h_used + step > max_height and current:
            pages.append(current)
            current, h_used = [], 0
        current.append(line)
        h_used += step
    if current:
        pages.append(current)
    return ["\n".join(p) for p in pages] or [""]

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
# CARD RENDER
# ============================================================
def render_card(
    message: str,
    author: str,
    style_key: str,
    page_index: int,
    page_count: int,
    font_path: str | None,
) -> Image.Image:
    W, H, margin, font_px, pad = STYLES[style_key]

    font_title  = load_font(font_path, int(font_px * 0.72))
    font_tag    = load_font(font_path, int(font_px * 0.34))
    font_main   = load_font(font_path, font_px)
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

    pages = paginate(message, font_main, inner_w, body_max_h)
    page_count = max(page_count, len(pages))
    text = pages[min(page_index, len(pages) - 1)]

    try:
        font_quote = load_font(font_path, int(font_px * 2.4))
        draw.text(
            (card_left + pad - int(font_px * 0.35),
             card_top + pad - int(font_px * 0.85)),
            "\u201C", font=font_quote, fill=(124, 92, 255, 60),
        )
    except Exception:
        pass

    line_h = int(font_px * 1.4)
    lines = text.split("\n")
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

    if page_count > 1:
        page_label = f"{page_index + 1} / {page_count}"
        pb = measure(draw, page_label, font_page)
        draw.text(
            (card_right - pad - (pb[2] - pb[0]), footer_y),
            page_label, font=font_page, fill=MUTED,
        )

    bb = measure(draw, BRAND_MARK, font_page)
    draw.text(
        (W // 2 - (bb[2] - bb[0]) // 2, H - int(H * 0.055)),
        BRAND_MARK, font=font_page, fill=DIM,
    )

    return img.convert("RGB")

# ============================================================
# SOCIAL MEDIA HELPERS
# ============================================================
def send_to_social_media_api(platform, link, text, media=None, area=None,
                              x_comm_id=None, fb_post_to=None):
    api_url = f"https://roynek.com/alltrenders/codes/python_API/social-media/{platform}"
    payload = {
        "link_2_post": link,
        "message": ascii_safe(text),
        "media": media,
        "pages_ordered_ids": area,
        # "comm_id": x_comm_id,
        # "post_to": fb_post_to,
    }
    headers = {"Content-Type": "application/json"}
    # ensure_ascii=True so our own terminal never dies on non-ASCII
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
            m = re.search(r'"?(?:post_)?id"?\s*[:=]\s*"?(\d+_\d+)"?', str(response_text))
            return m.group(1) if m else None

    for k in ("post_id", "id", "postId"):
        if isinstance(data.get(k), str):
            return data[k]
    inner = data.get("data")
    if isinstance(inner, dict):
        for k in ("post_id", "id"):
            if isinstance(inner.get(k), str):
                return inner[k]
    return None

# ============================================================
# FACEBOOK PUBLISH — one post per card, CTA comment on each
# ============================================================
def post_cards_to_facebook(
    card_paths: list[Path],
    *,
    public_base_url: str,
    page_num: int,
    post_to: str,
    link: str,
    post_text: str,
    cta_text: str,
    pre_delay: tuple[int, int],
    between_delay: tuple[int, int],
) -> list[dict]:
    results: list[dict] = []
    if not card_paths:
        print("[facebook] No cards to post.")
        return results

    base = public_base_url.rstrip("/")
    if not base:
        print("[facebook] X CARDS_BASE_URL is empty - cannot build media URLs.")
        return results

    pre = random.randint(*pre_delay)
    print(f"[facebook] Sleeping {pre}s before first post...")
    time.sleep(pre)

    total = len(card_paths)
    for idx, path in enumerate(card_paths, start=1):
        url = f"{base}/{path.name}"
        caption = post_text.format(
            link=link or "",
            page=idx,
            total=total,
            brand=BRAND_TITLE,
        )

        print(f"\n[facebook] -- Post {idx}/{total} -- {path.name}")
        # resp = send_to_social_media_api(
        #     platform="facebook",
        #     link=link or "",
        #     text=caption,
        #     media=url,
        #     area=str(page_num),
        #     fb_post_to=post_to,
        # )
        resp = send_to_social_media_api(
            platform="facebook",
            link="",
            text="",
            media=url,
            area=str(page_num),
            fb_post_to=post_to,
        )
        print(f"[facebook] Response: {str(resp)[:300]}")

        post_id = extract_post_id_from_response(resp) if resp else None
        entry = {"card": path.name, "post_id": post_id, "comment": None, "ok": bool(post_id)}
        results.append(entry)

        if not post_id:
            print(f"[facebook] Post {idx} did not return a post id - skipping comment.")
            if idx < total:
                d = random.randint(*between_delay)
                print(f"[facebook] Sleeping {d}s before next post...")
                time.sleep(d)
            continue

        print(f"[facebook] OK Post {idx} -> {post_id}")

        cd = random.randint(*between_delay)
        print(f"[facebook] Sleeping {cd}s before CTA comment...")
        time.sleep(cd)

        comment_body = cta_text.format(link=link, page=idx, total=total)
        cresp = post_facebook_comment(post_id, comment_body, str(page_num))
        entry["comment"] = cresp
        print(f"[facebook] OK CTA comment posted on {post_id}")

        if idx < total:
            d = random.randint(*between_delay)
            print(f"[facebook] Sleeping {d}s before next post...")
            time.sleep(d)

    return results

# ============================================================
# MAIN
# ============================================================
def main() -> int:
    ap = argparse.ArgumentParser(description="Render a random whisper as a shareable card.")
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

    print(f"-> server : {args.server}")
    print(f"-> cards  : {CARDS_BASE_URL}")
    print(f"-> social : {'ON' if (POST_TO_FACEBOOK and not args.no_social) else 'off'}")

    data = api_random(args.server, args.author, args.exclude_id)
    msg = data.get("message")
    if not msg:
        sys.exit(f"No messages found for @{args.author}.")

    text = (msg.get("message") or "").strip()
    if not text:
        sys.exit("Message is empty.")

    # ---- Clear outdir ----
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

    # ---- Pagination pre-compute ----
    W, H, margin, font_px, pad = STYLES[style_key]
    font_title = load_font(font_path, int(font_px * 0.72))
    font_tag   = load_font(font_path, int(font_px * 0.34))
    font_main  = load_font(font_path, font_px)

    dummy = Image.new("RGB", (10, 10))
    d = ImageDraw.Draw(dummy)
    header_bottom = draw_brand_header(
        Image.new("RGBA", (W, H), (0, 0, 0, 0)), d,
        cx=W // 2, top_y=int(H * 0.075),
        font_title=font_title, font_tag=font_tag,
    )
    card_top    = header_bottom + int(H * 0.045)
    card_bottom = H - int(H * 0.095)
    card_h      = card_bottom - card_top
    card_w      = W - margin * 2
    inner_w     = card_w - pad * 2
    inner_h     = card_h - pad * 2
    footer_h    = int(font_px * 1.6)
    body_max_h  = inner_h - footer_h

    pages = paginate(text, font_main, inner_w, body_max_h)
    page_count = len(pages)

    # ---- Render ----
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base = outdir / f"whisper-{msg['id']}-{stamp}"

    written: list[Path] = []
    for i in range(page_count):
        img = render_card(
            text, args.author, style_key,
            page_index=i, page_count=page_count,
            font_path=font_path,
        )
        suffix = f"-{i + 1}of{page_count}" if page_count > 1 else ""
        path = base.with_name(base.name + suffix + ".png")
        img.save(path, "PNG", optimize=True)
        written.append(path)

    preview = text[:60] + ("..." if len(text) > 60 else "")
    print(f"OK picked whisper #{msg['id']}  (\"{preview}\")")
    print(f"  author : @{args.author}")
    print(f"  style  : {style_key}  ({W}x{H})")
    print(f"  cards  : {page_count}")
    for p in written:
        print(f"    -> {p}")

    # ---- Facebook ----
    if POST_TO_FACEBOOK and not args.no_social:
        print("\n" + "-" * 60)
        print("  FACEBOOK POST")
        print("-" * 60)

        results = post_cards_to_facebook(
            written,
            public_base_url=CARDS_BASE_URL,
            page_num=FB_PAGE_NUM,
            post_to=FB_POST_TO,
            link=FB_LINK,
            post_text=FB_POST_TEXT,
            cta_text=FB_CTA_TEXT,
            pre_delay=(FB_PRE_DELAY_MIN, FB_PRE_DELAY_MAX),
            between_delay=(FB_DELAY_MIN, FB_DELAY_MAX),
        )

        ok = sum(1 for r in results if r["ok"])
        print(f"\n[facebook] OK {ok}/{len(written)} posts created")
        for r in results:
            tag = "OK" if r["ok"] else "X"
            print(f"  {tag} {r['card']}  post_id={r['post_id']}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())