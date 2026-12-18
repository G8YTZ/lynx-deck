"""Send the Deck's log to a syslog server (UDP, RFC 3164), 18 Dec 2026.

Off unless a server is set (Settings, syslogServer): nothing kept on the SD
card, nothing to install. A station's Deck and Tx can then be read side by
side on one server (a Synology's Log Center, rsyslog, ...).
"""
from __future__ import annotations

import logging
import logging.handlers
import re
import socket

log = logging.getLogger(__name__)
_handler: logging.Handler | None = None


def parse(server: str):
    """(host, port) from "host" or "host:port"; None for empty."""
    v = (server or "").strip()
    if not v:
        return None
    m = re.fullmatch(r"\[?([A-Za-z0-9.\-:]+?)\]?(?::(\d{1,5}))?", v)
    if not m or (m.group(2) and not 0 < int(m.group(2)) < 65536):
        raise ValueError("syslogServer is an address or name, with :port if not 514 (or empty)")
    return m.group(1), int(m.group(2) or 514)


def _rfc3164_time(record, datefmt=None):
    import time
    t = time.localtime(record.created)
    return time.strftime("%b ", t) + f"{t.tm_mday:2d}" + time.strftime(" %H:%M:%S", t)


def _worth_sending(r):
    """Not to the server: successful web requests, and the library's
    clip-by-clip listing at each start (its count still goes)."""
    if r.name.startswith("uvicorn.access") and r.levelno < logging.WARNING:
        return False
    if r.name.endswith(".library") and r.levelno < logging.WARNING and str(r.msg).startswith("  "):
        return False
    return True


def apply(server: str):
    """Start, change or stop sending. Never raises for a server that cannot
    be reached: UDP, and the handler drops what it cannot send."""
    global _handler
    root = logging.getLogger()
    if _handler is not None:
        root.removeHandler(_handler)
        _handler.close()
        _handler = None
    try:
        hp = parse(server)
    except ValueError as exc:
        log.warning("Syslog: %s", exc)
        return
    if not hp:
        return
    # A name is looked up once, here, never per line: a slow or broken DNS
    # can never hold up the Deck's logging (fire and forget, UDP).
    try:
        hp = socket.getaddrinfo(hp[0], hp[1], type=socket.SOCK_DGRAM)[0][4][:2]
    except OSError as exc:
        log.warning("Syslog: cannot find %s (%s): not sending", server.strip(), exc)
        return
    h = logging.handlers.SysLogHandler(address=hp, facility=logging.handlers.SysLogHandler.LOG_USER,
                                       socktype=socket.SOCK_DGRAM)
    h.append_nul = False
    # RFC 3164 header (time, host, tag) as the Tx sends, so a log server
    # shows the Deck by name, not just its address (18 Dec 2026)
    h.setFormatter(logging.Formatter(
        f"%(asctime)s {socket.gethostname()} lynx-deck: %(levelname)s %(name)s: %(message)s",
        datefmt="%b %d %H:%M:%S"))
    h.formatter.formatTime = _rfc3164_time
    h.addFilter(_worth_sending)
    h.handleError = lambda record: None      # a lost packet is never an error here
    root.addHandler(h)
    _handler = h
    log.info("Syslog: logging to %s from %s", server.strip(), socket.gethostname())
