#!/usr/bin/env python3
"""
test_fb_api.py — probe the roynek social-media API to see exactly what it
returns for each input combination.

Cases:
    1) media only            (no message, no link)
    2) media + message
    3) media + message + link
    4) message only          (no media)
    5) link only             (no media, no message)

Prints the full request + response for each. No Facebook side-effects beyond
whatever the API decides to post.
"""

import json
import sys
import requests

API_BASE = "https://roynek.com/alltrenders/codes/python_API/social-media"

# ---- EDIT ME ----
PAGE_ID = "11"                                     # your FB page id
MEDIA   = "https://roynek.com/anonymous/web_app/cards/whisper-287-20261202-031124-1of2.png"
MESSAGE = "A whisper from the void.\n\nSend your own anonymous message or confession -> https://roynek.com/anonymous/web_app/"
LINK    = "https://roynek.com/anonymous/web_app/"
# -----------------

def probe(label: str, payload: dict):
    url = f"{API_BASE}/facebook"
    print("\n" + "=" * 70)
    print(f"  CASE: {label}")
    print("=" * 70)
    print("REQUEST:")
    print(json.dumps(payload, indent=2, ensure_ascii=False))

    try:
        r = requests.post(url, json=payload, timeout=120)
    except Exception as e:
        print(f"REQUEST ERROR: {e}")
        return

    print(f"\nHTTP {r.status_code}")
    print("HEADERS:")
    for k in ("Content-Type", "Content-Length", "Server"):
        if k in r.headers:
            print(f"  {k}: {r.headers[k]}")

    print("\nRAW BODY (first 1000 chars):")
    print(r.text[:1000])

    # Try to parse JSON and pretty-print
    try:
        j = r.json()
        print("\nPARSED JSON:")
        print(json.dumps(j, indent=2, ensure_ascii=False))

        # Hunt for any id-shaped field
        def find_ids(obj, prefix=""):
            found = []
            if isinstance(obj, dict):
                for k, v in obj.items():
                    path = f"{prefix}.{k}" if prefix else k
                    if isinstance(v, str) and ("id" in k.lower() or "_" in v and v.replace("_", "").isdigit()):
                        found.append((path, v))
                    else:
                        found.extend(find_ids(v, path))
            elif isinstance(obj, list):
                for i, v in enumerate(obj):
                    found.extend(find_ids(v, f"{prefix}[{i}]"))
            return found

        ids = find_ids(j)
        if ids:
            print("\nID-LIKE FIELDS FOUND:")
            for path, val in ids:
                print(f"  {path} = {val!r}")
        else:
            print("\nNO ID-LIKE FIELDS FOUND IN RESPONSE")
    except ValueError:
        print("\n(respose is not JSON)")


def main():
    cases = [
        ("media only", {
            "media": MEDIA,
            "pages_ordered_ids": PAGE_ID,
        }),
        ("media + message", {
            "media": MEDIA,
            "message": MESSAGE,
            "pages_ordered_ids": PAGE_ID,
        }),
        ("media + message + link", {
            "media": MEDIA,
            "message": MESSAGE,
            "link_2_post": LINK,
            "pages_ordered_ids": PAGE_ID,
        }),
        ("message only", {
            "message": MESSAGE,
            "pages_ordered_ids": PAGE_ID,
        }),
        ("link only", {
            "link_2_post": LINK,
            "pages_ordered_ids": PAGE_ID,
        }),
    ]

    # Allow selecting one case from CLI: python test_fb_api.py 2
    if len(sys.argv) > 1:
        try:
            n = int(sys.argv[1]) - 1
            label, payload = cases[n]
            probe(label, payload)
            return
        except (ValueError, IndexError):
            print(f"Usage: {sys.argv[0]} [1-{len(cases)}]")
            sys.exit(1)

    for label, payload in cases:
        probe(label, payload)


if __name__ == "__main__":
    main()