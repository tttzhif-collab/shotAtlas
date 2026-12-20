"""Exercise actual bundled demux/decoder and proxy paths on tiny local fixtures."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine
import storage
import studio
import studio_proxy
import studio_render

# Fixture generation only. User-facing inputs never enable lavfi or playlists.
TONE = ["-f", "lavfi", "-i", "sine=f=440:d=1.2:r=48000"]
AUDIO = {
    "mp3": ("libmp3lame", "mp3"), "wav": ("pcm_s24le", "wav"),
    "aiff": ("pcm_s16be", "aiff"), "aif": ("pcm_s24be", "aiff"),
    "m4a": ("alac", "ipod"), "aac": ("aac", "adts"), "m4b": ("aac", "ipod"),
    "flac": ("flac", "flac"), "caf": ("pcm_s16be", "caf"),
    "ogg": ("libvorbis", "ogg"), "oga": ("libvorbis", "ogg"),
    "opus": ("libopus", "opus"), "weba": ("libopus", "webm"),
    "wma": ("wmav2", "asf"), "mp2": ("mp2", "mp2"),
}
VIDEO = {
    "mov": ("prores_ks", "pcm_s16le", "mov"), "mp4": ("libx264", "aac", "mp4"),
    "avi": ("mpeg4", "libmp3lame", "avi"), "m4v": ("libx264", "aac", "mp4"),
    "mkv": ("libx265", "flac", "matroska"), "mxf": ("mpeg2video", "pcm_s16le", "mxf"),
    "webm": ("libvpx-vp9", "libopus", "webm"), "mts": ("libx264", "ac3", "mpegts"),
    "m2ts": ("libx264", "ac3", "mpegts"), "ts": ("libx264", "aac", "mpegts"),
    "mpg": ("mpeg2video", "mp2", "mpeg"), "mpeg": ("mpeg2video", "mp2", "mpeg"),
    "wmv": ("wmv2", "wmav2", "asf"), "flv": ("libx264", "aac", "flv"),
    "3gp": ("libx264", "aac", "3gp"), "3g2": ("libx264", "aac", "3g2"),
    "ogv": ("libtheora", "libvorbis", "ogg"),
}


class TestFormats(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="atlas-formats-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        for name in ("CACHE", "SOUNDS"):
            dest = self.base/name
            dest.mkdir()
            ctx = patch.object(studio, name, dest)
            ctx.start()
            self.addCleanup(ctx.stop)
        ctx = patch.dict(os.environ, {"ATLAS_SOFTWARE":"1"})
        ctx.start()
        self.addCleanup(ctx.stop)

    def generate(self, name, args):
        src = self.base/name
        engine._run([*studio_render.FF, "-n", *args, str(src)], 30)
        return src

    def test_audio(self):
        self.assertEqual({"."+s for s in AUDIO}, engine.AUDIO)
        for ext, (codec, mux) in AUDIO.items():
            with self.subTest(ext=ext):
                path = self.generate("测试."+ext.upper(), [*TONE, "-c:a", codec, "-f", mux])
                stamp, sha = storage.ident(path), storage.sha256(path)
                row = studio.sound(path)
                self.assertEqual(row["sha"], sha)
                self.assertAlmostEqual(row["duration"], 1.2, delta=.1)
                proxy = studio.CACHE/(sha+".m4a")
                cmd = [engine.FFPROBE, *engine._GUARD, "-show_entries",
                       "stream=codec_name,sample_rate,channels,duration", "-of","json","-i",str(proxy)]
                stream, = json.loads(engine._run(cmd, 15))["streams"]
                self.assertEqual((stream["codec_name"], stream["sample_rate"], stream["channels"]),
                                 ("aac", "48000", 2))
                self.assertAlmostEqual(float(stream["duration"]), 1.2, delta=.1)
                self.assertGreater(max(studio_render.waveform(path)), 0)
                self.assertEqual((storage.ident(path), storage.sha256(path)), (stamp, sha))

    def test_video(self):
        self.assertEqual({"."+s for s in VIDEO}, storage.VIDEO)
        cases = [*VIDEO.items(), ("mp4", ("libx265", "aac", "mp4")),
                 ("mov", ("libx265", "aac", "mov")), ("mkv", ("libaom-av1", "aac", "matroska"))]
        for ext, (v, a, mux) in cases:
            with self.subTest(ext=ext, codec=v):
                extra = []
                if v=="libx265":
                    extra += ["-x265-params", "pools=none:frame-threads=1:log-level=error",
                              "-preset", "ultrafast", "-pix_fmt", "yuv420p10le"]
                    if mux in ("mov","mp4"):
                        extra += ["-tag:v","hvc1"]
                if v=="libaom-av1":
                    extra += ["-cpu-used","8"]
                if v=="prores_ks":
                    extra += ["-pix_fmt", "yuv422p10le"]
                if ext in {"mts", "m2ts"}:
                    extra += ["-mpegts_m2ts_mode", "1"]
                path = self.generate(v+"."+ext.upper(), ["-f", "lavfi", "-i",
                    "testsrc2=size=160x96:rate=25:duration=1.2", *TONE, "-c:v", v, "-threads:v", "2",
                    "-g", "12", "-c:a", a, *extra, "-f", mux])
                stamp, sha = storage.ident(path), storage.sha256(path)
                info = engine.probe(path)
                self.assertTrue(info["hasAudio"])
                self.assertAlmostEqual(info["duration"], 1.2, delta=.1)
                if v=="libx265":
                    self.assertEqual((info["codec"], info["pixFmt"]), ("hevc", "yuv420p10le"))
                engine.proxy(path, self.base/"review.mp4", fast=True)
                c = dict(path=str(path), sha=sha, kind="video")
                edit = studio_proxy.build(c, studio.CACHE)
                meta = engine.probe(edit)
                self.assertEqual((meta["codec"],meta["fps"],meta["hasAudio"]), ("h264",30,True))
                self.assertLessEqual(abs(meta["duration"]-info["duration"]), 1/30)
                # Exercise a mid-clip trim on the original as used by final rendering.
                part = dict(c, visual=str(path), a=0, b=12, props={}, duration=.4, out=.76, **{"in":.36})
                frames = list(studio_render._visual(part,0,12,(160,96),30,{},False))
                self.assertEqual(len(frames),12)
                self.assertGreater(frames[0].std(), 2)
                samples, = studio_render._sound(part, 19200)
                self.assertEqual(samples[1].shape, (19200,2))
                self.assertGreater(samples[1].std(),.02)
                self.assertEqual((storage.ident(path), storage.sha256(path)), (stamp, sha))

    def test_mpeg_seek_matches_linear_decode(self):
        for ext, codec, mux in (("mts", "libx264", "mpegts"), ("mpg", "mpeg2video", "mpeg")):
            with self.subTest(ext=ext):
                path = self.generate("seek."+ext, ["-f", "lavfi", "-i",
                    "testsrc2=size=160x96:rate=25:duration=7", "-c:v", codec, "-threads:v", "2",
                    "-g","50","-f",mux])
                info = engine.probe(path)
                self.assertEqual(info["container"], mux)
                c = dict(visual=str(path),props={})
                params = studio_render._decoder(c,info,(160,96),False)
                ref = list(studio_render._decode(c, info, params, 0, 6, 0, .04, 150))
                # 5.36s falls between two keyframes. Decode an isolated edit
                # and verify exact equality with every matching source frame.
                part = list(studio_render._decode(c, info, params, 5.36, 5.76, 5.36, .04, 10))
                self.assertEqual(len(part),10)
                for i, frame in enumerate(part):
                    self.assertTrue((frame == ref[134+i]).all(), i)

    def test_guard(self):
        self.assertEqual(engine._GUARD[engine._GUARD.index("-protocol_whitelist")+1],"file")
        self.assertFalse(set(engine._FORMATS.split(",")) & {"concat","hls","dash","sdp","lavfi"})
        for text in ("ffconcat version 1.0\nfile missing.mp4\n",
                     "#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\nmissing.ts\n#EXT-X-ENDLIST\n"):
            for ext, fn in (("mp4",engine.probe), ("mp3",studio.sound)):
                path = self.base/("renamed."+ext)
                path.write_text(text)
                with self.assertRaises((ValueError,RuntimeError)):
                    fn(path)
        self.assertEqual(list(studio.SOUNDS.iterdir()), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
