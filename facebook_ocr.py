#!/usr/bin/env python3
"""Extract text from images that mention "anonymous".

Accepts screenshots, saved photos, or the ZIP files from Facebook's
"Export your information" tool.
"""

import os
import re
import csv
import json
import shutil
import sqlite3
import hashlib
import zipfile
import argparse
import tempfile

from pathlib import Path
from datetime import datetime

from PIL import Image, ImageOps, ImageStat
import pytesseract


# ==========================================
# CONFIGURATION
# ==========================================

START_DATE = "2024-06-01"

DB_FILE = "facebook_messages.db"
CSV_FILE = "facebook_messages.csv"

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}

REQUIRED_WORD = "anonymous"


# ==========================================
# FILE HASH
# ==========================================

def get_file_hash(path):
    sha = hashlib.sha256()

    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            sha.update(chunk)

    return sha.hexdigest()


# ==========================================
# ZIP FILES
# ==========================================

def extract_zips(folder, destination):
    """Unpack images and JSON metadata from every ZIP in the folder."""
    wanted = IMAGE_EXTENSIONS | {".json"}
    count = 0

    for number, archive in enumerate(sorted(folder.rglob("*"))):
        if archive.suffix.lower() != ".zip" or not archive.is_file():
            continue

        print(f"Unpacking: {archive.name}")

        try:
            with zipfile.ZipFile(archive) as z:
                for member in z.namelist():
                    if Path(member).suffix.lower() in wanted:
                        z.extract(member, Path(destination) / str(number))
            count += 1
        except (zipfile.BadZipFile, OSError) as e:
            print(f"ERROR: could not unpack {archive.name}: {e}")

    return count


# ==========================================
# IMAGE DATE
# ==========================================

def load_export_dates(folders):
    """Map image filename -> date, using the JSON in a Facebook export."""
    dates = {}

    def walk(node):
        if isinstance(node, dict):
            uri = node.get("uri")
            stamp = node.get("creation_timestamp")

            if isinstance(uri, str) and isinstance(stamp, (int, float)) and stamp > 0:
                dates[Path(uri).name] = (
                    datetime.fromtimestamp(stamp).date().isoformat()
                )

            for value in node.values():
                walk(value)

        elif isinstance(node, list):
            for value in node:
                walk(value)

    for folder in folders:
        for path in Path(folder).rglob("*.json"):
            try:
                with open(path, encoding="utf-8") as f:
                    walk(json.load(f))
            except (OSError, ValueError):
                continue

    return dates


def get_image_date(path, export_dates):
    """Return (date, source). Both are None if no date can be found."""

    # 1. Facebook export metadata
    if path.name in export_dates:
        return export_dates[path.name], "facebook"

    # 2. EXIF (DateTimeOriginal lives in the Exif sub-directory)
    try:
        with Image.open(path) as img:
            exif = img.getexif()

            for value in (exif.get_ifd(0x8769).get(36867), exif.get(306)):
                if value:
                    taken = datetime.strptime(
                        str(value)[:19], "%Y:%m:%d %H:%M:%S"
                    )
                    return taken.date().isoformat(), "exif"
    except Exception:
        pass

    # 3. Date in filename, e.g. Screenshot_20250114-101500.png
    #    The digit boundaries stop long Facebook ID numbers matching.
    match = re.search(
        r"(?<!\d)(20\d{2})([-_.]?)(\d{2})\2(\d{2})(?!\d)", path.name
    )

    if match:
        try:
            found = datetime(
                int(match.group(1)),
                int(match.group(3)),
                int(match.group(4)),
            )
            return found.date().isoformat(), "filename"
        except ValueError:
            pass

    return None, None


# ==========================================
# OCR EXTRACTION
# ==========================================

def extract_text(path):
    with Image.open(path) as original:
        img = ImageOps.exif_transpose(original)

        # Put transparent images on a white background
        if img.mode in ("RGBA", "LA", "P"):
            img = img.convert("RGBA")
            white = Image.new("RGBA", img.size, "white")
            img = Image.alpha_composite(white, img)

        img = img.convert("L")

        # Dark-mode screenshots: switch to dark text on light
        if ImageStat.Stat(img).mean[0] < 110:
            img = ImageOps.invert(img)

        # Enlarge small images
        longest = max(img.size)

        if longest < 1800:
            scale = 1800 / longest
            img = img.resize(
                (round(img.width * scale), round(img.height * scale)),
                Image.LANCZOS,
            )

        # Try automatic layout first, then single-block mode
        text = ""

        for psm in (3, 6):
            text = pytesseract.image_to_string(
                img, lang="eng", config=f"--psm {psm}"
            ).strip()

            if REQUIRED_WORD in text.lower():
                break

        return text


# ==========================================
# DATABASE AND CSV
# ==========================================

def initialize_database(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            filename TEXT NOT NULL,
            image_hash TEXT UNIQUE,
            image_date TEXT,
            extracted_text TEXT,
            processed_at TEXT
        )
    """)
    conn.commit()


def export_csv(conn):
    cursor = conn.execute("""
        SELECT filename, image_date, extracted_text,
               image_hash, processed_at
        FROM messages
        ORDER BY image_date
    """)

    with open(CSV_FILE, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow([
            "filename", "image_date", "extracted_text",
            "image_hash", "processed_at",
        ])
        writer.writerows(cursor.fetchall())


# ==========================================
# PROCESS IMAGES
# ==========================================

def process_folder(folder, strict_date=False):
    folder = Path(folder)

    if not folder.is_dir():
        print(f"ERROR: Not a directory: {folder.resolve()}")
        return

    if not shutil.which(pytesseract.pytesseract.tesseract_cmd):
        print("ERROR: Tesseract is not installed.")
        print("Run: sudo apt install tesseract-ocr tesseract-ocr-eng")
        return

    print(f"\nScanning folder: {folder.resolve()}\n")

    with tempfile.TemporaryDirectory(prefix="fb_unzip_", dir=".") as temp:
        extract_zips(folder, temp)

        roots = [folder.resolve(), Path(temp).resolve()]
        images = sorted({
            path
            for root in roots
            for path in root.rglob("*")
            if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS
        })

        if not images:
            print("No images found. Put one of these in the folder:")
            print("  - screenshots or saved photos (.jpg .jpeg .png .webp)")
            print("  - the ZIP file(s) from Facebook 'Export your information'")
            print(f"Folder: {folder.resolve()}")
            return

        export_dates = load_export_dates(roots)
        run(images, export_dates, strict_date)


def run(images, export_dates, strict_date):
    conn = sqlite3.connect(DB_FILE)
    initialize_database(conn)

    saved = skipped = failed = 0

    for number, path in enumerate(images, 1):
        label = f"[{number}/{len(images)}] {path.name}"

        try:
            image_date, source = get_image_date(path, export_dates)

            if image_date and image_date < START_DATE:
                skipped += 1
                print(f"{label}: SKIPPED (older than {START_DATE})")
                continue

            if not image_date and strict_date:
                skipped += 1
                print(f"{label}: SKIPPED (no date)")
                continue

            image_hash = get_file_hash(path)

            if conn.execute(
                "SELECT 1 FROM messages WHERE image_hash = ?",
                (image_hash,),
            ).fetchone():
                skipped += 1
                print(f"{label}: SKIPPED (duplicate)")
                continue

            text = extract_text(path)

            if REQUIRED_WORD not in text.lower():
                skipped += 1
                print(f"{label}: SKIPPED (no '{REQUIRED_WORD}' in text)")
                continue

            conn.execute(
                """
                INSERT INTO messages (
                    filename, image_hash, image_date,
                    extracted_text, processed_at
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    path.name, image_hash, image_date,
                    text, datetime.now().isoformat(),
                ),
            )
            conn.commit()

            saved += 1
            print(
                f"{label}: SAVED (date: {image_date or 'unknown'}"
                f"{f' from {source}' if source else ''})"
            )

            if saved % 25 == 0:
                export_csv(conn)

        except Exception as e:
            failed += 1
            print(f"{label}: ERROR: {e}")

    export_csv(conn)
    conn.close()

    print("\n========== COMPLETE ==========")
    print(f"Images found: {len(images)}")
    print(f"Saved:        {saved}")
    print(f"Skipped:      {skipped}")
    print(f"Failed:       {failed}")
    print(f"\nDatabase: {DB_FILE}")
    print(f"CSV:      {CSV_FILE}")


# ==========================================
# MAIN
# ==========================================

if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Extract anonymous messages from images"
    )
    parser.add_argument(
        "folder",
        nargs="?",
        default="facebook_archive",
        help="Folder containing images or Facebook export ZIP files",
    )
    parser.add_argument(
        "--strict-date",
        action="store_true",
        help="Skip images whose date cannot be determined",
    )
    args = parser.parse_args()

    process_folder(args.folder, args.strict_date)