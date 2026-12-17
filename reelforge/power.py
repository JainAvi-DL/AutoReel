"""Keep the computer awake while a run is in progress.

Windows puts an idle laptop into sleep or Modern Standby, and a sleeping laptop pauses
the render. Run 14 slept for 72 minutes in the middle of a 4-minute render.
``SetThreadExecutionState`` asks Windows not to sleep or turn off the display because of
inactivity. It does not stop sleep when the lid is closed or the power button is pressed,
and other operating systems are left alone.
"""
from __future__ import annotations

import contextlib
import logging
import sys

log = logging.getLogger(__name__)

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002


def _set_state(flags: int) -> bool:
    import ctypes

    return ctypes.windll.kernel32.SetThreadExecutionState(flags) != 0


@contextlib.contextmanager
def keep_awake(enabled: bool = True, display: bool = True):
    """Block idle sleep for the current thread until the ``with`` block ends.

    ``display`` also keeps the screen on, which is what stops Modern Standby laptops
    from entering standby when idle. Yields True when the request was accepted.
    """
    if not enabled or sys.platform != "win32":
        yield False
        return
    flags = ES_CONTINUOUS | ES_SYSTEM_REQUIRED | (ES_DISPLAY_REQUIRED if display else 0)
    try:
        accepted = _set_state(flags)
    except Exception as e:  # never let power management break a run
        log.warning("Could not ask Windows to stay awake: %s", e)
        accepted = False
    try:
        yield accepted
    finally:
        if accepted:
            try:
                _set_state(ES_CONTINUOUS)  # back to normal sleep rules
            except Exception:
                pass
