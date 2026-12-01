"""Independent host-to-mobile boundary tests: no model-generated code executed."""
import http.client
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import types
import unittest
from unittest import mock
from http.server import ThreadingHTTPServer
import monitor
import server

ID='a'*32
ALT='b'*32

class QueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.mon=monitor.Monitor(Path(self.tmp.name)/'state',lambda _: (None,None,None),lambda:None,lambda:[])
        self.queue=monitor.MobileDevQueue(self.mon)

    def test_durable_idempotent_ack_and_collision(self):
        a=self.queue.submit(ID,'inspect_mobile_source',now=100)
        self.assertEqual(a['state'],'queued');self.assertFalse(a['duplicate'])
        self.assertTrue(self.queue.submit(ID,'inspect_mobile_source',now=101)['duplicate'])
        self.assertEqual(len(self.queue.list_recent()),1)
        with self.assertRaises(ValueError):self.queue.submit(ID,'observe_self_development')
        # A new queue object sees the same record after a host restart.
        self.assertEqual(monitor.MobileDevQueue(self.mon).read(ID)['state'],'queued')

    def test_invalid_ids_and_actions_rejected(self):
        for rid in ('', '../secrets', 'abc', 'F'*32, 'a'*33, None):
            with self.subTest(rid=rid), self.assertRaises(ValueError):self.queue.submit(rid,'inspect_mobile_source')
        for kind in ('shell','run_selfdev','native_infer','arbitrary',''):
            with self.subTest(kind=kind), self.assertRaises(ValueError):self.queue.submit(ALT,kind)

    def test_claim_complete_and_exact_result(self):
        self.queue.submit(ID,'inspect_mobile_source',now=int(time.time()))
        item=self.queue.claim();self.assertEqual(item['state'],'processing')
        self.queue.finish(ID,'completed',{'version':'verified'})
        self.assertEqual(self.queue.read(ID)['result']['version'],'verified')
        with self.assertRaises(ValueError):self.queue.finish(ID,'completed',{'version':'again'})
        self.assertEqual(len(self.queue.list_recent()),1)

    def test_queued_only_cancellation_and_expiry(self):
        self.queue.submit(ID,'inspect_mobile_source',now=100)
        self.assertEqual(self.queue.cancel(ID)['state'],'cancelled')
        self.assertIsNone(self.queue.claim(now=101))
        self.queue.submit(ALT,'observe_self_development',now=200)
        self.assertIsNone(self.queue.claim(now=200+monitor.DEV_TTL))
        self.assertEqual(self.queue.read(ALT)['state'],'expired')

    def test_interrupted_after_host_restart_requires_new_request(self):
        self.queue.submit(ID,'inspect_mobile_source',now=int(time.time()))
        self.queue.claim()
        other=monitor.MobileDevQueue(self.mon)
        self.assertEqual(other.read(ID)['state'],'interrupted')
        self.assertIsNone(other.claim())

    def test_queue_limit_and_receipt_size_limit(self):
        for n in range(24):self.queue.submit(f'{n:032x}','inspect_mobile_source',now=int(time.time()))
        with self.assertRaises(OverflowError):self.queue.submit('f'*32,'inspect_mobile_source')
        picked=self.queue.claim()
        with self.assertRaises(ValueError):self.queue.finish(picked['request_id'],'completed',{'bad':'x'*2100})

    def test_real_host_side_source_inspection(self):
        result=server.process_mobile_dev_task('inspect_mobile_source')
        self.assertEqual(result['evidence']['version'],'0.7.3')
        self.assertEqual(result['evidence']['integrity'],'verified')
        self.assertEqual(result['waypoint']['state'],'not_configured')
        text=json.dumps(result)
        self.assertNotIn(str(Path(self.tmp.name)),text)
        self.assertNotIn('content',text)

class SelfdevObservationTests(unittest.TestCase):
    def test_explicit_configuration_only_and_status_is_historical(self):
        with mock.patch.dict(os.environ,{},clear=True):
            self.assertEqual(server.self_development_evidence()['state'],'not_configured')
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            (folder/'last.json').write_text(json.dumps({'policy':'selfdev-v1-review-only',
                'status':'verified_candidate','production_activated':False,
                'baseline':'a'*40,'waypoint_checkpoint':11,'secret':'very-private-secret','path':'/private'}))
            with mock.patch.dict(os.environ,{'SETH_SELFDEV_STATE':tmp}):
                response=server.self_development_evidence()
            self.assertEqual(response['state'],'historical_receipt')
            self.assertFalse(response['active'])
            self.assertEqual(response['waypoint_checkpoint'],11)
            self.assertNotIn('very-private-secret',json.dumps(response))
            self.assertNotIn('/private',json.dumps(response))
            self.assertFalse(response['production_activated'])
            (folder/'last.json').unlink();(folder/'last.json').symlink_to('/etc/passwd')
            with mock.patch.dict(os.environ,{'SETH_SELFDEV_STATE':tmp}):
                self.assertEqual(server.self_development_evidence()['state'],'unavailable')

    def test_waypoint_uses_main_topics_contract_not_new_database_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo=Path(tmp);(repo/'topics.py').write_text('# trusted stub contract fixture\n');(repo/'waypoints.py').write_text('# source store stub\n')
            fake=types.SimpleNamespace(create=mock.Mock(),show=mock.Mock(return_value={'roots':[str(server.ROOT.resolve())]}),register=mock.Mock(),note=mock.Mock(return_value=43),checkpoint=mock.Mock(return_value=42),read_checkpoint=mock.Mock(return_value={'knowledge':[43]}))
            with mock.patch.object(server,'REPO',repo), mock.patch.dict('sys.modules',{'topics':fake}),\
                 mock.patch.dict(os.environ,{'SETH_MOBILE_WAYPOINT_DB':str(repo/'notes.sqlite')}):
                result=server.mobile_waypoint('inspect_mobile_source','a'*64,{'version':'0.7.3'})
            self.assertEqual(result,{'state':'recorded','checkpoint':42,'knowledge':43})
            self.assertEqual(fake.note.call_args.args[2],'test')
            self.assertNotIn('secret',str(fake.note.call_args))

class HTTPBoundaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder=tempfile.TemporaryDirectory()
        mon=monitor.Monitor(Path(cls.folder.name)/'state',lambda _: (None,None,None),lambda:None,lambda:[])
        cls.queue=monitor.MobileDevQueue(mon)
        cls.original=server.DEV_QUEUE;server.DEV_QUEUE=cls.queue
        cls.web=ThreadingHTTPServer(('127.0.0.1',0),server.Handler)
        cls.web.auth_token='test-token-for-auth-0123456789'
        cls.thread=threading.Thread(target=cls.web.serve_forever,daemon=True);cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.web.shutdown();cls.web.server_close();cls.thread.join(timeout=3)
        server.DEV_QUEUE=cls.original;cls.folder.cleanup()

    def http(self,path,body=None,token=True,origin=None):
        conn=http.client.HTTPConnection('127.0.0.1',self.web.server_port,timeout=4)
        hdr={}
        if token:hdr['Authorization']='Bearer '+self.web.auth_token
        if body is not None:hdr['Content-Type']='application/json'
        if origin:hdr['Origin']=origin
        conn.request('POST' if body is not None else 'GET',path,body=json.dumps(body) if body is not None else None,headers=hdr)
        res=conn.getresponse();payload=json.loads(res.read());code=res.status;conn.close()
        return code,payload

    def test_auth_required_and_no_remote_shell(self):
        self.assertEqual(self.http('/api/dev/status',token=False)[0],401)
        self.assertEqual(self.http('/api/dev/task',{'request_id':ID,'kind':'inspect_mobile_source'},token=False)[0],403)
        self.assertEqual(self.http('/api/dev/task',{'request_id':ID,'kind':'run_selfdev'})[0],400)
        self.assertEqual(self.http('/api/dev/task',{'request_id':ID,'kind':'inspect_mobile_source','shell':'rm -rf /'})[0],400)
        self.assertEqual(self.http('/api/dev/task',{'request_id':ID,'kind':'inspect_mobile_source'},origin='https://untrusted.example')[0],403)

    def test_development_receipts_and_recovery(self):
        status,body=self.http('/api/dev/task',{'request_id':ALT,'kind':'observe_self_development'})
        self.assertEqual(status,202);self.assertFalse(body['duplicate'])
        code,repeat=self.http('/api/dev/task',{'request_id':ALT,'kind':'observe_self_development'})
        self.assertEqual(code,202);self.assertTrue(repeat['duplicate'])
        self.assertEqual(self.http('/api/dev/task?id='+ALT)[1]['state'],'queued')
        status,payload=self.http('/api/dev/status')
        self.assertEqual(status,200);self.assertEqual(payload['connection'],'authenticated_http_not_inference')
        self.assertFalse(payload['capabilities']['automatic_model_generation'])
        status,payload=self.http('/api/dev/cancel',{'request_id':ALT})
        self.assertEqual(payload['state'],'cancelled')

    def test_no_executable_text_and_malformed_ids(self):
        self.assertEqual(self.http('/api/dev/task?id=invalid')[0],400)
        self.assertEqual(self.http('/api/dev/task?id='+'c'*32)[0],404)
        self.assertEqual(self.http('/api/dev/cancel',{'request_id':'oops'})[0],400)

if __name__=='__main__':unittest.main()
