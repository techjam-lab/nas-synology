"""Thin wrapper around the rclone command."""

from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path

log = logging.getLogger(__name__)


class RcloneError(RuntimeError):
    pass


class Rclone:
    def __init__(self, config_file: Path, binary: str = "rclone"):
        self.config_file = config_file
        self.binary = binary

    def _base(self) -> list[str]:
        return [self.binary, "--config", str(self.config_file)]

    def run(self, args: list[str], check: bool = True) -> subprocess.CompletedProcess:
        cmd = self._base() + args
        log.debug("rclone %s", " ".join(args))
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if check and proc.returncode != 0:
            raise RcloneError(f"rclone {' '.join(args[:2])} failed ({proc.returncode}): {proc.stderr.strip()[-2000:]}")
        return proc

    def lsjson(self, remote_path: str, files_only: bool = True) -> list[dict]:
        args = ["lsjson", remote_path]
        if files_only:
            args.append("--files-only")
        return json.loads(self.run(args).stdout or "[]")

    def copy_file(self, remote_file: str, local_dir: Path) -> None:
        local_dir.mkdir(parents=True, exist_ok=True)
        self.run(["copy", remote_file, str(local_dir), "--retries", "3"])

    def delete_file(self, remote_file: str) -> None:
        # --drive-use-trash=false: delete for good, so the export stops using Google storage at once.
        self.run(["deletefile", remote_file, "--drive-use-trash=false"])

    def copy_logged(self, src: Path, dest: str, files_from: Path, log_file: Path, extra: list[str]) -> int:
        """rclone copy with a JSON log; returns rclone's exit code (non-zero when some files failed)."""
        args = [
            "copy", str(src), dest,
            "--files-from-raw", str(files_from),   # raw: no comment lines, names kept as they are
            "--copy-links",          # the source tree is made of symlinks to the real photos
            "--no-check-dest",       # do not list album contents (saves API requests)
            "--use-json-log", "--log-level", "INFO", "--log-file", str(log_file),
            "--stats", "0",
        ] + extra
        return self.run(args, check=False).returncode


def copied_objects(log_file: Path) -> set[str]:
    """Paths (relative to the copy source) that rclone reports as copied."""
    done: set[str] = set()
    if not log_file.exists():
        return done
    for line in log_file.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        msg = rec.get("msg", "")
        obj = rec.get("object")
        if obj and msg.startswith("Copied"):
            done.add(obj)
    return done
