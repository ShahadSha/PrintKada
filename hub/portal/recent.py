"""Files that were printed, kept for a while so they can be printed again without uploading them ("Print again").

Every file is a folder with the file and what's known about it. It belongs to the account that
was signed in, or else to the browser that sent it, and nobody else sees it. An admin chooses how
long files are kept (Admin → Printers → Print again), or switches it off.
"""
import fcntl
import json
import re
import secrets
import shutil
import time
from contextlib import contextmanager
from pathlib import Path

import store

DATA = Path(store.DB_PATH).parent
FOLDER = DATA / "recent"
CHOICES, USUAL = (0, 1, 7, 30), 7                # days; 0: nothing is kept
PINNED_FOR = 365                                 # days since it was last printed: its browser may be long gone
MOST = 40                                        # for each person, not counting pinned ones
KEEP_BYTES, PINNED_BYTES, LEAVE_FREE = 2 * 1024 ** 3, 1024 ** 3, 2 * 1024 ** 3
# What the Print page can show without the hub's help. Everything else has been converted to PDF by then.
KINDS = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".gif": "image/gif", ".bmp": "image/bmp"}
ID_RE = re.compile(r"[A-Za-z0-9_-]{16,64}")


def keep_days():
    try:
        days = int(store.setting("keep_days", USUAL))
    except ValueError:
        return USUAL
    return days if days in CHOICES else USUAL


@contextmanager
def locked():
    with open(DATA / "recent.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def write(record):
    folder = FOLDER / record["id"]
    tmp = folder / "about.new"
    tmp.write_text(json.dumps({k: v for k, v in record.items() if k != "id"}))
    tmp.replace(folder / "about.json")


def read(name):
    try:
        return {**json.loads((FOLDER / name / "about.json").read_text()), "id": name}
    except (OSError, ValueError):
        return None


def everything():
    """All files, the last printed first."""
    names = [p.name for p in FOLDER.glob("*")]
    return sorted((r for r in map(read, names) if r), key=lambda r: -r["at"])


def too_old(record, days):
    return not days or time.time() - record["at"] > (PINNED_FOR if record["pinned"] else days) * 86400


def mine(owner):
    days = keep_days()
    return [r for r in everything() if r["owner"] == owner and not too_old(r, days)] if owner and days else []


def find(name, owner):
    """One file, or None if it's gone or someone else's."""
    record = read(name) if owner and ID_RE.fullmatch(name or "") else None
    return record if record and record["owner"] == owner and not too_old(record, keep_days()) else None


def path(record):
    return FOLDER / record["id"] / record["file"]


def keep(owner, source, filename, digest, again, was=None):
    """Keep a file that was just printed. again: the settings to print it with next time. was: it was printed from here."""
    kind, size = source.suffix.lower(), source.stat().st_size
    if not keep_days() or kind not in KINDS:
        return
    with locked():
        same = was and find(was, owner) or next((r for r in mine(owner) if (r["digest"], r["filename"]) == (digest, filename)), None)
        if same:
            write({**same, "at": time.time(), "again": again})
        elif size <= KEEP_BYTES and shutil.disk_usage(DATA).free > LEAVE_FREE + size:
            FOLDER.mkdir(mode=0o700, exist_ok=True)
            name = secrets.token_urlsafe(16)
            (FOLDER / name).mkdir(mode=0o700)
            try:
                shutil.copyfile(source, FOLDER / name / ("file" + kind))
                write({"id": name, "owner": owner, "filename": filename, "file": "file" + kind, "size": size, "digest": digest,
                       "at": time.time(), "pinned": False, "again": again})
            except BaseException:
                drop(name)
                raise
    sweep()


def pin(name, owner, on):
    """False if there's no room for more pinned files."""
    with locked():
        record = find(name, owner)
        if record and on and not record["pinned"] and record["size"] + sum(r["size"] for r in everything() if r["pinned"]) > PINNED_BYTES:
            return False
        if record:
            write({**record, "pinned": on})
    return True


def drop(name):
    shutil.rmtree(FOLDER / name, ignore_errors=True)


def drop_owner(owner):
    with locked():
        for r in everything():
            if r["owner"] == owner:
                drop(r["id"])


def usage():
    found = everything()
    return {"files": len(found), "bytes": sum(r["size"] for r in found)}


def sweep():
    """Delete what is too old, and the oldest files when there are too many."""
    if not FOLDER.is_dir():
        return
    with locked():
        days, found, count = keep_days(), everything(), {}
        known, total = {r["id"] for r in found}, sum(r["size"] for r in found if r["pinned"])
        for p in FOLDER.glob("*"):
            if p.name not in known:                  # half written when the hub was stopped
                drop(p.name)
        for r in found:
            if not r["pinned"]:
                count[r["owner"]] = count.get(r["owner"], 0) + 1
                total += r["size"]
            if too_old(r, days) or (not r["pinned"] and (count[r["owner"]] > MOST or total > KEEP_BYTES)):
                drop(r["id"])
