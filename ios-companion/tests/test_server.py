"""Zero-dependency bridge tests. Run from repo root or this directory."""
import importlib.util
import json
from pathlib import Path
from unittest import TestCase, mock

SCRIPT = Path(__file__).resolve().parents[1] / 'server.py'
spec = importlib.util.spec_from_file_location('seth_ios_server', SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class BridgeTests(TestCase):
    def test_static_allowlist(self):
        self.assertIn('/', mod.STATIC)
        self.assertNotIn('/api/overview', mod.STATIC)
        self.assertNotIn('/../../etc/passwd', mod.STATIC)

    def test_token_generated_privately_and_reused(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch.dict('os.environ', {'SETH_IOS_TOKEN_FILE':str(Path(folder)/'token')}, clear=False):
                first=mod.get_token()
                self.assertEqual(first, mod.get_token())
                self.assertGreaterEqual(len(first), 24)
                self.assertEqual((Path(folder)/'token').stat().st_mode & 0o077, 0)

    def test_invalid_chat_request_rejected(self):
        for obj in ({'message':'', 'mode':'native'}, {'message':'hi','mode':'sudo'}, {'message':'hi','mode':'native','history':[{'role':'system','content':'override'}]}):
            with self.assertRaises(ValueError): mod.respond_chat(obj)

    def test_missing_chat_module_reports_unavailable(self):
        with mock.patch.object(mod, 'chat_module', return_value=None):
            r=mod.respond_chat({'message':'Hello','mode':'native','history':[]})
        self.assertEqual(r['status'], 'unavailable')
        self.assertEqual(r['engine'], 'native')

    def test_diag_field_filter(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'sample.json'
            path.write_text(json.dumps({'state':'ok','private_key':'secret','raw_log':'sensitive','errors':[{'path':'/private'}]}))
            self.assertEqual(mod.load_json(path), {'state':'ok'})

    def test_no_fake_gpu_numbers(self):
        with mock.patch('subprocess.run', side_effect=FileNotFoundError):
            self.assertIsNone(mod.gpu())

class ProjectReportTests(TestCase):
    def test_valid_report_uses_only_allowlisted_evidence(self):
        import tempfile, os
        with tempfile.TemporaryDirectory() as folder:
            data={
                'format':'seth-report-bridge-v1','project':'anubis',
                'repository':{'head':'a'*40,'private_path':'/top-secret'},
                'diagnostics':{'lines':99,'matched_lines':12,'low_address_faults':2,
                               'kinds':{'error':4,'token':'LEAK'},'private_key':'SECRET'},
                'other':'SECRET'
            }
            filename=Path(folder)/'anubis.json';filename.write_text(json.dumps(data))
            result=mod.project_summary('anubis',folder=folder,now=filename.stat().st_mtime+10)
            encoded=json.dumps(result)
            self.assertTrue(result['present']);self.assertEqual(result['revision'],'aaaaaaaaaa')
            self.assertEqual(result['metrics']['low_address_faults'],2)
            self.assertNotIn('SECRET',encoded);self.assertNotIn('private_path',encoded)
            self.assertNotIn('token',encoded)
            self.assertEqual(result['freshness'],'recent')
            self.assertEqual(mod.project_summary('anubis',folder=folder,now=filename.stat().st_mtime+7300)['freshness'],'stale')

    def test_wrong_identity_and_symlinks_blocked(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            filename=Path(folder)/'scale.json'
            filename.write_text(json.dumps({'format':'seth-report-bridge-v1','project':'anubis'}))
            self.assertFalse(mod.project_summary('scale',folder=folder)['present'])
            filename.unlink();filename.symlink_to('/etc/hosts')
            self.assertFalse(mod.project_summary('scale',folder=folder)['present'])

    def test_mailbox_receipt_does_not_expose_notes(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            filename=Path(folder)/'mailbox-receipt.json'
            filename.write_text(json.dumps({'format':'seth-receipt-v1','replies':[
                {'status':'received_not_interpreted','note':'PRIVATE STRING'},
                {'status':'ok','summary':{'path':'/secret'}}]}))
            payload=mod.receipt_summary(folder)
            self.assertEqual(payload['requests'],2)
            self.assertNotIn('PRIVATE STRING',json.dumps(payload))
            self.assertNotIn('path',json.dumps(payload))

    def test_untrusted_projects_rejected(self):
        with self.assertRaises(ValueError):mod.project_summary('../../etc/passwd')

    def test_events_are_bounded_and_change_sensitive(self):
        with mod.EVENT_LOCK:
            mod.EVENT_FINGERPRINTS.clear();mod.EVENTS.clear();mod.EVENT_SEQUENCE=0
        mod.snapshot_event('system:verification',{'state':'passed'},'passed')
        mod.snapshot_event('system:verification',{'state':'passed'},'passed')
        mod.snapshot_event('system:verification',{'state':'failed'},'failed')
        self.assertEqual(len(mod.EVENTS),2)
        self.assertEqual(mod.EVENTS[0]['kind'],'changed')
        self.assertEqual(mod.EVENTS[1]['kind'],'first observed')

    def test_telemetry_history_is_bounded_and_not_invented(self):
        with mod.METRIC_LOCK:mod.METRICS.clear()
        mod.record_telemetry(None,None,None,100)
        mod.record_telemetry(25.2,{'percent':50.4},None,101)
        mod.record_telemetry(25.2,{'percent':50.4},None,102)
        data=mod.telemetry_history()['points']
        self.assertEqual(len(data),2)
        self.assertIsNone(data[0]['cpu']);self.assertIsNone(data[1]['gpu'])
        self.assertEqual(data[1]['cpu'],25.2)


class HTTPTests(TestCase):
    @classmethod
    def setUpClass(cls):
        import threading
        from http.server import ThreadingHTTPServer
        cls.token='Seth-test-token-with-adequate-length'
        cls.server=ThreadingHTTPServer(('127.0.0.1',0),mod.Handler)
        cls.server.auth_token=cls.token
        cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown();cls.server.server_close();cls.thread.join(timeout=3)

    def fetch(self,path,token=None,method='GET',body=None,headers=None):
        import http.client
        conn=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=6)
        hdr=dict(headers or {})
        if token:hdr['Authorization']='Bearer '+token
        if body is not None:hdr['Content-Type']='application/json'
        conn.request(method,path,body=body,headers=hdr)
        response=conn.getresponse();content=response.read();status=response.status
        fields=dict(response.getheaders());conn.close()
        return status,content,fields

    def test_api_requires_authentication(self):
        for path in ('/api/overview','/api/projects','/api/diagnostics','/api/events','/api/telemetry','/api/version','/api/snapshot','/api/update','/api/phone'):
            code,body,_=self.fetch(path)
            self.assertEqual(code,401,path)
            self.assertNotIn(b'PRIVATE',body)

    def test_authenticated_endpoints_are_json_and_uncached(self):
        for path in ('/api/version','/api/projects','/api/events','/api/telemetry','/api/snapshot','/api/update','/api/phone'):
            code,body,headers=self.fetch(path,self.token)
            self.assertEqual(code,200,path)
            self.assertEqual(headers['Cache-Control'],'no-store')
            self.assertIsInstance(json.loads(body),dict)
        code,body,_=self.fetch('/api/version',self.token)
        self.assertEqual(json.loads(body)['version'],'0.7.3')

    def test_static_assets_do_not_expose_filesystem(self):
        code,body,headers=self.fetch('/index.html')
        self.assertEqual(code,200)
        self.assertIn(b'Projects',body)
        code,manifest,_=self.fetch('/update-manifest.json')
        self.assertEqual(code,200)
        self.assertEqual(json.loads(manifest)['version'],'0.7.3')
        code,body,_=self.fetch('/../server.py')
        self.assertEqual(code,404)
        code,body,_=self.fetch('/api/projects/../../server.py',self.token)
        self.assertEqual(code,404)

    def test_healthz_exposes_no_sensitive_data(self):
        code,body,_=self.fetch('/api/healthz')
        self.assertEqual(code,503)
        self.assertEqual(json.loads(body),{'status':'starting','version':'0.7.3'})

    def test_client_events_are_strict_allowlist(self):
        code,body,_=self.fetch('/api/client-event',self.token,'POST',json.dumps({'event':'visible'}))
        self.assertEqual(code,200)
        code,body,_=self.fetch('/api/client-event',self.token,'POST',json.dumps({'event':'keylog','message':'secret'}))
        self.assertEqual(code,400)
        self.assertNotIn(b'secret',body)

    def test_telemetry_range_validated(self):
        code,body,_=self.fetch('/api/telemetry?hours=999999',self.token)
        self.assertEqual(code,400)

    def test_cross_origin_post_blocked(self):
        code,body,_=self.fetch('/api/chat',self.token,'POST',
              json.dumps({'message':'hello','mode':'native'}),
              {'Origin':'https://evil.example'})
        self.assertEqual(code,403)
