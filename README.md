<p align="center">
  <img src="hub/portal/static/icon.svg" alt="PrintScan Hub" width="80" />
</p>
<h1 align="center">PrintScan Hub</h1>
<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-1a1a1a?style=for-the-badge" alt="MIT License" /></a>
  <a href="#quick-start"><img src="https://img.shields.io/badge/Docker_Compose-1a1a1a?style=for-the-badge&logo=docker&logoColor=white" alt="Runs with Docker Compose" /></a>
  <a href="#tested-hardware"><img src="https://img.shields.io/badge/Tested_hardware-1a1a1a?style=for-the-badge" alt="Tested hardware" /></a>
</p>
<p align="center">
  <strong>One box on your network that holds all the printer and scanner drivers,</strong><br>
  so other computers don't have to install anything.<br>
  Even a locked-down work laptop can print and scan: it's just a website.
</p>

<p align="center">
  <img src="docs/home.png" alt="PrintScan Hub home page with big Print and Scan buttons and printer status" width="800" />
</p>

> **Based on** [kyrlon/printscan-hub](https://github.com/kyrlon/printscan-hub) by Kyron Longwood, who made the original hub.
> This is now a project of its own. See [What's different from the original](#whats-different-from-the-original).

---

| What | Where | Who |
|---|---|---|
| **Home**: big Print / Scan buttons, toner levels and printer status | `http://<server>/` | anyone on the LAN |
| **Upload & print** from any browser (PDF, images, text, Word/Excel/PowerPoint) | `http://<server>/print` | anyone on the LAN |
| **Scan** to PDF/JPG in the browser, shared or private | `http://<server>/scan` | anyone on the LAN; optional accounts |
| **Scan from the printer's button** into a shared folder | FTP / SMB, see below | the printer |
| **Add as a network printer** without vendor drivers (IPP Everywhere / AirPrint / Mopria) | `http://<server>:631/printers/<queue>` | laptops/phones that are allowed to add printers |
| **Admin**: add printers, install drivers, printer maintenance | `http://<server>/admin` | `ADMIN_USER` / `ADMIN_PASSWORD` |
| Full CUPS admin | `http://<server>:631/admin` | same login |

631 is the default; set `CUPS_PORT` in `.env` if that port is taken (see [Linux host prep](#linux-host-prep-why-stop-the-hosts-cups)).

New to printer and scanner jargon (ADF, IPP, eSCL, PPD…)? See [Help: terms explained](#help-terms-explained).

## What's different from the original

On the **Print** page:

- **Preview before printing**: the pages appear as soon as you choose a file, the way they will come out on that printer's
  paper. They're drawn in your browser, so the hub has nothing to do until you press *Print* (only Word, Excel, PowerPoint,
  text and TIFF files are converted on the hub first).
- **Choose pages by clicking them**, or type a range like `1-3,5`. *Leave out blank pages* finds the empty ones for you.
- **Several files at once**: put them in order and print them as one document, up to 30 files.
- **Remembers your settings**: each printer starts with the ones you used last. Pick *Draft* or *Photo*, or save your own
  presets. They're kept in your browser, not on the hub.
- **Photos in exact sizes**: 10 × 15 cm, passport and others, as many as fit on a sheet, with lines to cut along.
- **Posters**: one page over 2, 4, 9 or 16 sheets to glue together.
- **The settings you know from other print dialogs**: several pages per sheet, booklets, mini books, fit / actual size / fill /
  custom %, orientation, both sides, page order, a margin for hole punching, and the paper sizes, paper types, trays and qualities of the chosen printer. They come
  from its driver, so every printer shows its own.
- **Both sides on printers that can't turn the paper**: the hub prints the fronts, tells you how to put the stack back, and
  prints the backs. You can close the page in between and continue later. See [Booklets and printing on both sides](#booklets-and-printing-on-both-sides).
- **Stop and continue**: stop a print job after a paper jam or when something looks wrong, say which page was the last good one, and
  print only the rest. See [Stopping a print job and printing the rest](#stopping-a-print-job-and-printing-the-rest).
- **Save ink or toner**: print lighter, put colored text in black, or leave out pictures. The preview shows the result. See
  [Saving ink](#saving-ink).
- **Easier uploads**: drop a file anywhere on the page, see the upload progress, and cancel it. If something goes wrong, your
  file and settings stay filled in.
- **Print queue at the top**: what is printing or waiting, with a *Cancel* button, updated by itself and without losing the file
  you have chosen. The Home page shows it too.
- **Print again**: the hub keeps printed files for 7 days, only for you, with the settings you used. Tap one and press *Print*; nothing
  is uploaded again. Pin the ones you print often. See [Printing a file again](#printing-a-file-again).
- **Says when the printer is off** before you press *Print*. The job then waits until it's on.
- **Short on phones**: the settings are one line, like *Office printer · 1 copy · Color · A4 · One side*. Tap it to change them.

On the **Scan** page:

- **Scan with your phone**, no scanner needed: photograph the pages, and the hub straightens them, removes shadows and saves
  one PDF. You can search and copy the text in it. See [Scan with your phone](#scan-with-your-phone).
- **Scanner or phone**: both are on the Scan page. Your saved scans are listed there too when no scanner is turned on.

On the **Admin** page:

- **Backup and restore**: printers, drivers, accounts and schedules in one file. See [Backup and restore](#backup-and-restore).

Under **Admin → Printers**:

- **Nozzle care for inkjets**: prints a small color page on a schedule, so a printer that sits unused doesn't clog. Off
  until you turn it on. It can reuse one sheet up to 12 times. See
  [Keeping inkjet nozzles from clogging](#keeping-inkjet-nozzles-from-clogging).
- **Pages printed**: how many pages each printer printed per month, with a reminder to check the ink. See
  [Counting pages](#counting-pages).
- **Self test page** and **Clean print heads** buttons, for printers whose driver supports them.
- **Printer status that updates by itself**, without reloading the page, here and on the Home and Print pages. A printer that's
  switched off shows as *Offline* (network printers, and USB printers the hub can recognize on the bus).
- **Add a printer** and **Drivers** are folded away until you need them.
- **Cancel all**: empties one printer's queue in one click.
- **Maintenance** and **More** menus, so *Delete* no longer sits next to the everyday buttons.

Built in:

- **More printer drivers from the start**: Gutenprint and Epson ESC/P-R (Epson, Canon and other inkjets), and drivers for
  many Brother, Samsung, Xerox, small HP and label printers. Nothing to install first, and an update doesn't have to
  download them again.

Already running the original hub? See [Switching from the original](#switching-from-the-original).

## How it fits together

`docker compose up` starts three containers. The scanner and inbox share the `scans/` folder, so scans the printer sends to the inbox appear on the scan page.

```
      Browsers, laptops and phones on your LAN
      │ :80 portal + scan page  │ :631 IPP
      ▼                         ▼
 ┌──────────────────────────────────┐  ┌───────────────────┐  ┌───────────────────┐
 │ hub                              │  │ scanner           │  │ inbox             │
 │ scan page, private files ────────├─►│ scanservjs        │  │ FTP server        │
 │ web portal ──► CUPS + drivers    │  │ SANE + airscan    │  │ (+ SMB on Linux)  │
 └────────────────┬─────────────────┘  └─────────┬─────────┘  └─────────▲─────────┘
                  │ print (IPP/USB)              │ scan (eSCL)          │ Scan to FTP
                  ▼                              ▼                      │
 ┌──────────────────────────────────────────────────────────────────────┴─────────────┐
 │                              Printer / scanner (MFP)                               │
 └────────────────────────────────────────────────────────────────────────────────────┘
```

| Container | Base image | What runs inside |
|---|---|---|
| **hub** (`printscan-hub`) | Debian 12 (bookworm-slim) | **CUPS** print server and its drivers, the **web portal** (Python/Flask, served by gunicorn, talks to CUPS via pycups), **LibreOffice** to turn Office files into PDF, **Avahi** for printer discovery, the `hub-driver` installer, and the gateway to the scan page that keeps private scans private (SQLite, in `data/portal/`) |
| **scanner** (`printscan-scanner`) | [`sbs20/scanservjs`](https://hub.docker.com/r/sbs20/scanservjs) | **scanservjs** web scanning app on top of **SANE** and **sane-airscan**, plus the hub's additions: driver installer, feeder detection, whole-stack feeder scans, 2-sided (long/short edge), page review before saving, links to View & rotate, Letter default, tooltips (press and hold on touch screens), "Scan now" label |
| **inbox** (`printscan-inbox`) | Alpine 3.20 | **vsftpd** FTP server (and **Samba** on Linux hosts) that saves the printer's own scans into `scans/` |

The scan app isn't reachable on its own port. The portal serves it at `/scan/app/` and shows it inside its **Scan** tab,
so it can decide who sees which scans. Ports above are the defaults; change them in `.env`.

### Built with

PrintScan Hub mostly wires together existing open-source projects. Many thanks to them:

| Project | Used for |
|---|---|
| [CUPS](https://openprinting.github.io/cups/) + [cups-filters](https://github.com/OpenPrinting/cups-filters) | Print server, print queues, IPP sharing, converting documents for printers |
| [OpenPrinting](https://openprinting.github.io/) drivers: [HPLIP](https://developers.hp.com/hp-linux-imaging-and-printing), Foomatic, `printer-driver-*` | The roughly 22,000 printer drivers included out of the box |
| [scanservjs](https://github.com/sbs20/scanservjs) by [sbs20](https://github.com/sbs20) | The web scanning interface (Scan page) |
| [SANE](http://www.sane-project.org/) + [sane-airscan](https://github.com/alexpevzner/sane-airscan) | Talking to scanners; driver-free network scanning over eSCL/WSD |
| [Flask](https://flask.palletsprojects.com/), [gunicorn](https://gunicorn.org/), [pycups](https://github.com/OpenPrinting/pycups) | The hub's web portal and its connection to CUPS |
| [LibreOffice](https://www.libreoffice.org/) | Printing Word/Excel/PowerPoint files (converted to PDF) |
| [PDF.js](https://mozilla.github.io/pdf.js/) | Draws the preview on the Print page, in the browser |
| [pikepdf](https://github.com/pikepdf/pikepdf) and [qpdf](https://qpdf.sourceforge.io/) | Put the pages on sheets as the preview shows them |
| [Tesseract](https://github.com/tesseract-ocr/tesseract) | Reads the text in phone scans |
| [Avahi](https://avahi.org/) | Bonjour/mDNS so printers and scanners can be discovered |
| [vsftpd](https://security.appspot.com/vsftpd.html), [Samba](https://www.samba.org/) | The scan inbox (Scan to FTP / network folder) |
| [Debian](https://www.debian.org/), [Alpine Linux](https://alpinelinux.org/), [Docker Compose](https://docs.docker.com/compose/) | Base images and running everything together |

Each project keeps its own license (see [License](#license)). The hub's own code is the portal (`hub/portal/`), the
entrypoints, `shared/hub-driver`, the scanner add-ons (`scanner/hub-*.js`,
`scanservjs/config/config.local.js`) and the compose files.

## Quick start

Best on a **Linux** host: a Raspberry Pi, mini PC, NAS or VM. The steps below are for Debian, Ubuntu,
Raspberry Pi OS and DietPi; for Fedora, RHEL and others see [non-Debian hosts](#on-fedora-rhel-arch-or-another-non-debian-host).

```bash
git clone https://github.com/ShahadSha/printscan-hub.git && cd printscan-hub
scripts/linux-host.sh prepare          # stop the host's CUPS; asks to install Docker, Avahi, ipp-usb (see below)
cp .env.example .env                   # set ADMIN_PASSWORD and HUB_ADDRESS (this machine's LAN IP)
docker compose up -d --build
```

Then open `http://<server>/admin`, click **Scan network & USB for printers**, and press **Add** next to your
printer. Pick its `ipp://` (or *driverless*) entry if it's listed: the driver is then `everywhere`, nothing to
install (works for most printers from the last ~10 years). Click **Add printer**. If the scan only shows an
`lpd://` or `socket://` entry, see [everywhere greyed out?](#everywhere-greyed-out).

### On Fedora, RHEL, Arch or another non-Debian host

The containers are **Debian 12 inside** (`debian:bookworm-slim` for the hub; the scan app's image is
Debian-based too), whatever distribution the host runs. Docker only needs the host's kernel, so the hub
runs the same on Fedora, RHEL, Rocky, Alma, Arch or openSUSE. What that means:

- **Drivers are Debian packages.** Upload a vendor's **`.deb`** download, not its `.rpm`, and
  install extra drivers by their Debian names (`printer-driver-dymo`, not Fedora's package names). This
  applies on every host, because the drivers live inside the container.
- **`scripts/linux-host.sh prepare` only knows Debian-family hosts.** Do its steps by hand:
  - stop the host's CUPS: `sudo systemctl disable --now cups cups-browsed`
  - install Avahi, and ipp-usb for USB printers: `sudo dnf install avahi ipp-usb` (Fedora/RHEL), then
    `sudo systemctl enable --now avahi-daemon`
  - install Docker from [Docker's instructions for your distro](https://docs.docker.com/engine/install/).
    `scripts/linux-host.sh status` still works anywhere.
- **SELinux** (on by default on Fedora/RHEL) can block the containers from the `data/`, `drivers/` and
  `scans/` folders, which shows up as "permission denied" in `docker compose logs`. Check with
  `getenforce`, and add `:z` to the folder mounts in `docker-compose.yml` (e.g. `./scans:/scans:z`).
- **firewalld** blocks incoming connections by default. Open what you use, e.g.
  `sudo firewall-cmd --permanent --add-service={http,ipp,ftp,samba,mdns} && sudo firewall-cmd --reload`.

These hosts aren't in [Tested hardware](#tested-hardware) yet; if you try one, please add a row.
### Linux host prep: why stop the host's CUPS?

On Linux the hub uses **host networking**, so its CUPS needs port **631** (or your `CUPS_PORT`) on the machine itself.
Desktop installs of Debian, Ubuntu and Raspberry Pi OS usually run their own CUPS there, and the
hub's CUPS can't start while it does. Every printer then lives in the hub instead. The helper script
does this for you:

| Command | What it does |
|---|---|
| `scripts/linux-host.sh status` | Read-only check: host CUPS/Avahi/ipp-usb/Docker, which hub ports are free, USB printers |
| `scripts/linux-host.sh prepare` | Stops and disables the host's `cups`/`cups-browsed`, then asks whether to install whatever is missing: `avahi-daemon`, `ipp-usb` (only for USB printers) and Docker |
| `scripts/linux-host.sh prepare --all` | Same, without questions: installs everything missing. Pick individual ones with `--avahi`, `--ipp-usb`, `--docker` (combine freely), or `--none` to only stop the host's CUPS |
| `scripts/linux-host.sh restore` | Turns the host's CUPS back on (run `docker compose down` first) |
| `scripts/linux-host.sh install-docker` | Installs Docker Engine + Compose from Docker's own repository and adds you to the `docker` group |

The commands that change the system ask for `sudo`. Minimal systems (DietPi, Debian netinst, Ubuntu Server) usually
don't have Avahi installed, so let `prepare` add it. Keep **Avahi** (discovery) running, and **ipp-usb**
if you have a USB printer: the hub uses both. If `prepare` installed Docker, log out and back in before
the `docker compose` step so you can run Docker without `sudo`.

**Port 631 already taken, and you want to keep it that way?** Set `CUPS_PORT` in `.env` (e.g.
`CUPS_PORT=8631`) and run `docker compose up -d`. The hub's CUPS moves to that port and the host's CUPS
can stay. Things that follow automatically:
- AirPrint / Mopria / Windows discovery: they announce the new port.
- The *Add to your computer* addresses on the Print page.
- The *full CUPS admin* link.
- The Docker Desktop port mapping.
- `scripts/linux-host.sh status`.

Printers added **by hand** on laptops need the port in the address, e.g. `http://<server>:8631/printers/<queue>`.
Keep 631 if you can: it's what clients try by default. Running both CUPS servers also means two sets of
printers show up in discovery, so name the hub's queues clearly.

**USB printers on Linux:** most USB printers from the last ~8 years (including all-in-ones) support
*IPP over USB*. `ipp-usb` shares them at `http://localhost:60000`, so the hub can print **and scan**
with no vendor driver. In **Admin → Add a printer**, use the device URI `ipp://localhost:60000/ipp/print`
with the `everywhere` driver. `scripts/linux-host.sh status` shows whether ipp-usb found your printer.
Older USB printers without IPP over USB show up as `usb://…` devices and need a driver from the
*Installing drivers* section.

**Docker Desktop (Windows/macOS)** works for network printers, but USB printers and
auto-discovery don't work (the admin page shows a warning). Containers run inside a
Linux VM that your PC's USB ports and LAN multicast don't reach. Add this line to `.env`
so the hub uses normal port mapping (on macOS, use `:` instead of `;`):

```
COMPOSE_FILE=docker-compose.yml;docker-compose.desktop.yml
```

Network scanners can't be auto-discovered there either, so list yours in `.env`
(most network MFPs support driverless eSCL at `http://<printer-ip>/eSCL`):

```
AIRSCAN_DEVICES=Office_MFC=http://192.168.1.50/eSCL,eSCL
```

On Windows, a USB printer can be passed into the VM with
[usbipd-win](https://github.com/dorssel/usbipd-win) (`usbipd bind` + `usbipd attach --wsl`).
The warning goes away once the container can see a USB bus.

## Installing drivers

### Do you need a driver? Usually not: the `everywhere` driver

`everywhere` is CUPS's built-in driver for **IPP Everywhere**, the standard that lets a computer print
without a model-specific driver. The Add printer form offers it, and picks it, whenever the printer's address is an
IPP one. How it works:

1. When you add the printer, CUPS asks it over IPP what it can do: paper sizes, trays, two-sided,
   color, resolutions and the file formats it accepts.
2. From the answers, CUPS writes the printer's settings file (a PPD), the same thing a vendor driver
   would install, so the options match that exact printer.
3. When you print, CUPS converts the document to a standard format the printer understands
   (PWG Raster, Apple Raster or PDF).

It's the same technology as **AirPrint** and **Mopria**, so a printer that supports either almost
certainly works with `everywhere`. That covers most printers from the last ~10 years. USB printers
on Linux work too, through `ipp-usb`. CUPS itself is moving this way: classic per-model drivers are
being phased out.

**Limits:**
- The printer must answer over IPP when you add it, so use an `ipp://`, `ipps://` or `dnssd://…_ipp…`
  address. `socket://` and `lpd://` addresses can't use it.
- You get the standard features: paper, trays, two-sided, color, quality. Brand-only extras (toner save,
  some finishing options) may need the vendor driver.
- Printers from before about 2013 usually don't support it.

#### everywhere greyed out?

The Driver list only offers `everywhere` for an `ipp://`, `ipps://` or `dnssd://…_ipp…` address, so it's greyed out
while **Device URI** is empty or holds an `lpd://`, `socket://` or `usb://` address. Common case: the host has no
Avahi, so the printer scan only finds the printer's `lpd://` address. Either:

- **Type the printer's IPP address** into Device URI: `ipp://<printer-ip>/ipp/print` works for most printers from
  the last ~10 years, and `everywhere` becomes available. Or install Avahi (`scripts/linux-host.sh prepare --avahi`),
  restart the hub and scan again, so the IPP entry is listed.
- **No IPP at all** (older printers): pick a driver for the model in the Driver list (*Search installed drivers…*).
  **If none is installed for your model, install one first**: see [Finding and installing a driver](#finding-and-installing-a-driver),
  then come back and search again.

**Use a vendor driver instead** for an older printer, a non-IPP connection, or a printer that prints
wrongly with `everywhere` (bad margins, a missing feature you need).

### Booklets and printing on both sides

On the **Print** page, *Layout* → **Booklet** puts two pages side by side, in the right order to fold the stack in the middle.
*All sheets together* suits a thin booklet you staple. For something thicker, choose *Bundles of 4 sheets*, fold each bundle
on its own, and sew or glue them together. *Custom…* takes any number up to 40, but more than 10 sheets are hard to fold flat. If your paper is A4, the booklet is A5. If text gets too close to the middle, choose
*Extra space at the fold*.

*Layout* → **Mini book** puts 8 pages on one side of one sheet. After folding and a single cut it's a small book (A7 from A4
paper), with no back sides to print. The page shows how to fold it.

Printers that can print on both sides do it by themselves. For the others, *Both sides* and *Booklet* work by hand:

1. Press **Print**. The hub prints the fronts.
2. When all sheets are out, turn the whole stack over like the page of a book, and put it back with the same edge going in first.
3. Press **Print the backs**.

**You don't have to stay on the page.** The hub keeps the job, also when you close the browser or the hub restarts. Every page
then shows a reminder with a *Continue* button, and the Print page tells you when the fronts are done. Only your browser sees it, or
your account if you're signed in. If the fronts were canceled, you can print them again from there. After a day without printing the
hub deletes it.

**Don't want to wait for the button?** Put exactly as many sheets in the printer as the job needs, and press *Print the backs*
right after *Print*. The printer stops when it runs out of paper. Turn the stack over, put it back, and press the paper button on the
printer. Try this with a short document first, because printers differ.

### Stopping a print job and printing the rest

While something with more than one sheet is printing, the **Print** page shows it at the top with a **Stop printing** button.

1. Press **Stop printing**, and wait until the printer stands still. It finishes the page it has already received.
2. Type the last page that came out well. With several pages on a sheet, or a booklet, count the sheets instead.
3. Check the picture: it shows the page it goes on with. Then press **Print the rest**.

You don't have to choose the file or the settings again. Many inkjets start with the last page, so for them the rest is, for example,
pages 4 to 1. The hub knows this from the driver and tells you. It works with copies and for both sides too.

You can also continue later: the hub keeps a stopped job for a day, for the browser that sent it. *Cancel* in the print queue or under *Recent jobs*
ends a job for good. Stopping only works for files sent from the Print page, and only until the printer has received everything.

**More sheets than the tray holds?** Set *Sheets at a time*, with *Custom…* for a number that isn't in the list. The hub then prints the fronts and backs of the first part, asks
you to load more paper, and goes on with the next part.

Printers stack paper differently, so try it with 3 or 4 pages first. If the backs land on the wrong sheets or upside down, tick
*Print the backs in the opposite order* or *Turn the backs upside down* next time. Your browser remembers it for that printer.

For real bookbinding (sewing marks, cutting lines, sheets folded more than once), prepare the PDF with
[bookbinder-js](https://momijizukamori.github.io/bookbinder-js/) and print the result here with *Size on paper* → *Actual size*.

### Saving ink

On the **Print** page, choose *Settings* → **Save ink**, or set it yourself:

| Setting | What it does |
|---|---|
| **Save ink** | *Lighter* or *Much lighter* prints everything paler |
| **Colored text in black** (More options) | Light text stays as it is, because it's probably on a dark background |
| **Leave out pictures** (More options) | Pages without text, like photos and scans, keep their pictures, or they would be empty |

**Combine *Lighter* with *Black & white*.** The *Save ink* preset does that. In color, many inkjets mix the paler black partly from
their color inks. For comparison, the ink an Epson L130 driver used in a test (counted in drops, so only a rough guide):

| | Page with pictures | Letter |
|---|---|---|
| Normal | 100% | 100% |
| Lighter, in color | 53% | 81%, most of it color ink |
| *Save ink* preset (lighter, black & white, colored text in black) | 18% | 39% |

This needs a printer with a driver on the hub, and a browser that shows the preview.

### Counting pages

**Admin → Printers → Pages printed** shows how many pages a printer printed each month, also from other computers and phones. Every
printed side counts as a page. The Home page shows the current month.

Many ink tank printers can't tell how much ink is left. For those, tick **Remind me to check the ink or toner** and choose a number of
pages. The Home page then tells you when it's time to look. Press **I refilled it** after filling the ink, and the hub counts from there.
It's only a reminder: the hub counts pages, it can't measure ink, and a photo uses far more than a letter.

Counting starts when you update to this version. Deleting a printer deletes its count.

### Keeping inkjet nozzles from clogging

Ink dries in the nozzles when an inkjet sits unused. The hub can print a small page now and then that uses every color.
Laser printers don't need it.

1. Go to **Admin → Printers** and open **Keep nozzles from clogging** under your printer.
2. Tick **Print a nozzle care page automatically**, choose the settings and press **Save**.

| Setting | What it does |
|---|---|
| **Every** | Any number of days, weeks or months. Once a week is a good start |
| **Print it** | *Only if unused* skips the page when something else was printed in that time. *Always* prints it anyway: better if you mostly print in black, so the colors get used too |
| **Between** | The hours when the hub may start a page |
| **Paper** | A new sheet each time, or the same sheet 2, 4, 8 or 12 times. Small paper offers fewer choices |

**The printer has to be on, with paper loaded.** If it's off, one page waits and prints when you turn it on; more
don't pile up.

**Reusing a sheet:** keep it, and load it the same way round just before the next page is due. The new page prints in the
next free space. Leave it out of the tray until then, or a normal print could land on it. The Home page reminds you a
day ahead.

**After each page**, the Admin page asks whether it printed well. If colors are missing, it guides you through cleaning
and testing, up to three rounds. After that it tells you to let the printer rest, because more cleaning only wastes ink.

**Self test page** and **Clean print heads** are also in the printer's **Maintenance** menu, if its driver supports them.

### Finding and installing a driver

The image already has about 22,000 drivers. Search for yours under **Admin → Add a printer → Driver → Search installed drivers…**
before installing anything. These are included:

| Driver package | For |
|---|---|
| Gutenprint | many Epson, Canon and other inkjets |
| Epson ESC/P-R (`escpr`) | Epson inkjets |
| HPLIP | HP |
| `brlaser` | Brother lasers |
| `splix` | Samsung and Xerox lasers |
| `foo2zjs` | small HP, Konica Minolta and other lasers (some, like the HP LaserJet 1020, also need a firmware file) |
| `ptouch` | Brother label printers |
| Foomatic and OpenPrinting PPDs | many older models of all makes |

If your printer isn't covered, there are three ways to add a driver. All three are
**remembered in `drivers/printer/` and re-installed automatically** whenever the
container is rebuilt or updated:

1. **Web upload**: Admin → Drivers → *Upload the printer maker's driver*: a vendor `.deb`, a `.ppd`/`.ppd.gz`, or a `.sh`
   install script.
2. **Debian package**: Admin → Drivers → *Find an open-source driver*, type the make and model, then click
   **Install** next to a matching package marked *not installed*. If you already know the name (e.g.
   `printer-driver-dymo`), use *Already know the Debian package name?* under it: it looks the names up first and
   shows what each one is before you confirm.
3. **Drop files in the folder**, then click *Re-install all* (or restart the container):

   ```
   drivers/printer/
     apt-packages.txt    one Debian package per line
     debs/               vendor .deb files (Brother, Epson, Canon, Kyocera, Xerox...)
     ppd/                .ppd / .ppd.gz files
     scripts/            *.sh, run once per container (for vendors that ship installers)
   ```

From a shell:

```bash
docker exec printscan-hub hub-driver search brother
docker exec printscan-hub hub-driver apt printer-driver-dymo
docker exec printscan-hub hub-driver add /drivers/debs/mfcl2710dwpdrv-4.0.0-1.i386.deb
docker exec printscan-hub hub-driver list
```

Notes:
- Download the vendor's **Linux → Debian/Ubuntu (.deb)** package, even if your host runs Fedora or RHEL:
  the drivers are installed inside the hub's Debian container, so `.rpm` packages don't apply. i386-only packages (common for
  Brother) are handled: 32-bit support is switched on automatically.
- The hub runs Debian 12 on whatever CPU your host has. On a Raspberry Pi or other ARM board
  (`armhf` or `arm64`), vendor packages built for x86 (`i386`/`amd64`, which includes most Brother,
  Canon and Epson downloads) can't run. The hub refuses them with a message instead of installing a
  driver that would fail on every job. Use `everywhere` or the open-source drivers
  (`printer-driver-*`, `hplip`) there.
- Search results and install results appear right in the Drivers section (full output folded underneath). Each
  install is logged to `drivers/printer/install.log`: read it under **Install log** on the admin page, or via
  *Open install log in new tab* after an install.

### Scanner drivers

Most network scanners from the last ~8 years work with no driver through eSCL/AirScan
(`sane-airscan` is included). For others, use `drivers/scanner/` the same way
(`apt-packages.txt`, `debs/` e.g. Brother `brscan4`, `scripts/`) and run
`docker compose restart scanner`. If a network scanner isn't detected, set
`SANED_NET_HOSTS`, `AIRSCAN_DEVICES` or `PIXMA_HOSTS` in `.env`.

## How scanning works

```
Browser ──► hub portal (/scan/app/) ──► scanservjs ──► scanimage (SANE) ──► backends ──► scanner
             hides others' private      web UI + API    the scanning tool    airscan, USB, hpaio…
             files
```

- **scanservjs** is a small Node.js web app. It doesn't talk to scanners itself: it runs SANE's
  `scanimage` to list scanners, read their options and scan.
- **SANE backends** (listed in `/etc/sane.d/dll.conf`) do the talking: **sane-airscan** for driverless
  network and IPP-over-USB scanners (eSCL/WSD), USB backends such as `epson2` or `genesys`, `net` for
  scanners shared by another Linux machine, and `hpaio` if you add `hplip` to `drivers/scanner/`.
  SANE's older `escl` backend is turned off because it listed every driverless scanner a second time.
- **Scanning and printing find devices separately.** Printers come from CUPS in the `hub` container;
  scanners come from SANE in the `scanner` container. An all-in-one appears in both, and adding a
  printer on the Admin page has no effect on the Scan page.

### When are scanners detected?

Not continuously. The first time the scan page (or, before any scanner is shown, the Admin page) loads after the scanner container starts, scanservjs
runs `scanimage -L` and asks each scanner for its options. That takes a few seconds to half a minute,
and the result is cached. Later page loads use the cache. It searches again when you press **↻** next
to *Device*, or when the scanner container restarts. **Plugged in or switched on a scanner later? Press ↻.**

Whether network scanners are found automatically depends on the host:

| Host | Network scanners | How |
|---|---|---|
| Linux | ✅ found automatically | sane-airscan hears Bonjour/mDNS announcements (through the host's Avahi) and sends WSD probes. USB devices shared by `ipp-usb` show up with "(USB)" |
| Docker Desktop | ❌ list them yourself | Announcements don't reach Docker's VM: add `AIRSCAN_DEVICES` to `.env` |

Scanners listed in `AIRSCAN_DEVICES`, `SANED_NET_HOSTS` or `PIXMA_HOSTS` are always searched for.

**Found isn't offered.** A scanner the hub finds is listed under **Admin → Scanners**, but people only see
it (Scan, Home and Print pages, *Add pages*) after an admin presses **Show** next to it. So a new
install doesn't put every scanner on the network in front of people, and a scanner that turns up later
(a neighbour's, a second connection to the same device) stays off until you decide. Until a scanner is
shown, the Scan page says none is set up. Printers work the same way: none is offered until it's added
under **Admin → Printers**. (Upgrading from a version without this keeps the scanners that were shown.)

The Home and Print pages list the same scanners as **Admin → Scanners** (only shown ones, and one row per
physical scanner), with each scanner's live state: *ready*, *busy*, *offline* or *needs attention*, asked from the
scanner itself every 15 seconds at most. Scanners found only through WSD or a USB backend show *detected*: they
don't report a status. Until the scan app has reported anything, these pages fall back to `AIRSCAN_DEVICES`.
In a name like `airscan:e1:…`, `e` means eSCL (`w` = WSD) and the number is just its position.

### What happens on Scan now

1. The page sends the settings (device, source, resolution, area, mode, format) to the scan API.
2. scanservjs runs `scanimage`; the raw image goes to a temporary folder.
3. A pipeline converts it to the chosen format (JPG, PNG, PDF, or PDF with text recognition).
4. The file is saved in `scans/` and its name returned. In a private mode, the portal records who owns it.

**Preview** is a quick low-resolution scan that isn't saved; drag the box on it to set the scan area.

The hub's additions (Letter default, automatic Source, the feeder status under *Device*, the renamed
Source choices) run in
scanservjs' settings hook (`scanservjs/config/config.local.js`) on **every** page load, not only after a
search. The feeder state comes from the scanner itself (`/eSCL/ScannerStatus`), so it updates
without pressing ↻. The answer is reused for up to 15 seconds, and while a scan is running, so
reloading the page doesn't keep asking a busy scanner.

## Glass or document feeder?

The **Source** list on the Scan page comes from each scanner, so it differs by device. The hub
renames the usual ones the way a printer maker's app would:

| Source | Scanner's own name | What you get |
|---|---|---|
| **Glass (flatbed)** | Flatbed | One page from the glass |
| **Feeder, 1-sided** | ADF | Every page in the feeder, front sides |
| **Feeder, 2-sided (flip on long edge)** | ADF Duplex | Both sides of every page, for pages that turn like a book |
| **Feeder, 2-sided (flip on short edge)** | ADF Duplex | Same, for pages that turn like a notepad (bound at the top): the back pages are turned the right way up |

The 2-sided choices only appear when the scanner's feeder scans both sides itself (the Brother
MFC-L3780CDW does). With a 1-sided feeder, use the **Batch** option *Auto (Collate 1, 3… 4, 2)*: scan the fronts, turn the
stack over, scan the backs, and the pages are put in order. A scanner that lists several feeders
(left-aligned, centred…) keeps its own names. Hover over any setting for a short description; on a
phone or tablet, press and hold it. This works throughout the portal too.

**Skip blank pages:** pick it under **Filters** (the Scan page remembers it). After a feeder scan, pages
with next to no ink are left out, such as the blank backs in a 2-sided scan of mixed pages. Shadows at
the edges, show-through from the other side and dust don't count as ink; a few lines of text or a
signature do. If every page looks blank, all are kept. Tune it with `SCAN_BLANK_INK` in `.env`
(default `0.02`, the % of the page that must have ink): raise it if blank backs are kept, lower it if
nearly empty pages go missing. **Add pages** on the View page has the same checkbox.

The feeder always scans every page you load. (Plain scanservjs scans only the first sheet unless
Batch is *Auto*.) On a scanner whose feeder scans both sides, choosing a Feeder source sets **Batch**
to *Auto* and greys it out; choose the glass and your Batch setting comes back. With a 1-sided
feeder, Batch stays available for *Collate*.

### Check the pages before saving

Set **Batch → Manual**. After each scan a window shows every page scanned so far:

- **Next** adds more pages: put the next page on the glass (or reload the feeder, on scanners with a 1-sided feeder)
- **Rescan** redoes the last scan (its pages are replaced, not added)
- **Finish** saves everything as one file

With any other Batch setting the file is saved straight away. You can still open or delete it under **Files**.

### View, zoom and edit a saved scan

After every scan a bar at the bottom says **Saved … · View & rotate**. In **Files**, the eye icon
opens the same page. It works for PDFs, images, and the `.zip` scanservjs makes when a multi-page
scan is saved as JPG or PNG (one image per page). Every page is shown as a thumbnail:

- **⟲ / ⟳** turns a page; **⟲ All / ⟳ All** turns every page
- **◀ / ▶** moves a page earlier or later, or drag it into place (on a touch screen, press and hold
  the page first, then slide it)
- **🗑** marks a page for deletion (click **↺** to keep it); **Undo all** forgets unsaved changes
- **+ Add pages** scans more and puts them at the end: pick the scanner, *Paper from* (glass or
  feeder), resolution and color, then **Scan and add**. Missed a page or need the backs? Scan
  them and move them into place. A single JPG/PNG can only hold one page, so adding to one turns it
  into a `.zip` of images (same name); scan to PDF if you want one file
- Click a page to zoom: mouse wheel, pinch, **+ / −**, double-click, or drag to move around.
  Keys: **← →** pages, **+ −** zoom, **0** fit, **1** actual size, **R** turn, **Esc** close
- **Save changes** writes everything into the file. PDFs keep their quality and any text layer
  (only the page list and each page's rotation flag change); turned images are saved again at high
  quality. The file keeps its date, so it stays in place in the list. **Download** gets the file as
  saved now.

A scan needs at least one page; to remove the whole file, delete it under **Files**.

The hub reads `scans/` directly for this (it's mounted into the hub container too), and only shows
scans this browser may see under the current Files mode.

`SCAN_DEFAULT_SOURCE` in `.env` sets where scans start:

| Value | Behaviour |
|---|---|
| `auto` (default) | Feeder if it has paper, otherwise the glass. Checked each time the scan page loads. The feeder state for the selected device shows under **Device**, with a **Switch to feeder/glass** button if you load or remove paper afterwards |
| `auto-duplex` | Same as `auto`, but both sides when using the feeder |
| `flatbed` / `adf` / `duplex` | Always start there |
| `remember` | Whatever was used last time in that browser |

You can still change Source by hand before each scan. Feeder detection uses eSCL, so it works for
scanners listed in `AIRSCAN_DEVICES` or found automatically on a Linux host.

## Printing a file again

Files you have printed are listed under *Print again* on the Print page. Tap one: it opens with the printer, pages and settings you
used last time (but one copy), and you can change them before you press *Print*.

- **Who sees them:** only the browser that printed them. If you're signed in, only your account, on every device you sign in on.
- **How long:** 7 days after you last printed the file. Files you pin stay until you delete them, or until you haven't printed them for a
  year. At most 40 files per person and 2 GB in total; the oldest go first.
- **Not this one?** Tick *Don't keep this file on the hub* before you print. *Delete all* and the bin next to a file remove files right away.
- **For everyone:** under **Admin → Printers → Print again** an admin chooses 1, 7 or 30 days, or switches it off. Switching it off
  deletes what was kept.

## Scan with your phone

**Scan → Scan with your phone** turns photos into a clean PDF. You don't need a scanner or an app.

1. Take a photo of each page, or choose photos you already have. Lay the page on a table of another color, with all four
   corners in the picture. Up to 60 pages go in one file.
2. The page finds the paper, straightens it and removes shadows. If it got the edges wrong, tap the page and drag the corners.
3. Put the pages in order, choose a look (color, gray, black and white, or the photo as it is), and tap **Save PDF**.

The PDF is saved with your other scans, shared or private, as you choose. All the work on the pictures happens in the phone's
browser: the hub only gets the finished pages, and never the original photos.

**Searchable text:** choose the language of the pages, and you can search the PDF and copy its text. The hub reads the text itself while
it saves, so nothing goes to the internet. It takes a few seconds per page. In a very long scan, the last pages may stay without text.
Printed text works well, handwriting usually doesn't. Choose *Off* to save faster. For other languages, set `OCR_LANGUAGES` in `.env` and
rebuild.

**The live camera needs `https://`.** Browsers only allow it there. With it you see the outline of the paper while you aim, and
take one page after another. With plain `http://` the page opens the phone's own camera app instead, one photo at a time.
Everything else is the same.

It works best with flat sheets that stand out from the table. White paper on a white table and small ID cards more often need
their corners set by hand. For ID cards, choose **Paper → ID card, real size** to print them in their true size.

## Who sees scans

The **Files:** switch at the top of the Scan page controls who sees scans under **FILES**:

| Mode | Who sees the files | Limits (`.env`) |
|---|---|---|
| **Shared** (default) | Everyone on the network. Scans sent from the printer's own Scan button always land here | none |
| **Only this browser** | Only the browser that made them. No account needed. Clearing the browser's cookies loses access | `PRIVATE_MAX_FILES=20`, `PRIVATE_KEEP_DAYS=7` |
| **Only me** (signed in) | The account holder, on any device they sign in on. Accounts start in this mode | `ACCOUNT_MAX_FILES=200`, `ACCOUNT_KEEP_DAYS=0` (keep) |

Past the file limit, the oldest private scans are removed; `0` means unlimited.

The **preview image** always belongs to the device that made it, whatever the mode. Someone else
pressing Preview or Scan doesn't change what you see, and your phone and computer each keep their
own preview even when signed in to the same account. Scan settings are also remembered per browser.
The admin can see every device's latest preview under **Admin → Scanners → Scan page sessions**.

While someone is previewing or scanning, everyone else's Scan page shows a **scanner in use** bar
(who started it and how long ago). Starting a scan on that same scanner is refused until it finishes;
other scanners stay free.

Scans the hub didn't start count too: when a network scanner reports that it's scanning (eSCL status
*Processing*) for another computer or app, such as the maker's own scan software, or from its own
panel, the bar says so and new scans on it wait. Scanners without eSCL status can't report this.

Accounts are optional: the admin creates them under **Admin → Accounts**, or set `ALLOW_SIGNUP=true`
so people can create their own. The **Sign in** link appears on the Scan page once accounts are on.
Deleting an account either keeps its scans (they become shared) or deletes them.

This keeps scans apart on a shared network. It isn't strong security: the hub uses plain HTTP, so
anyone who can watch your network traffic could see files in transit.

## Scan from the printer's own Scan button

The `inbox` service gives printers a place to save scans: FTP on every host, plus an
SMB share (`\\<hub>\scans`) on Linux hosts. Anything saved there shows up under **Files**
on the Scan page.

1. In `.env`, set `HUB_ADDRESS` (the hub's LAN IP) and `SCAN_INBOX_PASSWORD`, then run `docker compose up -d`.
2. Open **Admin → Scanners → Scan to hub via FTP**. It lists the exact values to enter in the printer's
   "Scan to FTP" / "Scan to Network" profile. Only printers with that option can use this; many
   home models (e.g. HP ENVY, DeskJet) can't, and use the Scan page instead.
3. On the printer: **Scan → FTP → (profile) → Start**.

Leave **Passive mode** on. On Docker Desktop only FTP is available, because Windows already uses port 445.

## Using it from client computers

- **Windows 10/11**: Settings → Printers & scanners → Add device. If the printer isn't listed, choose
  *Add manually* → *Select a shared printer by name* → `http://<server>:631/printers/<queue>`.
  If Windows asks for a driver, pick **Microsoft IPP Class Driver**. No vendor driver is needed.
- **macOS / iOS**: printers show up automatically (AirPrint).
- **Android / ChromeOS**: printers show up automatically (Mopria / built-in print service).
  The phone has to be on the same network as the hub: announcements don't pass from a guest Wi-Fi, a second router or a VPN.
- **Not allowed to add a printer at all**: use `http://<server>/`.

Auto-discovery needs mDNS. The hub uses the host's `avahi-daemon` if one is running
(`sudo apt install avahi-daemon`). If the host has none and no D-Bus, the container runs its own.
Set `AVAHI=off` to turn discovery off.

### On a phone, like an app

On phones the hub looks and works like an app, with a bar for Home, Print, Scan and Admin at the bottom. To open it with one
tap, choose **Add to Home screen** on its Home page. It shows the steps for your browser.

If the hub has an `https://` address (through a reverse proxy, for example), browsers that support it, like Chrome, install
it as an app right from that button. With plain `http://` you get an icon too, but some browsers then open it as a normal
tab, with the address bar.

## Tested hardware

✅ works · ⚠️ works with a caveat · ❌ doesn't work · ➖ not tested yet

### Printers

| Printer | Connection | Driver | Print from portal | Driverless clients (IPP) | Toner / status | Notes |
|---|---|---|---|---|---|---|
| Brother MFC-L3780CDW | Network (Wi-Fi/Ethernet) | `everywhere` (no driver) | ✅ text, Word (.docx), test page | ➖ | ✅ live CMYK levels | Added by IP address on Docker Desktop. On the Raspberry Pi 2: auto-discovered and added by its `.local` name, test page ✅ (about 40 s from Print to done) |
| HP ENVY Photo 7100 | USB, via `ipp-usb` on a Debian 13 host | `everywhere` (no driver), URI `ipp://localhost:60000/ipp/print` | ✅ test page (Print page button) | ➖ | ✅ tri-color + black ink; "Photo tray empty" shown per tray | Also on Wi-Fi; no Settings link when reached over USB. One early test page was reported "completed" by the printer but never came out, right as it flagged its empty photo tray |
| Epson L130 | USB, directly (`usb://` address) on a Debian 13 host | Gutenprint (included) | ✅ test page | ➖ | ➖ ink levels not reported | Nozzle care pages ✅. Too old for `everywhere` |

### Scanners

| Scanner | Connection | Backend | Browser scan | Scan from printer to hub folder (FTP) | Notes |
|---|---|---|---|---|---|
| HP ENVY Photo 7100 | USB via `ipp-usb`, and network | `sane-airscan` (eSCL, no driver) | ➖ (detected, Flatbed only) | ➖ | Auto-discovered on a Linux host, both as "(USB)" and over Wi-Fi |
| Brother MFC-L3780CDW | Network | `sane-airscan` (eSCL, no driver) | ✅ flatbed | ➖ | Reports Flatbed, ADF, ADF Duplex at 100–600 dpi. Feeder detection ✅ (auto-selects ADF when loaded); scanning through the ADF not tried yet. Needs `AIRSCAN_DEVICES` on Docker Desktop; found automatically on the Raspberry Pi 2 (eSCL and WSD, shown once) |

### Hosts

| Host | Network printing | USB devices | Auto-discovery | Notes |
|---|---|---|---|---|
| Windows 11 + Docker Desktop (WSL2) | ✅ | ❌ | ❌ | Use `docker-compose.desktop.yml`; add printers/scanners by IP |
| Debian 13 (trixie), amd64 | ✅ | ✅ via `ipp-usb`, or directly for older printers | ✅ scanners found automatically | Run `scripts/linux-host.sh prepare` first (stops the host's CUPS) |
| Raspberry Pi 2 (armv7l / armhf), DietPi on Debian 13 | ✅ | ➖ | ✅ printers and scanners found automatically | DietPi has no Avahi: let `prepare` install it. Slow but fine: the first build takes a while, and the scanner list is ready about 30 s after start. Vendor `.deb` drivers built for amd64/i386 can't run here |

Tried a device? Add a row, including failures. Note the connection, driver/backend and
anything you had to change.

## What lives where

| Path | Contents |
|---|---|
| `data/cups/` | CUPS state: printers, their PPDs, `cupsd.conf`. In the [backup](#backup-and-restore). |
| `data/portal/` | Accounts, nozzle care schedules, and which private scan belongs to whom (`portal.db`). In the [backup](#backup-and-restore). Also the settings the last restore replaced (`before-restore.zip`), and each device's scan preview and session info (`previews/`), which can be deleted |
| `data/shared/` | Scanners the scan app detected, and the ones shown on the Admin page (`scanners-hidden.json`) |
| Docker volume `print-jobs` | Print jobs that are still waiting, and the job list of the last day. No need to back it up |
| `drivers/printer/`, `drivers/scanner/` | Drivers to re-install on every rebuild |
| `scans/` | Scanned files (shared by the scan app, the printer's FTP/SMB inbox, and the hub's View & rotate page) |
| `hub/` | Print hub image: CUPS + portal (`hub/portal/app.py`) |
| `scanner/` | scanservjs image with the same driver manager |
| `inbox/` | FTP/SMB drop folder for the printer's own Scan button |
| `docker-compose.desktop.yml` | Override for Docker Desktop (port mapping instead of host networking) |
| `shared/hub-driver` | The driver installer used by both images |
| `scripts/linux-host.sh` | Linux host helper: status check, stop/restore the host's CUPS, install Avahi, ipp-usb and Docker (`prepare`, see [Linux host prep](#linux-host-prep-why-stop-the-hosts-cups)) |
| `docs/` | Images used in this README |

`hub/cupsd.conf` is only the default. After the first start, edit `data/cups/cupsd.conf` and
`docker compose restart hub`.

## Updating

```bash
git pull
docker compose build --pull && docker compose up -d
```

Your printers (`data/cups`), accounts and schedules (`data/portal`) and waiting print jobs are kept, and your drivers are re-installed from
`drivers/`. The first start after a rebuild takes longer while the drivers install.

### Backup and restore

**Admin → Backup** saves these settings of the hub in one file, and puts them back, on the same computer or a new one:

- printers, with their drivers' settings and `cupsd.conf`
- the drivers you added under *Admin → Printers*
- accounts, nozzle care schedules, page counts and which scanners people see
- who owns which private scan (not the scans themselves)

**Restoring replaces the printers and nozzle care schedules.** Accounts in the backup are added or get their old password back;
nothing else is removed. The hub checks the file first and refuses while something is printing. If the print system doesn't
start with the restored printers, it puts yours back. It also saves the settings it replaces, so you can go back: the link is on
the same page.

To move to a new computer: copy the `scans/` folder and `.env`, start the hub there, then restore the backup. Copy the scans
**before** restoring, or private ones have no owner and everybody sees them. Drivers for scanners are in `drivers/scanner/`; copy that
folder too if you use it.

Keep the file private. It holds password hashes, and printer addresses can include a password. Only restore backups you made
yourself: driver scripts in them run as root.

### Switching from the original

If you already run [kyrlon/printscan-hub](https://github.com/kyrlon/printscan-hub), you can switch without setting up your
printers again. Back up first, then run this in your hub's folder:

```bash
sudo cp -a data ../printscan-hub-data-backup
git remote set-url origin https://github.com/ShahadSha/printscan-hub.git
git pull
docker compose up -d --build
```

To go back, set the address to `https://github.com/kyrlon/printscan-hub.git` again, then run `git fetch`,
`git checkout -B main origin/main` and `docker compose up -d --build`. Your printers stay; the original just ignores the
nozzle care schedules.

## Security

- CUPS (port 631) only accepts clients on the **local network** (`@LOCAL`). The portal (port 80),
  which serves printing, scanning and the job list, has no network check of its own, so it relies on
  not being reachable from outside. Anyone who can open it can print, scan and cancel jobs.
- Admin pages need `ADMIN_USER`/`ADMIN_PASSWORD`. Driver uploads run as root inside a
  privileged container, so pick a strong password.
- The scan app only listens inside the host (or the containers' private network on Docker Desktop);
  everyone goes through the portal, which enforces private scans.
- Account passwords are stored hashed in `data/portal/portal.db`.
- A [backup](#backup-and-restore) holds those hashes and your printers' addresses. Only admins can download or restore one.
- Files are sent to the hub only when you press *Print*, except the ones it has to convert for the preview. Uploads are deleted
  right after printing, or after about 35 minutes at most, and only the browser that sent them can open them. A copy of what you
  printed stays for [printing it again](#printing-a-file-again) (`data/portal/recent/`), for 7 days unless you or an admin choose otherwise.
  Whoever manages this computer can open those files. When you turn the
  paper over by hand, the hub keeps the document until the backs are printed, for a day at most (`data/portal/turns/`). The same goes for a
  job you stopped (`data/portal/sent/`), until you print or delete the rest.
- Everyone can see that something is printing, but not what: other people's jobs are listed as *Document*. Your browser keeps the
  names of its own last 6 jobs in its session cookie.
- Don't expose ports 80/631 (or the inbox's FTP ports) to the internet.
- To shrink the image by ~400 MB, set `INSTALL_OFFICE=false` in `.env` and rebuild.
  Office files then have to be saved as PDF before uploading. `OCR_LANGUAGES=none` leaves out the text recognition for phone scans.

## Help: terms explained

### Scanning

| Term | What it means |
|---|---|
| **ADF** (Automatic Document Feeder) | The tray on top of many printers that pulls a stack of pages through one at a time. Load pages face up. Shown as *ADF* in the Source list |
| **Batch** | Putting several scanned pages into one file. *Manual* shows the pages after each scan so you can add more, redo the last scan or save; *Auto (Collate…)* pairs fronts and backs from a 1-sided feeder. The feeder always scans the whole stack |
| **Color / Gray / Lineart** | Scan modes. *Gray* is shades of gray (fine for black-and-white photos); *Lineart* is pure black and white with the smallest files, good for text |
| **DPI** (dots per inch) | How much detail a scan captures. 200–300 dpi for documents, 600 for photos. Doubling the dpi makes files about four times bigger |
| **Duplex** | Both sides of each page. *Feeder, 2-sided* (the scanner's *ADF Duplex*) scans front and back in one pass |
| **eSCL / AirScan** | The standard, driver-free way modern network scanners talk to computers (Apple calls it AirScan). The hub uses it to scan and to check whether the feeder has paper |
| **Flatbed / Platen** | The glass under the scanner lid. One page at a time; best for photos, books and fragile pages |
| **Preview** | A quick low-resolution scan for checking the page and dragging the box to choose the scan area. It doesn't save a file |
| **SANE** | The Linux scanning system the scan page is built on. *sane-airscan* is its driver-free eSCL backend |
| **Scan area** | The rectangle that gets scanned (Top, Left, Width, Height in mm). Defaults to Letter, set by `SCAN_DEFAULT_PAPER` |
| **scanservjs** | The open-source web scanning app shown on the Scan page |
| **Source** | Where the paper is scanned from: glass or feeder. Each scanner reports its own list |

### Printing

| Term | What it means |
|---|---|
| **AirPrint / Mopria** | Apple's and Android's built-in driver-free printing. Devices see the hub's printers this way without installing anything |
| **CUPS** | The print server inside the hub. It holds the queues and drivers and sends jobs to the printers |
| **Device URI** | The address CUPS uses to reach a printer, e.g. `ipp://192.168.1.185/ipp/print` (network), `socket://…:9100` (raw network) or `usb://…` |
| **Driver** | Software that turns a document into the printer's own language. With `everywhere` (IPP Everywhere), no vendor driver is needed |
| **Driverless** | Printing or scanning with built-in, standard protocols (IPP Everywhere, AirPrint, eSCL) instead of vendor drivers |
| **IPP** (Internet Printing Protocol) | The standard network printing protocol. Clients add the hub's printers with `http://<server>:631/printers/<queue>` |
| **IPP Everywhere** (`everywhere`) | The driver-free flavour of IPP that most printers from the last ~10 years support (anything with AirPrint or Mopria). CUPS asks the printer what it can do and builds its settings from the answer, so nothing is installed. Needs an `ipp`/`ipps` address. See [Do you need a driver?](#do-you-need-a-driver-usually-not-the-everywhere-driver) |
| **Job** | One print request. It shows as waiting, printing, done, canceled or failed |
| **PPD** (PostScript Printer Description) | A small file describing a printer's options (trays, duplex, paper sizes). Many Linux drivers come as PPDs |
| **Queue** | A printer as CUPS knows it, with a name like `home_printer`. One physical printer can have several queues with different settings |
| **Toner / marker levels** | Supply levels the printer reports (shown as colored bars). *Low* is the printer's own warning threshold |
| **Vendor `.deb`** | A Linux driver package from the printer maker (Debian/Ubuntu format). Upload it on the Admin page. Some are *i386* (32-bit), which the hub handles |

### Network & setup

| Term | What it means |
|---|---|
| **Bonjour / mDNS / Avahi** | How devices announce themselves on a local network so others can find them automatically. Avahi is the Linux version |
| **DHCP reservation** | A router setting that always gives a device the same IP address. Use it for the printer and the hub so their addresses don't change |
| **Docker Desktop / WSL2** | Docker for Windows and Mac. Containers run inside a small Linux virtual machine, which is why USB and auto-discovery don't work there |
| **`.env`** | The settings file for the hub (passwords, ports, defaults). Edit it, then run `docker compose up -d` |
| **FTP / passive mode** | A simple file-transfer protocol printers use for "Scan to FTP". *Passive mode* keeps it working through Docker and firewalls, so leave it on |
| **Host networking / port mapping** | Two ways containers reach the network. Host networking shares the computer's network directly (Linux). Port mapping forwards chosen ports (Docker Desktop) |
| **Hub address** (`HUB_ADDRESS`) | This computer's IP on your network, e.g. `192.168.1.101`. Printers need it to send scans; "localhost" only means "this same computer" |
| **LAN** | Your local network: the devices on the same router or Wi-Fi |
| **SMB** | Windows file sharing (`\\server\share`). An alternative "Scan to Network" target on Linux hosts |
| **USB/IP (usbipd-win)** | A tool that passes a USB device from Windows into Docker Desktop's virtual machine |

## License

PrintScan Hub's own code is released under the [MIT License](LICENSE). The original is by Kyron Longwood
([kyrlon/printscan-hub](https://github.com/kyrlon/printscan-hub)); the additions in this project use the same license.

The projects it builds on keep their own licenses. Notably, scanservjs is GPL-2.0: if you publish
a built `printscan-scanner` image, its scanservjs part falls under that license.
