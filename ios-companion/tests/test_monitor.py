"""Persistent offline metrics and secure storage regressions."""
import importlib.util
import os
from pathlib import Path
import tempfile
import time
from unittest import TestCase

base=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('seth_ios_monitor',base/'monitor.py')
mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)

class MonitorTests(TestCase):
    def test_background_collection_without_phone(self):
        with tempfile.TemporaryDirectory() as folder:
            samples=[]
            def sampler(query_gpu):
                samples.append(query_gpu)
                return 23.5,{'percent':49.0},{'percent':50.0} if query_gpu else None
            m=mod.Monitor(Path(folder)/'private',sampler,lambda:None,lambda:[],interval=5)
            m.start()
            for _ in range(50):
                if m.snapshot()['sample']:break
                time.sleep(0.02)
            m.stop()
            self.assertGreaterEqual(len(samples),1)
            self.assertEqual(m.snapshot()['sample']['cpu_percent'],23.5)
            self.assertEqual(m.snapshot()['collection']['mode'],'host background')
            self.assertTrue(m.history(1)['points'])
            self.assertEqual((Path(folder)/'private').stat().st_mode&0o077,0)
            self.assertEqual((Path(folder)/'private'/'telemetry.sqlite3').stat().st_mode&0o077,0)

    def test_history_is_bounded_and_downsampled(self):
        with tempfile.TemporaryDirectory() as folder:
            m=mod.Monitor(Path(folder)/'private',lambda x:(0,None,None),lambda:None,lambda:[],10)
            with m._db() as db:
                now=int(time.time())
                db.executemany('INSERT INTO samples(t,cpu,ram,gpu) VALUES (?,?,?,?)',
                    [(now-3600+i*10,float(i%100),50.0,None) for i in range(360)])
            data=m.history(1)
            self.assertLessEqual(len(data['points']),mod.MAX_QUERY_POINTS)
            self.assertIsNone(data['points'][0]['gpu'])

    def test_unsafe_directories_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            private=Path(folder)/'unsafe';private.mkdir(mode=0o755)
            m=mod.Monitor(private,lambda x:None,lambda:None,lambda:[])
            with self.assertRaises(ValueError):
                with m._db(): pass

    def test_invalid_windows_clamped(self):
        with tempfile.TemporaryDirectory() as folder:
            m=mod.Monitor(Path(folder)/'private',lambda x:None,lambda:None,lambda:[])
            self.assertEqual(m.history(-3)['hours'],1)
            self.assertEqual(m.history(1000)['hours'],24)
