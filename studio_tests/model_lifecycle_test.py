"""Isolated tests. Use disposable Python stand-ins, no model weights or footage."""
from functools import lru_cache
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
_work = tempfile.TemporaryDirectory(prefix='shotatlas-model-lifecycle-')
_root = Path(_work.name).resolve()
with patch.dict(os.environ, SHOTATLAS_DATA=str(_root)):
    import engine
    import model_lifecycle as models
    import ops
    import vectors

_popen = subprocess.Popen
_worker = """import sys
for request in sys.stdin:
    print('@@{"rows":["ADw="]}', flush=True)
"""


def mock_encoder(args, **kwargs):
    assert args[1] == str(vectors.ROOT/'encoder.py')
    return _popen([sys.executable, '-B', '-c', _worker], **kwargs)


class ModelLifecycleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert vectors.DATA == ops.DATA == _root
        ops.init()

    @classmethod
    def tearDownClass(cls):
        vectors.close()
        _work.cleanup()

    def setUp(self):
        self.addCleanup(vectors.close)
        self.assertEqual(models.status(), {'busy': False, 'loaded': []})

    def test_cached_queries_and_polling_do_not_start_models(self):
        with patch.object(subprocess, 'Popen', side_effect=mock_encoder) as spawn:
            self.assertEqual(models.release()['released'], [])
            spawn.assert_not_called()
            query = ['synthetic test caption']
            first = vectors.encode(query)
            self.assertEqual(models.status(), {'busy': False, 'loaded': [models.SEARCH]})
            child = vectors.runtime
            self.assertEqual(models.release()['released'], [models.SEARCH])
            child.wait(timeout=5)
            self.assertIsNone(vectors.timer)
            self.assertEqual(models.status()['loaded'], [])
            self.assertEqual(spawn.call_count, 1)
            self.assertTrue((first == vectors.encode(query)).all())
            self.assertEqual(spawn.call_count, 1)

    def test_busy_release_returns_without_waiting_for_inference(self):
        started, finish = threading.Event(), threading.Event()

        def running():
            with vectors.mutex, models.activity(models.SEARCH):
                started.set()
                finish.wait(3)

        worker = threading.Thread(target=running)
        worker.start()
        try:
            self.assertTrue(started.wait(1))
            self.assertEqual(models.release(), {'busy':True, 'loaded':[models.SEARCH], 'released':[]})
            self.assertTrue(worker.is_alive())
        finally:
            finish.set()
            worker.join(3)

    @patch.object(subprocess, 'Popen', side_effect=mock_encoder)
    def test_idle_expiry_and_stale_timer(self, spawn):
        self.assertEqual(vectors.request(['sample']), [b'\x00<'])
        old = threading.Event()

        def expire():
            old.set()
            vectors._expire()

        with vectors.mutex:
            vectors.timer.cancel()
            stale = vectors.timer = threading.Timer(0, expire)
            stale.start()
            self.assertTrue(old.wait(1))
            vectors.request(['again'])
            child = vectors.runtime
        stale.join(timeout=2)
        self.assertFalse(stale.is_alive())
        self.assertIsNone(child.poll())
        with patch.object(models, 'SEARCH_IDLE_SECONDS', .05):
            vectors.request(['last'])
            vectors.timer.join(timeout=3)
        self.assertEqual(spawn.call_count, 1)
        self.assertIsNotNone(child.poll())
        self.assertIsNone(vectors.runtime)
        self.assertIsNone(vectors.timer)

    def test_reference_image_shares_session_until_last_exit(self):
        session = lru_cache(maxsize=1)(object)
        with patch.object(engine, '_clip', session), patch.object(engine, '_read_image'), \
             patch.object(engine, '_encode', side_effect=lambda _:session()):
            with engine._clip_session():
                self.assertIs(engine.embed('ignored'), engine.embed('ignored'))
                self.assertTrue(models.release()['busy'])
                self.assertEqual(session.cache_info().currsize, 1)
            self.assertEqual(session.cache_info().currsize, 0)
            with self.assertRaises(ValueError), engine._clip_session():
                session()
                raise ValueError('simulated frame failure')
            self.assertEqual(session.cache_info().currsize, 0)

    def test_transcript_error_resets_state(self):
        def fail(*args):
            self.assertEqual(models.status(), {'busy':True, 'loaded':[models.SPEECH]})
            raise RuntimeError('simulated speech failure')
        with patch.object(engine, '_run', return_value=b'0'), \
             patch.object(engine, '_voice_segments', side_effect=fail), self.assertRaises(RuntimeError):
            engine.transcribe(_root/'library.sqlite3')
        self.assertEqual(models.status()['loaded'], [])

    def test_action_worker_spawn_failure_and_timeout(self):
        with patch.object(subprocess, 'Popen', side_effect=OSError('mock')), self.assertRaises(OSError):
            ops.call_model('0'*64)
        self.assertEqual(ops.settings('deep'), '0')
        child = MagicMock(stdin=None, stdout=None)
        child.poll.return_value = None
        child.wait.side_effect = [subprocess.TimeoutExpired('mock', 0), subprocess.TimeoutExpired('mock', 0), 0]
        with patch.object(subprocess, 'Popen', return_value=child), self.assertRaises(subprocess.TimeoutExpired):
            ops.call_model('0'*64)
        child.terminate.assert_called_once()
        child.kill.assert_called_once()
        self.assertEqual(ops.settings('deep'), '0')
        self.assertIsNone(ops.CURRENT)
        self.assertFalse(models.status()['busy'])

    def test_index_worker_unloads_after_final_caption(self):
        src = _root/'fixture.jpg'
        src.write_bytes(b'synthetic stub')
        sha = ops.sha256(src)
        folder = ops.local(sha)
        folder.mkdir()
        (folder/'visual.json').write_text('{}')
        ops.pref('vectors', 1)
        row = dict(place='',shot='',action='test',description='',tags=[])
        with patch.object(ops, 'good', return_value=src), patch.object(ops, 'call_model'), \
             patch.object(engine, 'analyze', return_value={'status':'uncertain'}), \
             patch.object(ops, 'publish', return_value=1), patch.object(ops, 'active', return_value=[row]), \
             patch('picture_index.build_pictures'), patch.object(subprocess, 'Popen', side_effect=mock_encoder) as spawn:
            ops.process(sha)
        self.assertEqual(spawn.call_count, 1)
        self.assertEqual(models.status()['loaded'], [])
        self.assertIsNone(vectors.timer)
        self.assertEqual(src.read_bytes(), b'synthetic stub')


if __name__ == '__main__':
    unittest.main(verbosity=2)
