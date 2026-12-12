import json
import shutil
import subprocess
import unittest
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from photosync import metadata
from helpers import FakeExifTool, TempCase

TS_SUMMER = 1530446400   # 2018-07-01 12:00:00 UTC = 13:00 BST
TS_WINTER = 1546344000   # 2019-01-01 12:00:00 UTC = 12:00 GMT


def sidecar(path: Path, title: str, ts: int = TS_SUMMER, lat: float = 0.0, lon: float = 0.0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "title": title,
        "photoTakenTime": {"timestamp": str(ts), "formatted": "x"},
        "geoData": {"latitude": lat, "longitude": lon, "altitude": 10.0},
    }))


class Matching(TempCase):
    def test_name_forms(self):
        d = self.photos / "Album"
        for n in ["IMG_1.jpg", "IMG_2.jpg", "IMG_3.jpg", "IMG_3(1).jpg", "IMG_4.jpg", "IMG_4-edited.jpg",
                  "Screenshot_20200101-123456_Some Very Long App.jpg", "VID_5.mp4"]:
            self.make(f"Album/{n}")
        sidecar(d / "IMG_1.jpg.supplemental-metadata.json", "IMG_1.jpg")
        sidecar(d / "IMG_2.jpg.json", "IMG_2.jpg")                               # old style
        sidecar(d / "IMG_3.jpg.supplemental-metadata.json", "IMG_3.jpg", TS_WINTER)
        sidecar(d / "IMG_3.jpg.supplemental-metadata(1).json", "IMG_3.jpg")      # the (1) copy
        sidecar(d / "IMG_4.jpg.supplemental-me.json", "IMG_4.jpg")               # cut sidecar name
        sidecar(d / "Screenshot_20200101-123456_Some Very Long.json",            # cut media name
                "Screenshot_20200101-123456_Some Very Long App Name Here.jpg")
        sidecar(d / "VID_5.mp4.supplemental-metadata.json", "VID_5.mp4")
        (d / "metadata.json").write_text(json.dumps({"title": "Album", "description": ""}))
        m = {p.name: sc.json_path.name for p, sc in metadata.match_sidecars(d).items()}
        self.assertEqual(m["IMG_1.jpg"], "IMG_1.jpg.supplemental-metadata.json")
        self.assertEqual(m["IMG_2.jpg"], "IMG_2.jpg.json")
        self.assertEqual(m["IMG_3.jpg"], "IMG_3.jpg.supplemental-metadata.json")
        self.assertEqual(m["IMG_3(1).jpg"], "IMG_3.jpg.supplemental-metadata(1).json")
        self.assertEqual(m["IMG_4.jpg"], "IMG_4.jpg.supplemental-me.json")
        self.assertEqual(m["IMG_4-edited.jpg"], "IMG_4.jpg.supplemental-me.json")
        self.assertEqual(m["Screenshot_20200101-123456_Some Very Long App.jpg"],
                         "Screenshot_20200101-123456_Some Very Long.json")
        self.assertEqual(m["VID_5.mp4"], "VID_5.mp4.supplemental-metadata.json")
        self.assertEqual(len(m), 8)

    def test_album_metadata_is_not_a_sidecar(self):
        p = self.tmp / "metadata.json"
        p.write_text(json.dumps({"title": "Trip", "description": "", "access": "protected"}))
        self.assertIsNone(metadata.read_sidecar(p))


class Arguments(unittest.TestCase):
    def test_local_time_with_offset(self):
        tz = ZoneInfo("Europe/London")
        sc = metadata.Sidecar(Path("x.json"), datetime.fromtimestamp(TS_SUMMER, timezone.utc), 54.6, -5.9, 3.0)
        args, date, gps = metadata.write_args(Path("a.jpg"), sc, tz, True, True)
        self.assertIn("-DateTimeOriginal=2018:07:01 13:00:00", args)
        self.assertIn("-OffsetTimeOriginal=+01:00", args)
        self.assertIn("-GPSLongitudeRef=W", args)
        self.assertEqual(date, "2018:07:01 13:00:00+01:00")
        self.assertEqual(gps, "54.600000,-5.900000")
        sc.taken = datetime.fromtimestamp(TS_WINTER, timezone.utc)
        args, date, _ = metadata.write_args(Path("a.mov"), sc, tz, True, True)
        self.assertIn("-QuickTime:CreateDate=2019:01:01 12:00:00+00:00", args)
        self.assertFalse(any(a.startswith("-GPS") for a in args))      # no GPS for videos
        args, date, _ = metadata.write_args(Path("a.avi"), sc, tz, True, False)
        self.assertEqual(args, [])                                       # not writable

    def test_only_what_is_missing(self):
        tz = ZoneInfo("Europe/London")
        sc = metadata.Sidecar(Path("x.json"), datetime.fromtimestamp(TS_SUMMER, timezone.utc), 1.0, 2.0, 0.0)
        args, _, _ = metadata.write_args(Path("a.jpg"), sc, tz, need_date=False, need_gps=False)
        self.assertEqual(args, [])

    def test_has_date(self):
        self.assertFalse(metadata.has_date({"DateTimeOriginal": "0000:00:00 00:00:00"}))
        self.assertTrue(metadata.has_date({"CreateDate": "2019:01:01 10:00:00"}))
        self.assertFalse(metadata.has_date({}))


class FixDates(TempCase):
    def setup_library(self):
        a = self.make("Photos from 2018/IMG_1.jpg", b"one")
        b = self.make("Photos from 2018/IMG_2.jpg", b"two")
        c = self.make("2018/Oslo/IMG_1.jpg", b"one")           # identical copy, no sidecar
        v = self.make("Photos from 2018/old.avi", b"vid")
        sidecar(self.photos / "Photos from 2018/IMG_1.jpg.supplemental-metadata.json", "IMG_1.jpg", lat=54.6, lon=-5.9)
        sidecar(self.photos / "Photos from 2018/IMG_2.jpg.supplemental-metadata.json", "IMG_2.jpg",
                lat=51.5, lon=-0.1)
        sidecar(self.photos / "Photos from 2018/old.avi.supplemental-metadata.json", "old.avi")
        tags = {b: {"DateTimeOriginal": "2010:01:01 00:00:00"}}  # IMG_2 already has a date
        return a, b, c, v, FakeExifTool(tags)

    def test_dry_run_changes_nothing(self):
        a, b, c, v, et = self.setup_library()
        report = self.cfg.state_dir / "r.csv"
        r = metadata.fix_dates(self.photos, [], "Europe/London", True, report, et)
        self.assertEqual(et.written, [])
        self.assertEqual(a.read_bytes(), b"one")
        self.assertEqual(r["files_to_change"], 3)             # IMG_1 date+gps, its copy, IMG_2 gps
        self.assertEqual(r["unsupported_formats"], 1)
        self.assertIn("copy of Photos from 2018/IMG_1.jpg", report.read_text())

    def test_writes_missing_only(self):
        a, b, c, v, et = self.setup_library()
        r = metadata.fix_dates(self.photos, [], "Europe/London", False, None, et)
        written = {p.name if p.parent.name != "Oslo" else "copy": args for p, args in et.written}
        self.assertIn("-DateTimeOriginal=2018:07:01 13:00:00", written["IMG_1.jpg"])
        self.assertIn("-DateTimeOriginal=2018:07:01 13:00:00", written["copy"])
        self.assertFalse(any(x.startswith("-DateTimeOriginal") for x in written["IMG_2.jpg"]))
        self.assertTrue(any(x.startswith("-GPSLatitude=") for x in written["IMG_1.jpg"]))
        self.assertEqual(r["written"], 3)
        self.assertEqual(r["failed"], 0)
        self.assertEqual(a.read_bytes(), c.read_bytes())       # the copies stay identical

    def test_failure_is_reported(self):
        a, b, c, v, _ = self.setup_library()
        et = FakeExifTool({}, fail={"IMG_2.jpg"})
        r = metadata.fix_dates(self.photos, [], "Europe/London", False, None, et)
        self.assertEqual(r["failed"], 1)

    def test_moved_photos_matched_by_unique_name(self):
        moved = self.make("2017/Trip/IMG-20171122-WA0002.jpg", b"wa")      # photo moved out of the album
        self.make("2017/Other/IMG_0001.jpg", b"one")                       # two different IMG_0001.jpg
        self.make("2018/Other/IMG_0001.jpg", b"another")
        self.make("2019/X/IMG_0002.jpg", b"two")                           # one file, two sidecar dates
        album = self.photos / "Trip 2017"
        sidecar(album / "IMG-20171122-WA0002.jpg.supplemental-metadata.json", "IMG-20171122-WA0002.jpg",
                1511352000)                                                   # 2017-11-22, as in the name
        sidecar(album / "IMG_0001.jpg.supplemental-metadata.json", "IMG_0001.jpg")
        sidecar(album / "IMG_0002.jpg.supplemental-metadata.json", "IMG_0002.jpg", TS_SUMMER)
        sidecar(self.photos / "Photos from 2019/IMG_0002.jpg.supplemental-metadata.json", "IMG_0002.jpg", TS_WINTER)
        et = FakeExifTool()
        r = metadata.fix_dates(self.photos, [], "Europe/London", False, None, et)
        self.assertEqual([p for p, _ in et.written], [moved])
        self.assertEqual(r["matched_by_name_elsewhere"], 1)
        self.assertEqual(r["names_ambiguous"], 2)

    def test_doubtful_dates_take_the_album_date(self):
        TS_COPY = 1625844347                                                 # 2021-07-09: a copy date
        cam = {}
        for i, (n, stamp) in enumerate([("C1.jpg", "2019:09:10 10:00:00"), ("C2.jpg", "2019:09:12 10:00:00"),
                                        ("C3.jpg", "2019:09:14 10:00:00")]):
            cam[self.make(f"2019/Trip/Town/{n}", bytes([i]))] = {"DateTimeOriginal": stamp}
        a = self.make("2019/Trip/Town/A.jpg", b"a")
        b = self.make("2019/Trip/Town/B.jpg", b"b")
        sidecar(self.photos / "2019/Trip/Town/A.jpg.supplemental-metadata.json", "A.jpg", TS_COPY + 5)
        sidecar(self.photos / "2019/Trip/Town/B.jpg.supplemental-metadata.json", "B.jpg", TS_COPY)
        # Album without its own camera dates: falls back to the parent folder (2019/Trip).
        c = self.make("2019/Trip/Beach/D.jpg", b"d")
        sidecar(self.photos / "2019/Trip/Beach/D.jpg.supplemental-metadata.json", "D.jpg", TS_COPY)
        # Date in the file name agrees with Takeout: trusted, although the folder says 2014.
        w = self.make("2014/Misc/IMG-20200908-WA0000.jpg", b"w")
        sidecar(self.photos / "2014/Misc/IMG-20200908-WA0000.jpg.supplemental-metadata.json",
                "IMG-20200908-WA0000.jpg", 1599554644)                      # 2020-09-08
        # Nothing dated in that year anywhere up to the year folder: left undated.
        n = self.make("2012/Misc/N.jpg", b"n")
        sidecar(self.photos / "2012/Misc/N.jpg.supplemental-metadata.json", "N.jpg", TS_COPY)
        # Takeout year folder: never second-guessed.
        t = self.make("Photos from 2021/T.jpg", b"t")
        sidecar(self.photos / "Photos from 2021/T.jpg.supplemental-metadata.json", "T.jpg", TS_COPY)

        et = FakeExifTool(cam)
        report = self.cfg.state_dir / "r.csv"
        r = metadata.fix_dates(self.photos, [], "Europe/London", False, report, et)
        w_args = {p.name: args for p, args in et.written}
        self.assertIn("-DateTimeOriginal=2019:09:12 10:00:00", w_args["B.jpg"])      # median, first in order
        self.assertIn("-DateTimeOriginal=2019:09:12 10:00:01", w_args["A.jpg"])      # keeps the order
        self.assertIn("-DateTimeOriginal=2019:09:12 10:00:00", w_args["D.jpg"])      # from the parent folder
        self.assertIn("-DateTimeOriginal=2020:09:08 09:44:04", w_args["IMG-20200908-WA0000.jpg"])
        self.assertIn("-DateTimeOriginal=2021:07:09 16:25:47", w_args["T.jpg"])
        self.assertNotIn("N.jpg", w_args)
        self.assertEqual(r["album_dates"], 3)
        self.assertEqual(r["no_album_date"], 1)
        text = report.read_text()
        self.assertIn("album date: median of 3 camera dates in 2019/Trip/Town", text)
        self.assertIn("album date: median of 3 camera dates in 2019/Trip ", text)
        self.assertIn("no-album-date", text)

    def test_name_dates(self):
        self.assertEqual(metadata.name_dates("IMG_20170903_141557.jpg"), {"2017-09-03"})
        self.assertEqual(metadata.name_dates("1570039969956.jpg"), {"2019-10-02"})
        self.assertEqual(metadata.name_dates("HQ25.JPG"), set())
        self.assertIsNone(metadata.folder_year(Path("Photos from 2019/a.jpg")))
        self.assertEqual(metadata.folder_year(Path("2019/Trip/a.jpg")), 2019)

    def test_excluded_folder_untouched(self):
        self.make("MobileBackup/IMG_9.jpg")
        sidecar(self.photos / "MobileBackup/IMG_9.jpg.json", "IMG_9.jpg")
        et = FakeExifTool()
        r = metadata.fix_dates(self.photos, ["MobileBackup"], "Europe/London", False, None, et)
        self.assertEqual(r["sidecars_matched"], 0)


@unittest.skipUnless(shutil.which("exiftool"), "exiftool not installed")
class RealExifTool(TempCase):
    """Runs only where exiftool is installed (in the container image)."""

    def test_round_trip(self):
        jpg = self.photos / "Album" / "IMG_1.jpg"
        jpg.parent.mkdir()
        # A minimal valid JPEG made by exiftool itself is not possible; use Pillow-free bytes:
        jpg.write_bytes(bytes.fromhex(
            "ffd8ffe000104a46494600010100000100010000ffdb004300080606070605080707070909080a0c140d0c0b0b0c1912130f"
            "141d1a1f1e1d1a1c1c20242e2720222c231c1c2837292c30313434341f27393d38323c2e333432ffc0000b080001000101011100"
            "ffc4001f0000010501010101010100000000000000000102030405060708090a0bffc400b5100002010303020403050504040000"
            "017d01020300041105122131410613516107227114328191a1082342b1c11552d1f02433627282090a161718191a25262728292a"
            "3435363738393a434445464748494a535455565758595a636465666768696a737475767778797a838485868788898a9293949596"
            "9798999aa2a3a4a5a6a7a8a9aab2b3b4b5b6b7b8b9bac2c3c4c5c6c7c8c9cad2d3d4d5d6d7d8d9dae1e2e3e4e5e6e7e8e9eaf1f2"
            "f3f4f5f6f7f8f9faffda0008010100003f00fbd3ffd9"))
        sidecar(jpg.parent / "IMG_1.jpg.supplemental-metadata.json", "IMG_1.jpg", lat=54.6, lon=-5.9)
        r = metadata.fix_dates(self.photos, [], "Europe/London", False, None)
        self.assertEqual(r["written"], 1, r)
        out = subprocess.run(["exiftool", "-s3", "-DateTimeOriginal", str(jpg)], capture_output=True, text=True)
        self.assertEqual(out.stdout.strip(), "2018:07:01 13:00:00")
        self.assertFalse((jpg.parent / "IMG_1.jpg_original").exists())


if __name__ == "__main__":
    unittest.main()
