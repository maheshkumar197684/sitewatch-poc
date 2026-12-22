"""Logging helpers, including credential redaction for URLs."""

import logging
import re

# Any scheme://...@ token: everything between "://" and the LAST "@" before whitespace is
# credentials, whatever characters ("/", "#", "?", "@", ":") the password holds. Over-redacting
# a later "@" in the same token is accepted (fail-safe).
_URL_CREDENTIALS = re.compile(r"([a-z][a-z0-9+.-]*://)\S*@", re.IGNORECASE)


def redact_url(text: str) -> str:
    return _URL_CREDENTIALS.sub(r"\1***@", text)


class _RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact_url(super().format(record))


# HTTP client libraries log every request URL at INFO/DEBUG. A URL path can be a capability
# (the ntfy topic), so their request lines are never logged, whatever LOG_LEVEL is.
_QUIET_LOGGERS = ("httpx", "httpcore")


def setup_logging(level: str) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(_RedactingFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    for name in _QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
