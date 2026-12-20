"""Read-only process attribution checks; no live GUI, network or credentials."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import performance_meter as meter


class MeterTest(unittest.TestCase):
    def setUp(self):
        self.previous = meter._cached
        meter._cached = None

    def tearDown(self):
        meter._cached = self.previous

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS libproc')
    def test_live_child(self):
        with subprocess.Popen([sys.executable, '-B', '-c',
                               'import sys; print(1,flush=True); sys.stdin.read()'],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
            try:
                self.assertEqual(child.stdout.readline(), b'1\n')
                with patch.object(sys, 'argv', ['test']):
                    measured = meter.memory()
                self.assertEqual(measured['method'], 'footprint')
                self.assertGreaterEqual(measured['count'], 2)
                self.assertGreater(measured['total'], measured['used'])
                self.assertGreater(measured['used'], 0)
                self.assertIn(child.pid, meter._descendants(os.getpid())[0])
            finally:
                child.stdin.close()

    def test_webkit_and_parent(self):
        listing = """13 - com.apple.WebKit.GPU.app-A
                     14 - com.apple.WebKit.Networking.app-A
                     15 - com.apple.WebKit.WebContent.app-A
                     15 - com.apple.WebKit.WebContent.app-A
                     0 - com.apple.WebKit.WebContent
                     99 - com.apple.unrelated.agent
                     service = com.apple.WebKit.GPU"""
        names = {13:'GPU',14:'Networking',15:'WebContent'}
        def path(pid):
            return Path('/XPCServices/com.apple.WebKit.' + names[pid])
        with patch.object(sys, 'argv', ['server.py','--desktop']), \
             patch.object(os, 'getppid', return_value=12), \
             patch.object(meter, '_is_launcher', return_value=True), \
             patch.object(meter, '_path', side_effect=path), \
             patch.object(meter, '_descendants', return_value=({11},False)), \
             patch.object(meter, '_output', return_value=listing) as output, \
             patch.object(meter, '_physical', side_effect=lambda pid: pid*100):
            measured = meter.memory()
            self.assertFalse(measured['partial'])
            self.assertEqual(measured['count'], 5)
            self.assertEqual(measured['used'], 6500)
            output.assert_called_once_with(['/bin/launchctl', 'print', 'pid/12'])

    def test_unverified_host_and_stale_webkit(self):
        with patch.object(sys, 'argv', ['server.py','--desktop']), \
             patch.object(os,'getppid', return_value=12), \
             patch.object(meter,'_path',return_value=Path('/unrelated/ShotAtlas')), \
             patch.object(meter,'_descendants',return_value=({11},False)), \
             patch.object(meter,'_physical',return_value=100), \
             patch.object(meter,'_output',return_value='15 - com.apple.WebKit.GPU.app-A') as output:
            measured = meter.memory()
            self.assertTrue(measured['partial'])
            self.assertEqual(measured['count'],1)
            output.assert_not_called()
            self.assertEqual(meter._webkit(12),(set(),True))

    def test_missing_measurements(self):
        with patch.object(sys,'argv',['test']), \
             patch.object(meter,'_descendants',return_value=({10,11},False)), \
             patch.object(meter,'_physical',side_effect=lambda pid: 7000 if pid==10 else None), \
             patch.object(meter,'_output',return_value='10 4\n11 6\n88 512') as command:
            measured = meter._sample()
            self.assertEqual(measured['method'],'rss')
            self.assertFalse(measured['partial'])
            self.assertEqual(measured['used'],10*1024)
            command.return_value=''
            self.assertTrue(meter._sample()['partial'])
            with patch.object(meter,'_physical',return_value=None):
                failed=meter._sample()
            self.assertEqual(failed['method'],'unavailable')
            self.assertIsNone(failed['used'])
            self.assertEqual(failed['count'],0)

    def test_concurrent_short_cache(self):
        with patch.object(meter,'_sample',return_value={'used':123}) as sample, \
             patch.object(meter.time,'monotonic',return_value=1.0) as clock:
            with ThreadPoolExecutor(max_workers=4) as pool:
                results=list(pool.map(lambda _:meter.memory(), range(20)))
            results[0]['used']=0
            self.assertEqual(meter.memory()['used'],123)
            self.assertEqual(sample.call_count,1)
            clock.return_value=1+meter._TTL
            self.assertEqual(meter.memory()['used'],123)
            self.assertEqual(sample.call_count,2)


if __name__ == '__main__':
    unittest.main()
