"""Independent integration checks for Seth.Mobile's machine-readable gates."""
import base64
import hashlib
import http.client
import json
from pathlib import Path
import shutil
import tempfile
import threading
import unittest
from unittest import mock
from http.server import ThreadingHTTPServer

import server
import updater

ROOT=Path(__file__).resolve().parents[1]
PREVIOUS=Path('/mnt/data/seth-ios-v0.5.2/ios-companion')


class SourceInspectionTests(unittest.TestCase):
    def test_source_inventory_and_commitment(self):
        report=updater.inspect_source(ROOT)
        self.assertEqual(report['integrity'],'verified')
        self.assertEqual(report['version'],'0.7.3')
        self.assertEqual(report['sequence'],12)
        self.assertEqual({x['file'] for x in report['files']},set(updater.ALLOWED))
        self.assertEqual(report['candidate_approved'],False)
        source=next(x for x in report['files'] if x['file']=='server.py')
        self.assertIn('readiness_snapshot',source['top_level_functions'])
        self.assertEqual(source['sha256'],hashlib.sha256((ROOT/'server.py').read_bytes()).hexdigest())
        self.assertNotIn(str(ROOT),str(report))

    def test_comparison_reuses_verified_baseline(self):
        if not PREVIOUS.exists():self.skipTest('old source not attached')
        report=updater.inspect_source(ROOT,baseline=PREVIOUS)
        self.assertEqual(report['comparison']['baseline_version'],'0.5.2')
        self.assertTrue(report['comparison']['sequence_increased'])
        self.assertIn('updater.py',report['comparison']['changed_files'])
        self.assertIn('server.py',report['comparison']['changed_files'])
        self.assertFalse(report['candidate_approved'])

    def test_tampered_source_and_symlink_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            target=Path(tmp)
            for name in (*updater.ALLOWED,updater.MANIFEST):
                shutil.copyfile(ROOT/name,target/name)
            with (target/'app.js').open('a') as f:f.write('//tampered')
            with self.assertRaisesRegex(ValueError,'hash mismatch'):
                updater.inspect_source(target)
            shutil.copyfile(ROOT/'app.js',target/'app.js')
            (target/'style.css').unlink();(target/'style.css').symlink_to(ROOT/'style.css')
            with self.assertRaisesRegex(ValueError,'unsafe release file'):
                updater.inspect_source(target)

    def test_isolation_never_falls_back_to_host(self):
        with mock.patch.object(updater.shutil,'which',return_value=None):
            self.assertEqual(updater.isolated_tests(ROOT),'unavailable_no_bubblewrap')
        # Portable synthetic baseline: tests do not depend on /mnt/data or on
        # the previous release archive being present on the actual laptop.
        with tempfile.TemporaryDirectory() as tmp:
            target=Path(tmp)
            for name in (*updater.ALLOWED,updater.MANIFEST):
                shutil.copyfile(ROOT/name,target/name)
            with (target/'style.css').open('a') as f:f.write('\n/* prior fixture */\n')
            manifest=json.loads((target/updater.MANIFEST).read_text())
            manifest['sequence']=7
            manifest['files']['style.css']=hashlib.sha256((target/'style.css').read_bytes()).hexdigest()
            (target/updater.MANIFEST).write_text(json.dumps(manifest))
            with mock.patch.object(updater,'isolated_tests',return_value='passed'):
                report=updater.inspect_source(ROOT,baseline=target,run_tests=True)
                self.assertEqual(report['comparison']['changed_files'],['style.css'])
                self.assertTrue(report['ready_for_independent_review'])
                self.assertFalse(report['candidate_approved'])


    def test_noop_update_cannot_be_review_ready(self):
        with tempfile.TemporaryDirectory() as tmp:
            target=Path(tmp)
            for name in (*updater.ALLOWED,updater.MANIFEST):
                shutil.copyfile(ROOT/name,target/name)
            manifest=json.loads((target/updater.MANIFEST).read_text())
            manifest['sequence']=7
            (target/updater.MANIFEST).write_text(json.dumps(manifest))
            with mock.patch.object(updater,'isolated_tests',return_value='passed'):
                report=updater.inspect_source(ROOT,baseline=target,run_tests=True)
                self.assertFalse(report['ready_for_independent_review'])
                self.assertEqual(report['comparison']['changed_files'],[])
                self.assertFalse(report['candidate_approved'])



class PinnedActivationTests(unittest.TestCase):
    def channel(self,**changes):
        doc={'format':'seth-ios-activation-v1','sequence':12,'version':'0.7.3','commit':'a'*40}
        doc.update(changes)
        raw=base64.b64encode(json.dumps(doc).encode()).decode()
        return {'type':'file','encoding':'base64','content':raw}

    def test_announcement_is_pinned_not_moving_main(self):
        with mock.patch.object(updater,'json_api',return_value=self.channel()) as call:
            self.assertEqual(updater.activation_announcement()['commit'],'a'*40)
            self.assertEqual(call.call_args.args[0],updater.CHANNEL)

    def test_malformed_channel_fails_closed(self):
        for data in [self.channel(commit='../evil'),self.channel(sequence=True),
                     self.channel(version='0.6'),self.channel(unknown='x'),
                     {'type':'file','encoding':'base64','content':'not+base64!!!'}]:
            with self.subTest(data=data):
                with mock.patch.object(updater,'json_api',return_value=data):
                    with self.assertRaises(RuntimeError):updater.activation_announcement()

    def test_mismatched_announcement_never_downloads_other_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'private';root.mkdir(mode=0o700)
            official=(ROOT/updater.MANIFEST).read_bytes()
            def read(commit,name,size):
                self.assertEqual(commit,'a'*40)
                if name==updater.MANIFEST:return official
                raise AssertionError('unexpected source download before release validation')
            with mock.patch.object(updater,'activation_announcement',return_value={
                     'sequence':12,'version':'0.8.0','commit':'a'*40}),\
                 mock.patch.object(updater,'content_at',side_effect=read):
                with self.assertRaisesRegex(RuntimeError,'does not match pinned release'):
                    updater.update(root)
            self.assertFalse((root/'current').exists())

    def test_corrupted_installed_bytes_cannot_be_reported_current(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'release';path.mkdir()
            for name in (*updater.ALLOWED,updater.MANIFEST):
                shutil.copyfile(ROOT/name,path/name)
            (path/'server.py').write_text('bad')
            with self.assertRaisesRegex(RuntimeError,'installed release is corrupt'):
                updater.installed_sequence(path)


class LiveReadinessTests(unittest.TestCase):
    def test_corrupt_shell_causes_failed_readiness(self):
        self.assertTrue(server.runtime_release_integrity())
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for name in (*updater.ALLOWED,updater.MANIFEST):
                shutil.copyfile(ROOT/name,root/name)
            self.assertTrue(server.runtime_release_integrity(root))
            with (root/'index.html').open('a') as f:f.write('<script></script>')
            self.assertFalse(server.runtime_release_integrity(root))

    def test_authenticated_live_readonly_audit_route(self):
        web=ThreadingHTTPServer(('127.0.0.1',0),server.Handler)
        web.auth_token='test-token-abcdefghijklmnopqrstuvwxyz'
        thread=threading.Thread(target=web.serve_forever,daemon=True);thread.start()
        def get(token):
            conn=http.client.HTTPConnection('127.0.0.1',web.server_port,timeout=4)
            conn.request('GET','/api/self-audit',headers={'Authorization':'Bearer '+token} if token else {})
            response=conn.getresponse();data=json.loads(response.read());code=response.status;conn.close()
            return code,data
        try:
            self.assertEqual(get(None)[0],401)
            code,doc=get(web.auth_token)
            self.assertEqual(code,200)
            self.assertEqual(doc['integrity'],'verified')
            self.assertIn('runtime',doc)
            self.assertNotIn('source',doc)
            self.assertNotIn(web.auth_token,json.dumps(doc))
        finally:
            web.shutdown();web.server_close();thread.join(timeout=3)

if __name__=='__main__':unittest.main()
