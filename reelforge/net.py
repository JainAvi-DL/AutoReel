"""Network helper: skip IPv6 when the network drops it.

Python connects to a host's addresses one after another, IPv6 first, and waits for each one
to time out (about 21 s on Windows). Phone hotspots often hand out IPv6 addresses but drop the
packets: Gemini's API has 8 IPv6 addresses, so every AI call waited about 170 s before trying
IPv4 (runs 25 and 26 lost ~14 minutes to this: topic choice, first draft, director, caption).
Browsers do not have this problem (they try both at once), so only Python requests are slow.

``install()`` replaces ``socket.getaddrinfo`` with a version that probes IPv6 once (a 2 s
connection to a public IPv6 address, repeated every ``RECHECK_SECONDS``) and, if IPv6 does not
work, returns only the IPv4 addresses. When IPv6 works nothing changes.
"""
from __future__ import annotations

import logging
import socket
import threading
import time

log = logging.getLogger("reelforge")

PROBE_ADDRESSES = [("2001:4860:4860::8888", 443), ("2606:4700:4700::1111", 443)]  # Google, Cloudflare DNS
PROBE_SECONDS = 2.0
RECHECK_SECONDS = 300
_original = socket.getaddrinfo
_state = {"ipv6": None, "checked": 0.0, "installed": False}
_lock = threading.Lock()


def _probe() -> bool:
    """True if an IPv6 TCP connection opens within PROBE_SECONDS."""
    for addr in PROBE_ADDRESSES:
        try:
            s = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        except OSError:
            return False  # no IPv6 stack at all
        s.settimeout(PROBE_SECONDS)
        try:
            s.connect(addr)
            return True
        except OSError:
            continue
        finally:
            s.close()
    return False


def ipv6_works(force: bool = False) -> bool:
    """Cached result of the IPv6 probe (re-checked every RECHECK_SECONDS: the network may change)."""
    with _lock:
        if force or _state["ipv6"] is None or time.time() - _state["checked"] > RECHECK_SECONDS:
            ok = _probe()
            if ok != _state["ipv6"]:
                log.info("Network: IPv6 %s", "works" if ok else "does not work here; using IPv4 only")
            _state.update(ipv6=ok, checked=time.time())
        return bool(_state["ipv6"])


def _getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    infos = _original(host, port, family, type, proto, flags)
    if family not in (0, socket.AF_UNSPEC) or not any(i[0] == socket.AF_INET6 for i in infos):
        return infos
    v4 = [i for i in infos if i[0] == socket.AF_INET]
    if not v4 or ipv6_works():
        return infos
    return v4


def install() -> bool:
    """Use the IPv6-aware lookup in this process. Returns whether IPv6 works right now."""
    if not _state["installed"]:
        socket.getaddrinfo = _getaddrinfo
        _state["installed"] = True
    return ipv6_works(force=True)


def uninstall() -> None:
    socket.getaddrinfo = _original
    _state["installed"] = False
