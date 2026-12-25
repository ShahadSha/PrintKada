"""Preview on the Print page: shows the sheets as they will come out of the printer.

The pages are laid out by the print system's own first step (cupsfilter runs the same
filters a job goes through) with the printer's paper size, so scaling, turning and cut-off
edges match the paper. The uploaded file is kept for a short while, so printing after a
preview doesn't upload it again.
"""
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from io import BytesIO
from pathlib import Path

import cups
from PIL import Image

FOLDER = Path(tempfile.gettempdir()) / "printscan-previews"
KEEP_FOR = 1800                  # seconds an upload is kept after it was last used
KEEP_UPLOADS = 20                # and never more than this many, or this many bytes
KEEP_BYTES = 1024 ** 3
KEEP_LAYOUTS = 3                 # per upload: one for each set of settings tried last
TIMEOUT = 60
SMALL, LARGE = 480, 1500         # pixels, long side of a page picture
ID_RE = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
KEY_RE = re.compile(r"^[0-9a-f]{16}$")
PICTURES = {".png", ".jpg", ".jpeg", ".gif", ".tif", ".tiff", ".bmp"}
# The filters run as "lp", like they do for a print job, never as root.
FILTER_USER = {"user": "lp", "group": "lp", "extra_groups": []} if os.getuid() == 0 else {}

_busy = threading.BoundedSemaphore(2)


class PreviewError(Exception):
    """The message is shown on the page."""


def run(*command, **more):
    return subprocess.run([str(c) for c in command], timeout=TIMEOUT, stderr=subprocess.PIPE,
                          env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "TMPDIR": tempfile.gettempdir()},
                          **{"stdout": subprocess.PIPE, **FILTER_USER, **more})


# ------------------------------------------------------------ kept uploads ---
def new_folder():
    """(id, folder) for one upload. Only root and the filters can look inside."""
    sweep()
    FOLDER.mkdir(mode=0o711, exist_ok=True)
    upload = secrets.token_urlsafe(24)
    folder = FOLDER / upload
    folder.mkdir()
    if FILTER_USER:
        shutil.chown(folder, group="lp")
    folder.chmod(0o750)
    return upload, folder


def keep(folder, path, filename, owner):
    for other in folder.iterdir():           # left over from converting an Office file
        if other != path:
            shutil.rmtree(other) if other.is_dir() else other.unlink()
    path.chmod(0o644)                        # the folder itself is private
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


def start():
    """Delete old uploads in the background too, so they don't stay until the next preview."""
    def loop():
        while True:
            time.sleep(300)
            sweep()
    threading.Thread(target=loop, daemon=True).start()


# ------------------------------------------------------------------ layout ---
def paper(ppd):
    """Default paper of a printer: name, the parts of the sheet it can't print on, and if it prints gray."""
    text = ppd.read_text(errors="replace")

    def value(pattern):
        m = re.search(pattern, text, re.M)
        return m.group(1).strip() if m else ""

    size = value(r"^\*DefaultPageSize:\s*(\S+)")
    q = re.escape(size)
    name = value(rf"^\*PageSize\s+{q}/([^:]+):") or size
    edges = [0, 0, 0, 0]
    try:
        width, height = map(float, value(rf'^\*PaperDimension\s+{q}(?:/[^:]*)?:\s*"([^"]+)"').split())
        left, bottom, right, top = map(float, value(rf'^\*ImageableArea\s+{q}(?:/[^:]*)?:\s*"([^"]+)"').split())
        edges = [max(0, round(x, 4)) for x in (left / width, 1 - top / height, 1 - right / width, bottom / height)]
        if max(edges) > 0.25:            # nonsense in the driver
            edges = [0, 0, 0, 0]
    except (ValueError, ZeroDivisionError):
        pass
    gray = bool(re.search(r"gray|^black|^mono", value(r"^\*DefaultColorModel:\s*(\S+)"), re.I))
    return {"name": name, "edges": edges, "gray": gray, "color": value(r"^\*ColorDevice:\s*(\S+)").lower() != "false"}


def pages_info(pdf):
    """[clockwise rotation of each page] of a PDF."""
    out = run("pdfinfo", "-f", "1", "-l", "100000", pdf).stdout.decode(errors="replace")
    return [int(r) for r in re.findall(r"^Page\s+\d+ rot:\s+(-?\d+)", out, re.M)]


def _angle(matrix):
    """Counterclockwise turn of a PDF matrix, in steps of 90 degrees."""
    return round(math.degrees(math.atan2(float(matrix[1]), float(matrix[0]))) / 90) * 90


def content_turns(pdf, picture):
    """How far the print system turned the content of each page, counterclockwise."""
    data = json.loads(run("qpdf", "--json", pdf).stdout)
    objects = data["qpdf"][1]

    def get(x):
        while isinstance(x, str) and re.match(r"^\d+ \d+ R$", x):
            x = objects["obj:" + x]
            x = x.get("value", x.get("stream", {}).get("dict"))
        return x

    turns = []
    for page in data["pages"]:
        turn = 0
        if picture:                      # pictures are turned at the start of the page's drawing commands
            for ref in page["contents"][:1]:
                draw = run("qpdf", f"--show-object={ref.split()[0]}", "--filtered-stream-data", pdf).stdout
                draw = draw[:300].decode("latin-1")
                m = re.search(r"((?:-?[\d.]+\s+){6})cm", draw)
                turn = _angle(m.group(1).split()) if m else 0
        else:
            forms = get((get(get(page["object"]).get("/Resources")) or {}).get("/XObject")) or {}
            for form in list(forms.values())[:1]:
                turn = _angle((get(form) or {}).get("/Matrix") or [1, 0])
        turns.append(turn)
    return turns


def camera_turn(path):
    """Clockwise turn a photo needs to look upright (phones store it as a note in the file)."""
    try:
        with Image.open(path) as im:
            return {3: 180, 6: 90, 8: 270}.get(im.getexif().get(274), 0)
    except Exception:
        return 0


def page_numbers(ranges, total):
    """Pages of the document that get printed, in order."""
    if not ranges:
        return list(range(1, total + 1))
    wanted = set()
    for part in ranges.split(","):
        first, _, last = part.partition("-")
        wanted.update(range(int(first), min(int(last or first), total) + 1))
    return sorted(n for n in wanted if 1 <= n <= total)


def explain(stderr, ranges):
    if "invalid password" in stderr:
        return "This PDF is locked with a password, so the hub can't open or print it. Save a copy without the password first."
    if "Not allowed to print" in stderr:
        return "The maker of this PDF switched off printing, so the printer would refuse it."
    if ranges and "ERROR" not in stderr:
        return "The document has no such pages. Check the Pages field."
    return "The preview couldn't be made for this file. You can still try to print it."


def layout(kept, printer, options):
    """Lay the document out for a printer. Returns what the page needs to show it."""
    ppd = Path("/etc/cups/ppd") / f"{printer}.ppd"
    try:
        stamp = ppd.stat().st_mtime
    except OSError:
        raise PreviewError("There's no preview for this printer, because it gets files unchanged. You can still print.")
    folder, path = kept["folder"], kept["path"]
    ranges = options.get("page-ranges", "")
    color = options.get("print-color-mode", "")
    chosen = {k: options[k] for k in ("fit-to-page", "orientation-requested", "page-ranges") if k in options}
    key = hashlib.sha256(json.dumps([printer, stamp, color, chosen], sort_keys=True).encode()).hexdigest()[:16]
    note, pdf = folder / f"layout-{key}.json", folder / f"layout-{key}.pdf"
    if note.exists() and pdf.exists():
        os.utime(note)
        return json.loads(note.read_text())

    command = ["cupsfilter", "-p", ppd, "-m", "application/vnd.cups-pdf"]
    # Some printers start with the last page; the preview always starts with the first.
    for option, value in {**chosen, "OutputOrder": "Normal"}.items():
        command += ["-o", f"{option}={value}"]
    with _busy:
        fresh = folder / f"new-{secrets.token_hex(6)}"
        try:
            with open(fresh, "wb") as out:
                p = run(*command, path, stdout=out)
            if not fresh.stat().st_size:
                raise PreviewError(explain(p.stderr.decode(errors="replace"), ranges))
            sheet_turns = pages_info(fresh)
            count = len(sheet_turns)
            if p.returncode or not count:
                raise PreviewError(explain("ERROR", ranges))
            source_turns, numbers = [], list(range(1, count + 1))
            ext = path.suffix.lower()
            if ext == ".pdf":
                source_turns = pages_info(path)
                picked = page_numbers(ranges, len(source_turns))
                if len(picked) == count:
                    numbers = picked
            elif ext in PICTURES:
                source_turns = [camera_turn(path)]
            try:
                content = content_turns(fresh, ext in PICTURES)
            except (ValueError, KeyError, TypeError, AttributeError, IndexError):
                content = []             # only the reading direction is unknown
            turns = []
            for i in range(count):
                at = numbers[i] - 1
                turn = (content[i] if i < len(content) else 0) - sheet_turns[i]
                turns.append((turn + (source_turns[at] if at < len(source_turns) else 0)) % 360)
            about = paper(ppd)
            info = {"key": key, "numbers": numbers, "turns": turns, "paper": about["name"], "edges": about["edges"],
                    "gray": color == "monochrome" or not about["color"] or (not color and about["gray"]),
                    "duplex": prints_both_sides(printer)}
            fresh.replace(pdf)
            half = folder / f"{fresh.name}.json"
            half.write_text(json.dumps(info))
            half.replace(note)
        except subprocess.TimeoutExpired:
            raise PreviewError("Making the preview took too long. You can still print.")
        finally:
            fresh.unlink(missing_ok=True)
    for old in sorted(folder.glob("layout-*.json"), key=lambda f: f.stat().st_mtime, reverse=True)[KEEP_LAYOUTS:]:
        old.unlink(missing_ok=True)
        old.with_suffix(".pdf").unlink(missing_ok=True)
    return info


def prints_both_sides(printer):
    try:
        sides = cups.Connection().getPrinterAttributes(printer, requested_attributes=["sides-supported"])
    except (cups.IPPError, RuntimeError):
        return True                      # unknown: don't claim it can't
    sides = sides.get("sides-supported", [])
    return any(s.startswith("two-sided") for s in ([sides] if isinstance(sides, str) else sides))


def picture(kept, key, number, large):
    """One sheet as a JPEG, turned so it can be read. None if there's no such page."""
    if not KEY_RE.match(key):
        return None
    try:
        info = json.loads((kept["folder"] / f"layout-{key}.json").read_text())
        turn = info["turns"][number - 1] if number >= 1 else None
    except (OSError, ValueError, IndexError):
        return None
    if turn is None:
        return None
    size = LARGE if large else SMALL
    with _busy:
        # Drawn larger than shown, then scaled down: thin lines and small text stay readable.
        try:
            p = run("pdftoppm", "-f", number, "-l", number, "-scale-to", size if large else size * 2,
                    kept["folder"] / f"layout-{key}.pdf")
        except subprocess.TimeoutExpired:
            return None
        if not p.stdout:
            return None
        im = Image.open(BytesIO(p.stdout)).convert("L" if info["gray"] else "RGB")
        left, top, right, bottom = info["edges"]
        w, h = im.size
        inside = (round(w * left), round(h * top), w - round(w * right), h - round(h * bottom))
        if inside != (0, 0, w, h):       # the printer can't print on the edges
            sheet = Image.new(im.mode, im.size, "white")
            sheet.paste(im.crop(inside), inside[:2])
            im = sheet
        if turn:                         # the content lies counterclockwise by this much
            im = im.transpose({90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180,
                               270: Image.Transpose.ROTATE_90}[turn])
        im.thumbnail((size, size), Image.Resampling.LANCZOS)
        out = BytesIO()
        im.save(out, "JPEG", quality=85)
    return out.getvalue()
