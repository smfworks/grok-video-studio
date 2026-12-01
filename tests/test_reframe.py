"""vstudio_reframe: vertical blur-fill and letterbox keep the whole master, 30 fps CFR, audio intact."""
import io, json, subprocess, sys, tempfile, unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import vstudio_reframe as R
from vstudio_media import probe


def ff(*args):
    subprocess.run(["ffmpeg", "-y", "-v", "error", *args], check=True)


def frame(path, t=1.0):
    info = probe(path)
    w, h = info["video"]["width"], info["video"]["height"]
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(t), "-i", str(path), "-frames:v", "1",
                          "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 3).astype(int)


def nb_frames(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0",
                          "-show_entries", "stream=nb_read_frames,r_frame_rate,avg_frame_rate,color_space",
                          "-of", "json", str(path)], capture_output=True, text=True, check=True).stdout
    return json.loads(out)["streams"][0]


def make_master(path, w=1920, h=804, fps=24, dur=3, audio=True):
    """Red left third, green middle, blue right third, white edge columns: any crop shows up."""
    vf = (f"color=c=green:s={w}x{h}:r={fps}:d={dur},"
          f"drawbox=x=0:y=0:w={w // 3}:h={h}:color=red:t=fill,"
          f"drawbox=x={2 * w // 3}:y=0:w={w // 3}:h={h}:color=blue:t=fill,"
          f"drawbox=x=0:y=0:w=6:h={h}:color=white:t=fill,"
          f"drawbox=x={w - 6}:y=0:w=6:h={h}:color=white:t=fill,format=yuv420p")
    args = ["-f", "lavfi", "-i", vf]
    if audio:
        args += ["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=44100:duration={dur}", "-c:a", "aac"]
    ff(*args, "-c:v", "libx264", "-crf", "12", str(path))


class Vertical(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.td = tempfile.TemporaryDirectory()
        cls.d = Path(cls.td.name)
        cls.master = cls.d / "m.mp4"
        make_master(cls.master)
        cls.out = cls.d / "v.mp4"
        cls.meta = R.vertical(cls.master, cls.out)

    @classmethod
    def tearDownClass(cls):
        cls.td.cleanup()

    def test_size_fps_cfr_audio(self):
        info = probe(self.out)
        self.assertEqual((info["video"]["width"], info["video"]["height"]), (1080, 1920))
        self.assertEqual(info["video"]["fps"], 30.0)
        s = nb_frames(self.out)
        self.assertEqual(s["r_frame_rate"], "30/1")
        self.assertEqual(s["avg_frame_rate"], "30/1")
        self.assertEqual(int(s["nb_read_frames"]), 90)  # 3 s at 30 fps, none dropped or duplicated beyond cfr
        self.assertEqual(s["color_space"], "bt709")
        self.assertEqual(info["audio"]["sample_rate"], 48000)
        self.assertAlmostEqual(info["duration"], 3.0, delta=0.1)

    def test_band_is_full_width_and_uncropped(self):
        self.assertEqual(self.meta["band_height"], 452)  # 1080 * 804 / 1920 = 452.25 -> even
        f = frame(self.out)
        y = self.meta["band_y"]
        mid = f[y + self.meta["band_height"] // 2]
        self.assertTrue((mid[:2].min(axis=0) > 200).all(), "white edge column missing on the left")
        self.assertTrue((mid[-2:].min(axis=0) > 200).all(), "white edge column missing on the right")
        self.assertGreater(mid[100][0], 200); self.assertLess(mid[100][2], 60)     # red third
        self.assertGreater(mid[540][1], 100); self.assertLess(mid[540][0], 60)     # green middle
        self.assertGreater(mid[980][2], 200); self.assertLess(mid[980][0], 60)     # blue third

    def test_fill_is_blurred_dark_copy(self):
        f = frame(self.out)
        band_mean = f[self.meta["band_y"]:self.meta["band_y"] + 452].mean()
        top, bottom = f[:self.meta["band_y"] - 10], f[self.meta["band_y"] + 462:]
        for fill in (top, bottom):
            self.assertLess(fill.mean(), band_mean * 0.85, "fill must be darker than the band")
            self.assertGreater(fill.mean(), 20, "fill must still show the footage, not pure black")
            # blurred: no hard red/blue split like the band has
            row = fill[fill.shape[0] // 2]
            self.assertLess(np.abs(np.diff(row[:, 0])).max(), 60)

    def test_dim_range_and_dim_control(self):
        with self.assertRaises(ValueError):
            R.vertical(self.master, self.d / "bad.mp4", dim=1.0)
        o = self.d / "dim.mp4"; R.vertical(self.master, o, dim=0.9)
        f1, f2 = frame(self.out), frame(o)
        self.assertLess(f2[:700].mean(), f1[:700].mean())

    def test_no_audio_master(self):
        m = self.d / "noaudio.mp4"; make_master(m, audio=False)
        o = self.d / "noaudio_v.mp4"; R.vertical(m, o)
        self.assertIsNone(probe(o)["audio"])

    def test_tall_source_rejected(self):
        m = self.d / "tall.mp4"; make_master(m, w=1080, h=1920, audio=False)
        with self.assertRaises(ValueError):
            R.vertical(m, self.d / "x.mp4")

    def test_square_aspect(self):
        o = self.d / "sq.mp4"; meta = R.vertical(self.master, o, aspect="1x1")
        info = probe(o)
        self.assertEqual((info["video"]["width"], info["video"]["height"]), (1080, 1080))
        self.assertEqual(meta["band_height"], 452)


class Letterbox(unittest.TestCase):
    def test_letterbox_16x9(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td); m = d / "m.mp4"; make_master(m); o = d / "l.mp4"
            R.letterbox(m, o)
            info = probe(o)
            self.assertEqual((info["video"]["width"], info["video"]["height"]), (1920, 1080))
            self.assertEqual(int(nb_frames(o)["nb_read_frames"]), 90)
            f = frame(o)
            bar = (1080 - 804) // 2
            self.assertLess(f[:bar - 4].max(), 20); self.assertLess(f[-(bar - 4):].max(), 20)  # black bars
            mid = f[540]
            self.assertTrue((mid[:2].min(axis=0) > 200).all() and (mid[-2:].min(axis=0) > 200).all())  # full width kept


class Cli(unittest.TestCase):
    def test_cli_json_and_error(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td); m = d / "m.mp4"; make_master(m, dur=1); o = d / "o.mp4"
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(R.main(["vertical", str(m), str(o)]), 0)
            j = json.loads(buf.getvalue())
            self.assertEqual((j["width"], j["height"], j["fps"]), (1080, 1920, 30.0))
            err = io.StringIO()
            with redirect_stderr(err):
                self.assertEqual(R.main(["vertical", str(d / "missing.mp4"), str(o)]), 1)
            self.assertIn("error:", err.getvalue())


if __name__ == "__main__":
    unittest.main()
