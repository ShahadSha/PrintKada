"""Backup and restore: the hub's settings in one zip file (Admin → Backup).

In it: printers with their drivers' settings, accounts, nozzle care schedules, page counts, which
scanners people see, who owns which private scan, and the drivers added to the hub.
Not in it: the scans themselves, and .env with the admin password.

A backup holds password hashes and printer addresses, and driver scripts that run as
root when restored: only admins get here, and only their own backups belong here.
"""
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
import zipfile
import zlib
from pathlib import Path

import care
import counter
import recent
import scanproxy
import store

FORMAT = 1
CUPS = Path("/etc/cups")
DRIVERS = Path(os.environ.get("DRIVERS_DIR", "/drivers"))
DATA = Path(store.DB_PATH).parent
BEFORE = DATA / "before-restore.zip"             # the settings a restore replaced
CONFS = ("printers.conf", "classes.conf", "cupsd.conf", "lpoptions")
DRIVER_KINDS = {"debs": r"\.deb", "ppd": r"\.ppd(\.gz)?", "scripts": r"\.sh"}
ALLOWED = re.compile(r"manifest\.json|portal\.json|cups/(printers\.conf|classes\.conf|cupsd\.conf|lpoptions)"
                     r"|cups/ppd/[A-Za-z0-9_-]{1,127}\.ppd|drivers/apt-packages\.txt"
                     r"|drivers/(debs/[\w.+~-]{1,200}\.deb|ppd/[\w.+~-]{1,200}\.ppd(\.gz)?|scripts/[\w.+~-]{1,200}\.sh)", re.I)
SMALL, LARGE = 12 * 1024 ** 2, 2 * 1024 ** 3      # settings files; all driver files together
PACKAGE = re.compile(r"[a-z0-9][a-z0-9+.:-]+")
USERNAME = re.compile(r"[a-z0-9][a-z0-9._-]{1,31}")
CARE_SETTINGS = {"enabled": (0, 1), "every_days": (1, 366), "only_idle": (0, 1), "hour_from": (0, 23), "hour_to": (1, 24), "parts": (1, 64)}


class BackupProblem(Exception):
    """The message is shown to the admin."""


# -------------------------------------------------------------- making one ---
def printer_names(conf):
    return re.findall(r"^<(?:Default)?Printer ([^>\s]+)>", conf, re.M)


def read(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def settings():
    """{name in the zip: content} of everything except driver files."""
    found = {f"cups/{name}": read(CUPS / name) for name in CONFS}
    found.update({f"cups/ppd/{p.name}": read(p) for p in sorted((CUPS / "ppd").glob("*.ppd"))})
    found["drivers/apt-packages.txt"] = read(DRIVERS / "apt-packages.txt")
    with store.db() as c:
        portal = {table: [dict(r) for r in c.execute(f"SELECT * FROM {table}")] for table in ("users", "files", "care")}
    shown = scanproxy.shown_keys()
    portal["scanners"] = None if shown is None else sorted(shown)
    portal["keep_days"] = recent.keep_days()
    portal["counter"] = counter.export()
    found["portal.json"] = json.dumps(portal, indent=1).encode()
    return {k: v for k, v in found.items() if v is not None and ALLOWED.fullmatch(k)}


def driver_files():
    return [p for kind, ending in DRIVER_KINDS.items() for p in sorted((DRIVERS / kind).glob("*"))
            if p.is_file() and ALLOWED.fullmatch(f"drivers/{kind}/{p.name}")]


def write(file, with_drivers=True):
    parts = settings()
    manifest = {"app": "printkada", "format": FORMAT, "made": time.time(),
                "printers": printer_names(parts.get("cups/printers.conf", b"").decode(errors="replace"))}
    with zipfile.ZipFile(file, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest, indent=1))
        for name, content in parts.items():
            z.writestr(name, content)
        for p in driver_files() if with_drivers else []:
            z.write(p, f"drivers/{p.parent.name}/{p.name}", None if p.suffix == ".sh" else zipfile.ZIP_STORED)


def make():
    """An open file with the backup, gone from the disk when it's closed."""
    out = tempfile.TemporaryFile()
    write(out)
    out.seek(0)
    return out


def last_replaced():
    """When the last restore happened, for the Admin page."""
    try:
        return time.strftime("%b %-d, %Y %H:%M", time.localtime(BEFORE.stat().st_mtime))
    except OSError:
        return None


# ----------------------------------------------------------- checking one ---
def rows(portal, table, **columns):
    """The rows of a table, or BackupProblem if anything in it isn't what the hub writes."""
    found = portal.get(table)
    if not isinstance(found, list) or not all(isinstance(r, dict) for r in found):
        raise ValueError(table)
    for r in found:
        for name, fits in columns.items():
            if not fits(r.get(name)):
                raise ValueError(f"{table}.{name}")
    return found


def text(pattern):
    return lambda v: isinstance(v, str) and re.fullmatch(pattern, v) is not None


def number(low, high):
    return lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and low <= v <= high


def open_backup(file):
    """(zip, {name: content} without driver files, portal) after checking all of it. Changes nothing."""
    try:
        z = zipfile.ZipFile(file)
        infos = [i for i in z.infolist() if not i.is_dir()]
        names = [i.filename for i in infos]
        if "manifest.json" not in names or "portal.json" not in names or len(set(names)) != len(names) \
                or not all(ALLOWED.fullmatch(n) for n in names):
            raise ValueError("not our files")
        driver = [i for i in infos if re.match(r"drivers/\w+/", i.filename)]
        if any(i.file_size > SMALL for i in infos if i not in driver) or sum(i.file_size for i in driver) > LARGE or len(infos) > 5000:
            raise ValueError("too large")
        if z.testzip():
            raise zipfile.BadZipFile("damaged")
        parts = {i.filename: z.read(i) for i in infos if i not in driver}
        manifest, portal = json.loads(parts["manifest.json"]), json.loads(parts["portal.json"])
        if manifest.get("app") not in ("printkada", "printscan-hub") or not isinstance(manifest.get("format"), int):
            raise ValueError("not ours")
        if manifest["format"] > FORMAT:
            raise BackupProblem("This backup was made by a newer version of the hub. Update this hub first.")
        rows(portal, "users", username=text(USERNAME.pattern), pw_hash=text(r"(scrypt|pbkdf2):[^\s]{20,400}"), created=number(0, 1e11))
        rows(portal, "files", name=text(r"[^/\x00]{1,255}"), owner=text(r"[bu]:[^\x00]{1,100}"), created=number(0, 1e11))
        rows(portal, "care", printer=text(r"[A-Za-z0-9_-]{1,127}"), next_part=number(1, 64), **{k: number(*v) for k, v in CARE_SETTINGS.items()})
        if portal.get("keep_days", 0) not in recent.CHOICES:         # backups from before this setting don't have it
            raise ValueError("keep_days")
        counted = portal.get("counter", {"pages": [], "refills": []})
        rows(counted, "pages", printer=text(r"[A-Za-z0-9_-]{1,127}"), month=text(r"\d{4}-(0[1-9]|1[0-2])"), pages=number(0, 1e9))
        rows(counted, "refills", printer=text(r"[A-Za-z0-9_-]{1,127}"), every=number(0, counter.MOST), since=number(0, 1e9),
             remind=number(0, 2e9), refilled=number(0, 1e11))
        shown = portal.get("scanners")
        if shown is not None and not (isinstance(shown, list) and all(isinstance(k, str) and len(k) < 500 for k in shown)):
            raise ValueError("scanners")
        conf = parts.get("cups/printers.conf", b"").decode()
        if len(re.findall(r"^</", conf, re.M)) != len(printer_names(conf)):
            raise ValueError("printers.conf")
    except (zipfile.BadZipFile, zlib.error, EOFError):
        raise BackupProblem("This file is damaged or isn't a backup. Nothing was changed.")
    except (ValueError, KeyError, TypeError, AttributeError, NotImplementedError, RuntimeError, OSError) as e:
        if isinstance(e, BackupProblem):
            raise
        print(f"[portal] backup refused: {type(e).__name__}: {e}", flush=True)
        raise BackupProblem("This isn't a PrintKada backup. Nothing was changed.")
    return z, parts, portal


# -------------------------------------------------------------- restoring ---
def put(path, content, mode, group=None):
    """Write a file in one step, so it's never half there."""
    tmp = path.with_name(f".{path.name}.new")
    tmp.unlink(missing_ok=True)
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
        f.write(content)
    if group and os.getuid() == 0:
        shutil.chown(tmp, "root", group)
    tmp.chmod(mode)
    tmp.replace(path)


def cupsd_conf(content):
    """The backup's cupsd.conf with this hub's port, or None if CUPS wouldn't start with it."""
    current = (CUPS / "cupsd.conf").read_text(errors="replace")
    port = re.search(r"^\s*Port\s+(\d+)", current, re.M)
    wanted = content.decode(errors="replace")
    if port:
        wanted = re.sub(r"^(\s*Port\s+)\d+", rf"\g<1>{port.group(1)}", wanted, flags=re.M)
    if wanted == current:
        return None
    with tempfile.NamedTemporaryFile("w", suffix=".conf", dir=CUPS) as f:
        f.write(wanted)
        f.flush()
        ok = subprocess.run(["cupsd", "-t", "-c", f.name], capture_output=True, timeout=30).returncode == 0
    return wanted.encode() if ok else False


def cups_pids():
    return [int(p) for p in subprocess.run(["pgrep", "-x", "cupsd"], capture_output=True, text=True).stdout.split()]


def use_cups_files(parts, connect):
    """Swap CUPS' settings for these. True when it runs again and has the printers."""
    pids = cups_pids()
    for pid in pids:                             # frozen, so it can't write its own version over them
        os.kill(pid, signal.SIGSTOP)
    try:
        for name, mode in (("printers.conf", 0o600), ("classes.conf", 0o600), ("lpoptions", 0o644), ("cupsd.conf", 0o664)):
            content = parts.get(f"cups/{name}")
            if content is not None:
                put(CUPS / name, content, mode, "root" if name == "cupsd.conf" else "lp")
            elif name != "cupsd.conf":
                (CUPS / name).unlink(missing_ok=True)
        keep = {n.rsplit("/", 1)[1] for n in parts if n.startswith("cups/ppd/")}
        for p in (CUPS / "ppd").glob("*.ppd"):
            if p.name not in keep:
                p.unlink()
        for name in keep:
            put(CUPS / "ppd" / name, parts[f"cups/ppd/{name}"], 0o640, "lp")
    finally:
        for pid in pids:                         # the hub's watchdog starts it again
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    give_up = time.time() + 45
    wanted = set(printer_names(parts.get("cups/printers.conf", b"").decode(errors="replace")))
    answers = 0
    while answers < 6 and time.time() < give_up:
        time.sleep(1)
        if not set(cups_pids()) - set(pids):
            continue
        try:
            if set(connect().getPrinters()) >= wanted:
                return True
            answers += 1
        except Exception:                        # still starting
            pass
    return False


def add_drivers(z, parts, run_hub_driver):
    """Add drivers this hub doesn't have. (number added, True if all could be installed)."""
    added, listed = 0, DRIVERS / "apt-packages.txt"
    lines = lambda s: [w for w in (re.sub(r"#.*|\s", "", line) for line in s.splitlines()) if PACKAGE.fullmatch(w)]
    have = listed.read_text(errors="replace") if listed.exists() else ""
    new = [p for p in dict.fromkeys(lines(parts.get("drivers/apt-packages.txt", b"").decode(errors="replace"))) if p not in lines(have)]
    if new:
        with open(listed, "a") as f:
            f.write(("\n" if have and not have.endswith("\n") else "") + "\n".join(new) + "\n")
        added += len(new)
    for info in z.infolist():
        m = re.fullmatch(r"drivers/(debs|ppd|scripts)/([^/]+)", info.filename)
        if not m or (DRIVERS / m[1] / m[2]).exists():
            continue
        (DRIVERS / m[1]).mkdir(parents=True, exist_ok=True)
        tmp = DRIVERS / m[1] / f".{m[2]}.new"
        with z.open(info) as src, open(tmp, "wb") as dst:
            shutil.copyfileobj(src, dst)
        tmp.replace(DRIVERS / m[1] / m[2])
        added += 1
    if not added:
        return 0, True
    try:
        return added, run_hub_driver("sync")[0] == 0
    except subprocess.TimeoutExpired:
        return added, False


def restore(file, connect, run_hub_driver, save_shown_scanners):
    """Put a backup back. Returns what was done, in sentences, and whether something needs attention."""
    with open(DATA / "restore.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BackupProblem("Another restore is running. Wait for it to finish.")
        z, parts, portal = open_backup(file)
        waiting = "Something is printing or waiting to print. Let it finish or cancel it, then restore. Nothing was changed."
        if connect().getJobs(which_jobs="not-completed"):
            raise BackupProblem(waiting)
        tmp = DATA / ".before-restore.new"
        tmp.unlink(missing_ok=True)
        with open(os.open(tmp, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600), "w+b") as f:
            write(f, with_drivers=False)

        # Drivers first: printers need their filters.
        drivers, installed = add_drivers(z, parts, run_hub_driver)
        if connect().getJobs(which_jobs="not-completed"):         # installing can take minutes
            raise BackupProblem(waiting.replace("Nothing was changed.", "Only drivers were added so far."))
        tmp.replace(BEFORE)
        said, trouble = [], []
        old = {k: v for k, v in settings().items() if k.startswith("cups/")}
        new = {k: v for k, v in parts.items() if k.startswith("cups/")}
        conf = cupsd_conf(new.pop("cups/cupsd.conf")) if "cups/cupsd.conf" in new else None
        if conf:
            new["cups/cupsd.conf"] = conf
        elif conf is False:
            trouble.append("The print system's own settings (cupsd.conf) in the backup don't work here, so this hub's were kept.")
        try:
            fine = use_cups_files(new, connect)
        except OSError as e:                     # a full disk, for example
            print(f"[portal] restore: writing the printers failed: {e}", flush=True)
            fine = False
        if not fine:
            back = use_cups_files(old, connect)
            raise BackupProblem("The print system didn't start with the printers from the backup"
                                + (", so your printers were put back as they were." if back else
                                   " and putting yours back failed too. Restart the hub: docker compose restart hub."))
        printers = printer_names(new.get("cups/printers.conf", b"").decode(errors="replace"))
        said.append(f"{len(printers)} printer{'s' if len(printers) != 1 else ''}" + (f" ({', '.join(printers)})" if printers else ""))

        with store.db() as c:
            for u in portal["users"]:
                c.execute("INSERT INTO users(username, pw_hash, created) VALUES (?,?,?) ON CONFLICT(username) DO UPDATE SET pw_hash=excluded.pw_hash",
                          (u["username"], u["pw_hash"], u["created"]))
            # Only ever adds owners: a scan without one is seen by everybody.
            for r in portal["files"]:
                if os.path.exists(os.path.join(scanproxy.SCANS_DIR, r["name"])):
                    c.execute("INSERT OR IGNORE INTO files(name, owner, created) VALUES (?,?,?)", (r["name"], r["owner"], r["created"]))
            known = {r["printer"] for r in c.execute("SELECT printer FROM care")}
        n = len(portal["users"])
        said.append(f"{n} account{'s' if n != 1 else ''}")

        planned = {r["printer"]: r for r in portal["care"] if r["printer"] in printers}
        for name in known - set(planned):
            care.forget(name)
        for name, r in planned.items():          # the settings; what this hub printed since stays as it is
            care.save(name, {k: int(r[k]) for k in CARE_SETTINGS})
            if name not in known:
                care.update(name, next_part=min(int(r["next_part"]), int(r["parts"])))
        on = sum(1 for r in planned.values() if r["enabled"])
        if on:
            said.append(f"{on} nozzle care schedule{'s' if on != 1 else ''}")
        if "counter" in portal:
            counter.bring_back(portal["counter"], printers)
        if portal.get("scanners") is not None:
            save_shown_scanners(set(portal["scanners"]))
        if "keep_days" in portal:
            store.save_setting("keep_days", portal["keep_days"])
        if drivers:
            said.append(f"{drivers} driver{'s' if drivers != 1 else ''}")
        if not installed:
            trouble.append("Some drivers couldn't be installed. See the driver install log under Printers.")
        return "Restored " + (", ".join(said[:-1]) + " and " + said[-1]) + ".", trouble
