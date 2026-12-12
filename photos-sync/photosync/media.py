"""Which files are photos or videos, and which folders to ignore."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterator

PHOTO_EXT = {
    ".jpg", ".jpeg", ".png", ".gif", ".heic", ".heif", ".webp", ".tif", ".tiff", ".bmp",
    ".avif", ".dng", ".cr2", ".cr3", ".nef", ".arw", ".orf", ".rw2", ".raf",
}
VIDEO_EXT = {
    ".mp4", ".mov", ".m4v", ".3gp", ".3g2", ".avi", ".mkv", ".mts", ".m2ts", ".wmv", ".mpg", ".mpeg", ".webm",
}
# Synology and OS folders that hold thumbnails, recycle bins or snapshots.
SKIP_DIR_NAMES = {"@eaDir", "#recycle", "#snapshot", ".@__thumb", "@Recycle", ".Trash-1000", "lost+found"}


def kind(name: str) -> str | None:
    ext = os.path.splitext(name)[1].lower()
    if ext in PHOTO_EXT:
        return "photo"
    if ext in VIDEO_EXT:
        return "video"
    return None


def is_media(name: str) -> bool:
    return kind(name) is not None and not name.startswith(".")


def skip_dir(name: str) -> bool:
    return name in SKIP_DIR_NAMES or name.startswith((".", "@", "#"))


def media_in(directory: Path) -> list[Path]:
    """Media files directly inside `directory` (not in sub-folders), sorted by name."""
    try:
        entries = list(os.scandir(directory))
    except FileNotFoundError:
        return []
    return sorted(Path(e.path) for e in entries if e.is_file(follow_symlinks=False) and is_media(e.name))


def walk_dirs(root: Path) -> Iterator[Path]:
    """Every folder under `root` (root included), skipping thumbnail and recycle folders."""
    for current, dirs, _files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not skip_dir(d))
        yield Path(current)


def size_limit_ok(path: Path, size: int, max_photo_mb: int, max_video_mb: int) -> bool:
    k = kind(path.name)
    limit = max_photo_mb if k == "photo" else max_video_mb
    return size <= limit * 1024 * 1024
