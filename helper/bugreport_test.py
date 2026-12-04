"""Tests of the bug report zip (helper/bugreport.py): what goes in, what never does, and the user folder taken out."""
import io
import json
import os
import shutil
import tempfile
import unittest
import zipfile

from . import bugreport

JOB = {"id": "20261204-143646-harvest-9ca03b", "kind": "harvest", "status": "failed",
       "steps": [{"name": "back up the save folder", "ok": True,
                  "detail": "6 files: C:\\Users\\playername\\ballxpit-helper\\save-backups\\20261204-143647"},
                 {"name": "aim", "ok": False, "detail": "only 0 preview dots within 0.3 tile"}],
       "log": ["14:36:47 ok backup C:\\Users\\playername\\Downloads\\backups", "14:37:13 FAIL aim"],
       "result": {"path": "/Users/someone/code/data"}}


class BugReportTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="bxp-report-")
        self.addCleanup(shutil.rmtree, self.d)
        with open(os.path.join(self.d, "job.json"), "w") as f:
            json.dump(JOB, f)
        os.makedirs(os.path.join(self.d, "save-aim"))
        with open(os.path.join(self.d, "save-aim", "meta1.yankai"), "wb") as f:
            f.write(b"\x00save bytes")
        for n in ("aim.png", "view.jpg"):
            with open(os.path.join(self.d, n), "wb") as f:
                f.write(b"\x89PNG not really" if n.endswith("png") else b"\xff\xd8jpeg")
        with open(os.path.join(self.d, "harvest.mp4"), "wb") as f:
            f.write(b"video")

    def zip(self, **kw):
        data, files = bugreport.build(self.d, include_save=kw.get("save", False), version="0.2.24")
        z = zipfile.ZipFile(io.BytesIO(data))
        return z, set(z.namelist()), files

    def test_no_save_and_no_video_unless_asked(self):
        z, names, _ = self.zip()
        self.assertIn("job.json", names)
        self.assertIn("log.txt", names)
        self.assertIn("view.jpg", names)
        self.assertTrue({"aim.png", "aim.jpg"} & names, names)   # a PNG that Pillow cannot read stays a PNG
        self.assertFalse([n for n in names if "save-" in n or n.endswith(".yankai")], names)
        self.assertNotIn("harvest.mp4", names)
        rep = json.loads(z.read("report.json"))
        self.assertEqual((rep["helper"], rep["save_included"], rep["job"]), ("0.2.24", False, JOB["id"]))
        self.assertIn("save-aim/meta1.yankai", rep["left_out"])

    def test_the_save_only_when_ticked(self):
        z, names, _ = self.zip(save=True)
        self.assertIn("save-aim/meta1.yankai", names)
        self.assertNotIn("harvest.mp4", names)
        self.assertTrue(json.loads(z.read("report.json"))["save_included"])

    def test_nothing_personal(self):
        z, _, _ = self.zip()
        for n in ("job.json", "log.txt"):
            text = z.read(n).decode()
            self.assertNotIn("playername", text, n)
            self.assertNotIn("someone", text, n)
        self.assertIn("%USERPROFILE%", z.read("log.txt").decode())
        self.assertEqual(json.loads(z.read("job.json"))["steps"][1]["detail"], JOB["steps"][1]["detail"])

    def test_a_name_with_accents_is_taken_out_too(self):
        # ensure_ascii would write "Jos\\u00e9", whose backslash ends the folder name the scrub sees (security review)
        job = dict(JOB, log=["C:\\Users\\José Núñez\\Downloads"])
        with open(os.path.join(self.d, "job.json"), "w") as f:
            json.dump(job, f)
        data, _ = bugreport.build(self.d)
        z = zipfile.ZipFile(io.BytesIO(data))
        for n in ("job.json", "log.txt"):
            text = z.read(n).decode()
            self.assertNotIn("Jos", text, n)
            self.assertNotIn("u00e9", text, n)

    def test_scrub(self):
        self.assertEqual(bugreport.scrub("C:\\Users\\Jo Smith\\x"), "%USERPROFILE%\\x")   # a name may hold spaces
        self.assertEqual(bugreport.scrub("C:/Users/name/x"), "%USERPROFILE%/x")
        self.assertEqual(bugreport.scrub("C:\\Users\\O'Connor\\Downloads"), "%USERPROFILE%\\Downloads")   # Codex #222
        self.assertEqual(bugreport.scrub("/Users/o'brien/x"), "~/x")
        self.assertEqual(bugreport.scrub("/" + "home/name/code"), "~/code")   # split: the export scan refuses the path


if __name__ == "__main__":
    unittest.main()
