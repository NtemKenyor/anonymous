#!/usr/bin/env python3
"""
test_fb_api.py — probe the roynek social-media API to see exactly what it
returns for each input combination.

The first case matches the working chess_picture_post.py payload byte-for-byte.
Each subsequent case adds exactly one field, so you can see which one breaks
the response and turns summarised_fb_json into null.

Usage:
    python test_fb_api.py          # run all cases
    python test_fb_api.py 1        # run just case 1
    python test_fb_api.py 1-3      # run a range
"""

import json
import sys
import requests

API_BASE = "https://roynek.com/alltrenders/codes/python_API/social-media"
# anonymous/social_engine/cards
# ---- EDIT ME ----
PAGE_ID = "11"                                       # your FB page id
# MEDIA   = "https://roynek.com/anonymous/web_app/cards/whisper-287-20261202-031124-1of2.png"
MEDIA   = "https://roynek.com/anonymous/social_engine/cards/whisper-287-20261202-031124-1of2.png"
MESSAGE = (
    "A whisper from the void.\n\n"
    "Send your own anonymous message or confession -> "
    "https://roynek.com/anonymous/web_app/"
)
LINK    = "https://roynek.com/anonymous/web_app/"
# -----------------


# ============================================================
# CASES — chess first, then incremental additions
# ============================================================
CASES = [
    # 1) EXACT shape of the working chess_picture_post.py payload.
    ("chess-working shape (media, message, no link, post_to=None)", {
        "link_2_post": "",
        "message": MESSAGE,
        "media": MEDIA,
        "pages_ordered_ids": PAGE_ID,
        "comm_id": None,
        "post_to": None,
    }),

    # 2) Same as 1, but with the CTA URL in link_2_post.
    ("+ link_2_post populated", {
        "link_2_post": LINK,
        "message": MESSAGE,
        "media": MEDIA,
        "pages_ordered_ids": PAGE_ID,
        "comm_id": None,
        "post_to": None,
    }),

    # 3) Same as 1, but post_to='photos' (what whisper used to send).
    ("+ post_to='photos'", {
        "link_2_post": "",
        "message": MESSAGE,
        "media": MEDIA,
        "pages_ordered_ids": PAGE_ID,
        "comm_id": None,
        "post_to": "photos",
    }),

    # 4) Both changes — the payload that was failing.
    ("+ link_2_post populated + post_to='photos' (the failing whisper shape)", {
        "link_2_post": LINK,
        "message": MESSAGE,
        "media": MEDIA,
        "pages_ordered_ids": PAGE_ID,
        "comm_id": None,
        "post_to": "photos",
    }),

    # 5) Sanity: media only, no message, no link, no post_to.
    ("media only", {
        "media": MEDIA,
        "pages_ordered_ids": PAGE_ID,
    }),

    # 6) Sanity: message only, no media.
    ("message only (no media)", {
        "message": MESSAGE,
        "pages_ordered_ids": PAGE_ID,
    }),
]


# ============================================================
# HELPERS
# ============================================================
def find_ids(obj, prefix=""):
    """Walk any JSON structure and return every id-shaped string."""
    found = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            path = f"{prefix}.{k}" if prefix else k
            if isinstance(v, str) and (
                "id" in k.lower() or
                ("_" in v and v.replace("_", "").isdigit())
            ):
                found.append((path, v))
            else:
                found.extend(find_ids(v, path))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            found.extend(find_ids(v, f"{prefix}[{i}]"))
    return found


def probe(label: str, payload: dict) -> dict:
    url = f"{API_BASE}/facebook"
    print("\n" + "=" * 74)
    print(f"  CASE: {label}")
    print("=" * 74)
    print("REQUEST:")
    print(json.dumps(payload, indent=2, ensure_ascii=False))

    try:
        r = requests.post(url, json=payload, timeout=180)
    except Exception as e:
        print(f"REQUEST ERROR: {e}")
        return {"_error": str(e)}

    print(f"\nHTTP {r.status_code}")

    print("\nRAW BODY:")
    print(r.text[:1500])

    try:
        j = r.json()
    except ValueError:
        print("\n(response is not JSON)")
        return {"_raw": r.text}

    print("\nPARSED:")
    print(json.dumps(j, indent=2, ensure_ascii=False))

    # Highlight whether summarised_fb_json is populated — this is the signal
    # the working chess script relies on to get a real post_id back.
    s = j.get("summarised_fb_json")
    if s is None:
        print("\n⚠️  summarised_fb_json = null  → no post_id will be available")
    else:
        print(f"\n✅ summarised_fb_json populated  → {json.dumps(s)[:200]}")

    ids = find_ids(j)
    if ids:
        print("\nID-LIKE FIELDS:")
        for path, val in ids:
            print(f"  {path} = {val!r}")
    else:
        print("\n(no id-like fields in response)")

    return j


# ============================================================
# MAIN
# ============================================================
def main():
    if len(sys.argv) > 1:
        spec = sys.argv[1]
        if "-" in spec:
            a, b = spec.split("-", 1)
            indices = list(range(int(a) - 1, int(b)))
        else:
            indices = [int(spec) - 1]

        for i in indices:
            if 0 <= i < len(CASES):
                label, payload = CASES[i]
                probe(f"#{i + 1} {label}", payload)
            else:
                print(f"Case {i + 1} out of range (1..{len(CASES)})")
        return

    # Run all
    results = []
    for i, (label, payload) in enumerate(CASES, start=1):
        j = probe(f"#{i} {label}", payload)
        results.append((i, label, j))

    # ---- Summary table ----
    print("\n" + "=" * 74)
    print("  SUMMARY")
    print("=" * 74)
    print(f"{'#':>2}  {'post_id?':<10}  {'summarised_fb_json?':<22}  {'status':<10}  case")
    print("-" * 74)
    for i, label, j in results:
        if not isinstance(j, dict):
            continue
        has_post_id = any("id" in k.lower() for k in j) or j.get("post_id") or j.get("id")
        has_summary = j.get("summarised_fb_json") is not None
        status = j.get("status", j.get("message", "?"))
        print(
            f"{i:>2}  "
            f"{'yes' if has_post_id else 'no':<10}  "
            f"{'yes' if has_summary else 'no':<22}  "
            f"{str(status)[:10]:<10}  "
            f"{label[:40]}"
        )


if __name__ == "__main__":
    main()