"""Regression tests for collector liveness and authenticated activation gating."""
import http.client
import importlib.util
import json
from pathlib import Path
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import TestCase, mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('seth_ios_v05_server_readiness',ROOT/'server.py')
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)
from monitor import Monitor
upspec=importlib.util.spec_from_file_location('seth_ios_v05_updater_readiness',ROOT/'updater.py')
updater=importlib.util.module_from_spec(upspec)
upspec.loader.exec_module(updater)


class CollectionLivenessTests(TestCase):
    def test_stale_sample_does_not_look_live(self):
        with tempfile.TemporaryDirectory() as folder:
            m=Monitor(Path(folder)/'private',lambda x:(0,None,None),lambda:None,lambda:[])
            m.thread=mock.Mock()
            m.thread.is_alive.return_value=True
            m.current={'time':1000,'cpu_percent':10,'gpu_measured_at':995,'gpu_age_seconds':0}
            m.last_success_at=1000
            fresh=m.snapshot(now=1001)
            self.assertTrue(fresh['collection']['healthy'])
            self.assertEqual(fresh['sample']['gpu_age_seconds'],6)
            stale=m.snapshot(now=1030)
            self.assertFalse(stale['collection']['healthy'])
            self.assertEqual(stale['collection']['sample_age_seconds'],30)
            self.assertEqual(stale['sample']['gpu_age_seconds'],35)
            m.thread.is_alive.return_value=False
            self.assertFalse(m.snapshot(now=1001)['collection']['healthy'])

    def test_readiness_fails_for_missing_or_stale_collector(self):
        original=server.MONITOR
        try:
            server.MONITOR=None
            result=server.readiness_snapshot()
            self.assertFalse(result['ready'])
            server.MONITOR=mock.Mock()
            server.MONITOR.snapshot.return_value={'collection':{'healthy':True}}
            result=server.readiness_snapshot()
            self.assertTrue(result['ready'])
            self.assertEqual(result['app_shell'],'present')
            server.MONITOR.snapshot.return_value={'collection':{'healthy':False}}
            self.assertFalse(server.readiness_snapshot()['ready'])
        finally:
            server.MONITOR=original


class ReadinessHTTPTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.web=ThreadingHTTPServer(('127.0.0.1',0),server.Handler)
        cls.web.auth_token='an-authentication-token-long-enough'
        cls.thread=threading.Thread(target=cls.web.serve_forever,daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.web.shutdown();cls.web.server_close();cls.thread.join(timeout=3)

    def request(self,authorized):
        conn=http.client.HTTPConnection('127.0.0.1',self.web.server_port,timeout=3)
        headers={'Authorization': 'Bearer '+self.web.auth_token} if authorized else {}
        conn.request('GET','/api/readiness',headers=headers)
        response=conn.getresponse()
        code=response.status
        data=json.loads(response.read())
        conn.close()
        return code,data

    def test_healthz_fails_closed_without_collector(self):
        prior=server.MONITOR
        try:
            server.MONITOR=None
            conn=http.client.HTTPConnection('127.0.0.1',self.web.server_port,timeout=3)
            conn.request('GET','/api/healthz')
            response=conn.getresponse()
            self.assertEqual(response.status,503)
            self.assertEqual(json.loads(response.read())['status'],'starting')
            conn.close()
        finally:
            server.MONITOR=prior

    def test_requires_auth_and_refuses_stale_collector(self):
        original=server.MONITOR
        try:
            server.MONITOR=mock.Mock()
            server.MONITOR.snapshot.return_value={'collection':{'healthy':False}}
            self.assertEqual(self.request(False)[0],401)
            self.assertEqual(self.request(True)[0],503)
            # Older v0.4 updater probes /api/healthz; v0.5 keeps it safe.
            conn=http.client.HTTPConnection('127.0.0.1',self.web.server_port,timeout=3)
            conn.request('GET','/api/healthz')
            answer=conn.getresponse()
            self.assertEqual(answer.status,503)
            answer.read();conn.close()
            server.MONITOR.snapshot.return_value={'collection':{'healthy':True}}
            code,data=self.request(True)
            self.assertEqual(code,200)
            self.assertEqual(data['version'],'0.7.3')
            self.assertTrue(data['ready'])
        finally:
            server.MONITOR=original


class UpdateProbeTests(TestCase):
    def test_probe_requires_three_authenticated_ready_samples(self):
        calls=[]
        class Fake(BaseHTTPRequestHandler):
            protocol_version='HTTP/1.1'
            def log_message(self,*args): pass
            def do_GET(self):
                calls.append((self.path,self.headers.get('Authorization')))
                data=json.dumps({'version':'0.7.3','ready':True,'collector':'healthy','app_shell':'present'}).encode()
                self.send_response(200)
                self.send_header('Content-Length',str(len(data)))
                self.end_headers();self.wfile.write(data)
        with ThreadingHTTPServer(('127.0.0.1',0),Fake) as web:
            thread=threading.Thread(target=web.serve_forever,daemon=True);thread.start()
            try:
                with mock.patch.object(updater,'get_local_token',return_value='test-token-0000000000000000'):
                    self.assertTrue(updater.probe('0.7.3',port=web.server_port,attempts=4))
                    self.assertFalse(updater.probe('0.7.3',port=web.server_port,attempts=2))
                self.assertGreaterEqual(len(calls),5)
                self.assertTrue(all(path=='/api/readiness' for path,_ in calls))
                self.assertTrue(all(auth=='Bearer test-token-0000000000000000' for _,auth in calls))
            finally:
                web.shutdown();thread.join(timeout=3)
