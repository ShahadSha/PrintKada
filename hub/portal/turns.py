"""Print jobs that aren't finished on paper yet, kept so they can go on later.

turns: both sides on a printer that can't turn the paper. The hub prints the fronts, someone
turns the stack over, and the hub prints the backs. That can take a while, and people close
the page or tap somewhere else meanwhile. So the rest of the job is kept here, not in the page.

sent: what the Print page has sent. Only a note about the pages, without the document, until
someone stops the job; then the document is fetched from the print system and kept as well.

A job is a folder with what's known about it, and it belongs to the browser that sent it, or
to the account that was signed in.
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

DATA = Path(store.DB_PATH).parent                  # outside the container, so an update doesn't lose it
KEEP_FOR = 86400                                   # seconds since something was last printed from it
KEEP_BYTES = 1024 ** 3
ID_RE = re.compile(r"[A-Za-z0-9_-]{16,64}")


class Kept:
    def __init__(self, name, most):
        self.folder, self.most = DATA / name, most

    def new(self, source=None, **values):
        """Keep a job. values: owners, printer, filename, options and whatever else is needed to go on."""
        self.sweep()
        self.folder.mkdir(mode=0o700, exist_ok=True)
        job = secrets.token_urlsafe(16)
        (self.folder / job).mkdir(mode=0o700)
        try:
            if source:
                shutil.copyfile(source, self.document(job))
            self.write(job, values)
        except BaseException:
            self.drop(job)
            raise
        return job

    def write(self, job, record):
        tmp = self.folder / job / "turn.new"
        tmp.write_text(json.dumps({k: v for k, v in record.items() if k != "id"}))
        tmp.replace(self.folder / job / "turn.json")
        os.utime(self.folder / job)

    def read(self, job, owners):
        """The job, or None if it's finished, too old or someone else's."""
        if not ID_RE.fullmatch(job or ""):
            return None
        try:
            if time.time() - (self.folder / job).stat().st_mtime > KEEP_FOR:
                return None
            record = json.loads((self.folder / job / "turn.json").read_text())
        except (OSError, ValueError):
            return None
        return {**record, "id": job} if set(record["owners"]) & set(owners) else None

    def mine(self, owners):
        """This browser's jobs, newest first."""
        try:
            found = sorted(((e.stat().st_mtime, e.name) for e in os.scandir(self.folder)), reverse=True) if owners else []
        except OSError:
            return []
        return [r for r in (self.read(name, owners) for _, name in found) if r]

    @contextmanager
    def locked(self, job):
        """One step at a time, also when the button is pressed twice or in two tabs."""
        try:
            lock = open(self.folder / job / "lock", "w")
        except OSError:                                # finished a moment ago
            yield
            return
        with lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def document(self, job):
        return self.folder / job / "document.pdf"

    def drop(self, job):
        shutil.rmtree(self.folder / job, ignore_errors=True)

    def sweep(self):
        """Delete forgotten jobs, and the oldest ones when there are too many."""
        found = []
        for folder in self.folder.glob("*"):
            try:
                found.append((folder.stat().st_mtime, sum(f.stat().st_size for f in folder.iterdir()), folder.name))
            except OSError:
                continue
        total = 0
        for i, (used, size, name) in enumerate(sorted(found, reverse=True)):
            total += size
            if time.time() - used > KEEP_FOR or i >= self.most or (i and total > KEEP_BYTES):
                self.drop(name)


turns, sent = Kept("turns", 40), Kept("sent", 300)
