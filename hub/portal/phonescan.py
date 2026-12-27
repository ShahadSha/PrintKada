"""Scan with a phone: photos of pages become one PDF in the scans folder.

The phone finds the paper, straightens it and cleans it up in its own browser
(static/scan-phone.js and scan-work.js) and sends finished pages. The hub checks
them, puts them in a PDF and saves it by the Scan page's rules: shared, or private
for this browser or signed-in user (scanproxy).
"""
import fcntl
import json
import os
import re
import subprocess
import sys
import time
from functools import lru_cache

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, url_for

import scanproxy
import sheets
import store
import uploads
from scanproxy import SCANS_DIR

MAX_PAGES = 60
# Languages the hub can read (Dockerfile, OCR_LANGUAGES): their own names, and what browsers call them.
LANGUAGES = {"eng": ("English", "en"), "ara": ("العربية", "ar"), "deu": ("Deutsch", "de"), "spa": ("Español", "es"), "fra": ("Français", "fr"),
             "hin": ("हिन्दी", "hi"), "ita": ("Italiano", "it"), "nld": ("Nederlands", "nl"), "pol": ("Polski", "pl"), "por": ("Português", "pt"),
             "rus": ("Русский", "ru"), "tur": ("Türkçe", "tr"), "chi_sim": ("简体中文", "zh"), "jpn": ("日本語", "ja")}
LISTED = (".pdf", ".zip", ".jpg", ".jpeg", ".png", ".tif", ".tiff")      # what the viewer opens

bp = Blueprint("phonescan", __name__)


class ScanProblem(Exception):
    """The message is shown to the user."""


@lru_cache(maxsize=1)
def languages():
    """[(code, name, what browsers call it), …] of the languages whose text can be read."""
    try:
        said = subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True, timeout=20).stdout.splitlines()[1:]
    except (OSError, subprocess.TimeoutExpired):
        return []                                               # built without it
    codes = [c for c in (line.strip() for line in said) if re.fullmatch(r"[a-z]{3}(_[a-z]+)*", c) and c != "osd"]
    return sorted(((c, *LANGUAGES.get(c, (c, ""))) for c in codes), key=lambda x: (x[0] != "eng", x[0] not in LANGUAGES, x[1].lower()))


@bp.get("/scan/phone")
def phone():
    scanproxy.touch()
    return render_template("scan_phone.html", files=scanproxy.status(), max_pages=MAX_PAGES, languages=languages(),
                           script_version=int(os.path.getmtime(os.path.join(os.path.dirname(__file__), "static", "scan-phone.js"))))


def clean_name(name):
    """A file name that works on every computer, without .pdf."""
    name = re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|]+', " ", name or "")
    name = re.sub(r"\.pdf$", "", re.sub(r"\s+", " ", name).strip(" ."), flags=re.I).strip(" .")
    while len(name.encode()) > 120:
        name = name[:-1]
    return name.strip(" .") or time.strftime("Scan %Y-%m-%d %H.%M")


def put_in_scans(source, name, owner):
    """Move a finished PDF into the scans folder under a free name. owner None = everyone sees it."""
    folder = os.stat(SCANS_DIR)
    ready = os.path.join(SCANS_DIR, f".new-{os.path.basename(os.path.dirname(source))}")
    try:
        with open(source, "rb") as src, open(ready, "xb") as dst:
            while block := src.read(1 << 20):
                dst.write(block)
        os.chmod(ready, 0o644)
        try:
            os.chown(ready, folder.st_uid, folder.st_gid)       # so the scan app can rename and delete it
        except OSError:
            pass
        with open(os.path.join(os.path.dirname(store.DB_PATH), "scans.lock"), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            for n in range(1, 1000):
                final = f"{name}{f' ({n})' if n > 1 else ''}.pdf"
                if os.path.lexists(os.path.join(SCANS_DIR, final)) or store.owner_of(final):
                    continue
                if owner:
                    store.claim(final, owner)                   # before the file is there, so nobody else ever sees it
                try:
                    os.link(ready, os.path.join(SCANS_DIR, final))
                except FileExistsError:
                    continue
                except OSError:                                 # a folder that can't link, like some network drives
                    os.rename(ready, os.path.join(SCANS_DIR, final))
                return final
        raise ScanProblem("There are too many scans with this name. Choose another one.")
    finally:
        if os.path.exists(ready):
            os.remove(ready)


@bp.post("/scan/phone/save")
def save():
    try:
        return jsonify(ok=True, next=_save())
    except ScanProblem as e:
        return jsonify(ok=False, error=str(e)), 400
    except OSError as e:
        print(f"[portal] saving a phone scan failed: {e}", flush=True)
        return jsonify(ok=False, error="The hub couldn't save the scan. Its disk may be full."), 500


def _save():
    pages = request.files.getlist("page")
    try:
        sizes = json.loads(request.form.get("sizes") or "[]")
        if not isinstance(sizes, list) or len(sizes) != len(pages):
            raise ValueError
        sizes = [[float(w), float(h)] for w, h in sizes]
        if any(not 20 <= x <= 1500 for size in sizes for x in size):          # millimeters
            raise ValueError
    except (ValueError, TypeError):
        raise ScanProblem("The pages didn't arrive correctly. Try again.")
    if not pages:
        raise ScanProblem("There are no pages to save.")
    if len(pages) > MAX_PAGES:
        raise ScanProblem(f"One file can have up to {MAX_PAGES} pages.")
    language = request.form.get("text", "")
    if language not in [code for code, *_ in languages()]:
        language = ""
    _, folder = uploads.new_folder()
    try:
        for i, page in enumerate(pages):
            path = folder / f"{i}.jpg"
            page.save(path)
            path.chmod(0o644)
        target = folder / "scan.pdf"
        try:
            made = uploads.run(sys.executable, "-I", sheets.__file__, "photos", folder, json.dumps(sizes), target, language, timeout=240)
        except subprocess.TimeoutExpired:
            raise ScanProblem("Making the PDF took too long. Try fewer pages at a time.")
        if made.returncode or not target.is_file():
            error = made.stderr.decode(errors="replace")
            print(f"[portal] sheets.py photos failed: {error[-2000:]}", flush=True)
            told = re.search(r"^SHEETS: (.+)", error, re.M)
            raise ScanProblem(told.group(1) if told else "The hub couldn't make a PDF of these pages.")
        try:
            read, with_text = json.loads(made.stdout)
        except ValueError:
            read, with_text = 0, 0
        private = request.form.get("who") == "private"
        owner = scanproxy.owner_key() if private else None
        name = put_in_scans(str(target), clean_name(request.form.get("name")), owner)
    finally:
        uploads.drop(folder)
    if owner:
        scanproxy.enforce_limit(owner)
    many = f"{len(pages)} pages" if len(pages) > 1 else "1 page"
    seen = "Everyone on the network can see it." if not private else \
        "Only you can see it." if scanproxy.current_user() else "Only this browser can see it."
    text = "" if not language else "The hub couldn't read the text, so it can't be searched." if not read else \
        "No text was found in it." if not with_text and read == len(pages) else "You can search and copy its text." if read == len(pages) else \
        f"It's a long scan, so only the text on {read} of the pages can be searched."
    return url_for("scanview.view", f=name, saved=" ".join(x for x in (f"Saved {many}.", text, seen) if x))


# ------------------------------------------------- the list without a scanner ---
def list_files():
    """Saved scans this browser may see, newest first. The scan app has its own list,
    but it's only there when a scanner is turned on."""
    found, there = [], set()
    try:
        for entry in os.scandir(SCANS_DIR):
            there.add(entry.name)
            if entry.is_file(follow_symlinks=False) and not entry.name.startswith(".") and entry.name.lower().endswith(LISTED):
                found.append((entry.name, entry.stat(follow_symlinks=False)))
    except OSError:
        return []
    scanproxy.cleanup(existing_names=there)
    owners, me, mode = store.owners(), scanproxy.owner_key(), scanproxy.mode()
    rows = [{"name": name, "at": st.st_mtime, "when": time.strftime("%b %-d, %Y %H:%M", time.localtime(st.st_mtime)),
             "size": f"{st.st_size / 1048576:.1f} MB" if st.st_size >= 1048576 else f"{max(1, st.st_size // 1024)} KB"}
            for name, st in found if scanproxy.visible(name, owners, me, mode) and os.path.exists(os.path.join(SCANS_DIR, name))]
    return sorted(rows, key=lambda r: -r["at"])


@bp.post("/scan/files/delete")
def delete():
    name = request.form.get("f", "")
    if not name or "/" in name or "\\" in name or "\0" in name or name.startswith(".") or not name.lower().endswith(LISTED) \
            or not os.path.isfile(os.path.join(SCANS_DIR, name)) or not scanproxy.may_access(name):
        abort(404)
    if scanproxy.remove_scan(name):
        flash(f"Deleted {name}.", "ok")
    else:
        flash(f"{name} couldn't be deleted.", "error")
    return redirect(url_for("scan") + "#files")
