"""Tests for rationale number checks and creative zoom (python3 -m unittest discover -s code/tests). No API calls."""
import csv
import json
import sys
import unittest
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE))

from agent import creative as C, numbers as N, planner as P, tools as T  # noqa: E402

DATA = CODE.parent / "dataset"
SAMPLE_REQ = T.load_requests(str(DATA / "sample_marketing_requests.csv"))
with open(DATA / "sample_output.csv", newline="", encoding="utf-8") as f:
    GOLD = {r["case_id"]: {k: (json.loads(v) if k.endswith("_json") else v) for k, v in r.items()} for r in csv.DictReader(f)}


class RationaleNumbers(unittest.TestCase):
    def test_worked_sample_rationales_pass(self):
        # every worked rationale published by the organisers must pass (no false positives)
        bad = {}
        for cid, row in GOLD.items():
            issues = N.check_rationale(row["rationale"], P.build_evidence(SAMPLE_REQ[cid]), row)
            if issues:
                bad[cid] = issues
        self.assertEqual(bad, {})

    def test_one_cent_error_is_caught(self):
        row = GOLD["case_01"]
        ev = P.build_evidence(SAMPLE_REQ["case_01"])
        text = "Fund ad_13 in Seattle at $3.34 per first order."  # true value is $3.33
        self.assertEqual(N.check_rationale(text, ev, row), ["$3.34"])
        self.assertEqual(N.check_rationale("Fund ad_13 in Seattle at $3.33 per first order.", ev, row), [])

    def test_wrong_rate_is_caught(self):
        row = GOLD["case_01"]
        ev = P.build_evidence(SAMPLE_REQ["case_01"])
        self.assertEqual(N.check_rationale("Its uninstall rate is 6.8%.", ev, row), ["6.8%"])

    def test_rounded_figure_accepted(self):
        row = GOLD["case_01"]
        ev = P.build_evidence(SAMPLE_REQ["case_01"])
        self.assertEqual(N.check_rationale("About $3 per order and $15 unallocated.", ev, row), [])


class Zoom(unittest.TestCase):
    class FakeVision:
        vision_model = "fake"

        def __init__(self):
            self.sizes = []

        def chat(self, messages, **kw):
            import base64
            import io
            from PIL import Image
            url = messages[0]["content"][1]["image_url"]["url"]
            self.sizes.append(Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))).size)
            return {"content": "[unreadable]"}, {}

    def setUp(self):
        C._DESC_CACHE = Path("/tmp/zoom_test_cache")
        import shutil
        shutil.rmtree(C._DESC_CACHE, ignore_errors=True)

    def test_video_frame_zoom_enlarges_native_pixels(self):
        fake = self.FakeVision()
        r = C.zoom_creative(fake, "ad_68", {"x0": 0, "y0": 0.6, "x1": 1, "y1": 1}, at_s=2)
        self.assertEqual(r["native_size"], [360, 450])
        self.assertEqual(r["enlarged"], 3)
        self.assertEqual(fake.sizes, [(1080, 540)])

    def test_bad_region_rejected(self):
        self.assertIn("error", C.zoom_creative(None, "ad_68", {"x0": 0.5, "y0": 0.5, "x1": 0.51, "y1": 0.51}, at_s=1))
        self.assertIn("error", C.zoom_creative(None, "ad_68", {"x0": 0}, at_s=1))

    def test_images_sent_in_high_detail(self):
        self.assertEqual(C.DETAIL, "high")


if __name__ == "__main__":
    unittest.main()
