"""Offline preview audio tests. Only temp copies are changed. No speaker output."""
import math
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio_tests.render_qa import source_gate, read, OUT, np, engine, cv


class PCM(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global pcm, studio
        scratch = tempfile.TemporaryDirectory(prefix='shotatlas-pcm-')
        cls.addClassCleanup(scratch.cleanup)
        gate = source_gate(Path(scratch.name).resolve())()
        import studio_pcm as pcm
        import studio
        p = read(OUT/'example.json')
        cls.items = [p['clips'][-2], p['clips'][0], p['clips'][-1]]
        for c in cls.items:
            sha = c['sha']
            assert gate.source(c['asset'], True)['sha'] == sha
            source = ROOT/'data/studio/cache'/(sha+'-1080.mp4')
            if source.is_file():
                shutil.copyfile(source, pcm.CACHE/source.name)

    def test_joins(self):
        for c in self.items:
            sha = c['sha']
            path, duration, _ = pcm._proxy(sha)
            blocks = [pcm.read(sha, i) for i in range(math.ceil(duration/pcm.SECONDS))]
            self.assertTrue(all(len(b) == pcm.SAMPLES*4 for b in blocks))
            actual = np.frombuffer(b''.join(blocks),'<i2').reshape(-1,2)[:,0].astype('f')
            full = engine._run([engine.FFMPEG, '-nostdin', *engine._GUARD, '-i', str(path),
                                '-map','0:a:0','-vn','-af','aresample=48000:async=1:first_pts=0,'
                                'aformat=channel_layouts=stereo', '-ac','2','-ar','48000',
                                '-f','s16le','pipe:1'], 30)
            expected = np.frombuffer(full,'<i2').reshape(-1,2)[:,0].astype('f')
            size = min(len(expected), int(duration*pcm.RATE))
            self.assertGreater(size, pcm.SAMPLES)
            self.assertFalse(np.any(actual[int(duration*pcm.RATE):]))
            offsets = []
            for boundary in range(pcm.SAMPLES, size-3000, pcm.SAMPLES):
                x = actual[None,boundary-2400:boundary+2400]
                y = expected[None,boundary-2880:boundary+2880]
                if x.std() < 1:
                    continue
                score = cv.matchTemplate(y,x,cv.TM_CCORR_NORMED)
                offsets.append(int(score.argmax())-480)
                self.assertGreater(float(score.max()), .98)
            self.assertTrue(offsets)
            self.assertTrue(all(abs(i)<=1 for i in offsets))
            self.assertGreater(float(np.corrcoef(actual[:size],expected[:size])[0,1]),.99)
            print(path.suffix, len(blocks), 'source samples offset at joins', offsets)

    def test_access(self):
        sha = self.items[1]['sha']
        for bad, index in [('bad',0),('../'+sha,1),(sha,-1),(sha,False),(sha,99999),(sha,1.5)]:
            with self.assertRaises(ValueError):
                pcm.read(bad,index)
        self.assertTrue(any(pcm.read(sha,0)))
        studio.put("update originals set status='subtitle' where sha=?",(sha,))
        try:
            with self.assertRaises(ValueError):
                pcm.read(sha,0)
        finally:
            studio.put("update originals set status='clean' where sha=?",(sha,))

    def test_excluded_subrange(self):
        sha = self.items[1]['sha']
        prior = pcm.read(sha,0)
        q = studio.uid()
        studio.put("insert into edits(id,targets,patch,undone) values(?,?,?,0)",
                   (q, studio.dump([sha+'-1000-2000']),studio.dump({'exclude':True})))
        try:
            a,b = 4*pcm.RATE,8*pcm.RATE
            self.assertEqual(pcm.read(sha,0),prior[:a]+bytes(b-a)+prior[b:])
        finally:
            studio.put("delete from edits where id=?",(q,))


if __name__ == '__main__':
    unittest.main(verbosity=2)
