"""Pick up scheduled Google Takeout exports of Google Photos from Google Drive and file the
photos into album folders in the NAS photo folder.

For each export (one or more `takeout-<time>-NNN.zip` parts in Drive's Takeout folder):
  1. wait until its newest part is a few hours old (Google may still be writing parts);
  2. download all parts to the work folder and unpack the Google Photos part safely;
  3. write Takeout dates into photos that lack them (see metadata.py);
  4. file each photo:
       album folder        -> the album's NAS folder (from the album plan, else "<Event> <Year>"
                              -> "<Year>/<Event>", else a top-level folder with the album name)
       "Photos from <Year>" -> "<Year>/" (unless the same photo was filed from an album)
       already on the NAS (same name and size, anywhere) -> skipped
       same name, different photo -> kept as "name (2).jpg" (or skipped, by setting);
  5. only when all of that worked: delete the parts from Drive for good and mark the export done.

Nothing on the NAS is ever deleted or overwritten. A dry run does steps 1-4 without writing
to the NAS or deleting anything, and writes a report of what it would do.
"""

from __future__ import annotations

import csv
import json
import logging
import os
import re
import shutil
import tarfile
import unicodedata
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from . import albums, media, metadata
from .config import Config
from .rclone import Rclone, RcloneError
from .state import State

log = logging.getLogger(__name__)

PART_RE = re.compile(r"^(?P<group>takeout-\d{8}T\d{6}Z(?:-\d+)??)-(?P<part>\d{3})\.(?P<ext>zip|tgz)$")
PARTIAL_PREFIX = ".photosync-partial-"


@dataclass
class Part:
    name: str
    size: int
    modified: datetime


@dataclass
class Export:
    name: str
    parts: list[Part] = field(default_factory=list)

    @property
    def size(self) -> int:
        return sum(p.size for p in self.parts)

    @property
    def newest(self) -> datetime:
        return max(p.modified for p in self.parts)


@dataclass
class Filing:
    source: Path          # unpacked file
    album: str            # Takeout folder it came from
    dest: str             # path relative to the NAS photo root ("" when skipped)
    action: str           # new | renamed | duplicate | conflict-skipped | in-album


def _parse_time(text: str) -> datetime:
    t = text.replace("Z", "+00:00")
    # rclone prints nanoseconds; Python takes at most microseconds.
    t = re.sub(r"(\.\d{6})\d+", r"\1", t)
    dt = datetime.fromisoformat(t)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def group_exports(listing: list[dict]) -> list[Export]:
    groups: dict[str, Export] = {}
    for entry in listing:
        if entry.get("IsDir"):
            continue
        m = PART_RE.match(entry.get("Name", ""))
        if not m:
            continue
        g = groups.setdefault(m["group"], Export(m["group"]))
        g.parts.append(Part(entry["Name"], int(entry.get("Size", 0)), _parse_time(entry["ModTime"])))
    for g in groups.values():
        g.parts.sort(key=lambda p: p.name)
    return [groups[k] for k in sorted(groups)]


def _key(name: str, size: int) -> tuple[str, int]:
    return unicodedata.normalize("NFC", name).lower(), size


def _dup_free(name: str) -> str:
    """'IMG_1(1).jpg' -> 'IMG_1.jpg' (Takeout's copy numbering)."""
    stem, ext = os.path.splitext(name)
    return re.sub(r"\(\d+\)$", "", stem) + ext


def nas_index(root: Path) -> set[tuple[str, int]]:
    """(name, size) of every photo and video already under the NAS photo root."""
    keys: set[tuple[str, int]] = set()
    for d in media.walk_dirs(root):
        for f in media.media_in(d):
            size = f.stat().st_size
            keys.add(_key(f.name, size))
    return keys


# ---------------------------------------------------------------- unpacking

def _safe_member(name: str, photo_folders: set[str]) -> PurePosixPath | None:
    """Path inside the Google Photos folder of the export, or None to leave the member out."""
    p = PurePosixPath(name)
    if p.is_absolute() or ".." in p.parts:
        return None
    parts = p.parts
    if len(parts) < 3 or parts[0] != "Takeout" or parts[1] not in photo_folders:
        return None
    return PurePosixPath(*parts[2:])


def unpack(parts: list[Path], out: Path, photo_folders: list[str]) -> int:
    """Unpack the Google Photos folder of every part into `out`. Returns the number of files."""
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    names = set(photo_folders)
    count = 0
    for part in parts:
        if part.suffix == ".zip":
            with zipfile.ZipFile(part) as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    rel = _safe_member(info.filename, names)
                    if rel is None:
                        continue
                    dest = out.joinpath(*rel.parts)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info) as src, dest.open("wb") as dst:
                        shutil.copyfileobj(src, dst, 1024 * 1024)
                    count += 1
        else:
            with tarfile.open(part, "r:gz") as tf:
                for member in tf:
                    if not member.isfile():
                        continue
                    rel = _safe_member(member.name, names)
                    if rel is None:
                        continue
                    dest = out.joinpath(*rel.parts)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    src = tf.extractfile(member)
                    if src is None:
                        continue
                    with src, dest.open("wb") as dst:
                        shutil.copyfileobj(src, dst, 1024 * 1024)
                    count += 1
    return count


# ---------------------------------------------------------------- filing

def plan_filing(unpacked: Path, photos_dir: Path, known: set[tuple[str, int]], album_map: dict[str, str],
                skip_albums: list[str], on_conflict: str) -> list[Filing]:
    """Decide where every unpacked photo goes. Writes nothing."""
    skip = {s.lower() for s in skip_albums}
    album_dirs, year_dirs = [], []
    for d in sorted(p for p in unpacked.iterdir() if p.is_dir()):
        if d.name.lower() in skip:
            continue
        m = albums.TAKEOUT_YEAR_RE.match(d.name)
        (year_dirs if m else album_dirs).append((d, m[1] if m else None))

    filings: list[Filing] = []
    taken: set[str] = set()               # destination paths already chosen in this run (lower case)
    in_albums: set[tuple[str, int]] = set()

    def files_of(d: Path) -> list[Path]:
        return sorted(f for f in d.rglob("*") if f.is_file() and media.is_media(f.name))

    def place(f: Path, album: str, folder: str) -> None:
        size = f.stat().st_size
        k = _key(f.name, size)
        k2 = _key(_dup_free(f.name), size)
        if k in known or k2 in known:
            filings.append(Filing(f, album, "", "duplicate"))
            return
        name = f.name
        rel = f"{folder}/{name}" if folder else name
        n = 2
        while (photos_dir / rel).exists() or rel.lower() in taken:
            if on_conflict == "skip":
                filings.append(Filing(f, album, "", "conflict-skipped"))
                return
            stem, ext = os.path.splitext(f.name)
            name = f"{stem} ({n}){ext}"
            rel = f"{folder}/{name}" if folder else name
            n += 1
        taken.add(rel.lower())
        known.add(k)
        filings.append(Filing(f, album, rel, "new" if name == f.name else "renamed"))

    for d, _ in album_dirs:
        folder = albums.folder_for_album(d.name, album_map)
        for f in files_of(d):
            in_albums.add(_key(f.name, f.stat().st_size))
            place(f, d.name, folder)
    for d, year in year_dirs:
        for f in files_of(d):
            if _key(f.name, f.stat().st_size) in in_albums:
                filings.append(Filing(f, d.name, "", "in-album"))
                continue
            place(f, d.name, year)
    return filings


def apply_filing(filings: list[Filing], photos_dir: Path) -> int:
    """Copy the new photos into place. Never overwrites."""
    copied = 0
    for fl in filings:
        if not fl.dest:
            continue
        dest = photos_dir / fl.dest
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            raise FileExistsError(f"appeared while filing, not overwritten: {dest}")
        tmp = dest.with_name(PARTIAL_PREFIX + dest.name)
        shutil.copy2(fl.source, tmp)
        os.replace(tmp, dest)
        copied += 1
    return copied


def write_report(filings: list[Filing], unpacked: Path, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["takeout_file", "takeout_album", "nas_path", "action"])
        for fl in filings:
            w.writerow([fl.source.relative_to(unpacked).as_posix(), fl.album, fl.dest, fl.action])


def _counts(filings: list[Filing]) -> dict[str, int]:
    c: dict[str, int] = {}
    for fl in filings:
        c[fl.action] = c.get(fl.action, 0) + 1
    return c


# ---------------------------------------------------------------- the job

def run_fetch(cfg: Config, dry_run: bool = False, rclone: Rclone | None = None,
              exiftool: metadata.ExifTool | None = None, now: datetime | None = None) -> dict:
    rc = rclone or Rclone(cfg.rclone_config, cfg.rclone_binary)
    et = exiftool or metadata.ExifTool(cfg.exiftool_binary)
    now = now or datetime.now(timezone.utc)
    remote_dir = f"{cfg.drive_remote}{cfg.takeout_folder}"
    try:
        listing = rc.lsjson(remote_dir)
    except RcloneError as e:
        if "directory not found" in str(e).lower():
            listing = []
        else:
            raise
    exports = group_exports(listing)
    st = State(cfg.db_file)
    summary: dict = {"exports_seen": len(exports), "processed": [], "waiting": [], "already_done": [],
                     "failed": []}
    try:
        for ex in exports:
            status = st.export_status(ex.name)
            if status == "done":
                summary["already_done"].append(ex.name)
                continue
            age_h = (now - ex.newest).total_seconds() / 3600
            if age_h < cfg.export_min_age_hours:
                summary["waiting"].append(ex.name)
                continue
            try:
                result = _process(cfg, ex, rc, et, st, dry_run, remote_dir)
                summary["processed"].append(result)
            except Exception as e:  # keep going with the next export; the work folder is kept
                log.exception("export %s failed", ex.name)
                st.set_export(ex.name, ex.size, "failed", str(e)[:2000])
                summary["failed"].append({"export": ex.name, "error": str(e)[:500]})
    finally:
        st.close()
    return summary


def _process(cfg: Config, ex: Export, rc: Rclone, et: metadata.ExifTool, st: State, dry_run: bool,
             remote_dir: str) -> dict:
    work = cfg.work_dir / "fetch" / ex.name
    parts_dir = work / "parts"
    unpacked = work / "unpacked"
    parts_dir.mkdir(parents=True, exist_ok=True)

    need = ex.size * 2.2 - sum(f.stat().st_size for f in parts_dir.iterdir() if f.is_file())
    free = shutil.disk_usage(work).free
    if free < need:
        raise OSError(f"not enough free space in {cfg.work_dir}: need {need / 1e9:.1f} GB, have {free / 1e9:.1f} GB")

    local_parts = []
    for p in ex.parts:
        local = parts_dir / p.name
        if not (local.exists() and local.stat().st_size == p.size):
            log.info("downloading %s (%.1f GB)", p.name, p.size / 1e9)
            rc.copy_file(f"{remote_dir}/{p.name}", parts_dir)
        if not local.exists() or local.stat().st_size != p.size:
            raise OSError(f"download of {p.name} is incomplete")
        local_parts.append(local)

    n_files = unpack(local_parts, unpacked, cfg.takeout_photo_folder_names)
    if n_files == 0:
        raise ValueError("no Google Photos folder found in the export (check takeout_photo_folder_names)")
    # Decide first, on the files exactly as Google sent them: the duplicate check compares sizes.
    album_map = albums.album_folder_map(albums.read_plan(cfg.plan_file)) if cfg.plan_file.exists() else {}
    known = nas_index(cfg.photos_dir)
    filings = plan_filing(unpacked, cfg.photos_dir, known, album_map, cfg.takeout_skip_albums, cfg.on_name_conflict)
    # Then write the Takeout dates into the work copies (never into the NAS folder here).
    dates = metadata.fix_dates(unpacked, [], cfg.timezone, dry_run=False, report=work / "fix-dates.csv",
                               exiftool=et, propagate_copies=False)
    report = cfg.state_dir / "fetch-reports" / f"{ex.name}{'-dry-run' if dry_run else ''}.csv"
    write_report(filings, unpacked, report)
    counts = _counts(filings)
    result = {"export": ex.name, "parts": len(ex.parts), "size_gb": round(ex.size / 1e9, 2),
              "files_unpacked": n_files, "dates_written": dates["written"], "report": str(report),
              **counts, "dry_run": dry_run}

    if dry_run:
        st.set_export(ex.name, ex.size, "dry-run", json.dumps(counts))
        return result

    result["copied"] = apply_filing(filings, cfg.photos_dir)
    if cfg.delete_remote_after_fetch:
        for p in ex.parts:
            rc.delete_file(f"{remote_dir}/{p.name}")
    st.set_export(ex.name, ex.size, "done", json.dumps(counts))
    shutil.rmtree(work, ignore_errors=True)
    return result
