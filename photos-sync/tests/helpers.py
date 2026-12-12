"""Test helpers: a fake rclone (local folders stand in for Google) and a fake exiftool."""

from __future__ import annotations

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

from photosync import config, metadata

FAKE_RCLONE = r'''#!/usr/bin/env python3
"""Fake rclone for tests. Remotes map to folders: <root>/<remote name>/<path>."""
import json, os, shutil, sys, datetime
root = os.environ["FAKE_RCLONE_ROOT"]
args = sys.argv[1:]
with open(os.path.join(root, "calls.log"), "a") as fh:
    fh.write(json.dumps(args) + "\n")
if args[:1] == ["--config"]:
    args = args[2:]

def local(p):
    if ":" in p and not p.startswith("/"):
        remote, rest = p.split(":", 1)
        return os.path.join(root, remote, rest)
    return p

def opt(name):
    return args[args.index(name) + 1] if name in args else None

cmd = args[0]
if cmd == "lsjson":
    d = local(args[1])
    if not os.path.isdir(d):
        print("ERROR : directory not found", file=sys.stderr); sys.exit(3)
    out = []
    for n in sorted(os.listdir(d)):
        p = os.path.join(d, n)
        if os.path.isdir(p) and "--files-only" in args:
            continue
        st = os.stat(p)
        mt = datetime.datetime.fromtimestamp(st.st_mtime, datetime.timezone.utc)
        out.append({"Name": n, "Size": st.st_size, "ModTime": mt.isoformat().replace("+00:00", "Z"),
                    "IsDir": os.path.isdir(p)})
    print(json.dumps(out)); sys.exit(0)
if cmd == "copy":
    src, dest = local(args[1]), local(args[2])
    ff = opt("--files-from-raw")
    logf = opt("--log-file")
    code = 0
    if ff:
        lines = [l for l in open(ff, encoding="utf-8").read().split("\n") if l]
        with open(logf, "a", encoding="utf-8") as lg:
            for l in lines:
                if "FAIL" in l:
                    lg.write(json.dumps({"level": "error", "msg": "Failed to copy: quota", "object": l}) + "\n")
                    code = 1
                    continue
                s = os.path.join(src, l)
                t = os.path.join(dest, l)
                os.makedirs(os.path.dirname(t), exist_ok=True)
                shutil.copyfile(os.path.realpath(s), t)
                lg.write(json.dumps({"level": "info", "msg": "Copied (new)", "object": l}) + "\n")
        sys.exit(code)
    os.makedirs(dest, exist_ok=True)
    shutil.copyfile(src, os.path.join(dest, os.path.basename(src)))
    sys.exit(0)
if cmd == "deletefile":
    os.remove(local(args[1])); sys.exit(0)
print("fake rclone: unknown command " + cmd, file=sys.stderr); sys.exit(1)
'''


class FakeExifTool(metadata.ExifTool):
    """Keeps tags in a dict instead of in the files; a write also appends a byte so the size changes."""

    def __init__(self, tags: dict[Path, dict] | None = None, fail: set[str] | None = None):
        super().__init__("exiftool-not-used")
        self.tags = tags if tags is not None else {}
        self.fail = fail or set()
        self.written: list[tuple[Path, list[str]]] = []

    def read(self, files, batch=500):
        return {Path(f): dict(self.tags.get(Path(f), {})) for f in files}

    def write(self, commands):
        for path, args in commands:
            if path.name in self.fail:
                continue
            self.written.append((path, args))
            t = self.tags.setdefault(path, {})
            for a in args:
                if a.startswith("-DateTimeOriginal="):
                    t["DateTimeOriginal"] = a.split("=", 1)[1]
                elif a.startswith("-QuickTime:CreateDate="):
                    t["CreateDate"] = a.split("=", 1)[1]
                elif a.startswith("-GPSLatitude="):
                    t["GPSLatitude"] = float(a.split("=", 1)[1])
                elif a.startswith("-GPSLongitude="):
                    t["GPSLongitude"] = float(a.split("=", 1)[1])
            with path.open("ab") as fh:
                fh.write(b"\0")
        return ""


class TempCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.photos = self.tmp / "photos"
        self.photos.mkdir()
        self.remote_root = self.tmp / "remotes"
        (self.remote_root / "gphotos").mkdir(parents=True)
        (self.remote_root / "gdrive").mkdir(parents=True)
        self.rclone_bin = self.tmp / "rclone"
        self.rclone_bin.write_text(FAKE_RCLONE.replace("#!/usr/bin/env python3", f"#!{sys.executable}"))
        self.rclone_bin.chmod(self.rclone_bin.stat().st_mode | stat.S_IEXEC)
        os.environ["FAKE_RCLONE_ROOT"] = str(self.remote_root)
        self.cfg = config.Config(
            photos_dir=self.photos, state_dir=self.tmp / "state", work_dir=self.tmp / "work",
            rclone_config=self.tmp / "rclone.conf", rclone_binary=str(self.rclone_bin),
        )

    def tearDown(self):
        self._tmp.cleanup()

    def make(self, rel: str, data: bytes = b"x" * 10) -> Path:
        p = self.photos / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p

    def rclone_calls(self) -> list[list[str]]:
        import json
        log = self.remote_root / "calls.log"
        return [json.loads(l) for l in log.read_text().splitlines()] if log.exists() else []
