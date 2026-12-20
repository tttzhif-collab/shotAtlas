"""Standalone lifecycle tests. Only temporary media and an offline stub model."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
_work = tempfile.TemporaryDirectory(prefix='shotatlas-4b-worker-')
_root = Path(_work.name).resolve()
with patch.dict(os.environ, SHOTATLAS_DATA=str(_root)):
    import storage as db
    import action_worker as worker
    import model_lifecycle as models
    import vectors


_popen = subprocess.Popen
_fixture = """
import os,sys,time,types
import action_worker
import semantic
semantic.converse = lambda *args, **kwargs: args[0]
def inspect(movie, base):
    print('diagnostic', flush=True)
    assert movie.read_bytes().decode() == base['source']
    if base.get('fail'):
        raise RuntimeError('fixture failure')
    if base.get('delay'):
        movie.with_name('running').touch()
        time.sleep(base['delay'])
    if base.get('playback'):
        movie.with_name('running').touch()
        assert semantic.converse('ok', None, n=17) == 'ok'
    return dict(version='stub', chunks=[dict(sha=movie.parent.name,pid=os.getpid())])
sys.modules['events'] = types.SimpleNamespace(inspect=inspect)
action_worker._serve()
"""


def mock_worker(command, **kwargs):
    assert command[-1] == '--serve'
    assert kwargs['env']['SHOTATLAS_DATA'] == str(_root)
    return _popen([sys.executable, '-B', '-c', _fixture], **kwargs)


class ActionWorkerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert db.DATA == _root == vectors.DATA
        db.init()

    @classmethod
    def tearDownClass(cls):
        worker.close()
        _work.cleanup()

    def setUp(self):
        self.addCleanup(worker.close)
        self.spawn = self.enterContext(patch.object(subprocess, 'Popen', side_effect=mock_worker))
        self.assertFalse(worker.loaded())

    def fixture(self, **options):
        sha = db.uid() * 2
        path = db.local(sha)
        path.mkdir()
        (path/'proxy.mp4').write_bytes(sha.encode())
        (path/'base.json').write_text(json.dumps(dict(source=sha, **options)))
        return sha, path/'visual.json'

    def test_batch_reuses_worker_and_closes_encoder(self):
        a, first = self.fixture()
        b, second = self.fixture()
        with patch.object(vectors, 'close', wraps=vectors.close) as close:
            with models.RESOURCE_LOCK:
                worker.run(a)
                worker.run(b)
            self.assertEqual(close.call_count, 2)
        self.assertEqual(self.spawn.call_count, 1)
        for sha, file in ((a, first), (b, second)):
            row = json.loads(file.read_text())['chunks'][0]
            self.assertEqual(row, dict(sha=sha,pid=worker._worker.pid))
        self.assertTrue(worker.loaded())
        self.assertEqual(db.settings('deep'), '0')
        self.assertFalse(models.status()['busy'])
        self.assertEqual((db.DATA/'model.log').read_text().count('diagnostic'), 2)
        proc = worker._worker
        with models.RESOURCE_LOCK:
            worker.close()
        self.assertIsNotNone(proc.poll())
        self.assertTrue(proc.stdin.closed and proc.stdout.closed)
        self.assertFalse(worker.loaded())

    def test_expiry_and_stale_timers(self):
        a, _ = self.fixture()
        worker.run(a)
        proc = worker._worker
        with models.RESOURCE_LOCK:
            worker._timer.cancel()
            stale = worker._timer = threading.Timer(0, worker._expire)
            stale.start()
            worker.run(a)
        stale.join(2)
        self.assertTrue(worker.loaded())
        with patch.object(worker, 'IDLE_SECONDS', .08):
            worker.run(a)
            worker._timer.join(3)
        self.assertFalse(worker.loaded())
        self.assertIsNotNone(proc.poll())
        self.assertIsNone(worker._timer)

    def test_match_event_sampling_and_recovery_on_synthetic_video(self):
        # Run the real decoder, sampler, parser and secondary review. Only the
        # generative model is replaced, so no model weights or raw footage load.
        import engine
        import events
        import semantic
        raw = '室内|正面|特写|灯光|测试\n1-2|握持|样本'
        script = ('import action_worker, events, semantic; '
                  f'semantic.converse=lambda *args,**kwargs:{raw!r}; action_worker._serve()')
        self.spawn.side_effect = lambda command, **kw: _popen(
            [sys.executable, '-B', '-c', script], **kw)
        sha = db.uid()*2
        folder = db.local(sha)
        folder.mkdir()
        proxy = folder/'proxy.mp4'
        with _popen([engine.FFMPEG, '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
                     'color=purple:size=176x260:rate=12:duration=6', '-an', '-c:v',
                     'libx264', '-threads', '1', '-pix_fmt', 'yuv420p', str(proxy)]) as proc:
            self.assertEqual(proc.wait(timeout=20), 0)
        with patch.object(semantic, 'converse', return_value=raw):
            for adaptive in (False, True):
                base = dict(duration=6., kind='video', adaptiveActions=adaptive)
                (folder/'base.json').write_text(db.dump(base))
                expected = events.inspect(proxy, base)
                worker.run(sha)
                result = json.loads((folder/'visual.json').read_bytes())
                self.assertEqual(result, expected)
                self.assertTrue(result['chunks'][0]['reviews'])
        self.assertEqual(self.spawn.call_count, 1)

    def test_timeout_and_recovery(self):
        a, first = self.fixture(delay=30)
        first.write_text('old result')
        with patch.object(worker, 'TIMEOUT', .12), self.assertRaises(TimeoutError):
            worker.run(a)
        self.assertEqual(first.read_text(),'old result')
        self.assertFalse(worker.loaded())
        self.assertEqual(db.settings('deep'), '0')
        self.assertFalse(models.status()['busy'])
        b, second = self.fixture()
        worker.run(b)
        self.assertTrue(second.is_file())
        self.assertEqual(self.spawn.call_count, 2)

    def test_child_and_start_failures_are_reaped(self):
        a, first = self.fixture(fail=True)
        first.write_text('old result')
        with self.assertRaises(RuntimeError):
            worker.run(a)
        self.assertFalse(worker.loaded())
        self.assertEqual(db.settings('deep'), '0')
        self.spawn.side_effect = OSError('simulated spawn failure')
        with self.assertRaises(OSError):
            worker.run(a)
        self.assertEqual(first.read_text(), 'old result')
        self.assertFalse(worker.loaded())
        self.assertFalse(models.status()['busy'])
        self.assertEqual(db.settings('deep'), '0')

    def test_reject_untrusted_paths(self):
        with self.assertRaises(ValueError):
            worker.run('../abc')
        a, first = self.fixture()
        base = first.parent/'base.json'
        base.unlink()
        base.symlink_to(first.parent/'proxy.mp4')
        with self.assertRaises(ValueError):
            worker.run(a)
        self.spawn.assert_not_called()
        b, second = self.fixture()
        target = second.parent/'base.json'
        before = target.read_bytes()
        second.symlink_to(target)
        with self.assertRaises(ValueError):
            worker.run(b)
        self.assertTrue(second.is_symlink())
        self.assertEqual(target.read_bytes(), before)

    def start_busy(self, duration):
        sha, out = self.fixture(delay=duration)
        errors = []

        def run():
            try:
                worker.run(sha)
            except Exception as e:
                errors.append(e)

        task = threading.Thread(target=run)
        task.start()
        deadline = time.monotonic() + 5
        while not (out.parent/'running').is_file():
            if time.monotonic() > deadline:
                worker.stop()
                self.fail(f'worker failed to start: {errors}')
            time.sleep(.005)
        return task, out, errors

    def test_stop_while_busy(self):
        task, out, errors = self.start_busy(30)
        self.assertTrue(models.status()['busy'])
        self.assertIn(models.ACTION, models.status()['loaded'])
        self.assertEqual(db.settings('deep'), '1')
        self.assertTrue(models.release()['busy'])
        proc = worker._worker
        t = time.monotonic()
        worker.stop()
        self.assertLess(time.monotonic() - t, .5)
        task.join(5)
        self.assertFalse(task.is_alive())
        self.assertIsInstance(errors[0], InterruptedError)
        self.assertFalse(out.exists())
        self.assertIsNotNone(proc.poll())
        self.assertFalse(worker.loaded())
        self.assertEqual(db.settings('deep'), '0')

    def test_changed_input_discards_reply(self):
        task, out, errors = self.start_busy(.15)
        (out.parent/'base.json').write_text('{}')
        task.join(5)
        self.assertFalse(task.is_alive())
        self.assertIsInstance(errors[0], ValueError)
        self.assertFalse(out.exists())
        self.assertFalse(worker.loaded())

    def test_pause_in_worker_then_resume_when_playback_stops(self):
        marker = _root/'jobs'/'ingest-playback'
        marker.touch()
        self.addCleanup(marker.unlink, missing_ok=True)
        sha, out = self.fixture(playback=True)
        task = threading.Thread(target=worker.run, args=(sha,))
        task.start()
        try:
            deadline = time.monotonic() + 3
            while not (out.parent/'running').exists() and time.monotonic() < deadline:
                time.sleep(.005)
            self.assertTrue((out.parent/'running').exists())
            task.join(.25)
            self.assertTrue(task.is_alive())
            self.assertFalse(out.exists())
        finally:
            marker.unlink()
            task.join(3)
        self.assertFalse(task.is_alive())
        self.assertTrue(out.is_file())

    def test_yield_requires_valid_recent_marker_and_live_parent(self):
        marker = _root/'jobs'/'ingest-playback'
        self.addCleanup(marker.unlink, missing_ok=True)
        marker.touch()
        stamp = marker.stat().st_mtime
        with patch.object(worker.time, 'time', return_value=stamp+4.99):
            self.assertTrue(worker._playing())
        for now in (stamp+5, stamp-1):
            with patch.object(worker.time, 'time', return_value=now):
                self.assertFalse(worker._playing())
        with patch.object(worker.os, 'getppid', side_effect=[123,1]), \
             patch.object(worker.time, 'sleep') as delay, self.assertRaises(SystemExit):
            worker._yield_playback(123)
        delay.assert_called_once_with(.2)
        marker.write_text('foreign')
        self.assertFalse(worker._playing())
        marker.unlink()
        other = _root/'marker'
        other.touch()
        marker.symlink_to(other)
        self.assertFalse(worker._playing())
        marker.unlink()
        os.link(other, marker)
        self.assertFalse(worker._playing())


if __name__ == '__main__':
    unittest.main(verbosity=2)
