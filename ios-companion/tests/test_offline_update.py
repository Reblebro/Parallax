"""App-shell update and previous-updater compatibility checks."""
from pathlib import Path
import importlib.util
from unittest import TestCase

ROOT=Path(__file__).resolve().parents[1]

class OfflineShellTests(TestCase):
    def test_app_shell_updates_as_a_single_release(self):
        sw=(ROOT/'sw.js').read_text()
        self.assertIn("seth-ios-shell-v0.7.3",sw)
        self.assertIn('Promise.all(ASSETS.map(',sw)
        self.assertIn("crypto.subtle.digest('SHA-256'",sw)
        self.assertIn('manifest.files[file] === hex',sw)
        self.assertIn('cache.match(path)',sw)
        self.assertNotIn('cache.put(event.request',sw)
        self.assertIn("url.pathname.startsWith('/api/')",sw)

    def test_app_detects_version_mismatch_and_preserves_chat(self):
        js=(ROOT/'app.js').read_text()
        self.assertIn("const APP_VERSION = '0.7.3'",js)
        self.assertIn("hostVersion !== APP_VERSION",js)
        self.assertIn("const HISTORY_KEY = 'seth-ios-conversations-v2'",js)
        self.assertIn('function schedulePoll()',js)

    def test_v04_updater_accepts_v052_manifest(self):
        old=Path('/mnt/data/seth-ios-v0.4/ios-companion/updater.py')
        if not old.exists():self.skipTest('v0.4 source not mounted')
        spec=importlib.util.spec_from_file_location('published_updater_04',old)
        previous=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(previous)
        manifest=previous.verify_manifest((ROOT/'update-manifest.json').read_bytes())
        self.assertEqual(manifest['sequence'],11)
        previous.verify_files(ROOT,manifest)

    def test_previous_v05_updater_can_validate_patch(self):
        prior=Path('/mnt/data/seth-ios-v0.5/ios-companion/updater.py')
        if not prior.is_file():self.skipTest('v0.5 source not mounted')
        spec=importlib.util.spec_from_file_location('published_updater_05',prior)
        previous=importlib.util.module_from_spec(spec);spec.loader.exec_module(previous)
        manifest=previous.verify_manifest((ROOT/'update-manifest.json').read_bytes())
        self.assertEqual(manifest['sequence'],11)
        previous.verify_files(ROOT,manifest)
