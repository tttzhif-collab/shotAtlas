"""Local deterministic render tests. No catalogue, source footage or models required.

runtime/py/bin/python3 -B studio_tests/render_test.py
"""
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import studio_render as sr
from studio_render import np, cv, engine

def clip(kind, ident, track, duration=1., start=0., **extra):
    return dict(dict(kind=kind, id=ident, track=track, duration=duration, start=start,
                     props={}, keys=[]), **extra)


class TestRender(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name)
        cls.src = cls.root/"剪辑台 ffmpeg ; test.mp4"
        cls.music = cls.root/"rhythm.wav"
        cls.still = cls.root/"static.png"
        engine._run([*sr.FF, "-f", "lavfi", "-i", "testsrc2=s=288x512:rate=60:d=3", "-f", "lavfi",
                     "-i", "sine=f=600:d=3:r=48000", "-c:v", "libx264", "-crf", "12", "-threads", "3",
                     "-c:a", "aac", str(cls.src)], 40)
        with wave.open(str(cls.music), "wb") as f:
            f.setparams((1, 2, 48000, 0, "NONE", "PCM"))
            arr = np.zeros(48000*4, dtype="<i2")
            for i in range(0, len(arr), 24000):
                arr[i:i+2000] = np.sin(np.arange(2000)*.15)*18000
            f.writeframes(arr.tobytes())
        img = np.zeros((48, 48, 4), np.uint8)
        cv.circle(img, (24, 24), 20, (255, 15, 15, 220), -1)
        cv.imwrite(str(cls.still), img)
        cls.digest = hashlib.sha256(cls.src.read_bytes()).digest()

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        self.vid = clip("video", "v", "main", path=str(self.src), hasAudio=True, out=1., **{"in":0.})
        self.p = dict(width=1080, height=1920, fps=30, clips=[self.vid], tracks=[
            dict(id=s, kind=k) for s, k in (("main", "video"), ("pip", "overlay"), ("fx", "effect"),
                                          ("sub", "text"), ("voice", "voice"), ("bgm", "music"))])
        self.opts = dict(height=288, fps=30, bitrate=3)

    def tearDown(self):
        self.assertEqual(hashlib.sha256(self.src.read_bytes()).digest(), self.digest)

    def test_layers(self):
        self.vid["props"].update(brightness=.04, contrast=.9, saturation=1.1, fadeIn=.07, denoise=True)
        self.p["clips"] += [
            dict(self.vid, id="b", start=1., props=dict(reverse=True, curve="easeIn", transition="fade")),
            dict(self.vid, id="c", start=2., props=dict(curve="easeOut", transition="slideLeft")),
            dict(self.vid, id="d", start=3., props=dict(freeze=True)),
            dict(self.vid, track="pip", id="o", start=.2, keys=[dict(t=0, x=-.2), dict(t=.8, x=.2)],
                 props=dict(scale=.4, rotation=20, flipX=True, cropL=.1, opacity=.7, mask="circle", blend="screen")),
            clip("effect", "e", "fx", duration=2., props=dict(filter="warm")),
            clip("text", "s", "sub", duration=3., text="镜库 + A | TORRAS\n钢化膜", props=dict(animation="type", highlight="镜库")),
            clip("sticker", "t", "sub", start=.2, text="➜", props=dict(animation="pop", size=110)),
            clip("image", "i", "pip", start=2., path=str(self.still), props=dict(scale=.25, mask="rect", blend="multiply")),
            dict(self.vid, track="voice", kind="audio", id="a", props=dict(denoise=True, volume=.5)),
            clip("audio", "m", "bgm", duration=4., path=str(self.music), out=4., **{"in":0},
                 props=dict(duck=True, fadeOut=.2))]
        path = self.root/"layers.mp4"
        progress = []
        result = sr.render(self.p, path, self.opts, progress.append)
        self.assertEqual(result["frames"], 120)
        self.assertTrue(result["audio"])
        self.assertLessEqual(result["trackDrift"], 1/30)
        self.assertEqual(progress[-1], 1)
        video = cv.VideoCapture(str(path))
        try:
            for i in (9, 18, 32, 44, 47, 62, 77, 100):
                test = self.root/f"frame{i}.png"
                self.assertEqual(sr.frame(self.p, i/30, test, self.opts)["frame"], i)
                video.set(cv.CAP_PROP_POS_FRAMES, i)
                ok, actual = video.read()
                self.assertTrue(ok)
                diff = cv.absdiff(actual, cv.imread(str(test)))
                self.assertLess(diff.mean(), 10., msg=f"preview mismatch {i} {diff.mean()}")
        finally:
            video.release()
        print("layers", result)

    def test_audio(self):
        data = sr.analyze_audio(self.music)
        self.assertEqual(data["bpm"], 120)
        self.assertEqual(len(data["silence"]), 8)
        self.assertEqual(len(data["beats"]), 8)
        peaks = sr.waveform(self.music)
        self.assertEqual(len(peaks), 1200)
        self.assertEqual(max(peaks), 1)
        self.assertEqual(min(peaks), 0)

    def test_codecs(self):
        for fmt, fps, ext in [("hevc", 25, ".mp4"), ("prores", 50, ".mov"), ("h264", 24, ".mp4"),
                              ("h264", 60, ".mp4")]:
            path = self.root/(fmt+str(fps)+ext)
            result = sr.render(self.p, path, dict(self.opts, codec=fmt, fps=fps))
            print("codec", result)
            self.assertEqual(result["frames"], fps)
            self.assertEqual(engine.probe(path)["codec"], fmt)

    def test_safety(self):
        with self.assertRaises(ValueError):
            sr.render(self.p, self.src, self.opts)
        with self.assertRaises(InterruptedError):
            sr.render(self.p, self.root/"cancel.mp4", self.opts, cancelled=lambda: True)
        self.assertFalse((self.root/"cancel.mp4").exists())
        self.vid["duration"] = 1.5
        with self.assertRaises(ValueError):
            sr.render(self.p, self.root/"short.mp4", self.opts)
        self.assertFalse((self.root/"short.mp4").exists())
        self.vid["duration"] = 1.
        self.vid["maxOut"] = .8
        with self.assertRaises(ValueError):
            sr.frame(self.p, .3, self.root/"blocked.jpg", self.opts)

    def test_speed_and_mute(self):
        self.vid.update(duration=.5, props=dict(speed=2, muted=True))
        self.p["tracks"][1]["hidden"] = True
        self.p["clips"].append(dict(self.vid, id="extra", track="pip", props=dict(speed=2)))
        out = sr.render(self.p, self.root/"speed.mp4", self.opts)
        self.assertFalse(out["audio"])
        self.assertEqual(out["frames"], 15)

    def test_proxy_and_freeze(self):
        broken = self.root/"broken.mp4"
        broken.write_bytes(b"proxy unavailable")
        self.vid.update(proxyPath=str(broken), props=dict(freeze=True), maxOut=3., out=.4, **{"in":.4})
        opts = dict(self.opts, proxy=True)
        for i in (0, 17):
            sr.frame(self.p, i/30, self.root/f"freeze{i}.png", opts)
        self.assertEqual((self.root/"freeze0.png").read_bytes(), (self.root/"freeze17.png").read_bytes())
        self.assertEqual(broken.read_bytes(), b"proxy unavailable")

    def test_sticker_glyphs(self):
        sprites = set()
        for symbol in "★✓➜！✦◆×◎":
            c = clip("sticker", "s", "sub", text=symbol)
            result = sr._caption(c, c["props"], .4, (1080, 1920), 1080)
            self.assertGreater(cv.countNonZero(result[:,:,3]), 80)
            sprites.add(result.tobytes())
        self.assertEqual(len(sprites), 8)

    def test_raw_raster_rounding_at_zoom_tie(self):
        # Regression for Apple 4K portrait + 1.065x zoom. Recomputing the
        # proportional height with integer arithmetic once read two rows less.
        meta = dict(width=2160, height=3840, rotation=270, kind="video",
                    transfer="arib-std-b67", matrix="bt2020nc", primaries="bt2020")
        self.vid["keys"] = [dict(t=0, scale=1), dict(t=1, scale=1.065)]
        for rotation in (0, 90, 180, 270):
            for size in [(720, 1280), (1080, 1920), (2160, 3840)]:
                w,h,vf = sr._decoder(self.vid, dict(meta, rotation=rotation), size, False)
                a,b = (h,w) if rotation % 180 else (w,h)
                self.assertTrue(vf[0].startswith(f"scale={a}:{b}:"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
