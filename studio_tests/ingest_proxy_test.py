"""Review proxy tests using only temporary fixtures. No live library or service."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine


class ReviewProxy(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory(prefix="ingest-proxy-"))
        self.folder = Path(root).resolve()
        self.enterContext(patch.dict(os.environ, {"ATLAS_SOFTWARE": "0"}))
        self.enterContext(patch.object(engine.sys, "platform", "darwin"))
        self.source = self.folder/"test.mov"
        self.source.write_bytes(b"test fixture")
        self.out = self.folder/"proxy.mp4"
        self.source_meta = dict(kind="video", width=2160, height=3840, index=0, duration=4.,
                                codec="hevc", pixFmt="yuv420p", fps=59.94, hasAudio=True,
                                brand="qt", rotation=270, transfer="bt709", matrix="bt709",
                                primaries="bt709")
        self.result_meta = dict(self.source_meta, codec="h264", width=360, height=640,
                                fps=12., rotation=0)
        self.commands = []

    def simulate(self, broken=None, fast=False, mutate=False):
        def run(cmd, _timeout):
            self.commands.append(cmd)
            Path(cmd[-1]).write_bytes(b"new proxy")
            if mutate:
                self.source.write_bytes(b"different")
            if isinstance(broken, BaseException) and len(self.commands) == 1:
                raise broken

        def probe(path):
            if path == self.source:
                return self.source_meta
            if isinstance(broken, dict) and len(self.commands) == 1:
                return dict(self.result_meta, **broken)
            return self.result_meta

        with patch.object(engine, "probe", probe), patch.object(engine, "_run", run):
            engine.proxy(self.source, self.out, fast=fast, hardware=True)

    def test_vt_scales_after_resampling_and_preserves_rotation(self):
        self.simulate()
        cmd, = self.commands
        self.assertIn("h264_videotoolbox", cmd)
        self.assertIn("videotoolbox_vld", cmd)
        self.assertIn("fps=12:start_time=0:round=near,scale_vt=w=640:h=360,hwdownload,"
                      "format=nv12,setsar=1,transpose=clock", cmd[cmd.index("-vf")+1])
        self.assertEqual(self.out.read_bytes(), b"new proxy")

    def test_hdr_keeps_linear_tone_mapping(self):
        self.source_meta.update(pixFmt="yuv420p10le", matrix="bt2020nc", primaries="bt2020")
        for transfer in ("arib-std-b67", "smpte2084"):
            self.source_meta.update(transfer=transfer)
            self.commands.clear()
            self.simulate()
            cmd, = self.commands
            vf = cmd[cmd.index("-vf")+1]
            self.assertNotIn("scale_vt", vf)
            self.assertIn("tonemap=mobius", vf)
            self.assertIn("zscale=t=bt709", vf)
            for tag in ("-colorspace", "-color_trc", "-color_primaries"):
                self.assertEqual(cmd[cmd.index(tag)+1], "bt709")

    def test_partial_tail_preserves_video_and_audio_coverage(self):
        self.source_meta.update(duration=60.776667)
        self.result_meta.update(duration=60.833333)
        self.simulate()
        cmd, = self.commands
        self.assertIn("trim=end_frame=730", cmd[cmd.index("-vf")+1])
        self.assertIn("atrim=duration=60.776667", cmd)
        self.commands.clear()
        self.simulate(broken=dict(duration=60.75))
        self.assertIn("libx264", self.commands[-1])

    def test_incompatible_or_unavailable_hardware_falls_back(self):
        for broken in (RuntimeError("no hardware"), subprocess.TimeoutExpired("ffmpeg", 90),
                       dict(duration=1.), dict(width=180), dict(hasAudio=False), dict(rotation=90),
                       dict(fps=8.), dict(pixFmt="yuv420p10le"), dict(matrix="bt2020nc")):
            with self.subTest(broken=broken):
                self.commands.clear()
                self.simulate(broken=broken)
                vt, sw = self.commands
                self.assertIn("h264_videotoolbox", vt)
                self.assertIn("libx264", sw)
                self.assertNotEqual(vt[-1], sw[-1])
                self.assertEqual(self.out.read_bytes(), b"new proxy")

    def test_decoder_failure_falls_back_to_full_software(self):
        def run(cmd, _timeout):
            self.commands.append(cmd)
            if "-hwaccel" in cmd:
                raise RuntimeError("unsupported decoder")
            Path(cmd[-1]).write_bytes(b"CPU")
        with patch.object(engine, "probe", side_effect=[self.source_meta, self.result_meta]), \
                patch.object(engine, "_run", run):
            engine.proxy(self.source, self.out, hardware=True)
        self.assertEqual(self.out.read_bytes(), b"CPU")
        self.assertNotIn("-hwaccel", self.commands[-1])
        self.assertIn("libx264", self.commands[-1])

    def test_software_override_and_fast_cadence(self):
        with patch.dict(os.environ, {"ATLAS_SOFTWARE":"1"}):
            self.simulate(fast=True)
        cmd, = self.commands
        self.assertNotIn("-hwaccel", cmd)
        self.assertIn("libx264", cmd)
        self.assertIn("fps=6:", cmd[cmd.index("-vf")+1])

    def test_same_source_changed_source_and_all_attempts_failing(self):
        for path in (self.source, self.folder/"link", self.folder/"hard"):
            if path.name == "link":
                path.symlink_to(self.source)
            elif path.name == "hard":
                os.link(self.source, path)
            with self.assertRaises(ValueError):
                engine.proxy(self.source, path, hardware=True)
        self.out.write_bytes(b"keep existing")
        with patch.object(engine, "probe", return_value=self.source_meta), \
                patch.object(engine, "_run", side_effect=RuntimeError("fail")):
            with self.assertRaises(RuntimeError):
                engine.proxy(self.source, self.out, hardware=True)
        self.assertEqual(self.out.read_bytes(), b"keep existing")
        self.assertEqual(self.source.read_bytes(), b"test fixture")
        with self.assertRaises(ValueError):
            self.simulate(mutate=True)
        self.assertEqual(self.out.read_bytes(), b"keep existing")

    def test_real_hdr_and_sdr_audio_preserved(self):
        for hdr in (False, True):
            src = self.folder/("hlg.mp4" if hdr else "sdr.mp4")
            tags = (["-color_primaries","bt2020","-colorspace","bt2020nc","-color_trc","arib-std-b67"]
                    if hdr else ["-color_primaries","bt709","-colorspace","bt709","-color_trc","bt709"])
            engine._run([engine.FFMPEG, "-v", "error", "-nostdin", "-f", "lavfi", "-i",
                         "testsrc2=size=1280x720:rate=30:duration=1", "-f", "lavfi",
                         "-i", "sine=frequency=440:duration=1", "-c:v", "libx264",
                         "-pix_fmt", "yuv420p", "-threads:v", "2", "-preset", "ultrafast",
                         "-c:a", "aac", *tags, "-x264-params",
                         ("colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc"
                          if hdr else "colorprim=bt709:transfer=bt709:colormatrix=bt709"), str(src)], 30)
            self.assertEqual(engine.probe(src)["transfer"], "arib-std-b67" if hdr else "bt709")
            before = src.read_bytes()
            engine.proxy(src, self.out, hardware=True)
            result = engine.probe(self.out)
            self.assertEqual(result["transfer"], "bt709")
            self.assertEqual(result["matrix"], "bt709")
            self.assertEqual(result["primaries"], "bt709")
            self.assertEqual(result["fps"], 12.)
            self.assertTrue(result["hasAudio"])
            self.assertEqual(result["duration"], 1.)
            self.assertEqual((result["width"], result["height"]), (640, 360))
            self.assertEqual(src.read_bytes(), before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
