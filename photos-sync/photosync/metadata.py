"""Dates (and places) from Google Takeout `.json` sidecar files, written into photos with exiftool.

Google Takeout puts the date a photo was taken in a sidecar file next to it, and often
leaves the photo itself without a date. Google Photos sorts an uploaded photo by the
date inside the file, so photos without one would land on the upload day.

This module:
  * matches each sidecar to its photo (Takeout's naming is messy: truncated names,
    "(1)" copies, "-edited" versions, old and new sidecar names);
  * reads which photos already have a date (exiftool);
  * writes the Takeout date only where a photo has none, and GPS only where it has none;
  * distrusts a Takeout date whose year differs from the year folder the photo is filed in
    (for a photo without a camera date, Google records when the file was copied or uploaded)
    and uses the album's date instead: the median camera date of the other photos in the
    same folder, or a parent folder up to the year folder, keeping the photos' order.
Existing tags are never overwritten.
"""

from __future__ import annotations

import csv
import json
import logging
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable
from zoneinfo import ZoneInfo

from . import media

log = logging.getLogger(__name__)

SUPPLEMENTAL = "supplemental-metadata"
_DUP_RE = re.compile(r"^(?P<base>.*?)(?P<dup>\(\d+\))$")
_EMPTY_DATES = {"", "0000:00:00 00:00:00", "0000:00:00"}
# Takeout cuts long media file names; the cut stem is at least this long.
_MIN_PREFIX = 20

# Files exiftool can write a date into, and how.
_EXIF_WRITABLE = {
    ".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".tif", ".tiff", ".avif",
    ".dng", ".cr2", ".cr3", ".nef", ".arw", ".orf", ".rw2", ".raf",
}
_QUICKTIME_WRITABLE = {".mp4", ".mov", ".m4v", ".3gp", ".3g2"}
EDITED_SUFFIXES = ("-edited", "-bearbeitet", "-modifié", "-editado", "-modificato")


@dataclass
class Sidecar:
    json_path: Path
    taken: datetime | None          # UTC
    lat: float | None
    lon: float | None
    alt: float | None


@dataclass
class Change:
    path: Path
    date: str          # exiftool date text written, "" if none
    gps: str           # "lat,lon" written, "" if none
    source: str        # sidecar file name, or "copy of <path>"
    status: str        # planned | written | failed | unsupported | no-album-date


# ---------------------------------------------------------------- sidecars

def read_sidecar(path: Path) -> Sidecar | None:
    """Parse a Takeout sidecar. Returns None for files that are not photo sidecars
    (for example an album's `metadata.json`)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or "title" not in data:
        return None
    taken = None
    ts = (data.get("photoTakenTime") or {}).get("timestamp")
    if ts not in (None, "", "0"):
        try:
            taken = datetime.fromtimestamp(int(ts), tz=timezone.utc)
        except (ValueError, OverflowError, OSError):
            taken = None
    lat = lon = alt = None
    for key in ("geoData", "geoDataExif"):
        g = data.get(key) or {}
        la, lo = g.get("latitude"), g.get("longitude")
        if isinstance(la, (int, float)) and isinstance(lo, (int, float)) and (la, lo) != (0, 0):
            lat, lon, alt = float(la), float(lo), float(g.get("altitude") or 0.0)
            break
    if taken is None and lat is None:
        return None
    return Sidecar(path, taken, lat, lon, alt)


def _title(path: Path) -> str:
    try:
        return str(json.loads(path.read_text(encoding="utf-8")).get("title") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def _strip_supplemental(base: str) -> str:
    """'IMG_1.jpg.supplemental-meta' -> 'IMG_1.jpg'; 'IMG_1.jpg' stays."""
    head, dot, tail = base.rpartition(".")
    if dot and head and tail and SUPPLEMENTAL.startswith(tail) and "." in head:
        return head
    return base


def _with_dup(name: str, dup: str) -> str:
    if not dup:
        return name
    stem, ext = os.path.splitext(name)
    return f"{stem}{dup}{ext}"


def match_sidecars(folder: Path, orphans: list[tuple[str, Sidecar]] | None = None) -> dict[Path, Sidecar]:
    """Media file -> its sidecar, for the files directly inside `folder`.

    "-edited" versions get the sidecar of their original. Sidecars whose photo is not in the
    folder are added to `orphans` as (expected file name, sidecar), when a list is given.
    """
    try:
        entries = [e for e in os.scandir(folder) if e.is_file(follow_symlinks=False)]
    except FileNotFoundError:
        return {}
    files = {e.name for e in entries}
    lower = {n.lower(): n for n in files}
    media_names = [n for n in files if media.is_media(n)]
    result: dict[Path, Sidecar] = {}

    for jname in sorted(n for n in files if n.lower().endswith(".json")):
        if jname.lower() in ("metadata.json", "print-subscriptions.json", "shared_album_comments.json",
                             "user-generated-memory-titles.json"):
            continue
        sc = read_sidecar(folder / jname)
        if sc is None:
            continue
        base = jname[:-5]
        dup = ""
        m = _DUP_RE.match(base)
        if m:
            base, dup = m["base"], m["dup"]
        base = _strip_supplemental(base)
        # Old style "IMG_1.jpg(1).json": the copy number sits after the extension.
        title = _title(folder / jname)
        candidates = []
        for name in (title, base):
            if name:
                candidates.append(_with_dup(name, dup))
        if not dup:
            m2 = _DUP_RE.match(base)
            if m2:
                candidates.append(_with_dup(m2["base"], m2["dup"]))
        target = None
        for c in candidates:
            if c.lower() in lower and media.is_media(lower[c.lower()]):
                target = lower[c.lower()]
                break
        if target is None and title:
            target = _prefix_match(title, dup, media_names)
        if target is None:
            if orphans is not None and title:
                orphans.append((_with_dup(title, dup), sc))
            continue
        result.setdefault(folder / target, sc)
        stem, ext = os.path.splitext(target)
        for suffix in EDITED_SUFFIXES:
            edited = lower.get(f"{stem}{suffix}{ext}".lower())
            if edited:
                result.setdefault(folder / edited, sc)
    return result


def _prefix_match(title: str, dup: str, media_names: Iterable[str]) -> str | None:
    """Takeout cuts long file names. Find the one media file whose stem is a long prefix of the title."""
    t_stem, t_ext = os.path.splitext(title)
    found = []
    for n in media_names:
        stem, ext = os.path.splitext(n)
        if ext.lower() != t_ext.lower():
            continue
        if dup:
            if not stem.endswith(dup):
                continue
            stem = stem[: -len(dup)]
        if len(stem) >= _MIN_PREFIX and len(stem) < len(t_stem) and t_stem.startswith(stem):
            found.append(n)
    return found[0] if len(found) == 1 else None


# ---------------------------------------------------------------- exiftool

class ExifTool:
    def __init__(self, binary: str = "exiftool"):
        self.binary = binary

    def _run(self, args: list[str], files: list[Path]) -> subprocess.CompletedProcess:
        with tempfile.NamedTemporaryFile("w", suffix=".args", delete=False, encoding="utf-8") as fh:
            for f in files:
                fh.write(f"{f}\n")
            argfile = fh.name
        try:
            return subprocess.run([self.binary, *args, "-@", argfile], capture_output=True, text=True)
        finally:
            os.unlink(argfile)

    def read(self, files: list[Path], batch: int = 500) -> dict[Path, dict]:
        """Date and GPS tags per file."""
        out: dict[Path, dict] = {}
        tags = ["-DateTimeOriginal", "-CreateDate", "-QuickTime:CreateDate", "-GPSLatitude", "-GPSLongitude"]
        for i in range(0, len(files), batch):
            chunk = files[i:i + batch]
            proc = self._run(["-j", "-n", "-q", "-q", "-fast", *tags], chunk)
            try:
                records = json.loads(proc.stdout or "[]")
            except ValueError:
                records = []
            for rec in records:
                out[Path(rec.get("SourceFile", ""))] = rec
        return out

    def write(self, commands: list[tuple[Path, list[str]]]) -> str:
        """Run one exiftool process for many files; each file has its own tag arguments."""
        with tempfile.NamedTemporaryFile("w", suffix=".args", delete=False, encoding="utf-8") as fh:
            for path, args in commands:
                for a in args:
                    fh.write(f"{a}\n")
                fh.write(f"{path}\n-execute\n")
            argfile = fh.name
        try:
            proc = subprocess.run([self.binary, "-@", argfile, "-common_args", "-overwrite_original", "-q", "-q"],
                                  capture_output=True, text=True)
            return proc.stderr
        finally:
            os.unlink(argfile)


def has_date(tags: dict) -> bool:
    for key in ("DateTimeOriginal", "CreateDate"):
        v = str(tags.get(key, "") or "").strip()
        if v not in _EMPTY_DATES:
            return True
    return False


def has_gps(tags: dict) -> bool:
    return tags.get("GPSLatitude") not in (None, "") and tags.get("GPSLongitude") not in (None, "")


def write_args(path: Path, sc: Sidecar, tz: ZoneInfo, need_date: bool, need_gps: bool) -> tuple[list[str], str, str]:
    """exiftool arguments for one file. Returns (args, date_text, gps_text); empty args = nothing to do."""
    ext = path.suffix.lower()
    args: list[str] = []
    date_text = gps_text = ""
    if need_date and sc.taken is not None:
        local = sc.taken.astimezone(tz)
        stamp = local.strftime("%Y:%m:%d %H:%M:%S")
        off = local.strftime("%z")
        off = f"{off[:3]}:{off[3:]}"
        if ext in _EXIF_WRITABLE:
            args += [f"-DateTimeOriginal={stamp}", f"-CreateDate={stamp}", f"-OffsetTimeOriginal={off}"]
            date_text = f"{stamp}{off}"
        elif ext in _QUICKTIME_WRITABLE:
            # QuickTime dates are UTC; with QuickTimeUTC exiftool converts the local time + offset.
            args += ["-api", "QuickTimeUTC=1", f"-QuickTime:CreateDate={stamp}{off}",
                     f"-Keys:CreationDate={stamp}{off}"]
            date_text = f"{stamp}{off}"
    if need_gps and sc.lat is not None and ext in _EXIF_WRITABLE:
        args += [
            f"-GPSLatitude={abs(sc.lat)}", f"-GPSLatitudeRef={'N' if sc.lat >= 0 else 'S'}",
            f"-GPSLongitude={abs(sc.lon)}", f"-GPSLongitudeRef={'E' if sc.lon >= 0 else 'W'}",
        ]
        if sc.alt is not None:
            args += [f"-GPSAltitude={abs(sc.alt)}", f"-GPSAltitudeRef={'0' if sc.alt >= 0 else '1'}"]
        gps_text = f"{sc.lat:.6f},{sc.lon:.6f}"
    return args, date_text, gps_text


# ---------------------------------------------------------------- album dates

_YEAR_DIR_RE = re.compile(r"^((?:19|20)\d{2})$")
_NAME_DATE_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})[-_]?(\d{2})[-_]?(\d{2})(?!\d)")
_NAME_MS_RE = re.compile(r"(?<!\d)(1\d{12})(?!\d)")


def folder_year(rel: Path) -> int | None:
    """Year of a user year folder (`2019/...`); None for anything else, `Photos from 2019` included."""
    m = _YEAR_DIR_RE.match(rel.parts[0]) if len(rel.parts) > 1 else None
    return int(m.group(1)) if m else None


def name_dates(name: str) -> set[str]:
    """Dates (YYYY-MM-DD) found in a file name: IMG-20200908-WA0000, PXL_20260203_..., 1570039969956."""
    out = {f"{y}-{mo}-{d}" for y, mo, d in _NAME_DATE_RE.findall(name)}
    for ms in _NAME_MS_RE.findall(name):
        try:
            out.add(datetime.fromtimestamp(int(ms) / 1000, timezone.utc).strftime("%Y-%m-%d"))
        except (OverflowError, ValueError):
            pass
    return out


def _camera_date(tags: dict) -> datetime | None:
    for key in ("DateTimeOriginal", "CreateDate"):
        v = str(tags.get(key, "") or "").strip()[:19]
        if v in _EMPTY_DATES or len(v) < 19:
            continue
        try:
            return datetime.strptime(v, "%Y:%m:%d %H:%M:%S")
        except ValueError:
            continue
    return None


def doubtful(rel: Path, taken: datetime, tz: ZoneInfo) -> bool:
    """A Takeout date outside the photo's year folder, not backed by a date in the file name."""
    year = folder_year(rel)
    if year is None:
        return False
    local = taken.astimezone(tz)
    if local.year == year:
        return False
    return local.strftime("%Y-%m-%d") not in name_dates(rel.name)


def album_dates(root: Path, items: list[tuple[Path, datetime]], known: dict[Path, dict], et: ExifTool,
                tz: ZoneInfo) -> dict[Path, tuple[datetime, str]]:
    """New dates for doubtful photos: the median camera date (in the photo's folder year) of the
    other photos in the same folder, else in a parent folder up to the year folder. Photos of one
    folder keep their order (by Takeout date, then name), one second apart.

    `items`: (photo, Takeout date). `known`: exiftool tags already read. Returns photo -> (aware
    local datetime, description); photos without any album date are left out.
    """
    tags = dict(known)
    skip = {p for p, _ in items}
    by_dir: dict[Path, list[tuple[Path, datetime]]] = {}
    for p, taken in items:
        by_dir.setdefault(p.parent, []).append((p, taken))

    def dated_under(level: Path, year: int) -> list[datetime]:
        files = [f for d in media.walk_dirs(level) for f in media.media_in(d) if f not in skip]
        missing = [f for f in files if f not in tags]
        if missing:
            tags.update(et.read(missing))
        dates = [_camera_date(tags.get(f, {})) for f in files]
        return sorted(d for d in dates if d is not None and d.year == year)

    out: dict[Path, tuple[datetime, str]] = {}
    for d, group in sorted(by_dir.items()):
        year = folder_year(d.relative_to(root) / "x")
        if year is None:
            continue
        level = d
        dates: list[datetime] = []
        while True:
            dates = dated_under(level, year)
            if dates or level.parent == root or len(level.relative_to(root).parts) <= 1:
                break
            level = level.parent
        if not dates:
            continue
        base = dates[len(dates) // 2]
        where = level.relative_to(root).as_posix()
        for i, (p, taken) in enumerate(sorted(group, key=lambda x: (x[1], x[0].name))):
            when = (base + timedelta(seconds=i)).replace(tzinfo=tz)
            out[p] = (when, f"album date: median of {len(dates)} camera dates in {where} "
                            f"(Takeout had {taken.astimezone(tz):%Y-%m-%d})")
    return out


# ---------------------------------------------------------------- the job

def fix_dates(root: Path, exclude: list[str], tz_name: str, dry_run: bool, report: Path | None,
              exiftool: ExifTool | None = None, propagate_copies: bool = True) -> dict:
    """Write Takeout dates into photos under `root` that have none.

    With `propagate_copies`:
      * an identical copy of a matched photo elsewhere under `root` (same name and size) gets
        the same date, so both copies stay byte-identical and Google Photos stores them once;
      * a sidecar whose photo is not in its own folder (the photo was moved) is matched by
        file name anywhere under `root`, but only when that name is unambiguous: every file
        with the name has the same size, and no other sidecar gives that name another date.
    """
    et = exiftool or ExifTool()
    tz = ZoneInfo(tz_name)
    ex = set(exclude)

    matched: dict[Path, Sidecar] = {}
    orphans: list[tuple[str, Sidecar]] = []
    by_key: dict[tuple[str, int], list[Path]] = {}
    by_name: dict[str, list[Path]] = {}
    for d in media.walk_dirs(root):
        rel = d.relative_to(root)
        if rel.parts and rel.parts[0] in ex:
            continue
        matched.update(match_sidecars(d, orphans if propagate_copies else None))
        if propagate_copies:
            for f in media.media_in(d):
                by_key.setdefault((f.name.lower(), f.stat().st_size), []).append(f)
                by_name.setdefault(f.name.lower(), []).append(f)

    targets: dict[Path, tuple[Sidecar, str]] = {p: (sc, sc.json_path.name) for p, sc in matched.items()}
    if propagate_copies:
        for p, sc in matched.items():
            for other in by_key.get((p.name.lower(), p.stat().st_size), []):
                if other not in targets:
                    targets[other] = (sc, f"copy of {p.relative_to(root).as_posix()}")

    moved = ambiguous = 0
    if propagate_copies and orphans:
        claims: dict[str, list[Sidecar]] = {}
        for name, sc in orphans:
            claims.setdefault(name.lower(), []).append(sc)
        for name, scs in sorted(claims.items()):
            files = by_name.get(name, [])
            if not files:
                continue
            sizes = {f.stat().st_size for f in files}
            dates = {sc.taken for sc in scs}
            if len(sizes) > 1 or len(dates) > 1:
                ambiguous += 1
                continue
            sc = scs[0]
            for f in files:
                if f not in targets:
                    targets[f] = (sc, f"by name from {sc.json_path.relative_to(root).as_posix()}")
                    moved += 1

    files = sorted(targets)
    tags = et.read(files) if files else {}

    # Takeout dates outside the photo's year folder: use the album's date instead.
    suspects = [(p, targets[p][0].taken) for p in files
                if targets[p][0].taken is not None and not has_date(tags.get(p, {}))
                and doubtful(p.relative_to(root), targets[p][0].taken, tz)]
    replaced = album_dates(root, suspects, tags, et, tz) if suspects else {}
    suspect_set = {p for p, _ in suspects}
    no_album_date = 0

    changes: list[Change] = []
    commands: list[tuple[Path, list[str]]] = []
    unsupported = 0
    for p in files:
        sc, source = targets[p]
        if p in replaced:
            when, why = replaced[p]
            sc = Sidecar(sc.json_path, when.astimezone(timezone.utc), sc.lat, sc.lon, sc.alt)
            source = f"{why}; from {source}"
        elif p in suspect_set:
            no_album_date += 1
            changes.append(Change(p, "", "", f"Takeout date outside the year folder; {source}", "no-album-date"))
            continue
        t = tags.get(p, {})
        args, date_text, gps_text = write_args(p, sc, tz, need_date=not has_date(t), need_gps=not has_gps(t))
        if not args:
            if not has_date(t) and sc.taken is not None:
                unsupported += 1
                changes.append(Change(p, "", "", source, "unsupported"))
            continue
        changes.append(Change(p, date_text, gps_text, source, "planned"))
        commands.append((p, args))

    errors = ""
    if not dry_run and commands:
        for i in range(0, len(commands), 300):
            errors += et.write(commands[i:i + 300])
        after = et.read([p for p, _ in commands])
        for c in changes:
            if c.status != "planned":
                continue
            t = after.get(c.path, {})
            ok = (not c.date or has_date(t)) and (not c.gps or has_gps(t))
            c.status = "written" if ok else "failed"
        if errors.strip():
            log.warning("exiftool reported: %s", errors.strip()[-2000:])

    if report:
        report.parent.mkdir(parents=True, exist_ok=True)
        with report.open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["file", "date", "gps", "source", "status"])
            for c in changes:
                w.writerow([c.path.relative_to(root).as_posix(), c.date, c.gps, c.source, c.status])

    return {
        "sidecars_matched": len(matched),
        "copies_included": len(targets) - len(matched) - moved,
        "matched_by_name_elsewhere": moved,
        "names_ambiguous": ambiguous,
        "files_to_change": len(commands),
        "dates": sum(1 for c in changes if c.date),
        "gps": sum(1 for c in changes if c.gps),
        "album_dates": len(replaced),
        "no_album_date": no_album_date,
        "unsupported_formats": unsupported,
        "written": sum(1 for c in changes if c.status == "written"),
        "failed": sum(1 for c in changes if c.status == "failed"),
        "dry_run": dry_run,
    }
