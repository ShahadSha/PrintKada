"""PrintScan Hub portal.

Public:  upload a file from any browser and print it (no drivers on the client).
Admin:   add/remove printers, discover devices, install drivers.
"""
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache, wraps
from pathlib import Path

import cups
import requests
from flask import (Flask, Response, abort, flash, get_flashed_messages, has_request_context, redirect,
                   render_template, request, send_file, session, url_for)
from werkzeug.utils import secure_filename

import backup
import care
import counter
import phonescan
import recent
import scanproxy
import scanview
import sheets
import store
from turns import sent, turns
import uploads

ADMIN_USER = os.environ.get("ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
HUB_NAME = os.environ.get("HUB_NAME", "PrintScan Hub")
CUPS_PORT = os.environ.get("CUPS_PORT", "631").strip() or "631"   # where laptops print to
def _env_mb(name, default):
    """Read a size in MB from .env; a typo falls back to the default instead of crashing."""
    raw = os.environ.get(name, "").strip().lower().removesuffix("mb").strip()
    try:
        value = float(raw) if raw else default
        if value <= 0:
            raise ValueError
    except ValueError:
        print(f"[portal] WARNING: {name}={os.environ.get(name)!r} is not a positive number, using {default}", flush=True)
        value = default
    return int(value) if value == int(value) else value


MAX_UPLOAD_MB = _env_mb("MAX_UPLOAD_MB", 200)                 # files sent to print
MAX_DRIVER_UPLOAD_MB = _env_mb("MAX_DRIVER_UPLOAD_MB", 500)   # driver packages (admin)
DRIVERS_DIR = Path(os.environ.get("DRIVERS_DIR", "/drivers"))

PRINTABLE = {".pdf", ".ps", ".txt", ".png", ".jpg", ".jpeg", ".gif", ".tif", ".tiff", ".bmp"}
OFFICE = {".doc", ".docx", ".odt", ".rtf", ".xls", ".xlsx", ".ods", ".csv", ".ppt", ".pptx", ".odp"}
HAS_OFFICE = shutil.which("soffice") is not None
ACCEPTED = PRINTABLE | (OFFICE if HAS_OFFICE else set())

JOB_STATES = {3: "pending", 4: "held", 5: "printing", 6: "stopped",
              7: "canceled", 8: "aborted", 9: "completed"}
PRINTER_STATES = {3: "idle", 4: "printing", 5: "stopped"}
WAITING_RE = re.compile(r"waiting for printer to become|unavailable at this time|not responding|"
                        r"unable to locate printer|is offline", re.I)

NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,127}$")
PAGES_RE = re.compile(r"^\d+(-\d+)?(,\d+(-\d+)?)*$")

def detect_environment():
    """Work out whether USB printers can possibly work in this container.

    Docker Desktop (Windows/macOS) and Docker inside WSL2 run containers in a
    Linux VM. The VM's kernel name gives it away, and the host's USB ports are
    not connected to that VM unless the user attaches them with USB/IP.
    """
    try:
        kernel = Path("/proc/sys/kernel/osrelease").read_text().strip()
    except OSError:
        kernel = ""
    k = kernel.lower()
    if "linuxkit" in k:
        vm = "Docker Desktop"
    elif "microsoft" in k or "wsl" in k:
        vm = "Docker Desktop / WSL2"
    else:
        vm = None
    usb_dir = Path("/sys/bus/usb/devices")
    usb_bus = usb_dir.is_dir() and any(usb_dir.iterdir())
    return {"vm": vm, "kernel": kernel, "usb_bus": usb_bus}


ENVIRONMENT = detect_environment()

HUB_ADDRESS = os.environ.get("HUB_ADDRESS", "").strip()
INBOX = {
    "enabled": bool(os.environ.get("SCAN_INBOX_PASSWORD")),
    "user": os.environ.get("SCAN_INBOX_USER", "scanner"),
    "password": os.environ.get("SCAN_INBOX_PASSWORD", ""),
    "ftp_port": os.environ.get("SCAN_INBOX_FTP_PORT", "21"),
    # Windows owns port 445, so the desktop override turns SMB off.
    "smb": os.environ.get("SCAN_INBOX_SMB", "true").lower() == "true" and not ENVIRONMENT["vm"],
    "smb_port": os.environ.get("SCAN_INBOX_SMB_PORT", "445"),
}

ALLOW_SIGNUP = os.environ.get("ALLOW_SIGNUP", "false").lower() == "true"
USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,31}$")

app = Flask(__name__)
# Hard ceiling for any request; per-page limits are checked in check_limits().
app.config["MAX_CONTENT_LENGTH"] = int(max(MAX_UPLOAD_MB, MAX_DRIVER_UPLOAD_MB) * 1024 * 1024) + 1024 * 1024
def _load_secret_key():
    """Random signing key kept next to the database, shared by all gunicorn workers.
    (It used to be derived from ADMIN_PASSWORD, which let anyone holding a session
    cookie test password guesses offline, and forge cookies if the password was known.)"""
    path = os.path.join(os.path.dirname(store.DB_PATH), "secret_key")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(secrets.token_bytes(32))
    except FileExistsError:
        pass
    for _ in range(50):                     # another worker may still be writing it
        with open(path, "rb") as f:
            key = f.read()
        if len(key) == 32:
            return key
        time.sleep(0.1)
    raise RuntimeError(f"{path} is damaged; delete it and restart")


app.secret_key = _load_secret_key()
app.config.update(SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_HTTPONLY=True,
                  PERMANENT_SESSION_LIFETIME=30 * 86400)

# Before store.init() creates it: no database yet means a brand-new install.
NEW_INSTALL = not os.path.exists(store.DB_PATH)
store.init()
care.init()
counter.init()
app.register_blueprint(scanproxy.bp)
app.register_blueprint(scanview.bp)
app.register_blueprint(phonescan.bp)

_cups_user_lock = threading.Lock()
DRIVER_LIST = "/run/printscan-drivers"        # "name<tab>model" lines, see get_ppds()


# ---------------------------------------------------------------- helpers ---
class CupsDown(RuntimeError):
    """The print system isn't answering, for example while it restarts."""


CUPS_DOWN = "The print system isn't answering right now. Try again in a moment."


def conn():
    try:
        return cups.Connection()
    except RuntimeError as e:
        raise CupsDown(str(e)) from e


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    return session["csrf"]


app.jinja_env.globals["csrf_token"] = csrf_token


@app.url_defaults
def script_versions(endpoint, values):
    """Scripts and icons get the time they were changed in their address, so browsers can keep them until then."""
    if endpoint == "static" and values.get("filename", "").endswith((".js", ".svg", ".png")):
        try:
            values.setdefault("v", int(os.path.getmtime(os.path.join(app.static_folder, values["filename"]))))
        except OSError:
            pass


app.get_send_file_max_age = lambda name: 365 * 86400 if has_request_context() and request.args.get("v") else None


def upload_limit_mb():
    return MAX_DRIVER_UPLOAD_MB if request.endpoint in ("admin_driver_upload", "admin_restore") else MAX_UPLOAD_MB


@app.before_request
def check_limits():
    # Runs before the body is read, so an oversized upload is refused immediately.
    if request.method == "POST" and request.content_length:
        if request.content_length > upload_limit_mb() * 1024 * 1024 + 64 * 1024:  # + form fields
            abort(413)


@app.before_request
def check_csrf():
    # The proxied scan app sends JSON API calls; it's guarded in scanproxy instead.
    if request.method == "POST" and not request.path.startswith("/scan/app/"):
        sent = request.form.get("csrf", "")
        if not sent or not hmac.compare_digest(sent, session.get("csrf", "")):
            abort(400, "Form expired, go back and reload the page.")


@app.context_processor
def inject_globals():
    host = request.host.rsplit(":", 1)[0] if not request.host.startswith("[") else request.host.split("]")[0] + "]"
    return {
        "hub_name": HUB_NAME,
        "scan_url": url_for("scanproxy.scan_app"),
        "signed_in_user": session.get("user"),
        "accounts_on": ALLOW_SIGNUP or store.user_count() > 0,
        "cups_url": f"http://{host}:{CUPS_PORT}",
        "ipp_base": f"http://{host}:{CUPS_PORT}/printers/",
        "env": ENVIRONMENT,
        "inbox": INBOX,
        "unfinished": [] if request.endpoint == "print_page" else unfinished_jobs(),
        "max_mb": MAX_UPLOAD_MB,
        "max_driver_mb": MAX_DRIVER_UPLOAD_MB,
        # Address printers should use to reach the hub ("localhost" is useless to them).
        "hub_address": HUB_ADDRESS or (host if host not in ("localhost", "127.0.0.1", "[::1]") else ""),
    }


def require_admin(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        auth = request.authorization
        ok = (auth is not None and ADMIN_PASSWORD
              and hmac.compare_digest(auth.username or "", ADMIN_USER)
              and hmac.compare_digest(auth.password or "", ADMIN_PASSWORD))
        if not ok:
            return Response("Admin login required", 401,
                            {"WWW-Authenticate": 'Basic realm="PrintScan Hub admin"'})
        return view(*args, **kwargs)
    return wrapper


STATUS_ATTRS = ["marker-names", "marker-levels", "marker-colors", "marker-types",
                "marker-low-levels", "printer-state-reasons", "printer-more-info",
                "printer-make-and-model"]
MARKER_LABELS = {"bk": "Black", "k": "Black", "black": "Black", "c": "Cyan", "cyan": "Cyan",
                 "m": "Magenta", "magenta": "Magenta", "y": "Yellow", "yellow": "Yellow"}
REASON_TEXT = {
    "media-empty": "Out of paper", "media-needed": "Load paper", "media-low": "Paper low",
    "media-jam": "Paper jam", "cover-open": "Cover open", "door-open": "Door open",
    "toner-low": "Toner low", "toner-empty": "Out of toner", "marker-supply-low": "Toner/ink low",
    "marker-supply-empty": "Toner/ink empty", "marker-waste-almost-full": "Waste toner box almost full",
    "marker-waste-full": "Waste toner box full", "developer-low": "Developer low",
    "opc-near-eol": "Drum nearing end of life", "opc-life-over": "Replace drum",
    "input-tray-missing": "Paper tray missing", "output-area-full": "Output tray full",
    "output-area-almost-full": "Output tray almost full", "offline": "Printer offline",
    "connecting-to-device": "Connecting to printer", "fuser-over-temp": "Fuser too hot",
    "interlock-open": "Cover open", "spool-area-full": "Printer memory full",
}
_status_cache = {}


def device_host_port(uri):
    """Host and port of a network device URI, or None for USB/local devices."""
    m = re.match(r"^(ipps?|https?|socket|lpd)://(\[[^\]]+\]|[^/:?]+)(?::(\d+))?", uri)
    if not m:
        return None, None
    default = {"ipp": 631, "ipps": 631, "http": 80, "https": 443, "socket": 9100, "lpd": 515}[m.group(1)]
    return m.group(2), int(m.group(3) or default)


def parse_supplies(a):
    names = a.get("marker-names") or []
    if isinstance(names, str):
        names = [names]
    levels = a.get("marker-levels") or []
    colors = a.get("marker-colors") or []
    lows = a.get("marker-low-levels") or []
    types = a.get("marker-types") or []
    out = []
    for i, n in enumerate(names):
        lvl = levels[i] if i < len(levels) else -1
        color = (colors[i] if i < len(colors) else "") or "#888888"
        color = "#" + color.split("#")[1] if "#" in color else "#888888"  # "#00FFFF#FF00FF" -> first
        low = lows[i] if i < len(lows) else 10
        kind = types[i] if i < len(types) else ""
        out.append({
            "label": MARKER_LABELS.get(n.lower(), n[:1].upper() + n[1:]),
            "level": lvl if lvl >= 0 else None,       # -1/-2 unknown, -3 "some left"
            "some": lvl == -3,
            "low": 0 <= lvl <= low,
            "color": color,
            "black": color.lower() in ("#000000", "#000"),
            "kind": kind.replace("-", " ") if kind not in ("toner", "ink", "ink-cartridge") else "",
        })
    return out


def parse_alerts(reasons):
    if isinstance(reasons, str):
        reasons = [reasons]
    alerts = []
    for r in reasons or []:
        if r in ("none", "paused") or r.startswith("cups-") or r.startswith("com."):
            continue
        sev = "info"
        for suffix, s in (("-error", "error"), ("-warning", "warn"), ("-report", "info")):
            if r.endswith(suffix):
                r, sev = r[: -len(suffix)], s
                break
        else:
            sev = "error" if r in ("media-empty", "media-jam", "cover-open", "door-open",
                                   "toner-empty", "offline", "interlock-open") else "warn"
        if r == "other":
            continue        # vague "other-error" says nothing useful next to a specific alert
        text = REASON_TEXT.get(r, r.replace("-", " ").capitalize())
        existing = next((a for a in alerts if a["text"] == text), None)
        if existing:        # same condition reported twice (e.g. two trays): show once, worst severity
            if ["info", "warn", "error"].index(sev) > ["info", "warn", "error"].index(existing["sev"]):
                existing["sev"] = sev
            continue
        alerts.append({"text": text, "sev": sev})
    return alerts


def input_trays(uri):
    """Per-tray state from printer-input-tray (pycups can't decode it; ipptool can).

    Printers report "media-empty" for the whole printer even when only one tray
    (often the photo tray) is empty; this tells us which one.
    """
    try:
        p = subprocess.run(["ipptool", "-T", "5", "-tv", uri, "get-printer-attributes.test"],
                           capture_output=True, text=True, timeout=12)
    except (subprocess.TimeoutExpired, OSError):
        return []
    m = re.search(r"printer-input-tray \(.*?\) = (.*)", p.stdout)
    if not m:
        return []
    trays = []
    for part in re.split(r",(?=type=)", m.group(1)):
        kv = dict(x.split("=", 1) for x in part.strip().rstrip(";").split(";") if "=" in x)
        if "type" not in kv:
            continue
        try:
            status = int(kv.get("status", "0"))
            feed, xfeed = int(kv.get("mediafeed", "-2")), int(kv.get("mediaxfeed", "-2"))
        except ValueError:
            continue
        if kv.get("type") == "other" and feed < 0:
            continue                      # manual-feed slot / unknown: not a real tray
        # Printer-MIB status bits: 8 = alert, 16 = critical alert; 4/5 = unavailable
        problem = bool(status & 24) or (status & 7) in (4, 5)
        name = kv.get("name", "Tray")
        if 0 < xfeed <= 130000 and 0 < feed <= 180000:   # 5x7 in or smaller
            label = "Photo tray"
        elif name == "InputTray1":
            label = "Main tray"
        else:
            label = re.sub(r"InputTray(\d+)", r"Tray \1", name)
        trays.append({"label": label, "problem": problem})
    return trays


USB_DEVICES = Path("/sys/bus/usb/devices")


def usb_connected(uri):
    """Whether the printer behind a usb:// address is plugged in and switched on. None if that isn't certain:
    some printers call themselves something else on the bus than in their address."""
    parts = urllib.parse.urlsplit(uri)
    serial = urllib.parse.parse_qs(parts.query).get("serial", [""])[0]
    model = urllib.parse.unquote(parts.path).strip("/").lower()
    try:
        devices = list(USB_DEVICES.iterdir())
    except OSError:
        return None

    def read(path):
        try:
            return path.read_text(errors="replace").strip()
        except OSError:
            return ""
    for d in devices:
        if (serial and read(d / "serial") == serial) or (model and model in read(d / "product").lower()):
            return True
    # Class 7 is a printer. If there's one that wasn't recognized, it could be this one.
    return None if not devices or any(read(d / "bInterfaceClass") == "07" for d in devices) else False


_reach_cache = {}


def printer_reachable(uri):
    """True or False if the hub can tell whether the printer is there, otherwise None."""
    if uri.startswith("usb://"):
        return usb_connected(uri)
    host, port = device_host_port(uri)
    if not host:
        return None
    hit = _reach_cache.get(uri)
    if not hit or time.time() - hit[0] > 10:
        hit = _reach_cache[uri] = (time.time(), _port_open(host.strip("[]"), port, timeout=1.0))
    return hit[1]


def printer_status(c, name, uri):
    """Live toner levels/alerts from the device itself, falling back to CUPS's cache."""
    reachable = printer_reachable(uri)
    cached = _status_cache.get((name, uri, reachable))
    if cached and time.time() - cached[0] < 60:
        return cached[1]

    host, port = device_host_port(uri)
    attrs, live = None, False
    if host:
        if reachable and uri.startswith("ipp://"):
            try:
                attrs = cups.Connection(host=host.strip("[]"), port=port).getPrinterAttributes(
                    uri=uri, requested_attributes=STATUS_ATTRS)
                live = True
            except (RuntimeError, cups.IPPError):
                attrs = None
    if attrs is None:
        try:
            attrs = c.getPrinterAttributes(name, requested_attributes=STATUS_ATTRS)
        except cups.IPPError:
            attrs = {}

    alerts = parse_alerts(attrs.get("printer-state-reasons"))
    # Per-tray paper state, shown quietly next to the ink levels. Printers raise
    # "out of paper" when *any* tray is empty (often just the photo tray); only
    # keep the alert when the main tray, or every tray, is empty.
    trays = []
    if uri.startswith(("ipp://", "ipps://")) and reachable is not False:
        trays = input_trays(uri)
    paper = next((a for a in alerts if a["text"] in ("Out of paper", "Load paper")), None)
    if paper and trays:
        main = next((t for t in trays if t["label"] == "Main tray"),
                    next((t for t in trays if t["label"] != "Photo tray"), None))
        if main and not main["problem"]:
            alerts.remove(paper)
        elif main and any(not t["problem"] for t in trays):
            paper["text"] = f"{main['label']} empty"
    # Printers reached via localhost (e.g. USB through ipp-usb) only serve their
    # web page to the hub itself, so a link would just point back at the hub.
    local = (host or "").strip("[]") in ("localhost", "127.0.0.1", "::1")
    web = None
    more = attrs.get("printer-more-info", "") if live else ""
    m = re.match(r"^(https?://[^/]+)", more or "")
    if m and not re.search(r"//(localhost|127\.0\.0\.1|\[::1\])", m.group(1)):
        web = m.group(1) + "/"
    elif host and not local:
        web = f"http://{host}/"

    # The real model, straight from the device. Queues made with the generic
    # "everywhere" driver may only say "Printer - IPP Everywhere".
    device_model = attrs.get("printer-make-and-model") if live else None
    status = {"supplies": parse_supplies(attrs), "alerts": alerts, "web": web, "live": live,
              "device_model": device_model, "trays": trays, "reachable": reachable, "host": host}
    _status_cache[(name, uri, reachable)] = (time.time(), status)
    return status


SHARED_DIR = Path(os.environ.get("HUB_SHARED_DIR", "/data/shared"))


# Which scanners people see (Scan, Home and Print pages). The scan app finds every
# scanner on the network, but only the ones an admin turned on under Admin ->
# Scanners are shown: {"approve": true, "shown": [keys]}. Files from before this
# rule ({"hidden": [keys]}, or none at all) are converted once at startup by
# migrate_scanner_visibility(). The scanner container reads the same file.
VISIBILITY_FILE = SHARED_DIR / "scanners-hidden.json"


shown_scanners = scanproxy.shown_keys   # keys the admin turned on, None before the migration


def save_shown_scanners(keys):
    SHARED_DIR.mkdir(parents=True, exist_ok=True)
    tmp = SHARED_DIR / f"scanners-hidden.json.{os.getpid()}.tmp"
    tmp.write_text(json.dumps({"approve": True, "shown": sorted(keys)}, indent=1))
    tmp.replace(VISIBILITY_FILE)


def migrate_scanner_visibility(new_install):
    """Once per install: switch to "only scanners the admin turned on". A hub that
    was already running keeps showing what it showed; a new install starts with none."""
    if shown_scanners() is not None:
        return
    if new_install:
        save_shown_scanners(set())
        return
    try:
        old_hidden = set(json.loads(VISIBILITY_FILE.read_text()).get("hidden", []))
    except (OSError, ValueError):
        old_hidden = set()
    try:
        detected = json.loads((SHARED_DIR / "scanners-detected.json").read_text()).get("devices", [])
    except (OSError, ValueError):
        detected = []
    save_shown_scanners({d["key"] for d in detected if d.get("key") and d["key"] not in old_hidden})


migrate_scanner_visibility(NEW_INSTALL)


def _ask_scan_app_for_devices():
    try:
        requests.get(scanproxy.SCANNER_URL + "/api/v1/context", timeout=240)
    except requests.RequestException:
        pass


_ident_cache = {}


def scanner_identity(url):
    """Serial number and UUID from an eSCL scanner's capabilities (cached 10 min)."""
    if not url:
        return {}
    hit = _ident_cache.get(url)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    ident = {}
    try:
        r = requests.get(url.rstrip("/") + "/ScannerCapabilities", timeout=3)
        if r.ok:
            for key, tag in (("serial", "SerialNumber"), ("uuid", "UUID")):
                m = re.search(rf"<(?:\w+:)?{tag}>\s*([^<]+?)\s*</", r.text)
                if m:
                    ident[key] = m.group(1)
    except requests.RequestException:
        pass
    _ident_cache[url] = (time.time(), ident)
    return ident


def _base_name(name):
    """'Brother_MFC-L3780CDW' and 'Brother MFC-L3780CDW series (USB)' -> 'brother mfc-l3780cdw'."""
    n = re.sub(r"\s*\((?:usb|network|wi-?fi)\)\s*$", "", name or "", flags=re.I)
    n = re.sub(r"\s*\[[0-9A-Fa-f]{6}\]", "", n).replace("_", " ")
    return re.sub(r"\s+series$", "", n.strip(), flags=re.I).lower()


def same_device_groups(entries):
    """Group entries that are one physical scanner: same UUID, same serial, or same
    name apart from the connection ('Brother_MFC-L3780CDW' found over eSCL with a
    serial, 'Brother MFC-L3780CDW series' over WSD without one). Returns one
    (matched-by, group id) per entry; matched-by is the strongest link in the group."""
    parent = list(range(len(entries)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    first = {}
    for i, s in enumerate(entries):
        keys = [("name", _base_name(s.get("name")))]
        if s.get("uuid"):
            keys.append(("uuid", s["uuid"].lower()))
        if s.get("serial"):
            keys.append(("serial", s["serial"]))
        for k in keys:
            if k not in first:
                first[k] = i
            elif k[0] != "name" or not _ids_conflict(s, entries[first[k]]):
                parent[find(i)] = find(first[k])   # two identical models keep apart by serial
    roots = [find(i) for i in range(len(entries))]
    out = []
    for i, root in enumerate(roots):
        members = [entries[j] for j in range(len(entries)) if roots[j] == root]
        def shared(field):                   # an ID two or more members have in common
            vals = [str(m.get(field) or "").lower() for m in members if m.get(field)]
            return len(vals) != len(set(vals))
        out.append(("uuid" if shared("uuid") else "serial" if shared("serial") else "name", root))
    return out


def _ids_conflict(a, b):
    """True if both report a serial or UUID and they differ: different devices."""
    return any(a.get(f) and b.get(f) and str(a[f]).lower() != str(b[f]).lower() for f in ("serial", "uuid"))


def detected_scanners():
    """What the scan app (SANE) found, as reported by the scanner container."""
    try:
        data = json.loads((SHARED_DIR / "scanners-detected.json").read_text())
    except (OSError, ValueError):
        return None, None
    shown = shown_scanners() or set()
    out = []
    for d in data.get("devices", []):
        url = d.get("url") or ""
        host, _ = device_host_port(url) if url else (None, None)
        prefix = d.get("id", "").split(":")[0]
        if host and host.strip("[]") in ("localhost", "127.0.0.1", "::1"):
            conn_label = "USB (shared by ipp-usb)"
        elif host:
            conn_label = f"Network ({host.strip('[]')})"
        elif prefix == "airscan":
            conn_label = "Network"
        elif prefix == "net":
            conn_label = "Shared by another computer"
        else:
            conn_label = f"USB / local ({prefix} driver)"
        res = [r for r in d.get("resolutions", []) if isinstance(r, (int, float))]
        ident = scanner_identity(url)
        tag = re.search(r"\[([0-9A-Fa-f]{6})\]", d.get("name", ""))
        local = bool(host) and host.strip("[]") in ("localhost", "127.0.0.1", "::1")
        out.append({**d, "hidden": d.get("key") not in shown, "connection": conn_label,
                    "web": f"http://{host}/" if host and not local else None,
                    "res_range": f"{min(res)}–{max(res)} dpi" if res else "",
                    "serial": ident.get("serial"), "uuid": ident.get("uuid"),
                    "mac_tag": tag.group(1).upper() if tag else None})

    # Same physical device reached two ways (USB + Wi-Fi): match on UUID or serial,
    # else on the name without the "(USB)" suffix.
    groups = {}
    for s, (how, gid) in zip(out, same_device_groups(out)):
        groups.setdefault(gid, (how, []))[1].append(s)
    for how, members in groups.values():
        visible = sum(not m["hidden"] for m in members)
        for s in members:
            s["twins"] = [m["connection"] for m in members if m is not s]
            s["twin_by"] = how if len(members) > 1 else None
            # Warn only while the duplicate is still visible on the Scan page.
            s["twin_resolved"] = visible <= 1
    return out, data.get("updated", "")


_avahi_cache = {"at": 0.0, "ok": True}


def avahi_running():
    """Is an avahi-daemon answering on the D-Bus the hub uses (the host's, or the
    container's own)? Without it the printer scan can't see printers' ipp:// (Bonjour)
    addresses. Checked live, cached a minute, so installing Avahi shows up by itself."""
    if os.environ.get("AVAHI", "auto").lower() == "off" or ENVIRONMENT["vm"]:
        return True                          # turned off on purpose / Docker Desktop has its own banner
    if time.time() - _avahi_cache["at"] < 60:
        return _avahi_cache["ok"]
    try:
        ok = subprocess.run(["dbus-send", "--system", "--print-reply", "--reply-timeout=2000",
                             "--dest=org.freedesktop.Avahi", "/",
                             "org.freedesktop.Avahi.Server.GetVersionString"],
                            capture_output=True, timeout=4).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        ok = False
    _avahi_cache.update(at=time.time(), ok=ok)
    return ok

def driverless_uri(uri):
    """True if the generic IPP Everywhere driver can talk to this address."""
    u = (uri or "").lower()
    return u.startswith(("ipp://", "ipps://")) or (u.startswith("dnssd://") and "._ipp" in u)


def queue_name_from(info):
    """'HP ENVY Photo 7100 series [1ACE54]' -> 'HP_ENVY_Photo_7100_series'."""
    base = re.sub(r"\s*(\[[0-9A-Fa-f]{6}\]|\((usb|driverless)\))", "", info or "")
    return re.sub(r"[^A-Za-z0-9_\-]+", "_", base).strip("_")[:60]


def serial_lookup(scanners):
    """Map UUID / IP / network name -> serial, learned from the scanners' eSCL replies.

    Printer discovery rarely includes a serial for network devices, but an
    all-in-one's scanner reports it, along with the same UUID and name.
    """
    by = {"uuid": {}, "host": {}, "name": {}}
    for s in scanners or []:
        if not s.get("serial"):
            continue
        if s.get("uuid"):
            by["uuid"][s["uuid"].lower().removeprefix("urn:uuid:")] = s["serial"]
        host, _ = device_host_port(s["url"]) if s.get("url") else (None, None)
        if host and host.strip("[]") not in ("localhost", "127.0.0.1", "::1"):
            by["host"][host.strip("[]")] = s["serial"]
        by["name"][(s.get("name") or "").lower()] = s["serial"]
    by["model"] = {}
    for name, serial in by["name"].items():
        model = re.sub(r"\s*(\[[0-9a-f]{6}\]|\(usb\))", "", name).strip()
        by["model"].setdefault(model, set()).add(serial)
    return by


def device_serial(uri, device_id, by):
    """Best-effort serial number for a discovered printer (None if unknown)."""
    m = re.search(r"(?:^|;)\s*(?:SN|SERN):\s*([^;]+)", device_id or "")
    if m and m.group(1).strip():
        return m.group(1).strip()
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(uri).query)
    if q.get("serial"):
        return q["serial"][0]
    if q.get("uuid") and q["uuid"][0].lower() in by["uuid"]:
        return by["uuid"][q["uuid"][0].lower()]
    host = urllib.parse.unquote(urllib.parse.urlsplit(uri).hostname or "")
    if host in by["host"]:
        return by["host"][host]
    # "dnssd://Name._ipp._tcp.local/" or "ipps://Name._ipps._tcp.local/": the
    # service name usually matches the one the scanner announces.
    svc = re.sub(r"\._ipps?\._tcp\.local\.?$", "", host, flags=re.I).lower()
    if svc in by["name"]:
        return by["name"][svc]
    # Brother "BRW<MAC>"-style hostnames: resolve over mDNS and match the IP.
    if host and "." not in host:
        try:
            ip = socket.getaddrinfo(host + ".local", None, socket.AF_INET)[0][4][0]
            return by["host"].get(ip)
        except (socket.gaierror, OSError, IndexError):
            pass
    # Last resort: the model, but only if exactly one device of that model is known.
    mfg = re.search(r"(?:^|;)\s*(?:MFG|MANUFACTURER):\s*([^;]+)", device_id or "")
    mdl = re.search(r"(?:^|;)\s*(?:MDL|MODEL):\s*([^;]+)", device_id or "")
    if mfg and mdl:
        model = f"{mfg.group(1).strip()} {mdl.group(1).strip()}".lower()
        hits = by["model"].get(model) or by["model"].get(model.removeprefix("hp ").strip()) or set()
        if len(hits) == 1:
            return next(iter(hits))
    return None


def _env_scanners():
    """Scanners listed in .env (AIRSCAN_DEVICES): the fallback before anything is detected."""
    raw = os.environ.get("AIRSCAN_DEVICES", "")
    out = []
    for entry in re.split(re.escape(os.environ.get("DELIMITER", ";")) + r"|\n", raw):
        name, _, rest = entry.partition("=")
        url = rest.split(",")[0].strip()
        if not name.strip() or not url:
            continue
        host, _ = device_host_port(url)
        out.append({"name": name.strip().strip('"').replace("_", " "), "url": url,
                    "web": f"http://{host}/" if host else None})
    return out


_scan_state_cache = {}
SCAN_STATE_TTL = 15
SEEN_FRESH = 10 * 60        # the scanner container searches the network every 2 minutes


def scanners_seen():
    """What the scanner container's last network search found: {base name: entry},
    entry = {"escl": url, "wsd": url, "seen": bool}. None if there's no recent search."""
    try:
        path = SHARED_DIR / "scanners-seen.json"
        if time.time() - path.stat().st_mtime > SEEN_FRESH:
            return None
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    out = {}
    for name, e in (data.get("devices") or {}).items():
        key = _base_name(name) + (" (usb)" if re.search(r"\(usb\)\s*$", name, re.I) else "")
        if e.get("seen") or key not in out:
            out[key] = e
    return out


def _seen_entry(name, seen):
    if seen is None:
        return None
    key = _base_name(name) + (" (usb)" if re.search(r"\(usb\)\s*$", name or "", re.I) else "")
    return seen.get(key, {"seen": False})


def _reachable(url):
    """Does anything answer at this http(s) address's host and port? (cached briefly)"""
    hit = _scan_state_cache.get(("tcp", url))
    if hit and time.time() - hit[0] < SCAN_STATE_TTL:
        return hit[1]
    host, port = device_host_port(url)
    ok = False
    if host:
        try:
            socket.create_connection((host.strip("[]"), port), timeout=2).close()
            ok = True
        except OSError:
            pass
    _scan_state_cache[("tcp", url)] = (time.time(), ok)
    return ok


def scanner_status(row, seen):
    """(label, css class) for a scanner row: its own eSCL status when it has one,
    else whether it's on the network at all (WSD-only scanners have no status page)."""
    entry = _seen_entry(row.get("name"), seen)
    url = row.get("url") or (entry or {}).get("escl")
    if url:
        return scanner_state(url)
    if entry is None:
        return "detected", ""                # no recent network search to go by
    if entry.get("wsd"):
        return ("available", "idle") if _reachable(entry["wsd"]) else ("offline", "stopped")
    if (row.get("id") or "airscan").split(":")[0] != "airscan":
        return "detected", ""                # USB / other drivers: not on the network
    return "offline", "stopped"


def scanner_state(url):
    """Live state from the scanner itself (eSCL ScannerStatus), cached briefly.
    Returns (label, css class): ready / busy / needs attention / offline, or
    ("detected", "") when there's no eSCL address to ask (WSD-only, USB backends)."""
    if not url:
        return "detected", ""
    hit = _scan_state_cache.get(url)
    if hit and time.time() - hit[0] < SCAN_STATE_TTL:
        return hit[1]
    try:
        r = requests.get(url.rstrip("/") + "/ScannerStatus", timeout=2.5)
        m = re.search(r"<(?:\w+:)?State>\s*(\w+)\s*</", r.text) if r.ok else None
        state = (m.group(1) if m else "").lower()
        result = {"idle": ("ready", "idle"), "processing": ("busy", "processing"),
                  "testing": ("busy", "processing")}.get(state, ("needs attention", "stopped") if state
                                                        else ("not responding", "stopped"))
    except requests.RequestException:
        result = ("offline", "stopped")
    _scan_state_cache[url] = (time.time(), result)
    return result


def list_scanners():
    """Scanners for the Home and Print pages: what the scan app detected (the same
    list as Admin -> Scanners, minus hidden ones), else AIRSCAN_DEVICES from .env.
    One row per physical scanner, each with its live state."""
    detected, _ = detected_scanners()
    if detected:
        visible = [s for s in detected if not s["hidden"]]
        rows, seen = [], {}
        for s, (_, gid) in zip(visible, same_device_groups(visible)):
            row = {"name": re.sub(r"\s*\[[0-9A-Fa-f]{6}\]", "", s.get("name") or s.get("id", "")).replace("_", " ").strip(),
                   "url": s.get("url"), "web": s.get("web"), "id": s.get("id")}
            if gid in seen:                  # same scanner found twice (eSCL + WSD, USB + Wi-Fi)
                prev = seen[gid]
                if not prev["url"] and row["url"]:
                    prev.update(row)         # keep the one we can ask for its status
                continue
            seen[gid] = row
            rows.append(row)
    else:
        rows = _env_scanners()
    add_scanner_states(rows)
    return rows


def add_scanner_states(rows):
    """Set state / state_class / state_title on each scanner row, checked in parallel."""
    if not rows:
        return
    seen = scanners_seen()
    titles = {"available": "Found on the network just now. This scanner doesn't report more than that",
              "offline": "Not found on the network: switched off, unplugged or asleep?",
              "detected": "Found by the scan app; this scanner doesn't report its status"}
    with ThreadPoolExecutor(max_workers=min(8, len(rows))) as pool:
        for row, (label, cls) in zip(rows, pool.map(lambda r: scanner_status(r, seen), rows)):
            row["state"], row["state_class"] = label, cls
            row["state_title"] = titles.get(label, "As reported by the scanner just now")

DISABLED_REASON = "Disabled by admin"
CUPS_PRINTER_REJECTING = cups.CUPS_PRINTER_REJECTING   # 0x80000, a bit in printer-type


def is_rejecting(attrs):
    """True if the queue isn't accepting jobs. getPrinters() omits
    printer-is-accepting-jobs, but printer-type carries it as a bit."""
    return bool(attrs.get("printer-type", 0) & CUPS_PRINTER_REJECTING)


def list_printers(details=True, include_disabled=True):
    """CUPS queues. Public pages pass include_disabled=False to leave out
    printers an admin switched off (Disable on the Admin page)."""
    c = conn()
    printers = c.getPrinters()
    try:
        default = c.getDefault()
    except cups.IPPError:
        default = None
    out, printed = [], counter.this_month()
    for name, a in sorted(printers.items()):
        disabled = is_rejecting(a)
        message = a.get("printer-state-message", "")
        # CUPS says "printing" even while it's only waiting for a printer that's off.
        waiting = a.get("printer-state") == 4 and WAITING_RE.search(message)
        if disabled and not include_disabled:
            continue
        uri = a.get("device-uri", "")
        status = printer_status(c, name, uri) if details and not disabled else {}
        state = "waiting" if waiting else PRINTER_STATES.get(a.get("printer-state"), "?")
        # Some network printers take one connection at a time, so they don't answer while they print.
        here = status.get("reachable")
        gone = here is False or (here is None and any(x["text"] == REASON_TEXT["offline"] for x in status.get("alerts", [])))
        if gone and (state in ("idle", "waiting") or (state == "printing" and uri.startswith("usb://"))):
            state = "offline"
            status = {**status, "alerts": []}        # from when it was still on
        info, location = a.get("printer-info") or name, a.get("printer-location", "")
        out.append({
            **status,
            "name": name,
            "info": info,
            "location": location,
            "label": info + (f" ({location})" if location else "") + {"stopped": " [paused]", "offline": " [offline]"}.get(state, ""),
            "model": a.get("printer-make-and-model", ""),
            "uri": uri,
            "state": state,
            "message": message,
            "accepting": not disabled,
            "disabled": disabled,
            "shared": a.get("printer-is-shared", True),
            "default": name == default, "month": printed.get(name),
        })
    return out


def queue_for_device(dev, printers):
    """Name of an existing queue that already uses this discovered device, or None.

    One printer can be discovered under several addresses (dnssd name, IP, USB),
    so compare the exact URI, then the host, then the model + connection type
    (USB via ipp-usb vs network count as different devices).
    """
    local = ("localhost", "127.0.0.1", "::1")
    uri = dev["uri"]
    host, _ = device_host_port(uri)
    host = (host or "").strip("[]")
    dev_usb = ("(usb)" in (dev.get("info") or "").lower() or "(usb)" in urllib.parse.unquote(uri).lower()
               or uri.startswith(("usb:", "hp:/usb")) or host in local)
    for p in printers:
        p_host = (device_host_port(p["uri"])[0] or "").strip("[]")
        if uri == p["uri"] or (host and host == p_host and host not in local):
            return p["name"]
    model = (dev.get("model") or dev.get("info") or "").lower().strip()
    for p in printers:
        p_model = (p.get("device_model") or p.get("model") or "").lower()
        p_host = (device_host_port(p["uri"])[0] or "").strip("[]")
        p_usb = p["uri"].startswith(("usb:", "hp:/usb")) or p_host in local
        if model and len(model) > 4 and p_model and (model in p_model or p_model.split(",")[0] in model) \
                and dev_usb == p_usb:
            return p["name"]
    return None


def list_jobs(limit=15):
    attrs = ["job-id", "job-name", "job-originating-user-name", "job-printer-uri",
             "job-state", "time-at-creation", "time-at-completed", "job-state-reasons"]
    c = conn()
    jobs = {}
    for which in ("not-completed", "completed"):
        try:
            jobs.update(c.getJobs(which_jobs=which, requested_attributes=attrs))
        except cups.IPPError:
            pass
    out, own = [], {job: (at, name) for job, at, name in session.get("jobs", [])}
    for jid, a in jobs.items():
        at, name = own.get(jid, (0, ""))
        # The print system soon forgets when a finished job was sent, but knows when it ended.
        created, ended = a.get("time-at-creation") or 0, a.get("time-at-completed") or 0
        if (abs(at - created) if created else at - ended) > 120:         # job numbers start at 1 again after a reinstall
            name = ""
        user = a.get("job-originating-user-name", "")
        out.append({
            "id": jid,
            "name": a.get("job-name") or name or ("Test page" if user == "test-page" else ""),
            "user": user,
            "printer": a.get("job-printer-uri", "").rsplit("/", 1)[-1],
            "state": JOB_STATES.get(a.get("job-state"), "?"),
            "active": a.get("job-state", 9) < 7,
            "when": time.strftime("%b %d %H:%M", time.localtime(created or ended)),
            "ended": ended,
        })
    out.sort(key=lambda j: j["id"], reverse=True)
    return out[:limit]


def print_queue(jobs, printers, hide=()):
    """What is printing or waiting now, the oldest first, plus what finished in the last minute."""
    by_name, found = {p["name"]: p for p in printers}, []
    for j in sorted(jobs, key=lambda j: j["id"]):
        if j["id"] in hide or not (j["active"] or time.time() - j["ended"] < 60):
            continue
        p = by_name.get(j["printer"], {})
        state = j["state"]
        if state in ("pending", "printing") and p.get("state") in ("offline", "waiting", "stopped"):
            state = "blocked"                        # "printing" would be wrong: nothing comes out
        found.append({**j, "state": state, "on": p.get("info", j["printer"]), "printer_state": p.get("state")})
    # Kept short, so it doesn't push the page down. All of them are under Recent jobs.
    active = [j for j in found if j["active"]]
    return [j for j in found if not j["active"]][-2:] + active[:4] + ([{"more": len(active) - 4}] if len(active) > 4 else [])


def convert_to_pdf(src: Path, workdir: Path) -> Path:
    profile = workdir / "lo-profile"
    cmd = ["soffice", f"-env:UserInstallation=file://{profile}", "--headless",
           "--norestore", "--convert-to", "pdf", "--outdir", str(workdir), str(src)]
    subprocess.run(cmd, check=True, timeout=180, capture_output=True,
                   env={**os.environ, "HOME": str(workdir)})
    pdf = workdir / (src.stem + ".pdf")
    if not pdf.exists():
        raise RuntimeError("conversion produced no PDF")
    return pdf


HOST_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,252})$")


def _port_open(host, port, timeout=2.0):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def probe_host(host):
    """Check one IP/hostname for printer services and suggest URI + driver.

    Needed because device discovery (mDNS/SNMP broadcast) can't cross the VM
    boundary on Docker Desktop, or reach printers on another subnet.
    """
    found = []
    if _port_open(host, 631):
        for path in ("/ipp/print", "/ipp", "/ipp/printer", "/printers/ipp", ""):
            uri = f"ipp://{host}:631{path}"
            try:
                p = subprocess.run(["ipptool", "-T", "5", "-tv", uri, "get-printer-attributes.test"],
                                   capture_output=True, text=True, timeout=15)
            except subprocess.TimeoutExpired:
                continue
            if "successful-ok" not in p.stdout:
                continue
            mm = re.search(r"printer-make-and-model \(.*?\) = (.+)", p.stdout)
            fmts = re.search(r"document-format-supported \(.*?\) = (.+)", p.stdout)
            fmts = fmts.group(1) if fmts else ""
            driverless = any(f in fmts for f in ("image/pwg-raster", "image/urf", "application/pdf"))
            found.append({
                "uri": f"ipp://{host}{path}" if path else uri,
                "info": (mm.group(1).strip() if mm else "IPP printer"),
                "model": "IPP Everywhere: no driver needed" if driverless else "IPP (needs a driver)",
                "cls": "network", "suggest": "everywhere" if driverless else "",
            })
            break
    if _port_open(host, 9100):
        found.append({"uri": f"socket://{host}:9100", "info": "Raw / JetDirect (port 9100)",
                      "model": "pick a driver for your model", "cls": "network", "suggest": ""})
    if _port_open(host, 515):
        found.append({"uri": f"lpd://{host}/queue", "info": "LPD (port 515)",
                      "model": "replace 'queue' with the printer's queue name", "cls": "network", "suggest": ""})
    return found


def run_hub_driver(*args, timeout=900):
    p = subprocess.run(["hub-driver", *args], capture_output=True, text=True, timeout=timeout)
    Path(DRIVER_LIST).unlink(missing_ok=True)       # it may have changed
    return p.returncode, (p.stdout + p.stderr).strip()


def get_ppds():
    """(name, model) of every installed driver, one by one. There can be more than 20,000 and they're only needed to
    add a printer, so they wait in a file that all workers share. A separate process asks CUPS, and gives the memory back."""
    def saved():
        try:
            f = open(DRIVER_LIST)
        except OSError:
            return None
        return f if time.time() - os.fstat(f.fileno()).st_mtime < 600 else f.close()
    found = saved()
    if not found:
        with open(DRIVER_LIST + ".lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            found = saved()                         # another worker may just have done it
            if not found:
                try:
                    p = subprocess.run([sys.executable, "-c", READ_PPDS, DRIVER_LIST], capture_output=True, text=True, timeout=120)
                except subprocess.TimeoutExpired:
                    raise RuntimeError("Reading the list of drivers took too long. Try again.")
                found = saved()
                if not found:
                    raise RuntimeError((p.stderr.strip().splitlines() or ["The list of drivers can't be read."])[-1])
    return (line.rstrip("\n").split("\t", 1) for line in found)


READ_PPDS = """
import cups, os, sys
clean = lambda s: " ".join(s.split())
with open(sys.argv[1] + ".new", "w") as f:
    for name, a in cups.Connection().getPPDs().items():
        f.write(name + "\\t" + clean(a.get("ppd-make-and-model") or name) + "\\n")
os.replace(sys.argv[1] + ".new", sys.argv[1])
"""


def suggest_drivers(info, limit=12):
    """Installed drivers whose model matches a printer name like 'HP ENVY Photo 7100 series'."""
    clean = re.sub(r"\[[0-9A-Fa-f]{6}\]|\((usb|driverless|network)\)", " ", info or "", flags=re.I)
    words = [w for w in re.findall(r"[a-z0-9][a-z0-9-]*", clean.lower())
             if w not in ("series", "printer", "all-in-one", "mfp", "aio")]
    if not words:
        return []
    numbers = [w for w in words if any(ch.isdigit() for ch in w)]
    try:
        ppds = get_ppds()
    except (cups.IPPError, RuntimeError):
        return []
    hits = []
    for name, model in ppds:
        if name in ("everywhere", "raw") or name.startswith("driverless"):
            continue                       # driverless/fax entries only work through IPP
        text = (model + " " + name).lower()
        if numbers and not all(re.search(rf"(?<![a-z0-9]){re.escape(n)}(?![a-z0-9])", text) for n in numbers):
            continue                       # the model number has to match as a whole word
        score = sum(w in text for w in words)
        if score >= max(2, len(words) // 2):
            hits.append((-score, model, name))
    hits.sort(key=lambda h: (h[0], h[1], _ppd_source_rank(h[2])))
    return dedupe_drivers([{"name": n, "model": m} for _, m, n in hits])[:limit]


def _ppd_source_rank(name):
    """Prefer CUPS's compiled drivers, then plain PPD files, then HPLIP's alias entries."""
    for i, prefix in enumerate(("drv:///", "lsb/", "foomatic", "hplip:", "hplip-data:")):
        if name.startswith(prefix):
            return i
    return 2


def dedupe_drivers(drivers):
    """One entry per driver: the same PPD is often listed once per product alias."""
    best = {}
    for d in drivers:
        cur = best.get(d["model"])
        if cur is None or _ppd_source_rank(d["name"]) < _ppd_source_rank(cur["name"]):
            best[d["model"]] = d
    seen, out = set(), []
    for d in drivers:                       # keep the original order
        if d["model"] not in seen:
            seen.add(d["model"])
            out.append(best[d["model"]])
    return out


# Reading every installed driver takes a few seconds; do it once in the background
# so the first Add-a-printer page doesn't wait for it.
def _warm_ppds():
    time.sleep(5)
    try:
        get_ppds()
    except (cups.IPPError, RuntimeError):
        pass                                # loaded on first use instead


threading.Thread(target=_warm_ppds, daemon=True).start()
care.start(conn, counter.refresh)
uploads.start(turns.sweep, sent.sweep, recent.sweep)


# ----------------------------------------------------------------- public ---
@app.get("/healthz")
def healthz():
    return "ok"


@app.get("/favicon.ico")
def favicon():
    # Browsers ask for /favicon.ico on their own (e.g. for bookmarks); hand them the SVG.
    return redirect(url_for("static", filename="icon.svg"), code=301)


def queue_now(printers, sent_shown=()):
    try:
        return print_queue(list_jobs(60), printers, {s["job"] for s in sent_shown})
    except (RuntimeError, cups.IPPError):
        return []


@app.get("/live")
def live():
    """Polled by the Home and Print pages: the parts of them that change by themselves."""
    on_print = request.args.get("page") == "print"
    try:
        printers = list_printers(include_disabled=False)
        jobs = list_jobs(60)
    except (RuntimeError, cups.IPPError):
        return {"parts": {}}, 503                    # CUPS restarting: the page keeps what it shows
    queue = print_queue(jobs, printers, {s["job"] for s in cards_shown()} if on_print else ())
    t = app.jinja_env.get_template("_status.html").make_module({"csrf_token": csrf_token, "url_for": url_for})
    parts = {"queue": t.print_queue(queue)}
    if on_print:
        parts["recent"] = t.recent_jobs(jobs[:15])
        for p in printers:
            parts["state:" + p["name"]], parts["ink:" + p["name"]] = t.printer_state(p), t.supplies(p)
    else:
        parts["printers"] = t.home_printers(printers)
    return {"parts": parts, "labels": {p["name"]: p["label"] for p in printers}, "states": {p["name"]: p["state"] for p in printers},
            "active": any(j["active"] for j in jobs)}


@app.get("/")
def index():
    """Home: big Print / Scan buttons plus a quick status overview."""
    try:
        printers, err = list_printers(include_disabled=False), None
    except (RuntimeError, cups.IPPError) as e:
        printers, err = [], f"Cannot reach CUPS: {e}"
    reminders = [p["name"] for p in printers if care.view(care.get(p["name"]))["load_sheet"]]
    refills = [(p["name"], v["since"]) for p in printers if (v := counter.view(p["name"]))["due"]]
    return render_template("home.html", refills=refills, printers=printers, error=err, scanners=list_scanners(),
                           queue=queue_now(printers) if printers else [],
                           care_reminders=reminders)


@app.get("/manifest.webmanifest")
def manifest():
    """Lets phones and computers add the hub to the home screen as an app."""
    icon = lambda name, size, purpose="any": {"src": url_for("static", filename=name), "sizes": f"{size}x{size}", "type": "image/png", "purpose": purpose}
    page = lambda name, url: {"name": name, "url": url, "icons": [icon("icon-192.png", 192)]}
    return app.response_class(json.dumps({
        "id": "/", "name": HUB_NAME, "short_name": HUB_NAME, "start_url": url_for("index"), "scope": "/", "display": "standalone",
        "background_color": "#f5f6f8", "theme_color": "#2563eb",
        "icons": [icon("icon-192.png", 192), icon("icon-512.png", 512), icon("icon-maskable.png", 512, "maskable")],
        "shortcuts": [page("Print", url_for("print_page")), page("Scan", url_for("scan"))],
    }), mimetype="application/manifest+json")


@app.get("/print")
def print_page():
    try:
        printers, jobs, err = list_printers(include_disabled=False), list_jobs(), None
    except (RuntimeError, cups.IPPError) as e:
        printers, jobs, err = [], [], f"Cannot reach CUPS: {e}"
    turned, cards = turn_views(), sent_views()       # sent_views() also forgets the jobs that are done
    return render_template("print.html", printers=printers, jobs=jobs, error=err,
                           scanners=list_scanners(), turns=turned, sent=cards, recent=recent_views(), keep_days=recent.keep_days(), queue=queue_now(printers, cards_shown()) if printers else [],
                           accepted=sorted(ACCEPTED), max_files=MAX_FILES, has_office=HAS_OFFICE)


@app.get("/scan")
def scan():
    scanproxy.touch()
    no_scanner = not scanproxy.any_scanner_shown()
    return render_template("scan.html", files=scanproxy.status(), no_scanner=no_scanner, found=scanproxy.scanner_found(),
                           saved=phonescan.list_files() if no_scanner else [])


def scanner_names():
    """scanservjs device id -> name as shown on the Scan page."""
    try:
        data = json.loads((SHARED_DIR / "scanners-detected.json").read_text())
    except (OSError, ValueError):
        return {}
    return {d.get("id"): re.sub(r"^airscan:e\d+:|\s*\[[0-9A-Fa-f]{6}\]", "", d.get("name") or d.get("id", "")).strip()
            for d in data.get("devices", [])}


def busy_info():
    names, me, now = scanner_names(), scanproxy.my_key(), time.time()
    return [{"scanner": names.get(b.get("device_id")) or "The scanner", "who": b.get("who", "Someone"),
             "kind": b.get("kind", "Scan"), "seconds": int(now - b.get("started", now)),
             "mine": b.get("key") == me} for b in scanproxy.busy_list()] + \
           [{"scanner": names.get(d) or "The scanner", "external": True, "mine": False, "seconds": 0,
             "who": "another computer or the printer's own panel", "kind": "Scan"}
            for d in scanproxy.external_busy()]


@app.get("/scan/status")
def scan_status():
    """Polled by the Scan page to show "scanner in use"."""
    return {"busy": busy_info()}


@app.post("/scan/mode")
def scan_mode():
    m = request.form.get("mode")
    resp = redirect(url_for("scan"))
    if m in ("shared", "private"):
        resp.set_cookie(scanproxy.MODE_COOKIE, m, max_age=2 * 365 * 86400, samesite="Lax")
    return resp


# --------------------------------------------------------------- accounts ---
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")
        if USERNAME_RE.match(username) and store.check_login(username, password):
            csrf = session.get("csrf")
            session.clear()                 # fresh session on sign-in
            session.permanent = True
            session["user"], session["csrf"] = username, csrf
            flash(f"Signed in as {username}. Your scans are private to your account.", "ok")
            resp = redirect(url_for("scan"))
            resp.delete_cookie(scanproxy.MODE_COOKIE)   # accounts default to private
            return resp
        time.sleep(1)                       # slow down password guessing
        flash("Wrong username or password.", "error")
    return render_template("login.html", allow_signup=ALLOW_SIGNUP)


@app.route("/signup", methods=["GET", "POST"])
def signup():
    if not ALLOW_SIGNUP:
        abort(404)
    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")
        err = account_form_error(username, password, request.form.get("password2", ""))
        if not err:
            try:
                store.create_user(username, password)
            except store.sqlite3.IntegrityError:
                err = "That username is taken."
        if err:
            flash(err, "error")
        else:
            session["user"] = username
            session.permanent = True
            flash(f"Account created. Signed in as {username}.", "ok")
            resp = redirect(url_for("scan"))
            resp.delete_cookie(scanproxy.MODE_COOKIE)
            return resp
    return render_template("login.html", allow_signup=True, signup=True)


@app.post("/logout")
def logout():
    session.pop("user", None)
    flash("Signed out.", "ok")
    resp = redirect(url_for("scan"))
    resp.delete_cookie(scanproxy.MODE_COOKIE)
    return resp


def account_form_error(username, password, password2=None):
    if not USERNAME_RE.match(username):
        return "Username: 2–32 lowercase letters, numbers, dots, dashes or underscores."
    if len(password) < 8:
        return "Password must be at least 8 characters."
    if password2 is not None and password != password2:
        return "The passwords don't match."
    return None


def upload_reply(response):
    """The Print page's upload script (X-Upload header) gets JSON instead of a redirect.

    On errors it shows the message itself, so the chosen file and settings stay in the form.
    """
    if not request.headers.get("X-Upload"):
        return response
    messages = get_flashed_messages(with_categories=True)
    if messages and messages[-1][0] == "error":
        return {"ok": False, "error": messages[-1][1]}
    for category, message in messages:
        flash(message, category)             # shown by the page it goes to next
    return {"ok": True, "next": response.location}


class PrintProblem(Exception):
    """Something is wrong with the Print form or its file. The message is shown to the user."""


def run_sheets(*args, timeout=180):
    """Run a command of sheets.py as its own program, without root rights."""
    try:
        p = uploads.run(sys.executable, "-I", sheets.__file__, *args, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise PrintProblem("Preparing the pages took too long. Try fewer pages at a time.")
    if p.returncode:
        error = p.stderr.decode(errors="replace")
        print(f"[portal] sheets.py {args[0]} failed: {error[-2000:]}", flush=True)
        told = re.search(r"^SHEETS: (.+)", error, re.M)
        raise PrintProblem(told.group(1) if told else "The hub couldn't prepare this file for printing. Try saving it as a new PDF.")
    return p.stdout


@lru_cache(maxsize=64)
def _gutenprint_margins(driver, sizes):
    return json.loads(run_sheets("margins", driver, *sizes, timeout=20))


def gutenprint_margins(driver, sizes):
    try:
        return _gutenprint_margins(driver, tuple(sizes))
    except (PrintProblem, ValueError):
        return {}                            # sheets.printer_options() assumes the usual 3 mm


def print_settings(printer):
    """What a printer offers on the Print page (sheets.printer_options), or None for a raw queue."""
    if not NAME_RE.match(printer):
        raise PrintProblem("Choose a printer.")
    offers = sheets.printer_options(printer, gutenprint_margins)
    if offers:
        try:
            sides = conn().getPrinterAttributes(printer, requested_attributes=["sides-supported"]).get("sides-supported", [])
        except (cups.IPPError, RuntimeError):
            raise PrintProblem(CUPS_DOWN)        # not a guess: the page would plan the sheets for the wrong printer
        offers["duplex"] = any(x.startswith("two-sided") for x in ([sides] if isinstance(sides, str) else sides))
    return offers


@app.get("/print/settings/<printer>")
def printer_print_settings(printer):
    try:
        return {"ok": True, "settings": print_settings(printer)}
    except PrintProblem:
        abort(404)


def print_options(offers):
    """CUPS options from the Print form, for the settings this printer has."""
    form, options = request.form, {}
    try:
        copies = max(1, min(99, int(form.get("copies", "1"))))
    except ValueError:
        copies = 1
    if copies > 1:
        options["copies"] = str(copies)
        # Whole sets one after the other, unless someone wants all first pages together.
        options["collate"] = "false" if form.get("copies_order") == "pages" else "true"
    if form.get("sides") in ("one-sided", "two-sided-long-edge", "two-sided-short-edge"):
        options["sides"] = form["sides"]
    if form.get("color") in ("monochrome", "color"):
        options["print-color-mode"] = form["color"]
    if offers:
        if form.get("paper") in [p["id"] for p in offers["papers"]]:
            options["PageSize"] = form["paper"]
        for name in ("type", "tray", "quality"):
            if offers[name] and form.get(name) in [c["id"] for c in offers[name]["choices"]]:
                options[offers[name]["option"]] = form[name]
        if offers["borderless"] and form.get("borderless"):
            options["StpFullBleed"] = "True"
    return options


def layout_options():
    """The parts of the layout the print system can do itself, for browsers that can't show the preview."""
    form, options = request.form, {}
    pages = form.get("pages", "").replace(" ", "")
    if pages:
        if not PAGES_RE.match(pages):
            raise PrintProblem("Page range should look like 1-3,5,8-10.")
        options["page-ranges"] = pages
    if form.get("scale", "fit") in ("fit", "shrink"):
        options["fit-to-page"] = "true"
    if form.get("orient") == "landscape":
        options["orientation-requested"] = "4"
    if form.get("layout") in ("2", "4", "6", "9", "16"):
        options["number-up"] = form["layout"]
    return options


def uploaded_name(f):
    """Checked name of a file in the Print form."""
    filename = secure_filename(f.filename) or "document"
    ext = Path(filename).suffix.lower()
    if ext not in ACCEPTED:
        raise PrintProblem(f"{ext or 'This file type'} is not supported. Supported: {', '.join(sorted(ACCEPTED))}")
    return filename


def save_upload(f, filename, folder):
    """Save an uploaded file, as PDF if it's an Office file. Returns its path."""
    path = folder / filename
    f.save(path)
    path.chmod(0o644)                        # the folder itself is private
    with path.open("rb") as saved:           # the same Word file makes a different PDF every time
        (folder / "digest").write_text(hashlib.file_digest(saved, "sha256").hexdigest())
    if path.suffix.lower() not in OFFICE:
        return path
    try:
        pdf = convert_to_pdf(path, folder)
    except subprocess.TimeoutExpired:
        raise PrintProblem("Converting the document took too long. Try saving it as PDF first.")
    except (subprocess.CalledProcessError, RuntimeError) as e:
        raise PrintProblem(f"Could not convert the document to PDF ({e}). Try saving it as PDF first.")
    pdf.chmod(0o644)
    path.unlink()
    shutil.rmtree(folder / "lo-profile", ignore_errors=True)
    return pdf


def as_pdf(path, printer):
    """The document as a PDF, for the preview or for putting its pages on sheets."""
    ext = path.suffix.lower()
    if ext == ".pdf":
        return path
    pdf = path.with_name("document.pdf")
    if ext in (".txt", ".ps"):
        paper = request.form.get("paper", "")
        command = ["cupsfilter", "-m", "application/pdf"]
        if sheets.ppd_path(printer).is_file():
            command += ["-p", sheets.ppd_path(printer)]
        if NAME_RE.match(paper):
            command += ["-o", f"PageSize={paper}"]
        try:
            pdf.write_bytes(uploads.run(*command, path).stdout)
        except subprocess.TimeoutExpired:
            raise PrintProblem("Converting the document took too long. Try saving it as PDF first.")
        if not pdf.stat().st_size:
            raise PrintProblem("The hub couldn't read this file. Try saving it as PDF first.")
    else:
        run_sheets("picture", path, pdf)
    pdf.chmod(0o644)
    return pdf


def flat_pdf(path, folder):
    """The PDF with form fields and notes made part of the page, like the print system does it."""
    ready = folder / "ready.pdf"
    ready.unlink(missing_ok=True)
    try:
        flat = uploads.run("qpdf", "--warning-exit-0", "--generate-appearances", "--flatten-annotations=print", path, ready)
    except subprocess.TimeoutExpired:
        return path
    return ready if flat.returncode == 0 and ready.exists() else path


def join_documents(docs, printer):
    """Several files as one document, kept like an upload."""
    parts = [flat_pdf(as_pdf(d["path"], printer), d["folder"]) for d in docs]
    filename = f"{docs[0]['filename']} and {len(docs) - 1} more"
    upload, folder = uploads.new_folder()
    try:
        path = folder / "document.pdf"
        run_sheets("join", path, *parts)
        uploads.keep(folder, path, filename, upload_owner())
    except BaseException:
        uploads.drop(folder)
        raise
    return {"id": upload, "folder": folder, "path": path, "filename": filename, "new": True}


def make_sheets(path, folder, printer, offers, options, plan_text):
    """Build the sheets the browser planned. Returns the PDF to print and the options to print it with."""
    paper = next((p for p in offers["papers"] if p["id"] == options.get("PageSize")), None)
    if not paper:
        raise PrintProblem("This printer doesn't have that paper size. Reload the page and choose again.")
    plan, target = folder / "plan.json", folder / "sheets.pdf"
    try:
        plan.write_text(json.dumps(sheets.read_plan(plan_text, paper)))
    except sheets.SheetError as e:
        raise PrintProblem(str(e))
    run_sheets("build", flat_pdf(as_pdf(path, printer), folder), plan, target)
    (folder / "ready.pdf").unlink(missing_ok=True)
    options["print-scaling"] = "none"        # the pages are in place already
    if offers["exact"]:
        options["StpiShrinkOutput"] = "Crop"         # Gutenprint: don't squeeze the sheet to fit its margins
    return target, options


def job_owner():
    """The name shown in the printer's queue."""
    return re.sub(r"[^A-Za-z0-9 ._@-]", "", request.form.get("user", ""))[:64].strip() or "web"


def remember_job(job, name):
    """The print system doesn't tell what a job is called, so everyone's browser remembers its own."""
    session["jobs"] = [*session.get("jobs", []), [job, int(time.time()), name[:50]]][-6:]


def print_job(printer, path, filename, options, user):
    """Hand a file to the print system. Returns the job's number."""
    try:
        with _cups_user_lock:
            cups.setUser(user)
            try:
                job = conn().printFile(printer, str(path), filename, options)
            finally:
                cups.setUser("root")
        remember_job(job, filename)
        return job
    except cups.IPPError as e:
        raise PrintProblem(f"Printer rejected the job: {e.args[-1] if e.args else e}")
    except CupsDown:
        raise PrintProblem(CUPS_DOWN)


def send_to_printer(printer, path, filename, options):
    return f"Sent \u201c{filename}\u201d to {printer} (job {print_job(printer, path, filename, options, job_owner())})."


def upload_owner():
    """Ties kept uploads to the browser they came from."""
    return hashlib.sha256(csrf_token().encode()).hexdigest()


def receive_uploads():
    """The files to print, in order: new uploads and ones the hub still has. None if one of those is gone."""
    files = [f for f in request.files.getlist("file") if f.filename]
    if request.form.get("upload"):
        order, files = [request.form["upload"]], []
    else:
        # The page's list: the id of a file the hub has, or null for the next uploaded one.
        try:
            order = json.loads(request.form.get("parts") or "null") or [None] * len(files)
            if not isinstance(order, list) or order.count(None) != len(files) or not all(x is None or isinstance(x, str) for x in order):
                raise ValueError
        except ValueError:
            raise PrintProblem("The files didn't arrive correctly. Reload the page and try again.")
    if not order:
        raise PrintProblem("Choose a file to print.")
    if len(order) > MAX_FILES:
        raise PrintProblem(f"That's more than {MAX_FILES} files. Print them in smaller groups.")
    names = [uploaded_name(f) for f in files]
    found = [x and not x.startswith("recent:") and uploads.find(x, upload_owner()) for x in order]
    if any(x and not kept and not x.startswith("recent:") for x, kept in zip(order, found)):
        return None
    try:
        for i, x in enumerate(order):
            if x and x.startswith("recent:"):
                found[i] = printed_before(x.split(":", 1)[1])
    except BaseException:
        drop_uploads([d for d in found if d])
        raise
    new = iter(zip(files, names))
    for i, kept in enumerate(found):
        if kept:
            continue
        f, filename = next(new)
        upload, folder = uploads.new_folder()
        found[i] = {"id": upload, "folder": folder, "filename": filename, "new": True}
        try:
            found[i]["path"] = save_upload(f, filename, folder)
            uploads.keep(folder, found[i]["path"], filename, upload_owner())
        except BaseException:
            drop_uploads(found)
            raise
    return found


def recent_owner(new=False):
    """Who sees a file under "Print again": the account that is signed in, or else this browser."""
    if session.get("user") or new or request.cookies.get(scanproxy.BROWSER_COOKIE):
        return scanproxy.owner_key()
    return None


def printed_before(name):
    """A file from "Print again", as if it had just been uploaded."""
    r = recent.find(name, recent_owner())
    if not r:
        raise PrintProblem("That file isn't on the hub any more. Choose it from your device again.")
    upload, folder = uploads.new_folder()
    try:
        path = folder / r["file"]
        shutil.copyfile(recent.path(r), path)
        path.chmod(0o644)
    except OSError:
        uploads.drop(folder)
        raise PrintProblem("That file isn't on the hub any more. Choose it from your device again.")
    return {"id": upload, "folder": folder, "path": path, "filename": r["filename"], "new": True, "recent": r["id"]}


def keep_recent(docs, printer):
    """Keep the printed files for "Print again". Printing has worked already, so this never fails it."""
    try:
        wanted = json.loads(request.form.get("again") or "{}")
        values = {k: v for k, v in wanted["values"].items() if re.fullmatch(r"[a-z_]{1,20}", k)
                  and (isinstance(v, bool) or isinstance(v, str) and len(v) <= 80)} if len(request.form.get("again", "")) < 4000 else {}
        pages = str(wanted.get("pages", ""))[:200] if len(docs) == 1 else ""
    except (ValueError, KeyError, TypeError, AttributeError):
        values, pages = {}, ""
    again = {"printer": printer, "values": values, "pages": pages if PAGES_RE.match(pages) else ""}
    for d in docs:
        try:
            digest = d["folder"] / "digest"
            recent.keep(recent_owner(new=True), d["path"], d["filename"], digest.read_text() if digest.exists() else d["id"], again, d.get("recent"))
        except OSError as e:
            print(f"[portal] couldn't keep a file for \"Print again\": {e}", flush=True)


def recent_views():
    return [{"id": r["id"], "name": r["filename"], "size": r["size"], "at": r["at"], "pinned": r["pinned"], "pdf": r["file"].endswith(".pdf"),
             "again": r["again"]} for r in recent.mine(recent_owner())]


def drop_uploads(docs, only_new=True):
    for d in docs:
        if d and (d.get("new") or not only_new):
            uploads.drop(d["folder"])


MAX_FILES = 30                                   # in one print job
EXPIRED = {"ok": False, "expired": True}         # the page uploads the file again


@app.post("/print")
def print_file():
    docs, kept = [], None
    try:
        printer = request.form.get("printer", "")
        offers = print_settings(printer)
        options = print_options(offers)
        by_hand = offers and request.form.get("turn")        # fronts now, backs once the paper is turned over
        planned = offers and request.form.get("plan")
        if not planned and not by_hand:
            options.update(layout_options())
        docs = receive_uploads() or []
        if not docs:
            return EXPIRED
        if by_hand or planned:
            kept = docs[0] if len(docs) == 1 else join_documents(docs, printer)
        if by_hand:
            # Otherwise the Print page shows what to do next.
            done = start_turn(kept, printer, offers, options, by_hand) and f"Sent \u201c{kept['filename']}\u201d to {printer}."
        elif planned:
            path, options = make_sheets(kept["path"], kept["folder"], printer, offers, options, planned)
            user = job_owner()
            job = print_job(printer, path, kept["filename"], options, user)
            note_sent(job, printer, kept["filename"], options, user, page_numbers(planned))
            done = f"Sent \u201c{kept['filename']}\u201d to {printer} (job {job})."
        else:
            for d in docs:
                done = send_to_printer(printer, d["path"], d["filename"], options)
            if len(docs) > 1:
                done = f"Sent {len(docs)} files to {printer}."
        if request.headers.get("X-Upload") and not request.form.get("nokeep"):       # without the script there's no list either
            keep_recent(docs, printer)
        drop_uploads([*docs, kept], only_new=False)
        if done:
            flash(done, "ok")
    except PrintProblem as e:
        again = kept if request.form.get("upload") else None
        drop_uploads([d for d in [*docs, kept] if d is not again])
        if again:
            return {"ok": False, "error": str(e), "upload": again["id"]}
        flash(str(e), "error")
    return upload_reply(redirect(url_for("print_page")))


# ----------------------------------------- both sides, turned over by hand ---
def turn_owners(new=False):
    """Who the unfinished jobs of this browser belong to."""
    user, browser = session.get("user"), scanproxy.browser_id() if new else request.cookies.get(scanproxy.BROWSER_COOKIE)
    return [k for k in (user and "u:" + user, browser and "b:" + browser) if k]


def start_turn(doc, printer, offers, options, text):
    """Keep the job and print the first fronts. True if there is nothing on the backs."""
    paper = next((p for p in offers["papers"] if p["id"] == options.get("PageSize")), None)
    try:
        wanted, runs = json.loads(text), []
        short = wanted.get("edge") == "short"
        if not paper or not isinstance(wanted["runs"], list) or not 1 <= len(wanted["runs"]) <= 1000:
            raise ValueError
        for fronts, backs in wanted["runs"]:
            for plan in (fronts, backs):             # checked now, not when half of it is on paper
                if not isinstance(plan.get("sides"), list) or len(plan["sides"]) != len(fronts["sides"]) or not plan["sides"]:
                    raise ValueError
            # A part's backs can all be blank, so the sheets are checked together.
            sheets.read_plan(json.dumps({"sides": fronts["sides"] + backs["sides"]}), paper)
            runs.append([fronts, backs])
    except sheets.SheetError as e:
        raise PrintProblem(str(e))
    except (ValueError, KeyError, TypeError, AttributeError):
        raise PrintProblem("The page layout didn't arrive correctly. Reload the page and try again.")
    ready = flat_pdf(as_pdf(doc["path"], printer), doc["folder"])
    turn = turns.new(ready, owners=turn_owners(new=True), printer=printer, filename=doc["filename"], options=options,
                     user=job_owner(), short=short, runs=runs, step=0, job=None)
    try:
        return print_step(turns.read(turn, turn_owners(new=True)), offers)
    except BaseException:
        turns.drop(turn)
        raise


def has_pages(plan):
    return any(s.get("pages") for s in plan["sides"])


def print_step(t, offers, order=False, over=False):
    """Print the next fronts or backs of a kept job. True when that was the last of it."""
    plan = t["runs"][t["step"] // 2][t["step"] % 2]
    if t["step"] % 2:
        # Turned like the page of a book, the paper is the right way up for the long edge; for the short edge the backs go upside down.
        upside_down = t["short"] != over
        plan = {**plan, "sides": [{**s, "over": upside_down} for s in (reversed(plan["sides"]) if order else plan["sides"])]}
    if has_pages(plan):
        _, folder = uploads.new_folder()                 # the programs that read documents can't look into the kept job
        try:
            source = folder / "document.pdf"
            shutil.copyfile(turns.document(t["id"]), source)
            source.chmod(0o644)
            path, options = make_sheets(source, folder, t["printer"], offers, dict(t["options"], sides="one-sided"), json.dumps(plan))
            t["job"] = print_job(t["printer"], path, t["filename"], options, t["user"])
            note_sent(t["job"], t["printer"], t["filename"], options, t["user"], page_numbers(json.dumps(plan)), turn=t["id"],
                      side="backs" if t["step"] % 2 else "fronts")
        finally:
            uploads.drop(folder)
    t["step"] += 1
    while t["step"] < 2 * len(t["runs"]) and not has_pages(t["runs"][t["step"] // 2][t["step"] % 2]):
        t["step"] += 1                                   # nothing on these backs: no need to turn the paper
    if t["step"] >= 2 * len(t["runs"]):
        turns.drop(t["id"])
        return True
    turns.write(t["id"], t)
    return False


def turn_views():
    """What the Print page shows about this browser's unfinished jobs."""
    found, c, noted = [], None, {s["job"]: s for s in sent.mine(turn_owners()) if s["turn"]}
    for t in turns.mine(turn_owners()):
        state, note = "sent", noted.get(t["job"])
        if note and note["turn"] == t["id"] and note["stopped"]:
            continue                                     # shown as a stopped job until that goes on
        try:
            c = c or conn()
            job = c.getJobAttributes(t["job"], ["job-state"]).get("job-state") if t["job"] else 9
            state = {5: "printing", 7: "canceled", 8: "canceled", 9: "sent"}.get(job, "waiting")
        except CupsDown:
            state = "waiting"
        except cups.IPPError:
            pass                                         # the print system forgets jobs after a day: it's done
        run, backs = divmod(t["step"], 2)
        found.append({"id": t["id"], "file": t["filename"], "printer": t["printer"], "step": t["step"], "backs": bool(backs), "state": state,
                      "sent": note["id"] if note and state in ("printing", "waiting") and len(paper_order(note)) > 1 else None,
                      "part": run + 1, "parts": len(t["runs"]), "sheets": len(t["runs"][run][0]["sides"]) * int(t["options"].get("copies", 1))})
    return found


@app.get("/print/turns")
def print_turns():
    return {"turns": turn_views()}


@app.post("/print/turns/<turn>/<action>")
def print_turn(turn, action):
    owners, done, error = turn_owners(), False, None
    if action not in ("next", "again", "stop") or not turns.read(turn, owners):
        return {"ok": False, "error": None if action == "stop" else "This job is finished already, or it was too long ago.", "turns": turn_views()}
    with turns.locked(turn):
        t = turns.read(turn, owners)
        if t and action == "stop":
            turns.drop(turn)
        elif t and request.form.get("step") == str(t["step"]):       # else it was pressed twice
            try:
                if action == "again" and t["step"]:
                    t["step"] -= 1
                    while t["step"] and not has_pages(t["runs"][t["step"] // 2][t["step"] % 2]):
                        t["step"] -= 1
                done = print_step(t, print_settings(t["printer"]), bool(request.form.get("order")), bool(request.form.get("over")))
            except PrintProblem as e:
                error = str(e)
    if done:
        flash(f"Sent the back sides of \u201c{t['filename']}\u201d to {t['printer']}.", "ok")
    return {"ok": not error, "error": error, "done": done, "turns": turn_views()}


# ------------------------------------------------- stopping and going on later ---
def page_numbers(plan_text):
    """The document's page on each side of a plan, None for an empty side. One None instead of the list if
    the sides can't be told apart by a page number: several pages on a sheet, or one page across several."""
    found = [[p[0] for p in s.get("pages") or []] for s in json.loads(plan_text)["sides"]]
    used = [p for pages in found for p in pages]
    return [pages[0] if pages else None for pages in found], len(set(used)) == len(used) and all(len(p) < 2 for p in found)


def note_sent(job, printer, filename, options, user, numbers, copy=None, turn=None, side=None):
    """Remember what is on the pages of a job, in case it's stopped halfway. The document isn't kept."""
    if options.get("sides") is None:
        return                                           # the printer decides, so it's unknown what shares a sheet
    try:
        sent.new(owners=turn_owners(new=True), job=job, at=time.time(), printer=printer, filename=filename, options=options, user=user,
                 numbers=numbers[0], by_number=numbers[1], copy=copy, turn=turn, side=side, stopped=False)
    except OSError as e:
        print(f"[portal] job {job} can't be continued if it's stopped: {e}", flush=True)


def paper_order(s):
    """The sheets of a sent job as they come out of the printer: [copy, [side, …]], sides counted from 0."""
    both, copies, count = s["options"]["sides"] != "one-sided", int(s["options"].get("copies", 1)), len(s["numbers"])
    last_first, own_copies = sheets.print_order(s["printer"])
    stack = [[i, i + 1] if both and i + 1 < count else [i] for i in range(0, count, 2 if both else 1)]
    if last_first:
        stack.reverse()
    if s["copy"]:
        return [[s["copy"][sides[0]], sides] for sides in stack]
    if s["options"].get("collate") == "false" and not (both and own_copies):
        return [[c, sides] for sides in stack for c in range(1, copies + 1)]
    return [[c, sides] for c in range(1, copies + 1) for sides in stack]


def print_system_job(c, s):
    """The job's state in the print system, or None if it isn't there. Job numbers can start at 1 again after a reinstall."""
    try:
        a = c.getJobAttributes(s["job"], ["job-state", "time-at-creation", "job-printer-uri"])
    except cups.IPPError:
        return None
    same = a.get("job-printer-uri", "").rsplit("/", 1)[-1] == s["printer"] and abs(a.get("time-at-creation", 0) - s["at"]) < 120
    return a.get("job-state") if same else None


def unfinished_jobs():
    """This browser's jobs that are only half printed, for the reminder on the other pages."""
    owners = turn_owners()
    stopped = [s for s in sent.mine(owners) if s["stopped"]]
    return stopped + [t for t in turns.mine(owners) if t["job"] not in {s["job"] for s in stopped if s["turn"] == t["id"]}]


def sent_views():
    """What the Print page shows about this browser's jobs that are printing or were stopped."""
    owners, found, c = turn_owners(), [], None
    waiting = {(t["id"], t["job"]) for t in turns.mine(owners)}      # these have a card of their own
    for s in sorted(sent.mine(owners), key=lambda s: (not s["stopped"], s["job"])):
        view = {"id": s["id"], "file": s["filename"], "printer": s["printer"], "side": s["side"]}
        if s["stopped"]:
            found.append({**view, "state": "stopped", "both": s["options"]["sides"] != "one-sided", "byNumber": s["by_number"],
                          "copies": int(s["options"].get("copies", 1)) if not s["copy"] else max(s["copy"]),
                          "sheets": [[copy, sides[0] + 1, [s["numbers"][i] for i in sides]] for copy, sides in paper_order(s)]})
            continue
        try:
            c = c or conn()
            state = print_system_job(c, s)
        except CupsDown:
            break
        if state is None or state >= 7:
            sent.drop(s["id"])                           # printed or canceled
        elif (s["turn"], s["job"]) not in waiting and len(paper_order(s)) > 1:
            found.append({**view, "state": "printing" if state == 5 else "waiting"})
    return found


def cards_shown():
    """This browser's jobs that have a card of their own on the Print page, so the queue there leaves them out."""
    owners = turn_owners()
    return [s for s in sent.mine(owners) if s["stopped"] or len(paper_order(s)) > 1] + [t for t in turns.mine(owners) if t["job"]]


def stop_sent(s):
    """Stop a job, and fetch its document first: the print system deletes it when the job ends."""
    c, copy = conn(), None
    if (print_system_job(c, s) or 9) >= 7:
        sent.drop(s["id"])
        raise PrintProblem(f"\u201c{s['filename']}\u201d has already been sent to the printer completely, so it can't be stopped here any more.")
    try:
        copy = c.getDocument(f"ipp://localhost/printers/{s['printer']}", s["job"], 1)["file"]
        shutil.copyfile(copy, sent.document(s["id"]))
        sent.write(s["id"], {**s, "stopped": True})
        c.cancelJob(s["job"])
    except (cups.IPPError, RuntimeError, OSError, KeyError) as e:
        print(f"[portal] job {s['job']} can't be stopped: {e}", flush=True)
        if (print_system_job(c, s) or 9) >= 7:
            sent.drop(s["id"])
            raise PrintProblem(f"\u201c{s['filename']}\u201d was just finished, so there is nothing to stop.")
        sent.document(s["id"]).unlink(missing_ok=True)
        sent.write(s["id"], {**s, "stopped": False})
        raise PrintProblem("The hub couldn't stop this job. Try again, or press Cancel under Recent jobs.")
    finally:
        if copy:
            Path(copy).unlink(missing_ok=True)


def print_rest(s, good):
    """Print a stopped job from where it was. good: how many sheets came out well."""
    order = paper_order(s)[good:]
    if sheets.print_order(s["printer"])[0]:
        order.reverse()                                  # the print system turns it around once more
    both, sides = s["options"]["sides"] != "one-sided", []
    for i, (copy, on_sheet) in enumerate(order):
        sides += [(n, copy) for n in on_sheet]
        if both and len(on_sheet) == 1 and i + 1 < len(order):
            sides.append((None, copy))                   # an empty back, so the next copy starts on its own sheet
    if len(sides) > sheets.MAX_SIDES:
        raise PrintProblem(f"That's more than {sheets.MAX_SIDES} pages. Print the rest as a new job, in parts.")
    _, folder = uploads.new_folder()
    try:
        source, target, wanted = folder / "document.pdf", folder / "rest.pdf", folder / "order.json"
        shutil.copyfile(sent.document(s["id"]), source)
        source.chmod(0o644)
        wanted.write_text(json.dumps([0 if n is None else n + 1 for n, _ in sides]))
        run_sheets("pick", source, wanted, target)
        options = {k: v for k, v in s["options"].items() if k not in ("copies", "collate")}
        job = print_job(s["printer"], target, s["filename"], options, s["user"])
    finally:
        uploads.drop(folder)
    note_sent(job, s["printer"], s["filename"], options, s["user"], ([None if n is None else s["numbers"][n] for n, _ in sides], s["by_number"]),
              copy=[c for _, c in sides], turn=s["turn"], side=s["side"])
    if s["turn"]:
        with turns.locked(s["turn"]):
            t = turns.read(s["turn"], turn_owners())
            if t and t["job"] == s["job"]:
                turns.write(t["id"], {**t, "job": job})
    sent.drop(s["id"])


@app.get("/print/sent")
def print_sent():
    return {"sent": sent_views(), "turns": turn_views()}


@app.get("/print/sent/<job>.pdf")
def print_sent_pdf(job):
    s = sent.read(job, turn_owners())
    if not s or not s["stopped"]:
        abort(404)
    response = send_file(sent.document(job), mimetype="application/pdf", conditional=True)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@app.post("/print/sent/<job>/<action>")
def print_sent_action(job, action):
    owners, error = turn_owners(), None
    if action not in ("stop", "rest", "drop"):
        abort(404)
    with sent.locked(job):
        s = sent.read(job, owners)
        try:
            if not s:
                # Pressed twice, or finished in the meantime. The page shows what's left.
                error = "This job is finished already." if action == "stop" else None
            elif action == "stop" and not s["stopped"]:
                # Fronts stopped with their backs already waiting: those would come out on blank paper.
                for later in sorted(sent.mine(owners), key=lambda x: -x["job"]):
                    if s["turn"] and later["turn"] == s["turn"] and later["job"] > s["job"] and not later["stopped"]:
                        stop_sent(later)
                stop_sent(s)
            elif action == "rest" and s["stopped"]:
                good = request.form.get("good", "")
                if not good.isascii() or not good.isdigit() or int(good) >= len(paper_order(s)):
                    raise PrintProblem("There are no such pages in this job.")
                print_rest(s, int(good))
            elif action == "drop" and s["stopped"]:
                sent.drop(job)
        except PrintProblem as e:
            error = str(e)
    return {"ok": not error, "error": error, "sent": sent_views(), "turns": turn_views()}


@app.post("/print/open")
def print_open():
    """Convert a file the browser can't show itself. The page loads the PDF from the address in the answer."""
    kept = None
    try:
        docs = receive_uploads()
        if not docs:
            return EXPIRED
        kept = docs[0]
        pdf = as_pdf(kept["path"], request.form.get("printer", ""))
        uploads.keep(kept["folder"], pdf, kept["filename"], upload_owner())
    except PrintProblem as e:
        if kept:
            uploads.drop(kept["folder"])
        return {"ok": False, "error": str(e)}
    return {"ok": True, "upload": kept["id"], "pdf": url_for("print_open_pdf", upload=kept["id"])}


@app.get("/print/open/<upload>.pdf")
def print_open_pdf(upload):
    kept = uploads.find(upload, upload_owner())
    if not kept or kept["path"].suffix.lower() != ".pdf":
        abort(404)
    response = send_file(kept["path"], mimetype="application/pdf", conditional=True)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@app.get("/print/recent")
def print_recent():
    return {"recent": recent_views()}


@app.get("/print/recent/<name>/file")
def print_recent_file(name):
    r = recent.find(name, recent_owner())
    if not r or not recent.path(r).is_file():
        abort(404)
    response = send_file(recent.path(r), mimetype=recent.KINDS[recent.path(r).suffix], conditional=True)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.post("/print/recent/<name>/<action>")
def print_recent_action(name, action):
    owner, error = recent_owner(), None
    if action in ("pin", "unpin"):
        if not recent.pin(name, owner, action == "pin"):
            error = "There's no room for more pinned files. Unpin or delete another one first."
    elif action == "drop" and name == "all":
        if owner:
            recent.drop_owner(owner)
    elif action == "drop":
        if recent.find(name, owner):
            recent.drop(name)
    else:
        abort(404)
    return {"ok": not error, "error": error, "recent": recent_views()}


@app.post("/admin/recent")
@require_admin
def admin_recent():
    days = request.form.get("days", "")
    if days not in map(str, recent.CHOICES):
        abort(400)
    store.save_setting("keep_days", days)
    recent.sweep()
    flash("Printed files aren't kept any more. The ones the hub had are deleted." if days == "0"
          else f"Printed files are now kept for {days} day{'s' if days != '1' else ''}.", "ok")
    return redirect(url_for("admin") + "#print-again")


@app.post("/print/discard")
def print_discard():
    for upload in request.form.getlist("upload")[:MAX_FILES + 1]:
        kept = uploads.find(upload, upload_owner())
        if kept:
            uploads.drop(kept["folder"])
    return {"ok": True}


def told(message, kind):
    """The answer to a button on the Home or Print page. live.js (X-Live header) stays on the page, so a chosen file isn't lost."""
    if request.headers.get("X-Live"):
        return {"ok": kind == "ok", "message": message}
    flash(message, kind)
    return redirect(url_for("index") if urllib.parse.urlsplit(request.referrer or "").path == url_for("index") else url_for("print_page"))


@app.post("/printers/<name>/test")
def print_test_page(name):
    """Anyone on the LAN can print a test page to check a printer works."""
    if not NAME_RE.match(name):
        abort(404)
    try:
        c = conn()
        queues = c.getPrinters()
        if name not in queues or is_rejecting(queues[name]):
            abort(404)
        with _cups_user_lock:
            cups.setUser("test-page")
            try:
                job = c.printTestPage(name)
            finally:
                cups.setUser("root")
        _status_cache.clear()
        remember_job(job, "Test page")
        return told(f"Test page sent to {name} (job {job}). It shows the printer's colors and alignment.", "ok")
    except cups.IPPError as e:
        return told(f"Couldn't send the test page: {e.args[-1] if e.args else e}", "error")


@app.post("/jobs/<int:job_id>/cancel")
def cancel_job(job_id):
    try:
        conn().cancelJob(job_id)
        return told(f"Job {job_id} canceled.", "ok")
    except cups.IPPError as e:
        return told(f"Couldn't cancel job {job_id}: {e.args[-1] if e.args else e}", "error")


# ------------------------------------------------------------------ admin ---
def admin_printers():
    """Printers plus their queue length and nozzle care, for Admin → Printers."""
    printers, queued = list_printers(), {}
    try:
        c = conn()
        care.refresh(c)
        counter.refresh(c)
        for a in c.getJobs(which_jobs="not-completed", requested_attributes=["job-id", "job-printer-uri"]).values():
            name = a.get("job-printer-uri", "").rsplit("/", 1)[-1]
            queued[name] = queued.get(name, 0) + 1
    except (RuntimeError, cups.IPPError):
        pass                                 # shows what was known at the last check
    for p in printers:
        p["care"], p["jobs"] = care.view(care.get(p["name"])), queued.get(p["name"], 0)
        p["pages"] = counter.view(p["name"])
    return printers


@app.get("/admin/printers/live")
@require_admin
def admin_printers_live():
    """Polled by the Admin page, so printer status changes without a reload."""
    try:
        printers = admin_printers()
    except (RuntimeError, cups.IPPError):
        return {"printers": {}}, 503         # CUPS restarting: the page keeps what it shows
    live = app.jinja_env.get_template("_printer_live.html").make_module(
        {"csrf_token": csrf_token, "url_for": url_for})
    return {"printers": {p["name"]: {"status": live.status_cell(p), "pill": live.care_pill(p["care"]),
                                     "care": live.care_state(p), "pages": live.pages_pill(p["pages"]),
                                     "counted": live.pages_state(p)} for p in printers}}


@app.get("/admin")
@require_admin
def admin():
    printers = admin_printers()
    for p in printers:
        p["commands"], p["layouts"] = care.abilities(conn(), p["name"])
    devices = None
    if request.args.get("discover"):
        try:
            raw = conn().getDevices(timeout=10)
            devices = sorted(
                ({"uri": u, "info": a.get("device-info", ""),
                  "model": a.get("device-make-and-model", ""),
                  "cls": a.get("device-class", ""), "device_id": a.get("device-id", "")}
                 for u, a in raw.items() if ":" in u),
                key=lambda d: (d["cls"] != "direct", d["info"]))
        except cups.IPPError as e:
            flash(f"Device discovery failed: {e}", "error")

    probe = request.args.get("probe", "").strip()
    if probe:
        if HOST_RE.match(probe):
            try:
                socket.getaddrinfo(probe, None)
                devices = probe_host(probe)
                if not devices:
                    flash(f"No printer services answered at {probe} (checked ports 631, 9100, 515).", "error")
            except socket.gaierror:
                devices = []
                flash(f"The hub couldn't resolve the name \u201c{probe}\u201d. Use the printer's IP address instead.", "error")
        else:
            flash("Enter an IP address or hostname, e.g. 192.168.1.50", "error")

    # Mark devices that already have a queue; the scan list hides them unless ?all=1.
    devices_added = []
    scanners, scanners_updated = detected_scanners()
    if scanners is None:
        # The scan app reports what it found when its device list is first asked for
        # (the Scan page used to do that; it doesn't load the app until a scanner is on).
        threading.Thread(target=_ask_scan_app_for_devices, daemon=True).start()
    add_scanner_states(scanners)
    if devices:
        serials = serial_lookup(scanners)
        for d in devices:
            d["added_as"] = queue_for_device(d, printers)
            d["serial"] = device_serial(d["uri"], d.get("device_id"), serials)
            if "suggest" not in d:
                d["suggest"] = "everywhere" if driverless_uri(d["uri"]) else ""
        # Other connections to a printer that already has a queue (same serial,
        # e.g. the Wi-Fi side of a USB printer) belong with the added ones.
        added_serials = {d["serial"]: d["added_as"] for d in devices if d["added_as"] and d["serial"]}
        for d in devices:
            if not d["added_as"] and d["serial"] in added_serials:
                d["same_as"] = added_serials[d["serial"]]
        # Serial ports and the braille driver aren't printers people want here.
        devices = [d for d in devices if not d["uri"].startswith(("serial:", "cups-brf:"))]
        devices_added = [d for d in devices if d["added_as"] or d.get("same_as")]
        devices = [d for d in devices if not (d["added_as"] or d.get("same_as"))]

    log_tail = ""
    log = DRIVERS_DIR / "install.log"
    if log.exists():
        log_tail = "\n".join(log.read_text(errors="replace").splitlines()[-60:])

    return render_template(
        "admin.html", printers=printers, devices=devices, probe=probe,
        users=store.list_users(), allow_signup=ALLOW_SIGNUP, limits=scanproxy.LIMITS,
        scan_sessions=scanproxy.sessions(), my_scan_key=scanproxy.my_key(), now=time.time(),
        scanners=scanners, scanners_updated=scanners_updated,
        devices_added=devices_added,
        prefill_uri=request.args.get("uri", ""), prefill_model=request.args.get("model", ""),
        prefill_info=request.args.get("info", ""),
        prefill_same=next((p["name"] for p in printers if p["name"] == request.args.get("same")), "")
        if request.args.get("uri") else "",
        prefill_name=queue_name_from(request.args.get("info", "")),
        prefill_driverless=driverless_uri(request.args.get("uri", "")),
        driver_choices=suggest_drivers(request.args.get("info", "")) if request.args.get("uri") else [],
        keep_days=recent.keep_days(), kept_files=recent.usage(),
        avahi_missing=not avahi_running(), replaced=backup.last_replaced(),
        log_tail=log_tail, weak_password=ADMIN_PASSWORD in ("changeme", "admin", "password"),
        apt_list=(DRIVERS_DIR / "apt-packages.txt").read_text() if (DRIVERS_DIR / "apt-packages.txt").exists() else "",
    )


@app.post("/admin/printers/add")
@require_admin
def admin_add_printer():
    name = request.form.get("name", "").strip()
    uri = request.form.get("uri", "").strip()
    model = request.form.get("model", "").strip()
    if model == "__other":                  # "Other…" in the driver list: typed by hand
        model = request.form.get("model_custom", "").strip()
    model = model or "everywhere"
    desc = request.form.get("desc", "").strip()[:127]
    loc = request.form.get("location", "").strip()[:127]
    if not NAME_RE.match(name):
        flash("Queue name may only contain letters, numbers, - and _ (no spaces).", "error")
        return redirect(url_for("admin", uri=uri, model=model) + "#add-form")
    if not re.match(r"^[a-z][a-z0-9+.-]*:", uri) or len(uri) > 1024:
        flash("Enter a valid device URI, e.g. ipp://192.168.1.50/ipp/print or socket://192.168.1.50:9100", "error")
        return redirect(url_for("admin", model=model) + "#add-form")
    if model == "everywhere" and not driverless_uri(uri):
        flash("The driverless (everywhere) driver needs an ipp://, ipps:// or dnssd://…_ipp… address. "
              "Use the printer's IPP address (e.g. ipp://<printer-ip>/ipp/print), or pick a driver for this one.", "error")
        return redirect(url_for("admin", uri=uri) + "#add-form")

    cmd = ["lpadmin", "-p", name, "-E", "-v", uri, "-m", model,
           "-o", "printer-is-shared=true", "-o", "printer-error-policy=retry-job"]
    if desc:
        cmd += ["-D", desc]
    if loc:
        cmd += ["-L", loc]
    try:
        existed = name in conn().getPrinters()
    except (RuntimeError, cups.IPPError):
        existed = True                       # can't tell: never delete it below
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if p.returncode != 0:
        hint = (" The printer did not answer as an IPP Everywhere device, so pick a specific driver instead."
                if model == "everywhere" else "")
        flash(f"Adding printer failed: {(p.stderr or p.stdout).strip()}{hint}", "error")
        return redirect(url_for("admin", uri=uri, model=model) + "#add-form")
    # When CUPS can't reach the printer, "everywhere" still reports success but makes a
    # raw queue with no driver (files go out unconverted, options ignored). Catch that.
    if model == "everywhere":
        try:
            made = conn().getPrinters().get(name, {}).get("printer-make-and-model", "")
        except (RuntimeError, cups.IPPError):
            made = ""
        if made == "Local Raw Printer":
            if not existed:
                subprocess.run(["lpadmin", "-x", name], capture_output=True)
            host = device_host_port(uri)[0] or uri
            flash(f"Couldn't set up {name}: the hub couldn't reach the printer at {host} to ask what it can do, "
                  "so the driverless (everywhere) driver can't be used. Check the printer is on, and try its IP "
                  "address instead, e.g. ipp://<printer-ip>/ipp/print. A .local name needs Avahi on the host.", "error")
            return redirect(url_for("admin", uri=uri, model=model) + "#add-form")
    subprocess.run(["cupsenable", name], capture_output=True)
    subprocess.run(["cupsaccept", name], capture_output=True)
    if request.form.get("default"):
        conn().setDefault(name)
    flash(f"Printer {name} added and shared.", "ok")
    return redirect(url_for("admin") + "#printers")


@app.post("/admin/printers/<name>/<action>")
@require_admin
def admin_printer_action(name, action):
    if not NAME_RE.match(name):
        abort(404)
    c = conn()
    try:
        _status_cache.clear()
        if action == "delete":
            c.deletePrinter(name)
            care.forget(name)
            counter.forget(name)
            flash(f"Removed {name}.", "ok")
        elif action == "default":
            c.setDefault(name)
            flash(f"{name} is now the default printer.", "ok")
        elif action == "test":
            job = c.printTestPage(name)
            flash(f"Test page sent to {name} (job {job}).", "ok")
        elif action in care.COMMANDS:
            if action not in care.commands(c, name):
                abort(404)
            job = care.run_command(name, action)
            flash((f"Cleaning the print heads of {name} (job {job}). Print a self test page afterwards to check."
                   if action == "clean" else f"Self test page sent to {name} (job {job}). Gaps in the pattern mean "
                   "blocked nozzles: clean the print heads, then test again."), "ok")
        elif action == "cancelall":
            c.cancelAllJobs(name=name, purge_jobs=False)     # keep the job history
            flash(f"Canceled everything waiting on {name}.", "ok")
        elif action == "resume":
            c.enablePrinter(name)
            c.acceptJobs(name)
            flash(f"{name} resumed.", "ok")
        elif action == "disable":
            # Keep the queue and its settings, but stop jobs, hide it from the
            # Home/Print pages and stop offering it to laptops on the network.
            c.rejectJobs(name, reason=DISABLED_REASON)
            c.disablePrinter(name, reason=DISABLED_REASON)
            c.setPrinterShared(name, False)
            flash(f"{name} is disabled: hidden from the Print page and not shared. Enable it any time.", "ok")
        elif action == "enable":
            c.enablePrinter(name)
            c.acceptJobs(name)
            c.setPrinterShared(name, True)
            flash(f"{name} is enabled and shared again.", "ok")
        else:
            abort(404)
    except cups.IPPError as e:
        flash(f"{action} failed: {e}", "error")
    except RuntimeError as e:
        flash(f"Couldn't send that to {name}: {e}", "error")
    return redirect(url_for("admin") + "#printers")


@app.post("/admin/printers/<name>/care")
@require_admin
def admin_printer_care(name):
    """Nozzle care: save the schedule, print a page now, or start on a fresh sheet."""
    c = conn()
    if not NAME_RE.match(name) or name not in c.getPrinters():
        abort(404)
    do = request.form.get("do", "save")
    try:
        if do == "now":
            care.refresh(c)
            job = care.send(c, name)
            flash(f"Nozzle care page sent to {name} (job {job})." if job else
                  f"{name} already has a nozzle care page waiting. Is the printer on?", "ok" if job else "error")
        elif do in ("good", "bad", "clean", "check", "dismiss"):
            message = care.answer(c, name, do)
            if message:
                flash(message, "ok")
        elif do == "newsheet":
            care.update(name, next_part=1)
            flash(f"The next nozzle care page on {name} starts a new sheet.", "ok")
        else:
            values = care.parse_form(request.form)
            care.save(name, values)
            flash(f"Nozzle care for {name}: {care.view(care.get(name))['label']}." if values["enabled"]
                  else f"Nozzle care for {name} is off.", "ok")
    except ValueError as e:
        flash(str(e), "error")
    except RuntimeError as e:
        flash(f"Couldn't print on {name}: {e}", "error")
    return redirect(url_for("admin") + "#printers")


@app.post("/admin/printers/<name>/pages")
@require_admin
def admin_printer_pages(name):
    """The page counter: when to be reminded of the ink, and that it was refilled."""
    if not NAME_RE.match(name) or name not in conn().getPrinters():
        abort(404)
    do = request.form.get("do", "save")
    if do == "refilled":
        counter.refresh(conn())              # pages that finished a moment ago used the old ink
        counter.refilled(name)
        flash(f"Counting the pages of {name} from the start again.", "ok")
    elif do == "later":
        counter.later(name)
        flash("OK, you'll be reminded again a bit later.", "ok")
    elif not request.form.get("remind"):
        counter.save(name, 0)
        flash(f"No ink reminder for {name}.", "ok")
    else:
        try:
            every = int(request.form.get("every", ""))
            if not 10 <= every <= counter.MOST:
                raise ValueError
            counter.save(name, every)
            flash(f"The hub reminds you after {every:,} pages on {name}.", "ok")
        except ValueError:
            flash(f"Enter a number of pages from 10 to {counter.MOST:,}.", "error")
    return redirect(url_for("admin") + "#printers")


def install_summary(ok, out):
    """One plain sentence for the top of an install result."""
    skipped = re.search(r"SKIPPED ([^:]+): (.*)", out)
    if skipped:
        return f"{skipped.group(1)} wasn't installed: {skipped.group(2)}"
    if "Skipped: only .deb" in out:
        return "Not installed: only .deb, .ppd, .ppd.gz and .sh files are supported."
    if ok:
        return "Installed. The new drivers now appear under Add a printer → Driver → Search installed drivers…"
    return "Finished with errors: see the full output."


def install_result(title, ok, out):
    """Inline fragment for the Admin page (partial=1), else the full result page."""
    ctx = dict(title=title, ok=ok, output=out, summary=install_summary(ok, out), log_url=url_for("admin_driver_log"))
    if request.form.get("partial"):
        return render_template("_install_result.html", **ctx)
    return render_template("result.html", **ctx)


@app.get("/admin/drivers/log")
@require_admin
def admin_driver_log():
    """The driver install log (newest at the bottom), e.g. opened in a new tab from an install result."""
    log = DRIVERS_DIR / "install.log"
    lines = log.read_text(errors="replace").splitlines()[-400:] if log.exists() else []
    return render_template("result.html", title="Driver install log", ok=True, show_status=False,
                           output="\n".join(lines) or "(empty)")


@app.post("/admin/drivers/upload")
@require_admin
def admin_driver_upload():
    files = [f for f in request.files.getlist("files") if f and f.filename]
    if not files:
        flash("Choose one or more driver files.", "error")
        return redirect(url_for("admin") + "#drivers")
    outputs, ok = [], True
    with tempfile.TemporaryDirectory(prefix="drv-") as tmp:
        for f in files:
            name = secure_filename(f.filename)
            if not re.search(r"\.(deb|ppd|ppd\.gz|sh)$", name, re.I):
                ok = False
                outputs.append(f"### {f.filename}\nSkipped: only .deb, .ppd, .ppd.gz and .sh files are supported.")
                continue
            path = Path(tmp) / name
            f.save(path)
            rc, out = run_hub_driver("add", str(path))
            ok &= rc == 0
            outputs.append(f"### {name}\n{out}")
    return install_result("Driver install", ok, "\n\n".join(outputs))


@app.post("/admin/drivers/apt")
@require_admin
def admin_driver_apt():
    pkgs = request.form.get("packages", "").split()
    if not pkgs or not all(re.match(r"^[a-z0-9][a-z0-9+.:-]+$", p) for p in pkgs):
        flash("Enter Debian package names separated by spaces, e.g. printer-driver-dymo", "error")
        return redirect(url_for("admin") + "#drivers")
    rc, out = run_hub_driver("apt", *pkgs)
    return install_result("Package install", rc == 0, out)


DRIVERISH = re.compile(r"print|scan|driver|ppd|cups|sane|foomatic|gutenprint|hplip|splix|brlaser|ptouch|toner|laser|inkjet", re.I)


@app.get("/admin/drivers/check")
@require_admin
def admin_driver_check():
    """Look up typed package names before installing: exists? installed? what is it?"""
    pkgs = list(dict.fromkeys(request.args.get("packages", "").lower().split()))[:20]
    if not pkgs or not all(re.match(r"^[a-z0-9][a-z0-9+.:-]+$", p) for p in pkgs):
        flash("Enter Debian package names separated by spaces, e.g. printer-driver-dymo", "error")
        return redirect(url_for("admin") + "#drivers")
    rc, out = run_hub_driver("check", *pkgs, timeout=300)
    checked = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) == 4 and parts[0] in pkgs:
            name, status, version, desc = parts
            checked.append({"name": name, "status": status, "version": version, "desc": desc,
                            "driverish": bool(DRIVERISH.search(name + " " + desc))})
    if not checked:
        return render_template("result.html", title="Check packages", ok=False, output=out)
    return render_template("check.html", checked=checked,
                           to_install=[c["name"] for c in checked if c["status"] == "available"])

@app.post("/admin/drivers/sync")
@require_admin
def admin_driver_sync():
    rc, out = run_hub_driver("sync")
    return render_template("result.html", title="Driver sync", ok=rc == 0, output=out)


@app.get("/admin/drivers/find")
@require_admin
def admin_driver_find():
    """Installed drivers matching every word typed (JSON, for the Driver search box)."""
    terms = request.args.get("q", "").lower().split()[:8]
    if not terms or len(" ".join(terms)) < 2:
        return {"results": [], "more": False}
    try:
        ppds = get_ppds()
    except (cups.IPPError, RuntimeError) as e:
        return {"results": [], "more": False, "error": str(e)}, 503
    hits = [{"name": n, "model": model}
            for n, model in ppds
            if n not in ("raw", "everywhere") and not n.startswith("driverless")
            and all(t in (model + " " + n).lower() for t in terms)]
    hits.sort(key=lambda p: (p["model"].lower(), _ppd_source_rank(p["name"])))
    hits = dedupe_drivers(hits)
    return {"results": hits[:50], "more": len(hits) > 50}


@app.get("/admin/drivers/search")
@require_admin
def admin_driver_search():
    term = request.args.get("term", "").strip()
    if not re.match(r"^[A-Za-z0-9 ._+-]{2,60}$", term):
        flash("Search term should be 2-60 letters/numbers.", "error")
        return redirect(url_for("admin") + "#drivers")
    rc, out = run_hub_driver("search", term, timeout=300)
    # Packages hub-driver marked "not installed" get an Install button on the page.
    section = out.split("== Driver packages in Debian ==", 1)[-1].split("== What this means", 1)[0]
    packages = [{"name": m.group(1), "desc": m.group(2).strip()}
                for m in re.finditer(r"^  ([a-z0-9][a-z0-9+.:-]+)\s+not installed\s+(.*)$", section, re.M)]
    m = re.search(r"^(None of the .*|\d+ of the .* match.*)$", out, re.M)
    summary = m.group(1).rstrip(".").split(". Showing")[0] + "." if m else ""
    meaning = out.split("== What this means ==", 1)[-1].strip() if "== What this means ==" in out else ""
    meaning = re.sub(r"\n(?=[^A-Z\n])", " ", meaning).replace("->", "→")   # rejoin wrapped sentences
    ctx = dict(term=term, output=out, packages=packages, summary=summary, meaning=meaning)
    if request.args.get("partial"):                      # inline in Admin -> Drivers
        return render_template("_driver_results.html", **ctx,
                               full_url=url_for("admin_driver_search", term=term))
    return render_template("driver_search.html", **ctx, open_full=True)


@app.get("/admin/scan-sessions/<key>/preview.jpg")
@require_admin
def admin_session_preview(key):
    """One device's last Scan-page preview (Admin → Scanners → Scan page sessions)."""
    data = scanproxy.preview_jpeg(key)
    if not data:
        abort(404)
    return Response(data, mimetype="image/jpeg", headers={"Cache-Control": "no-store"})


@app.post("/admin/scanners/refresh")
@require_admin
def admin_scanners_refresh():
    """Make the scan app search for scanners again (same as ↻ on the Scan page)."""
    try:
        requests.delete(scanproxy.SCANNER_URL + "/api/v1/context", timeout=15)
        r = requests.get(scanproxy.SCANNER_URL + "/api/v1/context", timeout=240)
        found = len(r.json().get("devices", []))
        devices, _ = detected_scanners()
        total = len(devices) if devices is not None else found
        flash(f"Scanner search finished: {total} found ({found} shown on the Scan page).", "ok")
    except (requests.RequestException, ValueError) as e:
        flash(f"Couldn't reach the scan app: {e}", "error")
    return redirect(url_for("admin") + "#scanners")


@app.post("/admin/scanners/<action>")
@require_admin
def admin_scanner_visibility(action):
    key = request.form.get("key", "")
    devices, _ = detected_scanners()
    known = {d["key"] for d in devices or []}
    if action not in ("hide", "show") or key not in known:
        abort(404)
    shown = shown_scanners() or set()
    if action == "hide":
        shown.discard(key)
    else:
        shown.add(key)
    save_shown_scanners(shown)
    name = next(d["name"] for d in devices if d["key"] == key)
    flash(f"{name} is now {'hidden from' if action == 'hide' else 'shown on'} the Scan page."
          + (" No scanner is shown now, so the Scan page says none is set up." if not shown & known else ""), "ok")
    return redirect(url_for("admin") + "#scanners")


@app.post("/admin/users/add")
@require_admin
def admin_user_add():
    username = request.form.get("username", "").strip().lower()
    password = request.form.get("password", "")
    err = account_form_error(username, password)
    if not err:
        try:
            store.create_user(username, password)
        except store.sqlite3.IntegrityError:
            err = f"An account named {username} already exists."
    flash(err or f"Account {username} created. They can sign in on the Scan page.", "error" if err else "ok")
    return redirect(url_for("admin") + "#accounts")


@app.post("/admin/users/<username>/<action>")
@require_admin
def admin_user_action(username, action):
    if not USERNAME_RE.match(username):
        abort(404)
    if action == "password":
        password = request.form.get("password", "")
        if len(password) < 8:
            flash("Password must be at least 8 characters.", "error")
        elif store.set_password(username, password):
            flash(f"Password for {username} changed.", "ok")
    elif action == "delete":
        names = store.delete_user(username)
        recent.drop_owner("u:" + username)
        if request.form.get("files") == "delete":
            scanproxy.delete_owned(names)
            flash(f"Deleted {username} and their {len(names)} scan(s).", "ok")
        else:
            store.forget(names)       # no owner any more -> shared
            flash(f"Deleted {username}. Their {len(names)} scan(s) are now shared.", "ok")
    else:
        abort(404)
    return redirect(url_for("admin") + "#accounts")


# ------------------------------------------------------- backup and restore ---
def private_download(file, name):
    resp = send_file(file, mimetype="application/zip", as_attachment=True, download_name=name, max_age=0)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/admin/backup")
@require_admin
def admin_backup():
    return private_download(backup.make(), time.strftime("printscan-hub-backup-%Y-%m-%d.zip"))


@app.get("/admin/backup/before")
@require_admin
def admin_backup_before():
    """What the last restore replaced."""
    if not backup.BEFORE.exists():
        abort(404)
    return private_download(backup.BEFORE, time.strftime("printscan-hub-before-restore-%Y-%m-%d.zip", time.localtime(backup.BEFORE.stat().st_mtime)))


@app.post("/admin/restore")
@require_admin
def admin_restore():
    f = request.files.get("backup")
    if not f or not f.filename:
        flash("Choose a backup file.", "error")
    else:
        try:
            done, trouble = backup.restore(f.stream, conn, run_hub_driver, save_shown_scanners)
            flash(done, "ok")
            for t in trouble:
                flash(t, "warn")
        except backup.BackupProblem as e:
            flash(str(e), "error")
        except OSError as e:
            print(f"[portal] restore failed: {e}", flush=True)
            flash(f"The restore stopped: {e.strerror or e}. Check your printers.", "error")
    return redirect(url_for("admin") + "#backup")


@app.errorhandler(CupsDown)
def cups_down(_):
    if request.method == "GET":              # going back could end up here again and again
        return render_template("result.html", title="Can't reach the print system", ok=False, show_status=False, output=CUPS_DOWN), 503
    flash(CUPS_DOWN, "error")
    return upload_reply(redirect(request.referrer or url_for("index")))


@app.errorhandler(413)
def too_large(_):
    flash(f"That upload is larger than the {upload_limit_mb()} MB limit.", "error")
    return upload_reply(redirect(request.referrer or url_for("index")))
