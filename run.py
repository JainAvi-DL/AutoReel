"""ReelForge entry point.

    python run.py              # start the dashboard on http://127.0.0.1:8765
    python run.py --once       # run one pipeline pass in the terminal (no dashboard)
"""
import argparse
import logging
import sys
import time
import webbrowser

# Logs contain ✓ ✗ → · and Hindi text. A console window handles them, but redirected output
# (start.bat > log.txt) would use the old Windows code page and raise encoding errors.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")


class _QuietDisconnects(logging.Filter):
    """Windows logs a traceback whenever a browser tab closes a live-update stream; it is harmless."""

    def filter(self, r):
        return not (r.exc_info and isinstance(r.exc_info[1], ConnectionResetError))


logging.getLogger("asyncio").addFilter(_QuietDisconnects())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="run one pipeline pass and exit")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()

    from reelforge import db, orchestrator

    db.init()
    if a.once:
        rid = orchestrator.start_run("cli")
        time.sleep(1)
        while orchestrator.is_running():
            time.sleep(2)
        run = db.q1("SELECT * FROM runs WHERE id=?", (rid,))
        print(f"\nRun {rid}: {run['status']} {run['error'] or ''}")
        reel = db.q1("SELECT video_path FROM reels WHERE run_id=?", (rid,))
        if reel:
            print("Video:", reel["video_path"])
        sys.exit(0 if run["status"] in ("published", "awaiting_approval") else 1)

    import uvicorn

    if not a.no_browser:
        webbrowser.open(f"http://127.0.0.1:{a.port}")
    uvicorn.run("reelforge.server:app", host="127.0.0.1", port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
