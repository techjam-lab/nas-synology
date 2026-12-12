"""Command line: python -m photosync <command>."""

from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import sys
from datetime import datetime, timezone

from . import __version__, albums, config, daemon, fetcher, metadata, uploader
from .state import State

log = logging.getLogger("photosync")


def _setup_logging(cfg: config.Config, verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(level)
    for old in list(root.handlers):        # main() may run more than once in one process (tests)
        root.removeHandler(old)
        old.close()
    h = logging.StreamHandler(sys.stderr)
    h.setFormatter(fmt)
    root.addHandler(h)
    try:
        cfg.state_dir.mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(cfg.state_dir / "photosync.log", maxBytes=5_000_000, backupCount=3)
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except OSError:
        pass


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


def cmd_plan(cfg: config.Config, args) -> int:
    fresh = albums.build_plan(cfg.photos_dir, cfg.exclude_folders)
    added, gone = [], []
    if cfg.plan_file.exists() and not args.replace:
        old = {r.folder: r for r in albums.read_plan(cfg.plan_file)}
        for r in fresh:
            if r.folder in old:            # keep the person's edits
                r.album, r.action = old[r.folder].album, old[r.folder].action
            else:
                added.append(r.folder)
        gone = sorted(set(old) - {r.folder for r in fresh})
    albums.write_plan(fresh, cfg.plan_file)
    s = albums.summarise(fresh)
    s.update({"plan_file": str(cfg.plan_file), "new_folders": added, "folders_no_longer_found": gone})
    _print(s)
    if args.show:
        per_album: dict[str, int] = {}
        for r in fresh:
            if r.action == "upload":
                per_album[r.album or "(library, no album)"] = per_album.get(r.album or "(library, no album)", 0) + r.files
        for name in sorted(per_album, key=str.lower):
            print(f"{per_album[name]:6d}  {name}")
    return 0


def cmd_fix_dates(cfg: config.Config, args) -> int:
    report = cfg.state_dir / ("fix-dates-dry-run.csv" if args.dry_run else "fix-dates-report.csv")
    with daemon.job_lock(cfg):
        result = metadata.fix_dates(cfg.photos_dir, cfg.exclude_folders, cfg.timezone, args.dry_run, report,
                                    metadata.ExifTool(cfg.exiftool_binary))
        if not args.dry_run:
            st = State(cfg.db_file)
            try:
                st.set("fix_dates_done", datetime.now(timezone.utc).isoformat(timespec="seconds"))
            finally:
                st.close()
    result["report"] = str(report)
    _print(result)
    return 1 if result["failed"] else 0


def cmd_upload(cfg: config.Config, args) -> int:
    with daemon.job_lock(cfg):
        result = uploader.run_upload(cfg, dry_run=args.dry_run, max_files=args.max_files)
    _print(result)
    return 1 if result.get("failed") else 0


def cmd_fetch(cfg: config.Config, args) -> int:
    with daemon.job_lock(cfg):
        result = fetcher.run_fetch(cfg, dry_run=args.dry_run)
    _print(result)
    return 1 if result["failed"] else 0


def cmd_status(cfg: config.Config, args) -> int:
    out: dict = {"version": __version__}
    st = State(cfg.db_file)
    try:
        out["uploaded"] = st.uploaded_count()
        out["requests_used_today_pacific"] = st.requests_used()
        out["daily_request_budget"] = cfg.daily_request_budget
        out["fix_dates_done"] = st.get("fix_dates_done")
        out["exports"] = [{"name": n, "size_gb": round(s / 1e9, 2), "status": stt, "updated": u, "detail": d}
                          for n, s, stt, u, d in st.exports()]
        if cfg.plan_file.exists():
            rows = albums.read_plan(cfg.plan_file)
            out["pending_uploads"] = len(uploader.pending_items(cfg, rows, st))
        else:
            out["pending_uploads"] = None
    finally:
        st.close()
    out["nightly_jobs"] = {"run_at": cfg.run_at, "fetch": cfg.run_fetch_in_daemon, "upload": cfg.run_upload_in_daemon}
    last = cfg.state_dir / "last-run.json"
    if last.exists():
        out["last_run"] = json.loads(last.read_text(encoding="utf-8"))
    _print(out)
    return 0


def cmd_daemon(cfg: config.Config, args) -> int:
    return daemon.run_daemon(args.config, once=args.once)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="photosync", description=__doc__)
    p.add_argument("--config", help="settings file (default: $PHOTOSYNC_CONFIG or /config/photosync.toml)")
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("plan", help="write or update the album plan (reads the photo folder only)")
    s.add_argument("--replace", action="store_true", help="start the plan again, dropping your edits")
    s.add_argument("--show", action="store_true", help="also print every album with its photo count")
    s.set_defaults(func=cmd_plan)

    s = sub.add_parser("fix-dates", help="write Takeout dates into photos that have none")
    s.add_argument("--dry-run", action="store_true", help="only report what would change")
    s.set_defaults(func=cmd_fix_dates)

    s = sub.add_parser("upload", help="upload the next slice of photos within today's request budget")
    s.add_argument("--dry-run", action="store_true", help="only report what would be uploaded")
    s.add_argument("--max-files", type=int, help="upload at most this many files")
    s.set_defaults(func=cmd_upload)

    s = sub.add_parser("fetch", help="file new Takeout exports from Google Drive into the photo folder")
    s.add_argument("--dry-run", action="store_true", help="download and report only; write nothing, delete nothing")
    s.set_defaults(func=cmd_fetch)

    s = sub.add_parser("status", help="progress, request use and exports")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("daemon", help="run the nightly jobs (the container's default command)")
    s.add_argument("--once", action="store_true", help="run the jobs that are switched on now, then exit")
    s.set_defaults(func=cmd_daemon)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cfg = config.load(args.config)
    except (ValueError, OSError) as e:
        print(f"photosync: settings: {e}", file=sys.stderr)
        return 2
    _setup_logging(cfg, args.verbose)
    try:
        return args.func(cfg, args)
    except (daemon.Busy, uploader.UploadRefused) as e:
        print(f"photosync: {e}", file=sys.stderr)
        return 3
