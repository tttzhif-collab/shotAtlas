"""Use an isolated catalogue, the first two vetted demo videos and a synthetic silent clip."""
from __future__ import annotations
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio_tests.render_qa import source_gate, read, OUT, digest
import studio_render as sr
from studio_render import cv, np, engine


def samples(path):
    buf = engine._run([*sr.FF,*engine._GUARD,"-i",str(path),"-map","0:a:0","-vn",
                       "-af","aresample=12000:async=1:first_pts=0","-ac","1","-f","f32le","pipe:1"],40)
    return np.frombuffer(buf,"<f4")


def movie_frame(c, n, total, source):
    row = dict(c, props={}, keys=[], a=0, b=total, visual=str(source), duration=total/30,
               out=engine.probe(source)["duration"], **{"in":0.})
    # Decode a single requested frame through the editor path, with no user effects.
    obj = sr._visual(row,n,n+1,(270,480),30,{},False)
    try:
        return next(obj)
    finally:
        obj.close()


class TestEditingProxy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global proxy
        temp = tempfile.TemporaryDirectory(prefix="atlas-proxy-")
        cls.addClassCleanup(temp.cleanup)
        cls.scratch = Path(temp.name).resolve()
        cls.cache = cls.scratch/"cache"
        cls.gate = source_gate(cls.scratch)
        import studio_proxy as proxy
        p = read(OUT/"example.json")
        cls.videos = [x for x in p["clips"] if x["track"]=="v1"][:2]
        cls.synth = cls.scratch/"short.mp4"
        engine._run([*sr.FF,"-f","lavfi","-i","testsrc2=size=480x270:rate=25:duration=1",
                     "-c:v","libx264","-threads","2",str(cls.synth)],30)
        cls.fake = dict(path=str(cls.synth),kind="video",sha=digest(cls.synth))

    def test_real_proxy(self):
        gate = self.gate()
        for sample in self.videos:
            c = gate.clip(sample["asset"], full=True)
            original = Path(c["path"])
            meta = engine.probe(original)
            expected = int(meta["duration"]*30+.5)
            with patch.object(proxy,"_encode",wraps=proxy._encode) as calls:
                start=time.monotonic()
                file=proxy.build(c,self.cache)
                elapsed=time.monotonic()-start
                hardware = calls.call_args.args[-2]
                self.assertEqual(file,self.cache/(c["sha"]+"-1080.mp4"))
                stamp=sr._stamp(file)
                calls.reset_mock()
                start=time.monotonic()
                self.assertEqual(file,proxy.build(c,self.cache))
                reuse = time.monotonic()-start
                calls.assert_not_called()
                self.assertEqual(stamp,sr._stamp(file))
            result = engine.probe(file)
            self.assertEqual((result["width"],result["height"],result["fps"],result["rotation"]),
                             (1080,1920,30,0))
            self.assertEqual(result["codec"],"h264")
            self.assertEqual(result["transfer"],"bt709")
            self.assertTrue(result["hasAudio"])
            self.assertLessEqual(abs(result["duration"]-meta["duration"]),1/30)
            doc=json.loads(engine._run([engine.FFPROBE,*engine._GUARD,"-select_streams","v:0",
                "-show_entries","packet=pts_time,flags","-of","json","-i",str(file)],30))
            pts=doc["packets"]
            self.assertEqual(len(pts),expected)
            delta=max(abs(float(r["pts_time"])-i/30) for i,r in enumerate(pts))
            self.assertLess(delta,.000001)
            keys=[i for i,row in enumerate(pts) if "K" in row["flags"]]
            self.assertEqual(keys[0],0)
            gop=int(max(np.diff(keys+[len(pts)])))
            self.assertLessEqual(gop,15)
            # Frame seeking at the beginning, selected interval, centre and last frame.
            diff=[]
            for n in (0,round(sample["in"]*30),expected//2,expected-1):
                a=movie_frame(c,n,expected,original)
                b=movie_frame(c,n,expected,file)
                diff.append(round(float(cv.absdiff(a,b).mean()),3))
            self.assertLess(max(diff),12)
            src=samples(original)
            dst=samples(file)
            # Compare the loudest 200ms within each third; ignore near-silence.
            offsets=[]
            for split in np.array_split(np.arange(1200,min(len(src),len(dst))-3600),3):
                x=split[::2400]
                i=max(x,key=lambda j:np.std(src[j:j+2400]))
                if np.std(src[i:i+2400])<.001:
                    continue
                corr=cv.matchTemplate(dst[None,i-1200:i+3600],src[None,i:i+2400],cv.TM_CCORR_NORMED)[0]
                offsets.append(round((int(corr.argmax())-1200)/12,3))
            self.assertTrue(all(abs(ms)<=1000/30 for ms in offsets),offsets)
            self.assertEqual(digest(original),c["sha"])
            print({"source":sample["start"],"fps":30,"frames":expected,"gop":gop,
                   "duration":result["duration"],"seconds":round(elapsed,3),"reuse":round(reuse,3),
                   "hardware":hardware,"rgbMAE":diff,"audioDeltaMs":offsets,
                   "sizeMiB":round(file.stat().st_size/2**20,2)},flush=True)
        gate2=self.gate()
        for sample in self.videos:
            self.assertEqual(gate2.source(sample["asset"],True)["sha"],sample["sha"])

    def test_cancel_and_collision(self):
        target=self.scratch/"cancel"
        with self.assertRaises(InterruptedError):
            proxy.build(self.fake,target,cancelled=lambda:True)
        # Cancel as soon as the encoder starts, even for a tiny input.
        started=[]
        popen=subprocess.Popen
        def observe(cmd,*args,**kwargs):
            result=popen(cmd,*args,**kwargs)
            if cmd[0]==engine.FFMPEG:
                started.append(result)
            return result
        with patch.object(proxy.subprocess,"Popen",side_effect=observe):
            with self.assertRaises(InterruptedError):
                proxy.build(self.fake,target,cancelled=lambda:bool(started))
        self.assertTrue(started)
        self.assertTrue(all(proc.poll() is not None for proc in started))
        self.assertEqual(list(target.iterdir()),[])
        with self.assertRaises(ValueError):
            proxy.build(dict(self.fake,sha="0"*64),target)
        dest=target/(self.fake["sha"]+"-1080.mp4")
        dest.write_bytes(b"not ours")
        with self.assertRaises(ValueError):
            proxy.build(self.fake,target)
        self.assertEqual(dest.read_bytes(),b"not ours")
        self.assertEqual(digest(self.synth),self.fake["sha"])

    def test_silent_software_fallback(self):
        with patch.dict(os.environ,{"ATLAS_SOFTWARE":"1"}):
            file=proxy.build(self.fake,self.scratch/"silent")
        m=engine.probe(file)
        self.assertEqual((m["width"],m["height"],m["fps"],m["hasAudio"]),(480,270,30,False))


if __name__=="__main__":
    unittest.main(verbosity=2)
