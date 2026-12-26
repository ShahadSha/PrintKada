"""Files the Print page has uploaded but not finished with yet.

A document the browser can't show itself (Word, for example) is uploaded and converted for
the preview, and printing by hand on both sides needs the same file twice. So uploads are
kept for a short while instead of being sent again.
"""
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

FOLDER = Path(tempfile.gettempdir()) / "printscan-uploads"
KEEP_FOR = 1800                  # seconds an upload is kept after it was last used
KEEP_UPLOADS = 80                # and never more than this many, or this many bytes
KEEP_BYTES = 1024 ** 3
ID_RE = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
# Programs that read people's files run as "lp", like the print system's own filters, never as root.
AS_LP = {"user": "lp", "group": "lp", "extra_groups": []} if os.getuid() == 0 else {}


def run(*command, timeout=120):
    """Run a program on an uploaded file, without root rights."""
    return subprocess.run([str(c) for c in command], timeout=timeout, capture_output=True, **AS_LP,
                          env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "TMPDIR": tempfile.gettempdir(), "LANG": "C.UTF-8"})


def new_folder():
    """(id, folder) for one upload. Only root and lp can look inside."""
    sweep()
    FOLDER.mkdir(mode=0o711, exist_ok=True)
    upload = secrets.token_urlsafe(24)
    folder = FOLDER / upload
    folder.mkdir()
    if AS_LP:
        shutil.chown(folder, group="lp")
    folder.chmod(0o770)
    return upload, folder


def keep(folder, path, filename, owner):
    (folder / "upload.json").write_text(json.dumps({"path": str(path), "filename": filename, "owner": owner}))


def find(upload, owner):
    """The kept upload, or None if it's gone or belongs to someone else."""
    if not ID_RE.match(upload or ""):
        return None
    folder = FOLDER / upload
    try:
        kept = json.loads((folder / "upload.json").read_text())
        if not hmac.compare_digest(kept["owner"], owner) or time.time() - folder.stat().st_mtime > KEEP_FOR:
            return None
        os.utime(folder)
    except (OSError, ValueError, KeyError):
        return None
    return {"id": upload, "folder": folder, "path": Path(kept["path"]), "filename": kept["filename"]}


def drop(folder):
    shutil.rmtree(folder, ignore_errors=True)


def sweep():
    """Delete old uploads, and the oldest ones when there are too many."""
    found = []
    for folder in FOLDER.glob("*"):
        try:
            size = sum(f.stat().st_size for f in folder.rglob("*") if f.is_file())
            found.append((folder.stat().st_mtime, size, folder))
        except OSError:
            continue                     # another worker just deleted it
    total = 0
    for i, (used, size, folder) in enumerate(sorted(found, key=lambda x: x[0], reverse=True)):
        total += size
        if time.time() - used > KEEP_FOR or i >= KEEP_UPLOADS or (i and total > KEEP_BYTES):
            drop(folder)


def start(*also):
    """Delete old uploads in the background too, so they don't stay until the next one. also: more to clean up."""
    def loop():
        while True:
            time.sleep(300)
            for clean in (sweep, *also):
                clean()
    threading.Thread(target=loop, daemon=True).start()
