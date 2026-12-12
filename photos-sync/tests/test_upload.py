import unittest
from datetime import datetime, timezone
from pathlib import Path

from photosync import albums, uploader
from photosync.state import State
from helpers import TempCase


def item(album: str, n: int = 0) -> uploader.Item:
    return uploader.Item(Path(f"/p/{album}/{n}.jpg"), f"{album}/{n}.jpg", 1, album)


class Budget(unittest.TestCase):
    def test_estimate(self):
        # 100 photos in one album, batches of 8: 100 + 13 + 1 album + 10 overhead
        self.assertEqual(uploader.estimate_requests({"A": 100}, 8), 124)
        self.assertEqual(uploader.estimate_requests({"": 8}, 8), 8 + 1 + 10)

    def test_choose_stops_at_budget(self):
        items = [item("A", i) for i in range(1000)]
        chosen = uploader.choose(items, 500, None, 8)
        self.assertLessEqual(uploader.estimate_requests({"A": len(chosen)}, 8), 500)
        self.assertGreater(uploader.estimate_requests({"A": len(chosen) + 1}, 8), 500)
        self.assertEqual(len(uploader.choose(items, 500, 20, 8)), 20)
        self.assertEqual(uploader.choose(items, 5, None, 8), [])

    def test_quota_day_is_pacific(self):
        # 07:30 UTC on 2 Jan is still 1 Jan in California
        self.assertEqual(State.quota_day(datetime(2027, 1, 2, 7, 30, tzinfo=timezone.utc)), "2027-01-01")
        self.assertEqual(State.quota_day(datetime(2027, 1, 2, 8, 30, tzinfo=timezone.utc)), "2027-01-02")


class Upload(TempCase):
    def setUp(self):
        super().setUp()
        self.make("2018/Oslo/a.jpg", b"a")
        self.make("2018/Oslo/Day 2/a.jpg", b"a2")        # same name, same album
        self.make("2018/loose.jpg", b"l")
        self.make("Rome 2019/r.mov", b"r")
        self.make("Rome 2019/r.json", b"{}")
        albums.write_plan(albums.build_plan(self.photos, []), self.cfg.plan_file)
        st = State(self.cfg.db_file)
        st.set("fix_dates_done", "test")
        st.close()

    def test_refuses_before_fix_dates(self):
        st = State(self.cfg.db_file)
        st.db.execute("DELETE FROM meta")
        st.db.commit()
        st.close()
        with self.assertRaises(uploader.UploadRefused):
            uploader.run_upload(self.cfg)
        self.assertEqual(uploader.run_upload(self.cfg, dry_run=True)["chosen"], 4)

    def test_refuses_without_plan(self):
        self.cfg.plan_file.unlink()
        with self.assertRaises(uploader.UploadRefused):
            uploader.run_upload(self.cfg)

    def test_upload_into_albums_and_library(self):
        r = uploader.run_upload(self.cfg)
        self.assertEqual((r["uploaded"], r["failed"], r["pending"]), (4, 0, 0))
        g = self.remote_root / "gphotos"
        self.assertEqual((g / "album/Oslo 2018/a.jpg").read_bytes(), b"a")
        self.assertEqual((g / "album/Oslo 2018/a (2).jpg").read_bytes(), b"a2")
        self.assertTrue((g / "album/Rome 2019/r.mov").exists())
        self.assertTrue((g / "upload/loose.jpg").exists())
        self.assertFalse((g / "album/Rome 2019/r.json").exists())
        copy_calls = [c for c in self.rclone_calls() if "copy" in c]
        self.assertTrue(all("--no-check-dest" in c and "--copy-links" in c for c in copy_calls))
        # second run: nothing left
        r2 = uploader.run_upload(self.cfg)
        self.assertEqual((r2["pending"], r2["chosen"]), (0, 0))
        st = State(self.cfg.db_file)
        self.assertGreater(st.requests_used(), 0)
        st.close()

    def test_failed_files_stay_pending(self):
        self.make("2018/Oslo/FAIL.jpg", b"f")
        albums.write_plan(albums.build_plan(self.photos, []), self.cfg.plan_file)
        r = uploader.run_upload(self.cfg)
        self.assertEqual((r["uploaded"], r["failed"], r["pending"]), (4, 1, 1))
        r2 = uploader.run_upload(self.cfg, dry_run=True)
        self.assertEqual(r2["pending"], 1)

    def test_daily_budget_is_shared_across_runs(self):
        self.cfg.daily_request_budget = 15
        r = uploader.run_upload(self.cfg)
        self.assertGreater(r["uploaded"], 0)
        self.assertLess(r["uploaded"], 4)
        r2 = uploader.run_upload(self.cfg)
        self.assertEqual(r2["chosen"], 0)       # budget for this Pacific day already used

    def test_skip_rows_and_changed_files(self):
        rows = albums.read_plan(self.cfg.plan_file)
        for row in rows:
            if row.folder == "Rome 2019":
                row.action = "skip"
        albums.write_plan(rows, self.cfg.plan_file)
        self.assertEqual(uploader.run_upload(self.cfg)["uploaded"], 3)
        self.make("2018/loose.jpg", b"changed")           # a changed photo is pending again
        self.assertEqual(uploader.run_upload(self.cfg, dry_run=True)["pending"], 1)

    def test_renamed_album_uploads_again(self):
        uploader.run_upload(self.cfg)
        rows = albums.read_plan(self.cfg.plan_file)
        for row in rows:
            if row.folder == "Rome 2019":
                row.album = "Roma 2019"
        albums.write_plan(rows, self.cfg.plan_file)
        self.assertEqual(uploader.run_upload(self.cfg, dry_run=True)["pending"], 1)


if __name__ == "__main__":
    unittest.main()
