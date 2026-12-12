import unittest
from pathlib import Path

from photosync import albums, cli, config
from helpers import TempCase


class AlbumNames(unittest.TestCase):
    def test_rules(self):
        ex = {"MobileBackup"}
        self.assertEqual(albums.album_for(Path("2018/Oslo"), ex), "Oslo 2018")
        self.assertEqual(albums.album_for(Path("2018/Oslo/Day 2"), ex), "Oslo 2018")
        self.assertEqual(albums.album_for(Path("2024/Vienna 2024"), ex), "Vienna 2024")
        self.assertEqual(albums.album_for(Path("2018"), ex), "")
        self.assertEqual(albums.album_for(Path("Photos from 2019"), ex), "")
        self.assertEqual(albums.album_for(Path("Vienna 2024/Day 1"), ex), "Vienna 2024")
        self.assertIsNone(albums.album_for(Path("MobileBackup/Phone/DCIM"), ex))
        self.assertIsNone(albums.album_for(Path("@eaDir/x"), ex))
        self.assertEqual(albums.album_for(Path("."), ex), "")

    def test_clean_name(self):
        self.assertEqual(albums.clean_name("Sam_s 17th"), "Sam's 17th")
        self.assertEqual(albums.clean_name("Sam_s and Alex_s wedding"), "Sam's and Alex's wedding")
        self.assertEqual(albums.clean_name("Trip_ "), "Trip")
        self.assertEqual(albums.clean_name("Two  spaces"), "Two spaces")

    def test_folder_for_album(self):
        known = {"Oslo 2018": "2018/Oslo"}
        self.assertEqual(albums.folder_for_album("Oslo 2018", known), "2018/Oslo")
        self.assertEqual(albums.folder_for_album("Rome 2027", known), "2027/Rome")
        self.assertEqual(albums.folder_for_album("Memes", known), "Memes")
        self.assertEqual(albums.folder_for_album("What? A/B trip.", known), "What- A-B trip")


class PlanFile(TempCase):
    def test_build_and_round_trip(self):
        self.make("2018/Oslo/a.jpg")
        self.make("2018/Oslo/Day 2/b.jpg")
        self.make("2018/loose.jpg")
        self.make("2018/Oslo/notes.json")
        self.make("MobileBackup/c.jpg")
        self.make("@eaDir/thumb.jpg")
        rows = albums.build_plan(self.photos, ["MobileBackup"])
        self.assertEqual([(r.folder, r.album, r.files) for r in rows],
                         [("2018", "", 1), ("2018/Oslo", "Oslo 2018", 1),
                          ("2018/Oslo/Day 2", "Oslo 2018", 1)])
        albums.write_plan(rows, self.cfg.plan_file)
        again = albums.read_plan(self.cfg.plan_file)
        self.assertEqual([r.__dict__ for r in again], [r.__dict__ for r in rows])
        self.assertEqual(albums.album_folder_map(rows), {"Oslo 2018": "2018/Oslo"})

    def test_read_plan_rejects_bad_values(self):
        self.cfg.plan_file.parent.mkdir(parents=True)
        self.cfg.plan_file.write_text("folder,album,files,size_mb,action\nx,A,1,1,maybe\n")
        with self.assertRaises(ValueError):
            albums.read_plan(self.cfg.plan_file)
        self.cfg.plan_file.write_text("folder,album,files,size_mb,action\nx,A/B,1,1,upload\n")
        with self.assertRaises(ValueError):
            albums.read_plan(self.cfg.plan_file)

    def test_plan_command_keeps_edits(self):
        self.make("2018/Oslo/a.jpg")
        conf = self.tmp / "photosync.toml"
        conf.write_text(f'photos_dir = "{self.photos}"\nstate_dir = "{self.cfg.state_dir}"\n'
                        f'work_dir = "{self.cfg.work_dir}"\n')
        self.assertEqual(cli.main(["--config", str(conf), "plan"]), 0)
        rows = albums.read_plan(self.cfg.plan_file)
        rows[0].album, rows[0].action = "Norway 2018", "skip"
        albums.write_plan(rows, self.cfg.plan_file)
        self.make("2019/Paris/b.jpg")
        self.assertEqual(cli.main(["--config", str(conf), "plan"]), 0)
        rows = {r.folder: r for r in albums.read_plan(self.cfg.plan_file)}
        self.assertEqual((rows["2018/Oslo"].album, rows["2018/Oslo"].action), ("Norway 2018", "skip"))
        self.assertEqual(rows["2019/Paris"].album, "Paris 2019")


class Settings(TempCase):
    def test_sections_and_unknown_keys(self):
        f = self.tmp / "c.toml"
        f.write_text('[upload]\ndaily_request_budget = 5000\n[paths]\nphotos_dir = "/x"\n')
        cfg = config.load(f)
        self.assertEqual(cfg.daily_request_budget, 5000)
        self.assertEqual(cfg.photos_dir, Path("/x"))
        f.write_text("daily_request_budjet = 5000\n")
        with self.assertRaises(ValueError):
            config.load(f)
        f.write_text("daily_request_budget = 20000\n")
        with self.assertRaises(ValueError):
            config.load(f)
        f.write_text('run_at = "25:00"\n')
        with self.assertRaises(ValueError):
            config.load(f)

    def test_example_file_matches_defaults(self):
        example = Path(__file__).resolve().parent.parent / "config.example.toml"
        self.assertEqual(config.load(example), config.Config())

    def test_jobs_off_by_default(self):
        cfg = config.Config()
        self.assertFalse(cfg.run_upload_in_daemon)
        self.assertFalse(cfg.run_fetch_in_daemon)


if __name__ == "__main__":
    unittest.main()
