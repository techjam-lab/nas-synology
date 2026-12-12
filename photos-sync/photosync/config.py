"""Settings, read from a TOML file (default /config/photosync.toml)."""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_CONFIG = "/config/photosync.toml"


@dataclass
class Config:
    # Folders (paths inside the container).
    photos_dir: Path = Path("/photos")
    state_dir: Path = Path("/state")
    work_dir: Path = Path("/work")
    rclone_config: Path = Path("/config/rclone.conf")

    # Google remotes, as named in rclone.conf.
    photos_remote: str = "gphotos:"
    drive_remote: str = "gdrive:"
    takeout_folder: str = "Takeout"

    # Local time zone of the photos, used when a date comes from Takeout metadata.
    timezone: str = "Europe/London"

    # Upload.
    daily_request_budget: int = 9000
    upload_library_photos: bool = True
    max_photo_mb: int = 200
    max_video_mb: int = 10240
    # rclone uploads this many files at once; Google Photos batches are the same size.
    rclone_transfers: int = 8
    # Refuse to upload until fix-dates has run (a fixed photo changes, so it would upload twice).
    require_fix_dates: bool = True

    # Folders under photos_dir that are never uploaded (for example a phone backup folder).
    exclude_folders: list[str] = field(default_factory=lambda: ["Phone", "PhotoLibrary", "MobileBackup"])

    # Fetch.
    takeout_photo_folder_names: list[str] = field(
        default_factory=lambda: ["Google Photos", "Google Foto", "Google Fotos", "Google Photo"]
    )
    takeout_skip_albums: list[str] = field(default_factory=lambda: ["Trash", "Bin", "Archive"])
    export_min_age_hours: float = 2.0
    delete_remote_after_fetch: bool = True
    on_name_conflict: str = "keep-both"  # or "skip"

    # Schedule (local time in `timezone`). Both jobs are off until you turn them on, so the
    # container can run (for one-off commands in its terminal) without doing anything.
    run_at: str = "02:30"
    run_upload_in_daemon: bool = False
    run_fetch_in_daemon: bool = False

    # Programs.
    rclone_binary: str = "rclone"
    exiftool_binary: str = "exiftool"

    @property
    def plan_file(self) -> Path:
        return self.state_dir / "album-plan.csv"

    @property
    def db_file(self) -> Path:
        return self.state_dir / "photosync.db"


_PATH_FIELDS = {"photos_dir", "state_dir", "work_dir", "rclone_config"}


def load(path: str | os.PathLike | None = None) -> Config:
    """Read the TOML file. Missing keys keep their defaults; unknown keys are an error."""
    path = Path(path or os.environ.get("PHOTOSYNC_CONFIG", DEFAULT_CONFIG))
    cfg = Config()
    if not path.exists():
        return cfg
    with path.open("rb") as fh:
        data = tomllib.load(fh)
    flat: dict = {}
    for key, value in data.items():
        if isinstance(value, dict):  # allow [sections] for readability
            flat.update(value)
        else:
            flat[key] = value
    known = set(Config.__dataclass_fields__)
    unknown = sorted(set(flat) - known)
    if unknown:
        raise ValueError(f"{path}: unknown setting(s): {', '.join(unknown)}")
    for key, value in flat.items():
        setattr(cfg, key, Path(value) if key in _PATH_FIELDS else value)
    if cfg.on_name_conflict not in ("keep-both", "skip"):
        raise ValueError("on_name_conflict must be 'keep-both' or 'skip'")
    if cfg.daily_request_budget > 10000:
        raise ValueError("daily_request_budget cannot be above Google's 10,000 a day")
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", cfg.run_at):
        raise ValueError("run_at must be HH:MM")
    return cfg
