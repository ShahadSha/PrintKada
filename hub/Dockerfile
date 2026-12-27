# PrintScan Hub - CUPS print server + web "upload & print" portal + driver manager
FROM debian:bookworm-slim

# Set to false to skip LibreOffice (~400 MB). Without it the portal can still
# print PDFs, images and plain text; Office documents will be rejected.
ARG INSTALL_OFFICE=true

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    DRIVERS_DIR=/drivers

# Stop package postinst scripts from trying to start/restart services.
RUN printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d && chmod +x /usr/sbin/policy-rc.d

RUN apt-get update && apt-get install -y --no-install-recommends \
        cups cups-bsd cups-client cups-filters cups-ipp-utils \
        avahi-daemon dbus libnss-mdns \
        # broad driver coverage out of the box
        # printer-driver-all only recommends the real drivers, and
        # --no-install-recommends skips those, so name the common ones here
        printer-driver-gutenprint printer-driver-escpr printer-driver-brlaser \
        printer-driver-splix printer-driver-ptouch printer-driver-foo2zjs \
        printer-driver-all printer-driver-cups-pdf \
        hplip foomatic-db-compressed-ppds openprinting-ppds \
        ghostscript poppler-utils \
        # portal
        python3 python3-flask python3-cups python3-requests gunicorn \
        # scan viewer: rotate PDF pages without re-encoding, render/rotate images
        qpdf python3-pil \
        # Print page: puts pages on sheets
        python3-pikepdf \
        # needed by many vendor installers
        ca-certificates curl wget file procps psmisc lsb-base \
    && if [ "$INSTALL_OFFICE" = "true" ]; then \
         apt-get install -y --no-install-recommends \
           libreoffice-writer-nogui libreoffice-calc-nogui libreoffice-impress-nogui \
           fonts-dejavu fonts-liberation2 ; \
       fi \
    && rm -rf /var/lib/apt/lists/*

# Reads the text in phone scans, so it can be searched and copied. OCR_LANGUAGES: Tesseract's codes, or "none".
ARG OCR_LANGUAGES=""
RUN langs="${OCR_LANGUAGES:-eng ara chi_sim deu fra hin ita jpn nld pol por rus spa tur}"; \
    if [ "$langs" != "none" ]; then \
      apt-get update && apt-get install -y --no-install-recommends tesseract-ocr \
        $(for l in $langs; do printf 'tesseract-ocr-%s ' "$l" | tr _ -; done) \
      && rm -rf /var/lib/apt/lists/* ; \
    fi

# Our default CUPS config; seeded into the /etc/cups volume on first start.
COPY hub/cupsd.conf /etc/cups/cupsd.conf
RUN sed -i 's/^#\?\s*SystemGroup.*/SystemGroup lpadmin root/' /etc/cups/cups-files.conf \
    && cp -a /etc/cups /opt/cups-defaults

# PDF.js draws the preview on the Print page, in the browser. Served by the hub itself, so it works without internet.
ARG PDFJS_VERSION=6.5.438
ARG PDFJS_SHA256=7461aefcd27c4ef0dd76f9ca5760f09466eb6b3f934432670c12132e7b3d6faa
RUN curl -fsSL "https://registry.npmjs.org/pdfjs-dist/-/pdfjs-dist-${PDFJS_VERSION}.tgz" -o /tmp/pdfjs.tgz \
    && echo "${PDFJS_SHA256}  /tmp/pdfjs.tgz" | sha256sum -c - \
    && mkdir -p /tmp/pdfjs /opt/portal/static/pdfjs/build \
    && tar -xzf /tmp/pdfjs.tgz -C /tmp/pdfjs --strip-components=1 \
    && cp /tmp/pdfjs/legacy/build/pdf.min.mjs /tmp/pdfjs/legacy/build/pdf.worker.min.mjs /opt/portal/static/pdfjs/build/ \
    && cp -r /tmp/pdfjs/cmaps /tmp/pdfjs/standard_fonts /tmp/pdfjs/wasm /tmp/pdfjs/iccs /tmp/pdfjs/LICENSE /opt/portal/static/pdfjs/ \
    && chmod -R a+rX /opt/portal/static/pdfjs && rm -rf /tmp/pdfjs /tmp/pdfjs.tgz

COPY shared/hub-driver /usr/local/bin/hub-driver
COPY hub/entrypoint.sh /entrypoint.sh
COPY hub/portal /opt/portal
RUN sed -i 's/\r$//' /usr/local/bin/hub-driver /entrypoint.sh \
    && chmod +x /usr/local/bin/hub-driver /entrypoint.sh

VOLUME ["/etc/cups", "/drivers"]
EXPOSE 631 80

HEALTHCHECK --interval=60s --timeout=5s --start-period=60s \
  CMD lpstat -r | grep -q "is running" && curl -fs "http://127.0.0.1:${PORTAL_PORT:-80}/healthz" >/dev/null || exit 1

ENTRYPOINT ["/entrypoint.sh"]
