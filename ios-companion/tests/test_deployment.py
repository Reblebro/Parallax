"""Simulate good updates and broken updates without touching real systemd."""
import importlib.util
import json
from pathlib import Path
import tempfile
from unittest import TestCase,mock

base=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('seth_ios_updater_scenarios',base/'updater.py')
up=importlib.util.module_from_spec(spec);spec.loader.exec_module(up)

class DeploymentTests(TestCase):
    def scenario(self, probe_works):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)/'private';root.mkdir(mode=0o700)
            old=root/'old';old.mkdir(mode=0o700)
            manifest=json.loads((base/up.MANIFEST).read_text())
            manifest['sequence']=2
            manifest['version']='0.6.0'
            for name in up.ALLOWED:
                raw=(base/name).read_bytes()
                if name in ('server.py','app.js','sw.js'):
                    raw=raw.replace(b'0.7.3',b'0.6.0')
                (old/name).write_bytes(raw)
                import hashlib
                manifest['files'][name]=hashlib.sha256(raw).hexdigest()
            (old/up.MANIFEST).write_text(json.dumps(manifest))
            current=root/'current';current.symlink_to(old)
            new_manifest=(base/up.MANIFEST).read_bytes()
            def content_at(commit,filename,limit):
                return new_manifest if filename==up.MANIFEST else (base/filename).read_bytes()
            with mock.patch.object(up,'activation_announcement',return_value={'commit':'a'*40,'sequence':12,'version':'0.7.3'}),\
                 mock.patch.object(up,'content_at',side_effect=content_at),\
                 mock.patch.object(up,'restart_service',return_value=True) as restart,\
                 mock.patch.object(up,'probe',return_value=probe_works):
                if probe_works:
                    self.assertEqual(up.update(root),'activated')
                    self.assertNotEqual(current.resolve(),old)
                else:
                    with self.assertRaisesRegex(RuntimeError,'rolled back'):
                        up.update(root)
                    self.assertEqual(current.resolve(),old)
                    self.assertEqual(restart.call_count,2)
            status=json.loads((root/'updates'/'status.json').read_text())
            self.assertEqual(status['status'],'activated' if probe_works else 'rolled_back')

    def test_restart_exception_also_rolls_back(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)/'private';root.mkdir(mode=0o700)
            old=root/'old';old.mkdir(mode=0o700)
            manifest=json.loads((base/up.MANIFEST).read_text())
            manifest['sequence']=2;manifest['version']='0.6.0'
            for name in up.ALLOWED:
                raw=(base/name).read_bytes()
                if name in ('server.py','app.js','sw.js'):
                    raw=raw.replace(b'0.7.3',b'0.6.0')
                (old/name).write_bytes(raw)
                import hashlib
                manifest['files'][name]=hashlib.sha256(raw).hexdigest()
            (old/up.MANIFEST).write_text(json.dumps(manifest))
            current=root/'current';current.symlink_to(old)
            new_manifest=(base/up.MANIFEST).read_bytes()
            def content_at(commit,filename,limit):
                return new_manifest if filename==up.MANIFEST else (base/filename).read_bytes()
            with mock.patch.object(up,'activation_announcement',return_value={'commit':'b'*40,'sequence':12,'version':'0.7.3'}), \
                 mock.patch.object(up,'content_at',side_effect=content_at), \
                 mock.patch.object(up,'restart_service',side_effect=[OSError('systemctl unavailable'),True]) as restart:
                with self.assertRaisesRegex(RuntimeError,'rolled back'):
                    up.update(root)
            self.assertEqual(current.resolve(),old)
            self.assertEqual(restart.call_count,2)
            status=json.loads((root/'updates'/'status.json').read_text())
            self.assertEqual(status['status'],'rolled_back')

    def test_stages_and_activates_if_healthy(self):self.scenario(True)
    def test_rolls_back_when_server_unhealthy(self):self.scenario(False)
