"""Update trust boundary and rollback paths without network or service changes."""
import importlib.util
import hashlib
import json
from pathlib import Path
import tempfile
from unittest import TestCase, mock

base=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('seth_ios_updater',base/'updater.py')
updater=importlib.util.module_from_spec(spec);spec.loader.exec_module(updater)

class UpdaterTests(TestCase):
    def test_bundled_release_verifies(self):
        self.assertEqual(updater.verify_manifest((base/'update-manifest.json').read_bytes())['version'],'0.7.3')
        updater.verify_files(base, updater.verify_manifest((base/'update-manifest.json').read_bytes()))

    def test_extra_files_and_path_traversal_not_accepted(self):
        doc=updater.verify_manifest((base/'update-manifest.json').read_bytes())
        doc['files']['../../evil.py']='0'*64
        with self.assertRaises(ValueError):updater.verify_manifest(json.dumps(doc).encode())
        with self.assertRaises(ValueError):updater.content_at('a'*40,'../../secret',2000)

    def test_digest_fails_closed_on_tamper(self):
        doc=updater.verify_manifest((base/'update-manifest.json').read_bytes())
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            for name in updater.ALLOWED:
                (root/name).write_bytes((base/name).read_bytes())
            (root/'app.js').write_text('UNTRUSTED')
            with self.assertRaisesRegex(ValueError,'hash mismatch'):
                updater.verify_files(root,doc)

    def test_update_check_skips_current_sequence(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)/'private'
            root.mkdir(mode=0o700)
            target=root/'release';target.mkdir(mode=0o700)
            for name in updater.ALLOWED:
                (target/name).write_bytes((base/name).read_bytes())
            (target/updater.MANIFEST).write_bytes((base/updater.MANIFEST).read_bytes())
            (root/'current').symlink_to(target)
            with mock.patch.object(updater,'activation_announcement',return_value={'commit':'b'*40,'sequence':12,'version':'0.7.3'}),mock.patch.object(updater,'content_at',return_value=(base/updater.MANIFEST).read_bytes()):
                self.assertEqual(updater.update(root,check_only=True),'current')
            status=json.loads((root/'updates'/'status.json').read_text())
            self.assertEqual(status['status'],'current')
            self.assertEqual((root/'updates'/'status.json').stat().st_mode & 0o077,0)

    def test_available_does_not_activate(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)/'private';root.mkdir(mode=0o700)
            data=(base/updater.MANIFEST).read_bytes()
            with mock.patch.object(updater,'activation_announcement',return_value={'commit':'b'*40,'sequence':12,'version':'0.7.3'}),mock.patch.object(updater,'content_at',return_value=data):
                self.assertEqual(updater.update(root,check_only=True),'available')
            self.assertFalse((root/'current').exists())

    def test_private_root_required(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)/'open';root.mkdir(mode=0o755)
            with self.assertRaises(ValueError):updater.update(root,check_only=True)

class PreviousUpdaterCompatibilityTests(TestCase):
    def test_previous_published_updater_can_validate_new_release(self):
        old=Path('/mnt/data/seth-ios-v0.3/ios-companion/updater.py')
        if not old.exists():
            self.skipTest('prior release source not available in isolated package')
        import importlib.util
        spec=importlib.util.spec_from_file_location('old_updater_03',old)
        previous=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(previous)
        self.assertEqual(set(previous.ALLOWED),set(updater.ALLOWED))
        doc=previous.verify_manifest((base/updater.MANIFEST).read_bytes())
        previous.verify_files(base,doc)
