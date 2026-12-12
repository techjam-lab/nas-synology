import io
import json
import os
import tarfile
import time
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from photosync import albums, daemon, fetcher
from photosync.state import State
from helpers import FakeExifTool, TempCase

T = "Takeout/Google Photos"


def sidecar_bytes(title: str) -> bytes:
    return json.dumps({"title": title, "photoTakenTime": {"timestamp": "1530446400"}}).encode()


class Grouping(unittest.TestCase):
    def test_parts_grouped(self):
        listing = [
            {"Name": "takeout-20270101T023000Z-001.zip", "Size": 5, "ModTime": "2027-01-01T03:00:00.123456789Z"},
            {"Name": "takeout-20270101T023000Z-002.zip", "Size": 7, "ModTime": "2027-01-01T04:00:00Z"},
            {"Name": "takeout-20270301T023000Z-3-001.tgz", "Size": 1, "ModTime": "2027-03-01T03:00:00Z"},
            {"Name": "something else.pdf", "Size": 1, "ModTime": "2027-03-01T03:00:00Z"},
        ]
        groups = fetcher.group_exports(listing)
        self.assertEqual([g.name for g in groups], ["takeout-20270101T023000Z", "takeout-20270301T023000Z-3"])
        self.assertEqual(groups[0].size, 12)
        self.assertEqual(groups[0].newest, datetime(2027, 1, 1, 4, 0, tzinfo=timezone.utc))


class Fetch(TempCase):
    def put_export(self, name: str, members: dict[str, bytes], age_hours: float = 5, tgz: bool = False) -> Path:
        d = self.remote_root / "gdrive" / "Takeout"
        d.mkdir(parents=True, exist_ok=True)
        if tgz:
            p = d / f"{name}.tgz"
            with tarfile.open(p, "w:gz") as tf:
                for n, data in members.items():
                    info = tarfile.TarInfo(n)
                    info.size = len(data)
                    tf.addfile(info, io.BytesIO(data))
        else:
            p = d / f"{name}.zip"
            with zipfile.ZipFile(p, "w") as zf:
                for n, data in members.items():
                    zf.writestr(n, data)
        t = time.time() - age_hours * 3600
        os.utime(p, (t, t))
        return p

    def setUp(self):
        super().setUp()
        self.make("2018/Oslo/a.jpg", b"aaaa")          # already on the NAS
        self.make("Rome 2019/r.jpg", b"old r")            # same name as an incoming, different photo
        albums.write_plan(albums.build_plan(self.photos, []), self.cfg.plan_file)
        self.part1 = self.put_export("takeout-20270101T023000Z-001", {
            f"{T}/Oslo 2018/a.jpg": b"aaaa",                       # duplicate -> skipped
            f"{T}/Oslo 2018/a.jpg.supplemental-metadata.json": sidecar_bytes("a.jpg"),
            f"{T}/Oslo 2018/new.jpg": b"new belfast",              # -> 2018/Oslo (from the plan)
            f"{T}/Rome 2019/r.jpg": b"new rome",                       # conflict -> r (2).jpg
            f"{T}/Lisbon 2027/l.jpg": b"lisbon",                      # new album -> 2027/Lisbon
            f"{T}/Lisbon 2027/metadata.json": b'{"title": "Lisbon 2027"}',
            "Takeout/archive_browser.html": b"<html>",
            f"{T}/../../escape.jpg": b"evil",
        })
        self.part2 = self.put_export("takeout-20270101T023000Z-002", {
            f"{T}/Photos from 2027/l.jpg": b"lisbon",                 # also in an album -> in-album
            f"{T}/Photos from 2027/y.jpg": b"year only",              # -> 2027/
            f"{T}/Photos from 2027/y.jpg.supplemental-metadata.json": sidecar_bytes("y.jpg"),
            f"{T}/Trash/t.jpg": b"binned",                            # skipped album
            f"{T}/Memes/m.jpg": b"meme",                              # -> Memes/
        }, tgz=True)

    def test_dry_run_writes_nothing(self):
        before = sorted(p.relative_to(self.photos) for p in self.photos.rglob("*"))
        r = fetcher.run_fetch(self.cfg, dry_run=True, exiftool=FakeExifTool())
        self.assertEqual(r["failed"], [], r)
        res = r["processed"][0]
        self.assertEqual(res["duplicate"], 1)
        self.assertEqual(res["in-album"], 1)
        self.assertEqual(res["renamed"], 1)
        self.assertEqual(res["new"], 4)
        self.assertEqual(sorted(p.relative_to(self.photos) for p in self.photos.rglob("*")), before)
        self.assertTrue(self.part1.exists() and self.part2.exists())
        report = Path(res["report"]).read_text()
        self.assertIn("2027/Lisbon/l.jpg", report)
        self.assertNotIn("escape", report)
        self.assertFalse((self.tmp / "escape.jpg").exists())
        self.assertFalse(any("escape" in str(p) for p in self.cfg.work_dir.rglob("*")))

    def test_real_run_files_and_deletes(self):
        et = FakeExifTool()
        r = fetcher.run_fetch(self.cfg, exiftool=et)
        self.assertEqual(r["failed"], [], r)
        self.assertEqual(r["processed"][0]["copied"], 5)
        self.assertEqual((self.photos / "2018/Oslo/new.jpg").read_bytes(), b"new belfast")
        self.assertEqual((self.photos / "Rome 2019/r.jpg").read_bytes(), b"old r")       # never overwritten
        self.assertEqual((self.photos / "Rome 2019/r (2).jpg").read_bytes(), b"new rome")
        self.assertEqual((self.photos / "2027/Lisbon/l.jpg").read_bytes(), b"lisbon")
        self.assertTrue((self.photos / "2027/y.jpg").exists())
        self.assertTrue((self.photos / "Memes/m.jpg").exists())
        self.assertFalse((self.photos / "2027/l.jpg").exists())
        self.assertFalse(any("Trash" in str(p) for p in self.photos.rglob("*")))
        self.assertFalse(any(p.name.startswith(fetcher.PARTIAL_PREFIX) for p in self.photos.rglob("*")))
        self.assertFalse(self.part1.exists() or self.part2.exists())     # deleted from Drive
        self.assertTrue(any(c[0:1] == ["--config"] and "deletefile" in c and "--drive-use-trash=false" in c
                            for c in self.rclone_calls()))
        self.assertFalse((self.cfg.work_dir / "fetch" / "takeout-20270101T023000Z").exists())
        # dates were fixed in the work copy (y.jpg had a sidecar), so the filed file differs
        self.assertTrue(any(p.name == "y.jpg" for p, _ in et.written))
        st = State(self.cfg.db_file)
        self.assertEqual(st.export_status("takeout-20270101T023000Z"), "done")
        st.close()
        r2 = fetcher.run_fetch(self.cfg, exiftool=FakeExifTool())
        self.assertEqual((r2["processed"], r2["exports_seen"]), ([], 0))

    def test_waits_for_young_exports(self):
        self.put_export("takeout-20270301T023000Z-001", {f"{T}/X/x.jpg": b"x"}, age_hours=0.5)
        r = fetcher.run_fetch(self.cfg, dry_run=True, exiftool=FakeExifTool())
        self.assertEqual(r["waiting"], ["takeout-20270301T023000Z"])

    def test_keep_both_off(self):
        self.cfg.on_name_conflict = "skip"
        r = fetcher.run_fetch(self.cfg, exiftool=FakeExifTool())
        self.assertEqual(r["processed"][0]["conflict-skipped"], 1)
        self.assertFalse((self.photos / "Rome 2019/r (2).jpg").exists())

    def test_no_takeout_folder(self):
        for p in (self.remote_root / "gdrive" / "Takeout").iterdir():
            p.unlink()
        (self.remote_root / "gdrive" / "Takeout").rmdir()
        r = fetcher.run_fetch(self.cfg, exiftool=FakeExifTool())
        self.assertEqual(r["exports_seen"], 0)

    def test_export_without_photos_fails_safely(self):
        for p in (self.remote_root / "gdrive" / "Takeout").iterdir():
            p.unlink()
        self.put_export("takeout-20270401T023000Z-001", {"Takeout/Mail/x.mbox": b"x"})
        r = fetcher.run_fetch(self.cfg, exiftool=FakeExifTool())
        self.assertEqual(len(r["failed"]), 1)
        self.assertTrue((self.remote_root / "gdrive/Takeout/takeout-20270401T023000Z-001.zip").exists())


class Schedule(TempCase):
    def test_next_run(self):
        now = datetime(2027, 1, 10, 1, 0, tzinfo=timezone.utc)
        self.assertEqual(daemon.next_run(now, "02:30", "Europe/London"),
                         datetime(2027, 1, 10, 2, 30, tzinfo=timezone.utc))
        now = datetime(2027, 1, 10, 3, 0, tzinfo=timezone.utc)
        self.assertEqual(daemon.next_run(now, "02:30", "Europe/London").date().isoformat(), "2027-01-11")
        # summer time: 02:30 BST is 01:30 UTC
        now = datetime(2027, 7, 1, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(daemon.next_run(now, "02:30", "Europe/London").astimezone(timezone.utc),
                         datetime(2027, 7, 1, 1, 30, tzinfo=timezone.utc))
        # the night the clocks go forward (28 March 2027) still gets a run
        now = datetime(2027, 3, 27, 12, 0, tzinfo=timezone.utc)
        nr = daemon.next_run(now, "02:30", "Europe/London")
        self.assertLess(nr - now, timedelta(hours=26))

    def test_lock(self):
        with daemon.job_lock(self.cfg):
            with self.assertRaises(daemon.Busy):
                with daemon.job_lock(self.cfg):
                    pass

    def test_cycle_with_jobs_off_does_nothing(self):
        r = daemon.run_cycle(self.cfg)
        self.assertNotIn("upload", r)
        self.assertNotIn("fetch", r)
        self.assertTrue((self.cfg.state_dir / "last-run.json").exists())
        self.assertEqual(self.rclone_calls(), [])


if __name__ == "__main__":
    unittest.main()
