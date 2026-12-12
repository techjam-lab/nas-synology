"""Run the nightly jobs: fetch new Takeout exports, then upload the next slice of photos.

The settings file is read again before every run, so turning a job on or off (or changing
the time) needs no restart. With both jobs off the container just waits, which keeps it
available for one-off commands in its terminal.
"""

from __future__ import annotations

import fcntl
import json
import logging
import signal
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import config as config_mod
from . import fetcher, uploader
from .config import Config

log = logging.getLogger(__name__)


class Busy(RuntimeError):
    pass


@contextmanager
def job_lock(cfg: Config):
    """One job at a time (the nightly run and a command typed in the terminal must not overlap)."""
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    with (cfg.state_dir / "photosync.lock").open("w") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Busy("another photosync job is running; try again later") from None
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def next_run(now: datetime, run_at: str, tz_name: str) -> datetime:
    """The next time the clock shows `run_at` in `tz_name`, strictly after `now`."""
    tz = ZoneInfo(tz_name)
    local = now.astimezone(tz)
    hh, mm = (int(x) for x in run_at.split(":"))
    candidate = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if candidate <= local:
        candidate = (local + timedelta(days=1)).replace(hour=hh, minute=mm, second=0, microsecond=0)
    # Rebuild from the wall-clock fields so a clock change (BST/GMT) between now and then is handled.
    return datetime(candidate.year, candidate.month, candidate.day, hh, mm, tzinfo=tz)


def run_cycle(cfg: Config) -> dict:
    result: dict = {"started": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    with job_lock(cfg):
        if cfg.run_fetch_in_daemon:
            try:
                result["fetch"] = fetcher.run_fetch(cfg)
            except Exception as e:
                log.exception("fetch failed")
                result["fetch"] = {"error": str(e)[:500]}
        if cfg.run_upload_in_daemon:
            try:
                result["upload"] = uploader.run_upload(cfg)
            except Exception as e:
                log.exception("upload failed")
                result["upload"] = {"error": str(e)[:500]}
    result["finished"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    (cfg.state_dir / "last-run.json").write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    return result


def run_daemon(config_path: str | None, once: bool = False) -> int:
    stop = threading.Event()

    def _stop(signum, _frame):
        log.info("signal %s: stopping", signum)
        stop.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    if once:
        cfg = config_mod.load(config_path)
        log.info("run now: %s", json.dumps(run_cycle(cfg), default=str))
        return 0

    while not stop.is_set():
        cfg = config_mod.load(config_path)
        when = next_run(datetime.now(timezone.utc), cfg.run_at, cfg.timezone)
        jobs = [n for n, on in (("fetch", cfg.run_fetch_in_daemon), ("upload", cfg.run_upload_in_daemon)) if on]
        log.info("next run %s (jobs on: %s)", when.isoformat(), ", ".join(jobs) or "none")
        while not stop.is_set():
            left = (when - datetime.now(timezone.utc)).total_seconds()
            if left <= 0:
                break
            stop.wait(min(left, 300))
        if stop.is_set():
            break
        cfg = config_mod.load(config_path)  # pick up changes made since the wait began
        if not (cfg.run_fetch_in_daemon or cfg.run_upload_in_daemon):
            continue
        try:
            log.info("run finished: %s", json.dumps(run_cycle(cfg), default=str))
        except Busy as e:
            log.warning("%s", e)
    return 0
