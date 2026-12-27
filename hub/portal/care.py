"""Nozzle care: print a small color page now and then so an inkjet doesn't clog.

Each printer has its own schedule (Admin → Printers), off until someone turns it on.
To save paper, one sheet can be used several times: each page prints in the next
free part of it. After a page, the Admin page asks how it looks and helps with cleaning.
"""
import fcntl
import os
import re
import sqlite3
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timedelta

import cups

import store

CHECK_EVERY = 300                # seconds between checks
JOB_NAME = "Nozzle care"
PARTS = {1: 1, 2: 1, 4: 1, 8: 2, 12: 3}      # pages on one sheet: columns they're printed in
MAX_ROUNDS = 3                   # cleanings in a row before it says to let the printer rest
COMMANDS = {"clean": ("Clean", "Clean all"), "selftest": ("PrintSelfTestPage", "PrintSelfTestPage")}


def init():
    with store.db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS care (
                       printer    TEXT PRIMARY KEY,
                       enabled    INTEGER NOT NULL DEFAULT 0,
                       every_days INTEGER NOT NULL DEFAULT 7,
                       only_idle  INTEGER NOT NULL DEFAULT 1,  -- skip it when the printer was used anyway
                       hour_from  INTEGER NOT NULL DEFAULT 10,
                       hour_to    INTEGER NOT NULL DEFAULT 18,
                       parts      INTEGER NOT NULL DEFAULT 1,  -- pages printed on one sheet
                       next_part  INTEGER NOT NULL DEFAULT 1,
                       started    REAL NOT NULL DEFAULT 0,     -- when it was switched on
                       last_print REAL NOT NULL DEFAULT 0,     -- anything printed on this printer
                       last_care  REAL NOT NULL DEFAULT 0,
                       tried      REAL NOT NULL DEFAULT 0,
                       job        INTEGER,                     -- sent, not finished yet
                       error      TEXT NOT NULL DEFAULT '',
                       step       TEXT NOT NULL DEFAULT '',    -- what to ask: look, clean, test, rest, manual
                       rounds     INTEGER NOT NULL DEFAULT 0)  -- cleanings since the last good page
                  """)
        have = {r["name"] for r in c.execute("PRAGMA table_info(care)")}
        for name, kind in (("step", "TEXT NOT NULL DEFAULT ''"), ("rounds", "INTEGER NOT NULL DEFAULT 0")):
            if name not in have:
                try:
                    c.execute(f"ALTER TABLE care ADD COLUMN {name} {kind}")
                except sqlite3.OperationalError as e:      # the other worker was faster
                    if "duplicate" not in str(e):
                        raise


DEFAULTS = {"enabled": 0, "every_days": 7, "only_idle": 1, "hour_from": 10, "hour_to": 18, "parts": 1,
            "next_part": 1, "started": 0, "last_print": 0, "last_care": 0, "tried": 0, "job": None, "error": "",
            "step": "", "rounds": 0}


def get(printer):
    with store.db() as c:
        row = c.execute("SELECT * FROM care WHERE printer=?", (printer,)).fetchone()
    return dict(row) if row else {"printer": printer, **DEFAULTS}


def update(printer, **values):
    with store.db() as c:
        c.execute("INSERT OR IGNORE INTO care(printer) VALUES (?)", (printer,))
        c.execute(f"UPDATE care SET {', '.join(k + '=?' for k in values)} WHERE printer=?", (*values.values(), printer))


def forget(printer):
    with store.db() as c:
        c.execute("DELETE FROM care WHERE printer=?", (printer,))


def next_due(row):
    """When the next page is planned (epoch seconds): that many days on the calendar after the last one, whatever
    the time was, at the start of the allowed hours. One that was canceled or failed is tried again the next day."""
    def later(since, days):
        return (datetime.fromtimestamp(since) + timedelta(days=days)).replace(
            hour=row["hour_from"], minute=0, second=0, microsecond=0).timestamp()
    due = later(max(row["started"], row["last_care"], row["last_print"] if row["only_idle"] else 0), row["every_days"])
    return max(due, later(row["tried"], 1)) if row["error"] else due


def is_due(row, now):
    return now >= next_due(row) and row["hour_from"] <= datetime.fromtimestamp(now).hour < row["hour_to"]


# ----------------------------------------------------------------- page ---
def media_points(name):
    """'iso_a4_210x297mm' or 'na_letter_8.5x11in' -> width, height in points (A4 if unclear)."""
    m = re.search(r"_([\d.]+)x([\d.]+)(mm|in)$", name or "")
    if not m:
        return 595.0, 842.0
    unit = 72 / 25.4 if m.group(3) == "mm" else 72
    return float(m.group(1)) * unit, float(m.group(2)) * unit


def layouts(width, height):
    """How many pages fit on one sheet, with room for full-size color blocks: {pages: columns}."""
    fits = {}
    for parts, columns in PARTS.items():
        if parts == 1 or (height / (parts // columns) >= 150 and (width - 72) / columns >= 150):
            fits[parts] = columns
    return fits


def page_pdf(width, height, part, parts, when):
    """One page with four color blocks in the given part of the sheet; the rest stays empty.

    The blocks are an inch tall where they fit, about the height of a print head, so
    every nozzle gets used, and narrow, so it takes little ink.
    """
    columns = PARTS[parts]
    row, column = divmod(part - 1, columns)
    slot = height / (parts // columns)
    margin = min(36, width * .1)
    cell = (width - 2 * margin) / columns
    left = margin + column * cell
    top = height - row * slot - min(36, slot * .15)
    size = min(8, cell / 22)
    block = min(80, slot * .5)
    wide = min(40, cell / 5)
    lines = [f"Nozzle care {when}  ({part} of {parts})"]
    if part < parts:
        lines.append("Keep. Load the same way round next time.")
    out = ["BT /F1 %.1f Tf 0 g" % size]
    out += ["1 0 0 1 %.1f %.1f Tm (%s) Tj" % (left, top - size * (1 + 1.4 * i), re.sub(r"([()\\])", r"\\\1", t))
            for i, t in enumerate(lines)]
    out.append("ET")
    y = top - size * 4 - block
    # RGB, not CMYK: drivers turn these into the pure ink, CMYK gets color-managed into a mix.
    for i, rgb in enumerate(("0 0 0", "0 1 1", "1 0 1", "1 1 0")):
        out.append("%s rg %.1f %.1f %.1f %.1f re f" % (rgb, left + i * wide * 1.15, y, wide, block))
    stream = "\n".join(out).encode("latin-1")
    objects = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
               b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 %.2f %.2f]/Contents 4 0 R"
               b"/Resources<</Font<</F1 5 0 R>>>>>>" % (width, height),
               b"<</Length %d>>stream\n" % len(stream) + stream + b"\nendstream",
               b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    pdf, offsets = b"%PDF-1.4\n", []
    for n, obj in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf += b"%d 0 obj\n" % n + obj + b"\nendobj\n"
    xref = len(pdf)
    pdf += b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return pdf + b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % xref


# ------------------------------------------------------------- printing ---
def _lp(printer, title, data, *options):
    with tempfile.NamedTemporaryFile(prefix="care-") as f:
        f.write(data)
        f.flush()
        p = subprocess.run(["lp", "-U", "nozzle-care", "-d", printer, "-t", title, *options, f.name],
                           capture_output=True, text=True, timeout=30)
    m = re.search(r"-(\d+) \(", p.stdout)
    if p.returncode or not m:
        raise RuntimeError((p.stderr or p.stdout).strip() or "CUPS didn't accept the page")
    return int(m.group(1))


def abilities(c, printer):
    """What this printer can do: the COMMANDS its driver supports, and pages per sheet on its paper."""
    try:
        a = c.getPrinterAttributes(printer, requested_attributes=["printer-commands", "media-default"])
    except cups.IPPError:
        a = {}
    have = a.get("printer-commands") or []
    have = have.split(",") if isinstance(have, str) else have
    return ([k for k, (name, _) in COMMANDS.items() if name in have],
            list(layouts(*media_points(a.get("media-default")))))


def commands(c, printer):
    return abilities(c, printer)[0]


def run_command(printer, key):
    return _lp(printer, "Clean print heads" if key == "clean" else "Self test page",
               f"#CUPS-COMMAND\n{COMMANDS[key][1]}\n".encode())


def send(c, printer):
    """Print the next page now. Returns the job number, or None when one is already on its way."""
    row = get(printer)
    if row["job"] is not None:
        return None
    now = time.time()
    with store.db() as db:                   # only one worker may win this
        db.execute("INSERT OR IGNORE INTO care(printer) VALUES (?)", (printer,))
        if db.execute("UPDATE care SET job=0, tried=?, error='', step='' WHERE printer=? AND job IS NULL",
                      (now, printer)).rowcount != 1:
            return None
    try:
        media = c.getPrinterAttributes(printer, requested_attributes=["media-default"]).get("media-default")
        size = media_points(media)
        parts = max(n for n in layouts(*size) if n <= row["parts"])
        if parts != row["parts"]:            # the paper size was changed to a smaller one
            row.update(parts=parts, next_part=1)
            update(printer, parts=parts, next_part=1)
        pdf = page_pdf(*size, row["next_part"], parts, time.strftime("%Y-%m-%d"))
        job = _lp(printer, JOB_NAME, pdf, "-n", "1", "-o", "sides=one-sided", "-o", "print-scaling=none")
    except (cups.IPPError, RuntimeError, OSError, subprocess.SubprocessError) as e:
        update(printer, job=None, error=str(e)[:200] or "The page couldn't be sent")
        raise RuntimeError(str(e)) from e
    update(printer, job=job)
    return job


def answer(c, printer, do):
    """One click in the "did it print well?" helper. Returns a message to show, or None."""
    row, can = get(printer), commands(c, printer)
    if do in ("good", "dismiss"):
        update(printer, step="", rounds=0)
        return "Good. Nothing else to do." if do == "good" else None
    if do == "bad":
        update(printer, step="manual" if "clean" not in can else "rest" if row["rounds"] >= MAX_ROUNDS else "clean")
        return None
    if do == "clean":
        with store.db() as db:               # a double click must not clean twice
            if db.execute("UPDATE care SET step='test', rounds=rounds+1 WHERE printer=? AND step='clean' AND rounds<?",
                          (printer, MAX_ROUNDS)).rowcount != 1:
                return None
        try:
            run_command(printer, "clean")
        except RuntimeError:
            update(printer, step="clean", rounds=row["rounds"])
            raise
        return f"Cleaning the print heads of {printer}."
    if do == "check" and row["step"] in ("test", "rest"):
        rounds = 0 if row["step"] == "rest" else row["rounds"]
        if "selftest" in can:
            run_command(printer, "selftest")
            update(printer, step="look", rounds=rounds)
        elif send(c, printer):               # asks once that page is done
            update(printer, rounds=rounds)
        else:
            return None
        return f"Test page sent to {printer}."
    return None


def _jobs(c, which):
    attrs = ["job-id", "job-name", "job-printer-uri", "job-state", "time-at-completed"]
    return c.getJobs(which_jobs=which, requested_attributes=attrs)


def refresh(c):
    """Note what was printed since the last look (CUPS only keeps its job list for a day)."""
    with store.db() as db:
        rows = [dict(r) for r in db.execute("SELECT * FROM care")]
    if not rows:
        return {}, set()
    active, done = _jobs(c, "not-completed"), _jobs(c, "completed")
    queue = lambda a: a.get("job-printer-uri", "").rsplit("/", 1)[-1]
    for row in rows:
        new = {}
        printed = [a.get("time-at-completed") or 0 for a in done.values()
                   if queue(a) == row["printer"] and a.get("job-state") == 9]
        if printed and max(printed) > row["last_print"]:
            new["last_print"] = max(printed)
        job = row["job"]
        if job is not None and job not in active:
            a = done.get(job, {})
            # A rebuilt container starts counting jobs from 1 again: make sure it's ours.
            # (CUPS may leave out private details such as the job's name.)
            ours = (queue(a) == row["printer"] and a.get("job-name", JOB_NAME) == JOB_NAME
                    and (a.get("time-at-completed") or 0) >= row["tried"] - 60)
            if ours and a.get("job-state") == 9:
                new.update(job=None, step="look", last_care=a.get("time-at-completed") or time.time(),
                           next_part=row["next_part"] % row["parts"] + 1)
            elif job or time.time() - row["tried"] > 120:      # 0: another worker is sending it
                new.update(job=None, error="The last page was canceled or didn't print")
        if new:
            # Both workers may be here at once, and a new page may have been sent since:
            # only write if this row's job is still the one looked at.
            with store.db() as db:
                db.execute(f"UPDATE care SET {', '.join(k + '=?' for k in new)} WHERE printer=? AND job IS ?",
                           (*new.values(), row["printer"], job))
            row.update(get(row["printer"]))
    return {r["printer"]: r for r in rows}, {queue(a) for a in active.values()}


def check(c, now=None):
    """Print the pages that are due. Returns the printers it sent one to."""
    now = now or time.time()
    rows, busy = refresh(c)
    printers = c.getPrinters() if any(r["enabled"] for r in rows.values()) else {}
    sent = []
    for name, row in rows.items():
        p = printers.get(name)
        # Not when something is waiting already: a printer that's off would collect a pile.
        if not row["enabled"] or p is None or name in busy or row["job"] is not None:
            continue
        if p.get("printer-state") == 5 or p.get("printer-is-accepting-jobs") is False or not is_due(row, now):
            continue
        try:
            if send(c, name):
                sent.append(name)
        except RuntimeError as e:
            print(f"[portal] nozzle care page for {name} failed: {e}", flush=True)
    return sent


def start(connect, *also):
    """Run check() in the background, in only one of the gunicorn workers. also: more to do each time."""
    def loop():
        lock = open(os.path.join(os.path.dirname(store.DB_PATH), "care.lock"), "w")
        fcntl.flock(lock, fcntl.LOCK_EX)     # waits; taken over if the other worker dies
        while True:
            for work in (check, *also):
                try:
                    work(connect())
                except Exception as e:       # CUPS restarting, for example: try again next time
                    print(f"[portal] {work.__module__}.{work.__name__} failed: {e}", flush=True)
            time.sleep(CHECK_EVERY)
    threading.Thread(target=loop, daemon=True).start()


# ------------------------------------------------------------- settings ---
def split_days(days):
    """14 -> (2, 'weeks'), for the form."""
    for unit, n in (("months", 30), ("weeks", 7)):
        if days % n == 0:
            return days // n, unit
    return days, "days"


def parse_form(form):
    """Settings from the Admin form; ValueError with a readable message when something's off."""
    try:
        days = int(form.get("every", "")) * {"days": 1, "weeks": 7, "months": 30}[form.get("unit", "")]
        start_h, end_h, parts = int(form["hour_from"]), int(form["hour_to"]), int(form["parts"])
    except (KeyError, ValueError):
        raise ValueError("Enter how often to print as a whole number.") from None
    if not 1 <= days <= 365:
        raise ValueError("Choose between 1 day and 1 year.")
    if not 0 <= start_h < end_h <= 24:
        raise ValueError("The end time has to be later than the start time.")
    if parts not in PARTS:
        raise ValueError("Pick how often to use a sheet from the list.")
    return {"enabled": 1 if form.get("enabled") else 0, "every_days": days, "hour_from": start_h, "hour_to": end_h,
            "parts": parts, "only_idle": 0 if form.get("when") == "always" else 1}


def save(printer, values):
    row = get(printer)
    if values["enabled"] and not row["enabled"]:
        values.update(started=time.time(), error="")
    if values["parts"] != row["parts"]:
        values["next_part"] = 1              # the half-used sheet no longer fits the new layout
    update(printer, **values)


def view(row, now=None):
    """What the pages show about one printer's schedule."""
    now = now or time.time()
    fmt = lambda t: time.strftime("%a %b %d", time.localtime(t)) if t else ""
    due = next_due(row) if row["enabled"] else 0
    planned = max(due, now) if due else 0
    if due and due < now and datetime.fromtimestamp(now).hour >= row["hour_to"]:
        planned = (datetime.fromtimestamp(now) + timedelta(days=1)).timestamp()      # too late for today
    every, unit = split_days(row["every_days"])
    label = f"every {unit[:-1]}" if every == 1 else f"every {every} {unit}"
    return {**row, "every": every, "unit": unit, "label": label, "waiting": row["job"] is not None,
            "max_rounds": MAX_ROUNDS,
            "next_str": "today" if due and fmt(planned) == fmt(now) and planned < now + 86400 else fmt(planned),
            "last_print_str": fmt(max(row["last_print"], row["last_care"])), "last_care_str": fmt(row["last_care"]),
            # Remind people to load the part-used sheet, from a day before it's needed.
            "load_sheet": bool(row["enabled"] and row["next_part"] > 1 and row["job"] is None and due - now < 86400)}
