"""Printing from the Print page: what a printer offers, and putting pages on sheets.

The browser shows the preview and decides where every page goes (static/print.js). It sends
that plan along with the file, and the hub builds exactly those sheets as a PDF, so the paper
matches the preview. The parts that read people's files run as a separate program without
root rights: python3 sheets.py <command> …
"""
import json
import math
import re
import sys
from pathlib import Path

# Driver settings shown on the Print page, under whichever name the driver uses.
MEDIA_TYPE = ("MediaType",)
TRAY = ("InputSlot",)
QUALITY = ("StpQuality", "cupsPrintQuality", "PrintQuality", "Quality", "OutputMode", "EPIJ_Qual", "CNQuality",
           "BRPrintQuality", "Resolution")
# Sizes people know, in points; the others go under "Other sizes".
COMMON = {"A3": (842, 1191), "A4": (595, 842), "A5": (420, 595), "A6": (298, 420), "Letter": (612, 792),
          "Legal": (612, 1008), "Tabloid": (792, 1224), "4 × 6 in photo": (288, 432), "5 × 7 in photo": (360, 504),
          "8 × 10 in photo": (576, 720)}
MAX_SIDES, MAX_ON_SIDE, MAX_MARKS = 5000, 200, 800
READ_FOR, PAGE_FOR = 100, 40            # seconds to look for text in a phone scan: all of it, one page
LIGHTER = (0, 25, 45)                  # percent of white laid over the pages to save ink


class SheetError(Exception):
    """The message is shown to the user."""


# ------------------------------------------------------ what a printer offers ---
def ppd_path(printer):
    return Path("/etc/cups/ppd") / f"{printer}.ppd"


def printer_options(printer, margins=None):
    """Paper sizes (in points, with the edges it can't print on), paper types, trays and qualities.

    None for a raw queue: it has no driver and gets files unchanged.
    margins(driver, sizes) asks Gutenprint, whose drivers claim to print up to the edge of the paper.
    """
    import cups
    path = ppd_path(printer)
    if not path.is_file():
        return None
    ppd = cups.PPD(str(path))
    ppd.markDefaults()
    text = path.read_text(errors="replace")

    def boxes(keyword):
        found = {}
        for size, value in re.findall(rf'^\*{keyword}\s+([^\s/:]+)(?:/[^:]*)?:\s*"([^"]+)"', text, re.M):
            try:
                found[size] = [float(x) for x in value.split()]
            except ValueError:
                continue
        return found

    def choices(*keywords):
        for keyword in keywords:
            option = ppd.findOption(keyword)
            if option and len(option.choices) > 1:
                # Gutenprint's "None" quality means setting dozens of values by hand.
                return {"option": keyword, "default": option.defchoice, "choices": [
                    {"id": c["choice"], "name": c["text"].strip() or c["choice"]} for c in option.choices
                    if not (keyword.startswith("Stp") and c["choice"] == "None") and not c["choice"].startswith("Custom")]}
        return None

    size_option = ppd.findOption("PageSize")
    if not size_option:
        return None
    dimensions, areas = boxes("PaperDimension"), boxes("ImageableArea")
    driver = re.search(r'^\*StpDriverName:\s*"([^"]+)"', text, re.M)
    borderless = bool(driver and ppd.findOption("StpFullBleed"))
    asked = (margins(driver.group(1), [c["choice"] for c in size_option.choices]) if margins else {}) if driver else {}
    papers, known = [], set()
    for choice in size_option.choices:
        size = choice["choice"]
        w, h = (dimensions.get(size) or [0, 0])[:2]
        if min(w, h) < 72 or len(areas.get(size, [])) != 4:
            continue                     # custom sizes have no dimensions
        left, bottom, right, top = areas[size]
        edges = [left, h - top, w - right, bottom]
        if driver:
            edges = asked.get(size) or [9, 9, 9, 9]
        edges = [round(max(0, x), 2) for x in edges]
        if edges[0] + edges[2] > w / 2 or edges[1] + edges[3] > h / 2:
            edges = [0, 0, 0, 0]         # nonsense in the driver
        common = next((n for n, (cw, ch) in COMMON.items() if abs(cw - w) < 3 and abs(ch - h) < 3), None)
        name = choice["text"].strip() or size
        if common and common not in known and size != size_option.defchoice:
            known.add(common)
            name = common
        elif not (size == size_option.defchoice):
            common = None
        else:
            known.add(common)
        papers.append({"id": size, "name": name, "w": w, "h": h, "edges": edges, "common": bool(common)})
    color = re.search(r"^\*ColorDevice:\s*(\S+)", text, re.M)
    model = ppd.findOption("ColorModel")
    return {"papers": papers, "paper": size_option.defchoice, "type": choices(*MEDIA_TYPE), "tray": choices(*TRAY),
            "quality": choices(*QUALITY), "borderless": borderless, "exact": ppd.findOption("StpiShrinkOutput") is not None,
            "color": not (color and color.group(1).lower() == "false"),
            "gray": bool(model and re.search(r"gray|^black|^mono", model.defchoice or "", re.I))}


def print_order(printer):
    """(True if the print system starts with the last page, True if it makes the copies itself).

    Many inkjets put the paper down with the printed side up, so their drivers ask for the last page first.
    """
    try:
        text = ppd_path(printer).read_text(errors="replace")
    except OSError:
        return False, False
    tray = re.search(r"^\*DefaultOutputBin:\s*(\S+)", text, re.M)
    order = (tray and re.search(rf'^\*PageStackOrder\s+{re.escape(tray.group(1))}(?:/[^:]*)?:\s*"?(\w+)', text, re.M)
             or re.search(r'^\*DefaultOutputOrder:\s*"?(\w+)', text, re.M))
    return bool(order and order.group(1).lower() == "reverse"), bool(re.search(r"^\*cupsManualCopies:\s*True", text, re.M | re.I))


# ---------------------------------------------------------------- the plan ---
def read_plan(text, paper):
    """Check the plan a browser sent. A side is {"turned": bool, "over": bool, "pages": [[page, quarter
    turns, x, y, w, h, clip x, clip y, clip w, clip h], …], "marks": [[x, y, x, y], …]}, in points from the top left
    corner. Marks are lines to cut along. To save ink: "light" (percent), "black" (colored text in black) and
    "bare" (without pictures)."""
    try:
        plan = json.loads(text)
        sides = []
        for side in plan["sides"]:
            pages = []
            for item in side["pages"]:
                page, turn, *box = item
                box = [float(x) for x in box]
                if (type(page) is not int or type(turn) is not int or page < 1 or turn not in (0, 1, 2, 3) or len(box) != 8
                        or not all(math.isfinite(x) and abs(x) < 20000 for x in box) or min(box[2], box[3]) <= 0):
                    raise ValueError
                pages.append([page, turn, *box])
            marks = [[float(x) for x in mark] for mark in side.get("marks") or []]
            if (len(pages) > MAX_ON_SIDE or len(marks) > MAX_MARKS
                    or not all(len(m) == 4 and all(math.isfinite(x) and abs(x) < 20000 for x in m) for m in marks)):
                raise ValueError
            sides.append({"turned": bool(side.get("turned")), "over": bool(side.get("over")), "pages": pages, "marks": marks})
        if not sides or not any(s["pages"] for s in sides):
            raise SheetError("Choose at least one page to print.")
        if len(sides) > MAX_SIDES:
            raise SheetError(f"That's more than {MAX_SIDES} sheets in one go. Print it in parts.")
        if plan.get("light", 0) not in LIGHTER:
            raise ValueError
        return {"w": paper["w"], "h": paper["h"], "lines": bool(plan.get("lines")), "light": int(plan.get("light", 0)),
                "black": bool(plan.get("black")), "bare": bool(plan.get("bare")), "sides": sides}
    except (ValueError, KeyError, TypeError, AttributeError):
        raise SheetError("The page layout didn't arrive correctly. Reload the page and try again.")


# ---------------------------------- commands, run as a program without root ---
def _times(m, n):
    """PDF matrix: first m, then n."""
    a, b, c, d, e, f = m
    g, h, i, j, k, l = n
    return (a * g + b * i, a * h + b * j, c * g + d * i, c * h + d * j, e * g + f * i + k, e * h + f * j + l)


def _numbers(values):
    return " ".join(f"{v:.5f}".rstrip("0").rstrip(".") for v in values)


def _open(source):
    import pikepdf
    try:
        pdf = pikepdf.open(source)
    except pikepdf.PasswordError:
        raise SheetError("This PDF is locked with a password. Save a copy without the password first.")
    except pikepdf.PdfError:
        raise SheetError("This PDF is damaged, so it can't be printed. Try saving it again from the program that made it.")
    if pdf.is_encrypted and not (pdf.allow.print_lowres or pdf.allow.print_highres):
        raise SheetError("The maker of this PDF switched off printing.")
    return pdf


def join(target, *sources):
    """Put several PDFs behind each other."""
    import pikepdf
    out, opened = pikepdf.new(), [_open(source) for source in sources]
    for pdf in opened:
        out.pages.extend(pdf.pages)
    out.save(target)


def pick(source, order_file, target):
    """Some pages of a PDF, in the order given. 0 is an empty page."""
    import pikepdf
    pdf, out = _open(source), pikepdf.new()
    box = [float(x) for x in pdf.pages[0].mediabox]
    for number in json.loads(Path(order_file).read_text()):
        if number:
            out.pages.append(pdf.pages[number - 1])
        else:
            out.add_blank_page(page_size=(box[2] - box[0], box[3] - box[1]))
    out.save(target)


# Saving ink. The preview does the same while it draws a page (print.js), so both follow the same rules.
SHOWS_TEXT = {"Tj", "TJ", "'", '"'}
STAYS_TEXT = SHOWS_TEXT | {"Td", "TD", "Tm", "T*", "Tc", "Tw", "Tz", "TL", "Tf", "Ts", "Tr", "BMC", "BDC", "EMC", "MP", "DP"}


def _rgb(space, values):
    """A color of a PDF as red, green and blue from 0 to 1, about right. None if it isn't a plain color."""
    import pikepdf
    try:
        name = str(space[0]) if isinstance(space, pikepdf.Array) else str(space)
        v = [float(x) for x in values]
        if name in ("/DeviceGray", "/CalGray", "/G"):
            return v[0], v[0], v[0]
        if name in ("/DeviceRGB", "/CalRGB", "/RGB"):
            return tuple(v[:3])
        if name in ("/DeviceCMYK", "/CMYK"):
            return tuple(1 - min(1, x + v[3]) for x in v[:3])
        if name == "/ICCBased":
            return _rgb(pikepdf.Name({1: "/DeviceGray", 3: "/DeviceRGB", 4: "/DeviceCMYK"}[int(space[1].N)]), v)
        if name == "/Lab":
            light = v[0] / 100
            return min(1, light + v[1] / 200), light, max(0, light - v[2] / 200)
        if name == "/Separation" and int(space[3].get("/FunctionType", 0)) == 2:
            low, high = ([float(x) for x in space[3].get(k, d)] for k, d in (("/C0", [0]), ("/C1", [1])))
            tint = v[0] ** float(space[3].N)
            return _rgb(space[2], [a + tint * (b - a) for a, b in zip(low, high)])
        if name in ("/Separation", "/DeviceN"):                  # a spot color: some color, as dark as there is ink
            return 1 - max(v), 1 - max(v) * .6, 1 - max(v) * .3
    except (KeyError, IndexError, TypeError, ValueError, AttributeError, ZeroDivisionError):
        pass
    return None


def _colored(space, values):
    """Text in this color is printed in black. Not gray text, and not light text: that is probably on a dark background."""
    rgb = _rgb(space, values)
    return rgb is not None and max(rgb) - min(rgb) > .08 and .299 * rgb[0] + .587 * rgb[1] + .114 * rgb[2] < .6


def _picture(thing):
    """True for a picture, but not for a single dot stretched into a line or a box."""
    try:
        return str(thing.get("/Subtype", "/Image")) == "/Image" and int(thing.get("/Width", 2)) * int(thing.get("/Height", 2)) > 1
    except (AttributeError, TypeError, ValueError):
        return False


def _inside(resources, name):
    return resources.get("/XObject", {}).get(str(name)) if resources is not None else None


def _has_text(holder, resources, mode=0, seen=()):
    """Is there text on it that one can see? A scanned page often has invisible text behind the picture."""
    import pikepdf
    kept = []
    for item in pikepdf.parse_content_stream(holder):
        op = str(item.operator)
        if op == "q":
            kept.append(mode)
        elif op == "Q" and kept:
            mode = kept.pop()
        elif op == "Tr" and item.operands:
            mode = int(item.operands[0])
        elif op in SHOWS_TEXT and mode & 3 != 3:
            return True
        elif op == "Do":
            form = _inside(resources, item.operands[0])
            if form is not None and form.get("/Subtype") == "/Form" and form.objgen not in seen and len(seen) < 20:
                if _has_text(form, form.get("/Resources", resources), mode, (*seen, form.objgen)):
                    return True
    return False


def _thrifty(holder, resources, black, bare, done, start=None):
    """The drawing commands of a page or a form without its pictures, or with colored text in black."""
    import pikepdf
    gray = pikepdf.Name("/DeviceGray")
    # For filling and for outlines: the commands that set the color, the color space, and whether text in it turns black.
    # A form starts with the colors of the page around it (start).
    colors, kept, changed, mode, out = dict(start or {"fill": ([], gray, False), "line": ([], gray, False)}), [], set(), 0, []
    put = lambda operands, op: out.append(pikepdf.ContentStreamInstruction(operands, pikepdf.Operator(op)))
    plain = {"g": ("fill", "/DeviceGray"), "rg": ("fill", "/DeviceRGB"), "k": ("fill", "/DeviceCMYK"),
             "G": ("line", "/DeviceGray"), "RG": ("line", "/DeviceRGB"), "K": ("line", "/DeviceCMYK")}
    choose, set_color = {"cs": "fill", "CS": "line"}, {"sc": "fill", "scn": "fill", "SC": "line", "SCN": "line"}

    def named(name):
        spaces = resources.get("/ColorSpace", {}) if resources is not None else {}
        return spaces.get(str(name), name)

    for item in pikepdf.parse_content_stream(holder):
        op = str(item.operator)
        if changed and op not in STAYS_TEXT:             # back to the real color before anything else is drawn
            for what in changed:
                out.extend(colors[what][0])
            changed.clear()
        if op == "q":
            kept.append((dict(colors), mode))
        elif op == "Q" and kept:
            colors, mode = kept.pop()
        elif op == "Tr" and item.operands:
            mode = int(item.operands[0])
        elif op in plain:
            what, space = plain[op]
            space = pikepdf.Name(space)
            colors[what] = ([item], space, _colored(space, item.operands))
        elif op in choose:
            colors[choose[op]] = ([item], named(item.operands[0]), False)
        elif op in set_color:
            what = set_color[op]
            first, space, _ = colors[what]
            first = [i for i in first if str(i.operator) in choose]
            colors[what] = ([*first, item], space, bool(first) and _colored(space, item.operands))
        elif op in SHOWS_TEXT and black:
            for what, used in (("fill", mode & 3 in (0, 2)), ("line", mode & 3 in (1, 2))):
                if used and colors[what][2] and what not in changed:
                    put([0], "g" if what == "fill" else "G")
                    changed.add(what)
        elif op == "INLINE IMAGE" and bare:
            image = item.iimage
            if image.width * image.height > 1:
                continue
        elif op == "Do":
            thing = _inside(resources, item.operands[0])
            if thing is not None and bare and _picture(thing):
                continue
            if thing is not None and thing.get("/Subtype") == "/Form" and thing.objgen not in done:
                done.add(thing.objgen)
                thing.write(_thrifty(thing, thing.get("/Resources", resources), black, bare, done, {
                    # A color space goes by a name that the form may not know, so text in such a color stays as it is.
                    k: v if all(str(i.operator) in plain for i in v[0]) else ([], v[1], False) for k, v in colors.items()}))
        out.append(item)
    return pikepdf.unparse_content_stream(out)


def build(source, plan_file, target):
    """Make the sheets as a PDF."""
    import pikepdf
    plan, pdf = json.loads(Path(plan_file).read_text()), _open(source)
    out = pikepdf.new()
    w, h, forms, done = plan["w"], plan["h"], {}, set()
    white = plan["light"] and out.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.ExtGState, ca=plan["light"] / 100, BM=pikepdf.Name.Normal))

    def save_ink(page):
        try:
            resources = page.obj.get("/Resources") or page.resources
            bare = plan["bare"] and _has_text(page, resources)            # or a scan would be an empty page
            if plan["black"] or bare:
                page.obj.Contents = pdf.make_stream(_thrifty(page, resources, plan["black"], bare, done))
        except (pikepdf.PdfError, AttributeError, KeyError, IndexError, TypeError, ValueError, RuntimeError) as e:
            print(f"a page is printed as it is: {type(e).__name__}: {e}", file=sys.stderr)

    def form(number):
        """A page as something that can be drawn on a sheet, and the matrix that makes it 1 × 1 and upright."""
        if number not in forms:
            if number > len(pdf.pages):
                raise SheetError("The document has no such pages.")
            page = pdf.pages[number - 1]
            media, crop = [float(x) for x in page.mediabox], [float(x) for x in page.cropbox]
            media, crop = [(min(b[0], b[2]), min(b[1], b[3]), max(b[0], b[2]), max(b[1], b[3])) for b in (media, crop)]
            box = (max(media[0], crop[0]), max(media[1], crop[1]), min(media[2], crop[2]), min(media[3], crop[3]))
            if box[2] <= box[0] or box[3] <= box[1]:
                box = media
            if plan["black"] or plan["bare"]:
                save_ink(page)
            page.trimbox = pikepdf.Array([round(x, 4) for x in box])
            drawn = out.copy_foreign(page.as_form_xobject())
            m = [float(x) for x in drawn.get("/Matrix", [1, 0, 0, 1, 0, 0])]
            corners = [(x * m[0] + y * m[2] + m[4], x * m[1] + y * m[3] + m[5]) for x in box[::2] for y in box[1::2]]
            left, bottom = min(c[0] for c in corners), min(c[1] for c in corners)
            width, height = max(c[0] for c in corners) - left, max(c[1] for c in corners) - bottom
            forms[number] = drawn, (1 / width, 0, 0, 1 / height, -left / width, -bottom / height)
        return forms[number]

    turns = {0: (1, 0, 0, 1, 0, 0), 1: (0, -1, 1, 0, 0, 1), 2: (-1, 0, 0, -1, 1, 1), 3: (0, 1, -1, 0, 1, 0)}   # clockwise
    for side in plan["sides"]:
        high = w if side["turned"] else h                       # of the sheet, as one reads it
        place = (0, 1, -1, 0, w, 0) if side["turned"] else (1, 0, 0, 1, 0, 0)
        if side["over"]:
            place = _times(place, (-1, 0, 0, -1, w, h))
        used, draw = {}, [f"q {_numbers(place)} cm"]
        for number, turn, x, y, pw, ph, cx, cy, cw, ch in side["pages"]:
            drawn, unit = form(number)
            used[f"/P{number}"] = drawn
            at = _times(_times(unit, turns[turn]), (pw, 0, 0, ph, x, high - y - ph))
            draw.append(f"q {_numbers((cx, high - cy - ch, cw, ch))} re W n {_numbers(at)} cm /P{number} Do Q")
            if white:
                draw.append(f"q {_numbers((cx, high - cy - ch, cw, ch))} re W n /Light gs 1 g {_numbers((x, high - y - ph, pw, ph))} re f Q")
            if plan["lines"]:
                draw.append(f"q 0.5 w 0.6 G {_numbers((x, high - y - ph, pw, ph))} re S Q")
        if side["marks"]:
            draw.append("q 0.5 w 0.45 G [4 3] 0 d")
            draw += [f"{_numbers((x, high - y))} m {_numbers((x2, high - y2))} l S" for x, y, x2, y2 in side["marks"]]
            draw.append("Q")
        draw.append("Q")
        sheet = out.make_indirect(pikepdf.Dictionary(
            Type=pikepdf.Name.Page, MediaBox=[0, 0, w, h],
            Resources=pikepdf.Dictionary(XObject=pikepdf.Dictionary(used), **({"ExtGState": pikepdf.Dictionary(Light=white)} if white else {})),
            Contents=out.make_stream("\n".join(draw).encode())))
        out.pages.append(pikepdf.Page(sheet))
    out.save(target)


def picture(source, target):
    """Turn a picture into a PDF, one page per picture, at full quality."""
    import zlib
    import pikepdf
    from PIL import Image, ImageOps, ImageSequence
    out = pikepdf.new()
    try:
        with Image.open(source) as im:
            many = im.format == "TIFF"
            jpeg = im.format == "JPEG" and im.mode in ("RGB", "L")
            for frame in ImageSequence.Iterator(im) if many else [im]:
                note = frame.getexif().get(274, 1)
                turn = {3: 180, 6: 90, 8: 270}.get(note, 0)
                if jpeg and (turn or note == 1):
                    data, filters, gray, (iw, ih) = Path(source).read_bytes(), "/DCTDecode", frame.mode == "L", frame.size
                else:
                    turn, frame = 0, ImageOps.exif_transpose(frame)
                    if frame.mode in ("RGBA", "LA", "PA") or "transparency" in frame.info:
                        frame = frame.convert("RGBA")
                        page = Image.new("RGB", frame.size, "white")
                        page.paste(frame, mask=frame.getchannel("A"))
                        frame = page
                    if frame.mode.startswith("I") or frame.mode == "F":           # 16 bits per color
                        frame = frame.point(lambda v: v / 256).convert("L")
                    gray = frame.mode in ("1", "L")
                    frame = frame.convert("L" if gray else "RGB")
                    data, filters, (iw, ih) = zlib.compress(frame.tobytes(), 6), "/FlateDecode", frame.size
                image = out.make_stream(data, Type=pikepdf.Name.XObject, Subtype=pikepdf.Name.Image, Width=iw, Height=ih,
                                        BitsPerComponent=8, ColorSpace=pikepdf.Name.DeviceGray if gray else pikepdf.Name.DeviceRGB,
                                        Filter=pikepdf.Name(filters))
                shrink = min(1, 14400 / max(iw, ih))            # the largest page a PDF can have
                pw, ph = iw * shrink, ih * shrink
                sheet = out.make_indirect(pikepdf.Dictionary(
                    Type=pikepdf.Name.Page, MediaBox=[0, 0, pw, ph], Rotate=turn,
                    Resources=pikepdf.Dictionary(XObject=pikepdf.Dictionary({"/Im": image})),
                    Contents=out.make_stream(f"q {_numbers((pw, 0, 0, ph, 0, 0))} cm /Im Do Q".encode())))
                out.pages.append(pikepdf.Page(sheet))
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as e:
        print(e, file=sys.stderr)
        raise SheetError("This picture can't be opened. It may be damaged or too large.")
    out.save(target)


def read_text(folder, count, language):
    """Find the text in 0.jpg, 1.jpg, …: {page: a PDF with only that text, invisible, in its place}. Stops after a while,
    so a long scan is saved in time. The pages it didn't get to just have no text."""
    import os
    import subprocess
    import time
    from concurrent.futures import ThreadPoolExecutor
    stop = time.monotonic() + READ_FOR

    def one(i):
        left = stop - time.monotonic()
        if left <= 0:
            return False
        try:
            return subprocess.run(["nice", "-n", "10", "tesseract", f"{i}.jpg", f"text{i}", "-l", language, "-c", "textonly_pdf=1", "pdf"],
                                  cwd=folder, capture_output=True, timeout=min(PAGE_FOR, left + 5), env={**os.environ, "OMP_THREAD_LIMIT": "1"}).returncode == 0
        except (subprocess.TimeoutExpired, OSError) as e:
            print(f"page {i + 1}: {e}", file=sys.stderr)
            return False

    with ThreadPoolExecutor(max(1, min(3, os.cpu_count() or 1))) as pool:
        return {i: Path(folder) / f"text{i}.pdf" for i, fine in enumerate(pool.map(one, range(count))) if fine}


def photos(folder, sizes, target, language=""):
    """The pages of a phone scan (0.jpg, 1.jpg, …) as a PDF. sizes: paper of each page in millimeters.
    With a language, the text in them can be searched and copied. Prints how many pages were read, and how many have text."""
    import pikepdf
    from PIL import Image
    out = pikepdf.new()
    sheets, texts, with_text = [], {}, 0
    for i, (pw, ph) in enumerate(json.loads(sizes)):
        path = Path(folder) / f"{i}.jpg"
        try:
            with Image.open(path) as im:
                if im.format != "JPEG" or im.mode not in ("RGB", "L") or im.width * im.height > 40_000_000:
                    raise SheetError(f"Page {i + 1} isn't a picture the hub can use.")
                im.load()                                       # notices a damaged picture
                iw, ih, gray = im.width, im.height, im.mode == "L"
        except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as e:
            print(e, file=sys.stderr)
            raise SheetError(f"Page {i + 1} arrived damaged. Try again.")
        pw, ph = pw * 72 / 25.4, ph * 72 / 25.4
        scale = min(pw / iw, ph / ih)                           # in the middle, as large as fits
        w, h = iw * scale, ih * scale
        image = out.make_stream(path.read_bytes(), Type=pikepdf.Name.XObject, Subtype=pikepdf.Name.Image, Width=iw, Height=ih,
                                BitsPerComponent=8, ColorSpace=pikepdf.Name.DeviceGray if gray else pikepdf.Name.DeviceRGB,
                                Filter=pikepdf.Name("/DCTDecode"))
        used, draw = pikepdf.Dictionary(XObject=pikepdf.Dictionary({"/Im": image})), f"q {_numbers((w, 0, 0, h, (pw - w) / 2, (ph - h) / 2))} cm /Im Do Q".encode()
        sheets.append((used, draw, (pw, ph, w, h)))
    if language:
        texts = read_text(folder, len(sheets), language)
    for i, (used, draw, (pw, ph, w, h)) in enumerate(sheets):
        if i in texts:
            try:
                with pikepdf.open(texts[i]) as text:
                    page = text.pages[0]
                    box, words = [float(x) for x in page.mediabox], page.Contents.read_bytes()
                    if b"Tj" in words or b"TJ" in words:
                        used.Font = out.copy_foreign(text.make_indirect(page.Resources.Font))
                        draw += b"\nq " + _numbers((w / box[2], 0, 0, h / box[3], (pw - w) / 2, (ph - h) / 2)).encode() + b" cm\n" + words + b"\nQ"
                        with_text += 1
            except (pikepdf.PdfError, AttributeError, KeyError, IndexError, ValueError, OSError) as e:
                print(f"page {i + 1}: text left out: {e}", file=sys.stderr)
        sheet = out.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Page, MediaBox=[0, 0, round(pw, 2), round(ph, 2)], Resources=used,
                                                     Contents=out.make_stream(draw)))
        out.pages.append(pikepdf.Page(sheet))
    out.save(target)
    print(json.dumps([len(texts), with_text]))


def margins(driver, *sizes):
    """Ask Gutenprint for the edges a printer can't print on: {size: [left, top, right, bottom]}."""
    import ctypes
    lib = ctypes.CDLL("libgutenprint.so.9", mode=ctypes.RTLD_GLOBAL)       # its printer modules look for it there
    for name in ("stp_get_printer_by_driver", "stp_printer_get_defaults", "stp_vars_create_copy"):
        getattr(lib, name).restype = ctypes.c_void_p
        getattr(lib, name).argtypes = [ctypes.c_char_p if name.endswith("driver") else ctypes.c_void_p]
    lib.stp_set_string_parameter.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
    lib.stp_get_media_size.argtypes = [ctypes.c_void_p] + [ctypes.POINTER(ctypes.c_double)] * 2
    lib.stp_get_imageable_area.argtypes = [ctypes.c_void_p] + [ctypes.POINTER(ctypes.c_double)] * 4
    lib.stp_init()
    printer = lib.stp_get_printer_by_driver(driver.encode())
    if not printer:
        raise SheetError("unknown driver")
    found = {}
    for size in sizes:
        settings = lib.stp_vars_create_copy(lib.stp_printer_get_defaults(printer))
        lib.stp_set_string_parameter(settings, b"PageSize", size.encode())
        w, h, left, right, bottom, top = (ctypes.c_double() for _ in range(6))
        lib.stp_get_media_size(settings, ctypes.byref(w), ctypes.byref(h))
        lib.stp_get_imageable_area(settings, *map(ctypes.byref, (left, right, bottom, top)))
        edges = [left.value, top.value, w.value - right.value, h.value - bottom.value]
        if w.value > 0 and all(-72 < x < 144 for x in edges):
            found[size] = [max(0, x) for x in edges]
    print(json.dumps(found))


if __name__ == "__main__":
    try:
        {"build": build, "join": join, "pick": pick, "picture": picture, "photos": photos, "margins": margins}[sys.argv[1]](*sys.argv[2:])
    except SheetError as error:
        print(f"SHEETS: {error}", file=sys.stderr)
        sys.exit(3)
