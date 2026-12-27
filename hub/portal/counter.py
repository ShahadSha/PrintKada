"""Pages printed: how many each printer printed per month, and a reminder to check its ink.

The numbers come from the print system, so they include what other computers and phones print.
Many ink tank printers can't tell how much ink is left. Counting pages since the last refill
is the next best thing: it doesn't measure ink, it only says when to have a look.
"""
import time

import store

KEEP_NOTES = 30 * 86400          # the print system forgets finished jobs after a day
MONTHS_SHOWN = 12
MOST = 100_000                   # pages between two reminders


def init():
    with store.db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS pages (
                       printer TEXT NOT NULL,
                       month   TEXT NOT NULL,              -- 2026-12
                       pages   INTEGER NOT NULL,
                       PRIMARY KEY (printer, month))""")
        c.execute("CREATE TABLE IF NOT EXISTS pages_counted (job TEXT PRIMARY KEY, at REAL NOT NULL)")
        c.execute("""CREATE TABLE IF NOT EXISTS refills (
                       printer  TEXT PRIMARY KEY,
                       every    INTEGER NOT NULL DEFAULT 0,    -- remind after this many pages; 0: never
                       since    INTEGER NOT NULL DEFAULT 0,    -- pages since the last refill
                       remind   INTEGER NOT NULL DEFAULT 0,    -- remind once "since" gets here
                       refilled REAL NOT NULL DEFAULT 0)""")


def refresh(c):
    """Add the jobs that finished since the last look. Both workers may do this at once."""
    # Without "job-id" pycups returns no jobs at all.
    wanted = ["job-id", "job-uuid", "job-state", "job-printer-uri", "time-at-completed", "job-impressions-completed", "job-media-sheets-completed"]
    done = []
    for a in c.getJobs(which_jobs="completed", requested_attributes=wanted).values():
        pages = max(a.get("job-impressions-completed") or 0, a.get("job-media-sheets-completed") or 0)
        printer = a.get("job-printer-uri", "").rsplit("/", 1)[-1]
        if pages > 0 and printer and a.get("job-uuid") and a.get("job-state", 0) >= 7:      # canceled ones used ink too
            done.append((a["job-uuid"], printer, pages, a.get("time-at-completed") or time.time()))
    if not done:
        return
    with store.db() as db:
        for job, printer, pages, at in done:
            # Job numbers can start at 1 again after a reinstall, this id never does.
            if db.execute("INSERT OR IGNORE INTO pages_counted(job, at) VALUES (?,?)", (job, time.time())).rowcount != 1:
                continue
            db.execute("INSERT INTO pages(printer, month, pages) VALUES (?,?,?) ON CONFLICT(printer, month) DO UPDATE SET pages=pages+excluded.pages",
                       (printer, time.strftime("%Y-%m", time.localtime(at)), pages))
            db.execute("INSERT INTO refills(printer, since) VALUES (?,?) ON CONFLICT(printer) DO UPDATE SET since=since+excluded.since", (printer, pages))
        db.execute("DELETE FROM pages_counted WHERE at < ?", (time.time() - KEEP_NOTES,))


def forget(printer):
    with store.db() as c:
        c.execute("DELETE FROM pages WHERE printer=?", (printer,))
        c.execute("DELETE FROM refills WHERE printer=?", (printer,))


def this_month():
    """{printer: pages} so far this month."""
    with store.db() as c:
        return {r["printer"]: r["pages"] for r in c.execute("SELECT printer, pages FROM pages WHERE month=?", (time.strftime("%Y-%m"),))}


def view(printer):
    """What the Admin page shows about one printer."""
    with store.db() as c:
        months = c.execute("SELECT month, pages FROM pages WHERE printer=? ORDER BY month DESC", (printer,)).fetchall()
        row = c.execute("SELECT * FROM refills WHERE printer=?", (printer,)).fetchone()
    r = dict(row) if row else {"every": 0, "since": 0, "remind": 0, "refilled": 0}
    name = lambda m: time.strftime("%B %Y", time.strptime(m, "%Y-%m"))
    return {**r, "now": next((m["pages"] for m in months if m["month"] == time.strftime("%Y-%m")), 0), "total": sum(m["pages"] for m in months),
            "months": [(name(m["month"]), m["pages"]) for m in months[:MONTHS_SHOWN]], "older": len(months) > MONTHS_SHOWN,
            "first": name(months[-1]["month"]) if months else "", "due": bool(r["every"] and r["since"] >= r["remind"]),
            "refilled_str": time.strftime("%b %-d, %Y", time.localtime(r["refilled"])) if r["refilled"] else ""}


def _set(printer, change, *values):
    with store.db() as c:
        c.execute("INSERT OR IGNORE INTO refills(printer) VALUES (?)", (printer,))
        c.execute(f"UPDATE refills SET {change} WHERE printer=?", (*values, printer))


def save(printer, every):
    _set(printer, "every=?, remind=?", every, every)


def refilled(printer):
    _set(printer, "since=0, remind=every, refilled=?", time.time())


def later(printer):
    """Looked, and there is enough left: remind again after a tenth of the pages."""
    _set(printer, "remind=since+MAX(20, every/10)")


# --------------------------------------------------------------- backup ---
def export():
    with store.db() as c:
        return {"pages": [dict(r) for r in c.execute("SELECT * FROM pages")], "refills": [dict(r) for r in c.execute("SELECT * FROM refills")]}


def bring_back(saved, printers):
    """Put numbers from a backup back. Where this hub has counted more in a month, its number stays."""
    with store.db() as c:
        for r in saved["pages"]:
            if r["printer"] in printers:
                c.execute("INSERT INTO pages(printer, month, pages) VALUES (?,?,?) ON CONFLICT(printer, month) DO UPDATE SET pages=MAX(pages, excluded.pages)",
                          (r["printer"], r["month"], int(r["pages"])))
        for r in saved["refills"]:
            if r["printer"] in printers:
                c.execute("""INSERT INTO refills(printer, every, since, remind, refilled) VALUES (?,?,?,?,?) ON CONFLICT(printer) DO UPDATE SET
                             every=excluded.every, since=MAX(since, excluded.since), remind=excluded.remind, refilled=MAX(refilled, excluded.refilled)""",
                          (r["printer"], *(int(r[k]) for k in ("every", "since", "remind")), r["refilled"]))
