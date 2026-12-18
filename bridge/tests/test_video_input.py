"""CPU-only checks for video sampling; run with unittest discover."""
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
import sys

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from esop_bridge import align
from esop_bridge.align import Reporter, Stopped, extract_video


class VideoInputTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.video = self.root / "input.avi"
        writer = cv2.VideoWriter(str(self.video), cv2.VideoWriter_fourcc(*"MJPG"), 10, (64, 48))
        self.assertTrue(writer.isOpened())
        for i in range(30):
            writer.write(np.full((48, 64, 3), i * 7, np.uint8))
        writer.release()

    def tearDown(self):
        self.temp.cleanup()

    def test_sampling_limit_and_fresh_runs(self):
        rep = Reporter(None)
        frames = extract_video(self.video, self.root / "dataset", 2, 3, rep)
        self.assertEqual(len(list(frames.glob("*.jpg"))), 3)
        means = [cv2.imread(str(p)).mean() for p in sorted(frames.glob("*.jpg"))]
        self.assertTrue(np.allclose(means, [0, 35, 70], atol=2), means)
        self.assertEqual(rep.state["videoprogress"], 1)
        self.assertEqual(frames, self.root / "dataset" / "_video_frames")
        (frames / "keep.txt").write_text("not ours")
        other = extract_video(self.video, self.root / "dataset", 2, 0, Reporter(None))
        self.assertEqual(frames, other)
        self.assertEqual(len(list(other.glob("*.jpg"))), 6)
        extract_video(self.video, self.root / "dataset", 2, 2, Reporter(None))
        self.assertEqual(len(list(frames.glob("*.jpg"))), 2)  # no stale frames
        self.assertTrue((frames / "keep.txt").exists())

    def test_truncation_is_reported(self):
        rep = Reporter(None)
        extract_video(self.video, self.root / "dataset", 2, 3, rep)
        self.assertIn("max frames reached", rep.state["message"])
        extract_video(self.video, self.root / "dataset", 2, 6, rep)  # exactly all of them
        self.assertNotIn("max frames reached", rep.state["message"])

    def test_non_ascii_paths(self):
        video = self.root / "città ñ" / "vidéo.avi"
        video.parent.mkdir()
        shutil.copy(self.video, video)
        frames = extract_video(video, video.parent / "dàtaset", 2, 0, Reporter(None))
        self.assertEqual(len(list(frames.glob("*.jpg"))), 6)

    def test_stop_is_latched(self):
        rep = Reporter(None)
        seq = [1]
        rep.ctl = SimpleNamespace(commands=SimpleNamespace(seq=lambda: seq[0],
                                                           read=lambda: {"cmd": "stop", "seq": 1}))
        rep._last_cmd = 0
        self.assertTrue(rep.stop_requested())
        self.assertTrue(rep.stop_requested())

    def test_sampling_above_source_does_not_duplicate(self):
        frames = extract_video(self.video, self.root / "dataset", 100, 0, Reporter(None))
        self.assertEqual(len(list(frames.glob("*.jpg"))), 30)

    def test_cancel_during_decode(self):
        rep = Reporter(None)
        checks = [0]
        def stop():
            checks[0] += 1
            return checks[0] > 4
        rep.stop_requested = stop
        with self.assertRaises(Stopped):
            extract_video(self.video, self.root / "dataset", 10, 0, rep)
        self.assertEqual(len(list((self.root / "dataset").rglob("*.jpg"))), 4)

    def test_reject_invalid_settings_and_bad_media(self):
        for rate in [0, -1, float("nan"), float("inf")]:
            with self.assertRaises(ValueError):
                extract_video(self.video, self.root / "dataset", rate, 0, Reporter(None))
        bad = self.root / "bad.mp4"
        bad.write_bytes(b"not a movie")
        with self.assertRaises(ValueError):
            extract_video(bad, self.root / "dataset", 2, 0, Reporter(None))
        with self.assertRaises(ValueError):
            extract_video(self.video, self.root / "dataset", 2, 1, Reporter(None))


class VideoAlignTests(unittest.TestCase):
    """main() end to end with a fake engine in place of the SfM run and the model steps."""

    setUp = VideoInputTests.setUp
    tearDown = VideoInputTests.tearDown

    def run_main(self, *extra):
        """Returns (engine args or None if SfM was skipped, every status update)."""
        engine, updates = [None], []
        update = Reporter.update

        def spy(rep, force=False, **kw):
            update(rep, force, **kw)
            updates.append(dict(rep.state))

        def fake_engine(exe, images, ws, a, rep):
            engine[0] = SimpleNamespace(images=images, sequence=a.sequence)
            (ws / "sparse" / "0").mkdir(parents=True, exist_ok=True)
            (ws / "sparse" / "0" / "images.bin").write_bytes(bytes(8))
            return 0

        model = SimpleNamespace(images={}, cameras={}, points=SimpleNamespace(ids=[], error=[]))
        with mock.patch.object(align, "run_spirula", fake_engine), \
                mock.patch.object(align, "find_engine", lambda *a: "spirula-sfm"), \
                mock.patch.object(align.cio, "read_model", lambda d: model), \
                mock.patch.object(align.cio, "write_model", lambda *a: None), \
                mock.patch.object(align, "undistort", lambda *a: None), \
                mock.patch.object(align, "write_previews", lambda *a: None), \
                mock.patch.object(align.time, "sleep", lambda s: None), \
                mock.patch.object(Reporter, "update", spy):
            code = align.main(["--video", str(self.video), "--out", str(self.root / "dataset"), *extra])
        self.assertEqual(code, 0)
        return engine[0], updates

    def test_video_runs_sequential_and_progress_restarts(self):
        engine, updates = self.run_main()
        self.assertTrue(engine.sequence)
        self.assertEqual(engine.images, self.root / "dataset" / "_video_frames")
        first_sfm = next(u for u in updates if u["phase"] == "sfm")
        self.assertEqual((first_sfm["progress"], first_sfm["stage"]), (0.0, ""))
        self.assertEqual((first_sfm["videoprogress"], first_sfm["frames"]), (1.0, 6))
        self.assertEqual(updates[-1]["phase"], "done")

    def test_reuse_sfm_only_for_the_same_frames(self):
        self.run_main()
        self.assertIsNone(self.run_main("--reuse-sfm")[0])
        self.assertIsNotNone(self.run_main("--reuse-sfm", "--sample-fps", "5")[0])
        self.assertIsNone(self.run_main("--reuse-sfm", "--sample-fps", "5")[0])


if __name__ == "__main__":
    unittest.main()
