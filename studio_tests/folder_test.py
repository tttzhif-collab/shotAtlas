"""Run with runtime/py/bin/python3 -B studio_tests/folder_test.py.

Real local codecs and queue, temporary catalogue and synthetic media only.
Approved intervals are fixtures. No recognition models or GUI are started.
"""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
work = TemporaryDirectory(prefix='atlas-folder-')
home = Path(work.name).resolve()
with patch.dict(os.environ, SHOTATLAS_DATA=str(home/'db')):
    import engine
    import storage as db
    import studio
    import studio_folder as folders


def generate(path, source, *opts):
    subprocess.run([engine.FFMPEG, '-loglevel', 'error', '-f', 'lavfi', '-i', source,
                    *opts, str(path)], stdin=subprocess.DEVNULL, timeout=15, check=True)


class FolderImport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if db.DATA != home/'db' or studio.HOME != home/'db'/'studio':
            raise unittest.SkipTest('请独立运行，保护现有数据库')
        db.init()
        studio.setup()

    @classmethod
    def tearDownClass(cls):
        work.cleanup()

    def setUp(self):
        self.root = home/self._testMethodName
        self.root.mkdir()
        self.project = studio.store(studio.fresh(), True)
        self.pid = self.project['id']

    def tearDown(self):
        self.assertEqual(studio.get(self.pid), self.project)

    def invoke(self, op, **kw):
        return studio.handle(dict(op=op, id=self.pid, **kw), browser=True)

    def load(self, *paths):
        return self.invoke('folder', paths=list(map(str, paths)))['job']

    def wait(self, task):
        deadline = time.monotonic()+15
        while time.monotonic() < deadline:
            info = self.invoke('job', job=task)
            if info['status'] not in ('queued', 'running'):
                return info
            time.sleep(.01)
        self.fail('导入超时')

    def test_browser_only_and_empty_bin(self):
        with self.assertRaises(ValueError):
            studio.handle(dict(op='folder', id=self.pid, paths=[str(self.root)]))
        with patch.object(studio, 'Gate', side_effect=AssertionError('空清单不应加载索引')):
            self.assertEqual(self.invoke('localBin')['items'], [])
            other = studio.store(studio.fresh(), True)
            folders.copy_bin(self.pid, other['id'])
            self.assertEqual(folders.listing(other['id'])['items'], [])

    def test_recursive_and_review(self):
        src = self.root/'子目录'
        src.mkdir()
        video, pic = src/'B.MP4', self.root/'C.JpG'
        mp3, flac, bad = src/'A.MP3', src/'备用.flac', self.root/'坏文件.mp3'
        for name in ('.hidden', 'Skip.app', 'torras-workbench', 'Photos.photoslibrary', 'Video.fcpbundle'):
            package = self.root/name
            package.mkdir()
            (package/'hidden.mp4').touch()
        (self.root/'linkdir').symlink_to(src, target_is_directory=True)
        (self.root/'link.mp4').symlink_to(video)
        (self.root/'readme.txt').touch()
        bad.write_text('invalid')
        generate(mp3, 'sine=frequency=440:duration=0.2')
        generate(flac, 'sine=frequency=220:duration=0.2')
        generate(video, 'color=c=blue:s=128x128:d=2:r=10', '-c:v', 'libx264')
        generate(pic, 'color=c=green:s=128x128:d=0.2:r=10', '-frames:v', '1')
        hashes = {p: db.sha256(p) for p in (video, pic, mp3, flac, bad)}
        job = self.wait(self.load(self.root, src, video))
        self.assertEqual((job['status'], job['done'], job['total'], job['progress']), ('done', 5, 5, 1.))
        self.assertEqual((job['audio'], job['queued'], job['failed']), (2, 2, 1))
        self.assertIn(bad.name, job['errors'][0])
        self.assertTrue((studio.HOME/'bins'/(self.pid+'.json')).is_file())
        pending = self.invoke('localBin')
        self.assertEqual(pending['counts'], dict(files=5, ready=2, pending=2, failed=1, missing=0, blocked=0, clips=2))
        self.assertEqual({r['path'] for r in db.rows('select path from tasks')}, {str(pic), str(video)})
        self.assertFalse(db.rows('select * from folders'))
        for item in pending['items']:
            if item['status'] == 'ready':
                c = self.invoke('resolve', items=[dict(id=item['id'], track='bgm')])['clips'][0]
                self.assertEqual(c['kind'], 'audio')
            else:
                self.assertFalse(item['id'] or item['preview'])

        with patch.object(db, 'dateof', return_value='2025-01-02'):
            while db.next_task():
                pass
        self.assertEqual(self.invoke('localBin')['counts'], pending['counts'])
        self.approve(hashes[video], '视频', [(0, .8), (.8, 2.)])
        self.approve(hashes[pic], '图片', [(0, 2.)])
        ready = self.invoke('localBin')
        self.assertEqual(ready['counts'], dict(files=5, ready=4, pending=0, failed=1, missing=0, blocked=0, clips=5))
        clips = [x for x in ready['items'] if x['kind'] == '视频']
        self.assertEqual([(x['start'], x['end']) for x in clips], [(0, .8), (.8, 2.)])
        self.assertEqual(len(self.invoke('resolve', items=clips)['clips']), 2)
        repeated = self.wait(self.load(src))
        self.assertEqual((repeated['queued'], repeated['audio'], repeated['skipped']), (0, 0, 3))
        self.assertEqual(self.invoke('localBin')['counts'], ready['counts'])
        other = studio.store(studio.fresh(), True)
        folders.copy_bin(self.pid, other['id'])
        self.assertEqual(folders.listing(other['id'])['items'], self.invoke('localBin')['items'])
        db.put('insert into edits values(?,?,?,?,?,0)', (db.uid(), db.now(), '排除',
               db.dump([clips[0]['id']]), db.dump(dict(exclude=True))))
        self.assertEqual([x['id'] for x in self.invoke('localBin')['items'] if x['kind'] == '视频'],
                         [clips[1]['id']])
        db.put("update originals set status='subtitle', reason='有字幕' where sha=?", (hashes[video],))
        self.assertEqual(self.invoke('localBin')['counts']['blocked'], 1)
        db.put('insert into renders values(?)', (hashes[pic],))
        self.assertEqual(self.invoke('localBin')['counts']['blocked'], 2)
        self.assertTrue(all(db.sha256(p) == sha for p, sha in hashes.items()))
        mp3.write_bytes(b'changed')
        self.assertEqual(self.invoke('localBin')['counts']['missing'], 1)

    @staticmethod
    def approve(sha, kind, ranges):
        db.local(sha).mkdir(parents=True)
        (db.local(sha)/'proxy.mp4').touch()
        meta = dict(width=128, height=128, kind=kind, duration=2,
                    preview='/media/'+sha+'/proxy.mp4', hasAudio=False)
        db.put("update originals set status='clean',reason='',meta=? where sha=?", (db.dump(meta), sha))
        for a, b in ranges:
            cid = f'{sha}-{int(a*1000)}-{int(b*1000)}'
            body = dict(id=cid, sha=sha, start=a, end=b, action='取框', description='产品',
                        place='户外', shot='特写', sku='', ocr='', exclude=False, favorite=False,
                        tags=[], quality=80, issues=[], _hash=['ff'], corrected=False,
                        preview=meta['preview'], thumb='/media/'+sha+'/0.jpg', frames=[])
            db.put('insert into clips values(?,?,?)', (cid, sha, db.dump(body)))

    def test_cancel_and_reject_concurrent_import(self):
        started, release = threading.Event(), threading.Event()
        original = studio.sound

        def block(path):
            started.set()
            release.wait(4)
            return original(path)

        for i in (1, 2):
            generate(self.root/f'{i}.wav', f'sine=frequency={i*330}:duration=0.25')
        with patch.object(studio, 'sound', side_effect=block):
            job = self.load(self.root)
            try:
                self.assertTrue(started.wait(3))
                self.assertEqual(self.invoke('localBin')['job']['status'], 'running')
                with self.assertRaises(ValueError):
                    self.load(self.root)
                self.invoke('cancel', job=job)
            finally:
                release.set()
            stopped = self.wait(job)
        self.assertEqual((stopped['status'], stopped['done'], stopped['total']), ('cancelled', 1, 2))
        self.assertEqual(self.invoke('localBin')['counts']['ready'], 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
