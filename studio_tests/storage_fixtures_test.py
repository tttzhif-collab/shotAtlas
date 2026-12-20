"""Tests use newly created synthetic files only. No production cleanup occurs."""
from contextlib import closing
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import storage_fixtures as fixtures


class DisposableFixtures(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix='shotatlas-fixture-test-')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / 'ShotAtlas'
        self.root.mkdir()
        self.qa = self.root / 'deliveries/qa'
        self.cache = self.qa / 'studio/cache'
        self.v2 = self.root / 'benchmark/v2'
        self.manifest = {'files': {}}
        stub = patch.object(fixtures, '_inventory', return_value=self.manifest)
        stub.start()
        self.addCleanup(stub.stop)

    def pin(self, p):
        self.manifest['files'][str(p.relative_to(self.root))] = [p.stat().st_size,
                                                                hashlib.sha256(p.read_bytes()).hexdigest()]
        return p

    def make(self, p, content=b'private test', pin=False):
        p.parent.mkdir(exist_ok=True, parents=True)
        p.write_bytes(content)
        return self.pin(p) if pin else p

    def group(self, key, count=1):
        base = self.v2 / key
        original = self.make(self.base / f'original-{key}.mp4', b'fake recording')
        sha = 'f' * 64
        rows = [{'path': str(original), 'sha256': sha} for _ in range(count)]
        self.make(base / 'sources.json', json.dumps(rows).encode(), True)
        self.make(base / 'first/run.json', b'{}', True)
        db = base / 'store/library.sqlite3'
        db.parent.mkdir(parents=True)
        with closing(sqlite3.connect(db)) as con:
            con.execute('create table locations (path, sha, stamp)')
            con.execute('insert into locations values (?,?,?)',
                        (str(original), sha, fixtures._stamp(original.stat())))
            con.commit()
        self.pin(db)
        return original, base / 'store/media' / sha

    def paths(self):
        found = list(fixtures.candidates(self.root))
        self.assertTrue(all(p.is_absolute() and p.is_relative_to(self.root) and not p.is_symlink()
                            and label for p, label in found))
        return {p for p, _ in found}

    def test_new_qa_and_active_lock(self):
        lock = self.make(self.qa / 'instance.lock')
        uid = '33333333333343338333333333333333'
        body = b'\x00\x00\x00\x20ftypisom...ShotAtlas finished export\x00'
        movie = self.make(self.cache / (uid + '.mp4'), body)
        index = self.make(self.cache / ('1' * 64 + '.manifest'),
                          json.dumps({'id': uid, 'stamp': fixtures._stamp(movie.stat())}).encode())
        self.make(self.cache / ('2' * 64 + '.manifest'),
                  json.dumps({'id': uid, 'stamp': 'stale'}).encode())
        self.make(self.cache / ('4' + uid[1:] + '.mp4'), b'other content')
        for name in ('user.mp4', 'a' * 32 + '.mp4', 'b' * 64 + '-1080.mp4', uid + '.m4a'):
            self.make(self.cache / name, body)
        (self.cache / ('1' + uid[1:] + '.mp4')).symlink_to(movie)
        hard = self.make(self.cache / ('2' + uid[1:] + '.mp4'), body)
        os.link(hard, self.base / 'original.mp4')
        with lock.open('rb') as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(self.paths(), set())
        self.assertEqual(self.paths(), {movie, index})

    def test_qa_directory_link_does_not_escape(self):
        self.make(self.qa / 'instance.lock')
        other = self.base / 'elsewhere'
        self.make(other / '33333333333343338333333333333333.mp4',
                  b'\x00\x00\x00\x20ftypisom...ShotAtlas finished export')
        self.cache.parent.mkdir()
        self.cache.symlink_to(other, target_is_directory=True)
        self.assertEqual(self.paths(), set())

    def test_old_render_needs_exact_replacement(self):
        d = self.qa / 'before-hlg'
        old = self.make(d / 'ShotAtlas-1080.mp4', pin=True)
        self.make(d / 'bench-1080.json', pin=True)
        self.assertEqual(self.paths(), set())
        current = self.make(self.root / 'deliveries' / old.name, b'final', True)
        self.assertEqual(self.paths(), {old})
        current.write_bytes(b'other')
        self.assertEqual(self.paths(), set())

    def test_original_stamp_and_replay_link(self):
        original, media = self.group('c')
        proxy = self.make(media / 'proxy.mp4', pin=True)
        self.make(media / 'base.json', pin=True)
        self.make(media / 'f001.jpg', pin=True)
        self.make(media / 'features.npz', pin=True)
        self.make(self.v2 / 'c/proxy.done', b'', True)
        for name in ('a', 'b'):
            self.make(self.v2 / name / 'store/media' / media.name / 'proxy.mp4', pin=True)
        with patch.object(fixtures, '_hash', wraps=fixtures._hash) as h:
            self.assertEqual(self.paths(), {proxy})
            self.assertNotIn(original, [call.args[0] for call in h.call_args_list])
        old_stat = original.stat()
        original.write_bytes(b'new recording with a different size')
        self.assertNotEqual(original.stat().st_size, old_stat.st_size)
        self.assertEqual(self.paths(), set())

    def test_linked_c_proxy_retained(self):
        _, media = self.group('c')
        proxy = self.make(media / 'proxy.mp4', pin=True)
        self.assertEqual(self.paths(), {proxy})
        replay = self.v2 / 'extra-replay'
        replay.mkdir()
        (replay / 'proxy.mp4').symlink_to(os.path.relpath(proxy, replay))
        self.assertEqual(self.paths(), set())

    def test_partial_only_after_completed_proxy(self):
        d = self.v2 / 'a/store/media' / ('0' * 64)
        part = self.make(d / 'tmpabcdef01/clip.mp4', pin=True)
        self.make(d / 'tmpabcdef01/source.mp4', pin=True)
        self.assertEqual(self.paths(), set())
        self.make(d / 'proxy.mp4', pin=True)
        self.assertEqual(self.paths(), {part})
        part.write_bytes(b'replaced')
        self.assertEqual(self.paths(), set())

    def test_product_frames_and_array_require_rebuild_inputs(self):
        src, d = self.group('a', count=23)
        frame = self.make(self.v2 / 'product-dev/frames/22/1.0.png', pin=True)
        self.make(self.v2 / 'product-dev/frames/22/1.5.png')
        self.make(self.v2 / 'product-dev/frames/1/1.0.png', pin=True)
        self.make(d / 'base.json')
        self.make(d / 'f001.jpg')
        ref = self.make(self.v2 / 'a/reference/ref.jpg')
        self.make(self.v2 / 'a/tasks.json')
        self.make(self.v2 / 'image-dev/old.pickle', pin=True)
        array = self.make(self.v2 / 'image-dev/a.npy', pin=True)
        self.manifest['imageInputs'] = fixtures._image_inputs(self.root)
        self.assertEqual(self.paths(), {frame, array})
        ref.write_bytes(b'missing')
        self.assertEqual(self.paths(), {frame})
        src.write_bytes(b'changed')
        self.assertEqual(self.paths(), set())


if __name__ == '__main__':
    unittest.main()
