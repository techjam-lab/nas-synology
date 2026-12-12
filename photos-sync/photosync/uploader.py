"""Upload the NAS photo library into Google Photos albums, a daily slice at a time.

Google allows 10,000 Photos API requests per project per day (uploads included).
Each run uploads only as many photos as fit in the remaining budget, records what
went up, and the next run carries on. Run it daily until `status` shows 0 pending.
"""

from __future__ import annotations

import logging
import math
import shutil
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from . import albums, media
from .config import Config
from .rclone import Rclone, copied_objects
from .state import State

log = logging.getLogger(__name__)

OVERHEAD = 10              # album listing and other small requests per run


@dataclass
class Item:
    path: Path     # real file
    rel: str       # path relative to the photo root (state key)
    size: int
    album: str     # "" = library only


def pending_items(cfg: Config, rows: list[albums.PlanRow], st: State) -> list[Item]:
    items: list[Item] = []
    for r in rows:
        if r.action != "upload":
            continue
        if not r.album and not cfg.upload_library_photos:
            continue
        d = cfg.photos_dir / r.folder if r.folder else cfg.photos_dir
        for f in media.media_in(d):
            size = f.stat().st_size
            if not media.size_limit_ok(f, size, cfg.max_photo_mb, cfg.max_video_mb):
                log.warning("too big for Google Photos, skipped: %s", f)
                continue
            rel = f.relative_to(cfg.photos_dir).as_posix()
            if not st.is_uploaded(rel, size, r.album):
                items.append(Item(f, rel, size, r.album))
    return items


def estimate_requests(by_album: dict[str, int], batch: int) -> int:
    """Upload requests + batch-create requests + album creation + small overhead.

    rclone's Google Photos backend (batch mode "sync") creates media items in batches of
    --transfers files, so each batch costs one more request.
    """
    total = OVERHEAD
    for album, n in by_album.items():
        total += n + math.ceil(n / max(1, batch)) + (1 if album else 0)
    return total


def choose(items: list[Item], budget: int, max_files: int | None, batch: int) -> list[Item]:
    """Take items in order while the estimated request count stays within budget."""
    chosen: list[Item] = []
    counts: dict[str, int] = defaultdict(int)
    for it in items:
        if max_files is not None and len(chosen) >= max_files:
            break
        counts[it.album] += 1
        if estimate_requests(counts, batch) > budget:
            counts[it.album] -= 1
            break
        chosen.append(it)
    return chosen


def _stage(items: list[Item], stage: Path) -> tuple[dict[str, list[str]], dict[str, Item]]:
    """Make a tree of symlinks: <stage>/albums/<album>/<file> and <stage>/library/<file>.

    Returns the --files-from lines per target ("albums" or "library") and a map
    from staged path back to the item.
    """
    if stage.exists():
        shutil.rmtree(stage)
    lines: dict[str, list[str]] = {"albums": [], "library": []}
    back: dict[str, Item] = {}
    used: set[str] = set()
    for it in items:
        target = "albums" if it.album else "library"
        sub = it.album if it.album else ""
        name = it.path.name
        rel = f"{sub}/{name}" if sub else name
        n = 2
        while f"{target}/{rel}" in used:   # same file name from two folders of one album
            stem, ext = Path(name).stem, Path(name).suffix
            rel = f"{sub}/{stem} ({n}){ext}" if sub else f"{stem} ({n}){ext}"
            n += 1
        used.add(f"{target}/{rel}")
        link = stage / target / rel
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(it.path)
        lines[target].append(rel)
        back[f"{target}/{rel}"] = it
    return lines, back


class UploadRefused(RuntimeError):
    pass


def run_upload(cfg: Config, dry_run: bool = False, max_files: int | None = None,
               rclone: Rclone | None = None) -> dict:
    if not cfg.plan_file.exists():
        raise UploadRefused(f"no album plan yet ({cfg.plan_file}); run `plan` first")
    rows = albums.read_plan(cfg.plan_file)
    st = State(cfg.db_file)
    try:
        if not dry_run and cfg.require_fix_dates and not st.get("fix_dates_done"):
            raise UploadRefused("fix-dates has not run yet (or set require_fix_dates = false)")
        batch = cfg.rclone_transfers
        items = pending_items(cfg, rows, st)
        used = st.requests_used()
        budget = max(0, cfg.daily_request_budget - used)
        chosen = choose(items, budget, max_files, batch)
        by_album: dict[str, int] = defaultdict(int)
        for it in chosen:
            by_album[it.album] += 1
        result = {
            "pending": len(items),
            "budget_left_today": budget,
            "chosen": len(chosen),
            "albums_in_run": sum(1 for a in by_album if a),
            "estimated_requests": estimate_requests(by_album, batch) if chosen else 0,
            "uploaded": 0,
            "failed": 0,
        }
        if dry_run or not chosen:
            if not chosen and items:
                log.info("daily request budget used up (%d used today); carry on tomorrow", used)
            return result

        rc = rclone or Rclone(cfg.rclone_config, cfg.rclone_binary)
        stage = cfg.work_dir / "upload-stage"
        lines, back = _stage(chosen, stage)
        done: list[tuple[str, int, str]] = []
        attempted = 0
        try:
            for target, dest in (("albums", f"{cfg.photos_remote}album"), ("library", f"{cfg.photos_remote}upload")):
                if not lines[target]:
                    continue
                files_from = stage / f"{target}.txt"
                files_from.write_text("\n".join(lines[target]) + "\n", encoding="utf-8")
                log_file = stage / f"{target}.log"
                extra = ["--transfers", str(batch), "--retries", "2", "--low-level-retries", "5"]
                code = rc.copy_logged(stage / target, dest, files_from, log_file, extra)
                ok = copied_objects(log_file)
                part = {k: v for k, v in back.items() if k.startswith(f"{target}/")}
                attempted += estimate_requests(_count(part.values()), batch)
                for key, it in part.items():
                    if key.split("/", 1)[1] in ok:
                        done.append((it.rel, it.size, it.album))
                if code != 0:
                    log.warning("rclone reported errors for %s (exit %d); see %s", target, code, log_file)
        finally:
            st.add_requests(attempted)
            st.mark_uploaded(done)
        result["uploaded"] = len(done)
        result["failed"] = len(chosen) - len(done)
        result["pending"] = len(items) - len(done)
        return result
    finally:
        st.close()


def _count(items) -> dict[str, int]:
    c: dict[str, int] = defaultdict(int)
    for it in items:
        c[it.album] += 1
    return c
