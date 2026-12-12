"""Turn a nested photo folder into Google Photos album names.

Google Photos albums are flat, so every folder that holds photos is given one
album name. The rules:

  <year>/<event>/...          -> "<event> <year>"   (sub-folders join the event's album)
  <year>/ (photos loose)      -> no album (library only)
  Photos from <year>/         -> no album (Google Takeout year folder)
  <name>/...                  -> "<name>"           (sub-folders join it)
  photos loose at the top     -> no album

Names are tidied: "Sam_s 17th" -> "Sam's 17th", trailing "_" removed.
The result is written to a CSV file that a person can edit before uploading.
"""

from __future__ import annotations

import csv
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from . import media

YEAR_RE = re.compile(r"^(?:19|20)\d{2}$")
TAKEOUT_YEAR_RE = re.compile(r"^Photos from ((?:19|20)\d{2})$")
EVENT_YEAR_RE = re.compile(r"^(?P<event>.*\S)\s+(?P<year>(?:19|20)\d{2})$")
# Characters Synology/SMB folders cannot hold.
_BAD_CHARS = re.compile(r'[\\/:*?"<>|]')

PLAN_FIELDS = ["folder", "album", "files", "size_mb", "action"]


def clean_name(name: str) -> str:
    """Undo the apostrophe-to-underscore damage some sync tools did, and tidy the name."""
    n = re.sub(r"(?<=[A-Za-z])_(?=s\b)", "'", name)       # Sam_s -> Sam's
    n = re.sub(r"(?<=[A-Za-z]s)_(?=\s|$)", "'", n)        # Friends_ Week -> Friends' Week
    n = re.sub(r"[_\s]+$", "", n)                         # trailing _ or spaces
    n = n.replace("/", "-")
    return re.sub(r"\s{2,}", " ", n).strip()


def event_album(event: str, year: str) -> str:
    e = clean_name(event)
    return e if re.search(rf"\b{year}\b", e) else f"{e} {year}"


def album_for(rel: Path, exclude: set[str]) -> str | None:
    """Album name for a folder path relative to the photo root.

    Returns "" for library-only (no album) and None for folders never uploaded.
    """
    parts = rel.parts
    if not parts:
        return ""
    top = parts[0]
    if top in exclude or media.skip_dir(top):
        return None
    if YEAR_RE.match(top):
        return "" if len(parts) == 1 else event_album(parts[1], top)
    if TAKEOUT_YEAR_RE.match(top):
        return ""
    return clean_name(top)


@dataclass
class PlanRow:
    folder: str   # relative to the photo root, "" for the root itself
    album: str    # "" = library only
    files: int
    size_mb: float
    action: str   # "upload" or "skip"


def build_plan(root: Path, exclude: list[str]) -> list[PlanRow]:
    rows: list[PlanRow] = []
    ex = set(exclude)
    for d in media.walk_dirs(root):
        files = media.media_in(d)
        if not files:
            continue
        rel = d.relative_to(root)
        album = album_for(rel, ex)
        if album is None:
            continue
        size = sum(f.stat().st_size for f in files)
        folder = "" if rel == Path(".") else rel.as_posix()
        rows.append(PlanRow(folder, album, len(files), round(size / 1e6, 1), "upload"))
    rows.sort(key=lambda r: r.folder.lower())
    return rows


def write_plan(rows: list[PlanRow], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=PLAN_FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow(r.__dict__)
    tmp.replace(path)


def read_plan(path: Path) -> list[PlanRow]:
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        missing = set(PLAN_FIELDS) - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"{path}: missing column(s) {', '.join(sorted(missing))}")
        rows = []
        for i, rec in enumerate(reader, start=2):
            action = (rec["action"] or "upload").strip().lower()
            if action not in ("upload", "skip"):
                raise ValueError(f"{path} line {i}: action must be 'upload' or 'skip', not {rec['action']!r}")
            album = (rec["album"] or "").strip()
            if "/" in album:
                raise ValueError(f"{path} line {i}: album names cannot contain '/': {album!r}")
            rows.append(PlanRow(rec["folder"].strip(), album, int(rec["files"] or 0),
                                float(rec["size_mb"] or 0), action))
    return rows


def summarise(rows: list[PlanRow]) -> dict:
    albums: dict[str, int] = defaultdict(int)
    library = 0
    for r in rows:
        if r.action != "upload":
            continue
        if r.album:
            albums[r.album] += r.files
        else:
            library += r.files
    return {
        "folders": len(rows),
        "albums": len(albums),
        "album_files": sum(albums.values()),
        "library_files": library,
        "skipped_folders": sum(1 for r in rows if r.action == "skip"),
        "size_gb": round(sum(r.size_mb for r in rows if r.action == "upload") / 1000, 1),
    }


def album_folder_map(rows: list[PlanRow]) -> dict[str, str]:
    """Album name -> the NAS folder that best represents it (the shortest folder path).

    Used by the fetch job to put photos from a Google album back where the album came from.
    """
    best: dict[str, str] = {}
    for r in rows:
        if r.album and (r.album not in best or len(r.folder) < len(best[r.album])):
            best[r.album] = r.folder
    return best


def folder_for_album(album: str, known: dict[str, str]) -> str:
    """Where a Google album lives on the NAS."""
    if album in known:
        return known[album]
    name = safe_folder_name(album)
    m = EVENT_YEAR_RE.match(name)
    if m:
        return f"{m['year']}/{m['event']}"
    return name


def safe_folder_name(name: str) -> str:
    n = _BAD_CHARS.sub("-", name).strip().rstrip(".")
    return n or "Untitled album"
