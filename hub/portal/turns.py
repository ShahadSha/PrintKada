"""Both sides on a printer that can't turn the paper: what is still to be printed.

The hub prints the fronts, someone turns the stack over, and the hub prints the backs. That
can take a while, and people close the page or tap somewhere else meanwhile. So the rest of
the job is kept here, not in the page: a folder per job with the document and what comes next.
It belongs to the browser that sent it, or to the account that was signed in.
"""
import fcntl
import json
import os
import re
import secrets
import shutil
import time
from contextlib import contextmanager
from pathlib import Path

import store

FOLDER = Path(store.DB_PATH).parent / "turns"      # outside the container, so an update doesn't lose it
KEEP_FOR = 86400                                   # seconds since something was last printed from it
KEEP_JOBS, KEEP_BYTES = 40, 1024 ** 3
ID_RE = re.compile(r"[A-Za-z0-9_-]{16,64}")


def new(source, **values):
    """Keep a job. values: owners, printer, filename, options and runs, a list of [fronts, backs, sheets]."""
    sweep()
    FOLDER.mkdir(mode=0o700, exist_ok=True)
    turn = secrets.token_urlsafe(16)
    folder = FOLDER / turn
    folder.mkdir(mode=0o700)
    try:
        shutil.copyfile(source, folder / "document.pdf")
        write(turn, {**values, "step": 0, "job": None})
    except BaseException:
        drop(turn)
        raise
    return turn


def write(turn, record):
    tmp = FOLDER / turn / "turn.new"
    tmp.write_text(json.dumps(record))
    tmp.replace(FOLDER / turn / "turn.json")
    os.utime(FOLDER / turn)


def read(turn, owners):
    """The job, or None if it's finished, too old or someone else's."""
    if not ID_RE.fullmatch(turn or ""):
        return None
    try:
        if time.time() - (FOLDER / turn).stat().st_mtime > KEEP_FOR:
            return None
        record = json.loads((FOLDER / turn / "turn.json").read_text())
    except (OSError, ValueError):
        return None
    return {**record, "id": turn} if set(record["owners"]) & set(owners) else None


def mine(owners):
    """This browser's unfinished jobs, newest first."""
    try:
        found = sorted(((e.stat().st_mtime, e.name) for e in os.scandir(FOLDER)), reverse=True) if owners else []
    except OSError:
        return []
    return [r for r in (read(name, owners) for _, name in found) if r]


@contextmanager
def locked(turn):
    """One step at a time, also when the button is pressed twice or in two tabs."""
    try:
        lock = open(FOLDER / turn / "lock", "w")
    except OSError:                                # finished a moment ago
        yield
        return
    with lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def document(turn):
    return FOLDER / turn / "document.pdf"


def drop(turn):
    shutil.rmtree(FOLDER / turn, ignore_errors=True)


def sweep():
    """Delete forgotten jobs, and the oldest ones when there are too many."""
    found = []
    for folder in FOLDER.glob("*"):
        try:
            found.append((folder.stat().st_mtime, sum(f.stat().st_size for f in folder.iterdir()), folder.name))
        except OSError:
            continue
    total = 0
    for i, (used, size, name) in enumerate(sorted(found, reverse=True)):
        total += size
        if time.time() - used > KEEP_FOR or i >= KEEP_JOBS or (i and total > KEEP_BYTES):
            drop(name)
