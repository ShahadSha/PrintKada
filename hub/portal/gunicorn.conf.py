"""Read by gunicorn when it starts in this folder."""
from gunicorn.glogging import Logger

# Asked again and again by the health check and by open pages. Only worth a line in the log when it goes wrong.
ROUTINE = {"/healthz", "/live", "/scan/status", "/print/turns", "/print/sent", "/admin/printers/live"}


class QuietLogger(Logger):
    def access(self, resp, req, environ, request_time):
        if not (req.method == "GET" and req.path in ROUTINE and resp.status_code < 400):
            super().access(resp, req, environ, request_time)


logger_class = QuietLogger
