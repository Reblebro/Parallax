"""Consent-gated iPhone aggregate endpoint and persistence regressions."""
import copy
import http.client
import importlib.util
import json
from pathlib import Path
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from unittest import TestCase, mock

ROOT = Path(__file__).resolve().parents[1]
sp = importlib.util.spec_from_file_location('phone_api_server', ROOT/'server.py')
server = importlib.util.module_from_spec(sp)
sp.loader.exec_module(server)
from monitor import Monitor, SAMPLE_KEYS, validate_phone as validate


def fixture():
    return {'schema':1,'visible':True,'online':True,'standalone':True,
            'viewport_w':375,'viewport_h':812,'pixel_ratio':2,
            'link_rtt_ms':25.4,'frame_rate_hz':59.8,'storage_used_mib':5.6,
            'storage_quota_mib':2048,'service_worker':True,'failures':0,
            'motion_api':True,'battery_api':False,'connection_api':False,
            'storage_api':True,'camera_api':True,'location_api':True,
            'motion_rms':None,'motion_samples':None}

class PhoneSchemaTests(TestCase):
    def test_capability_schema_closed(self):
        sample = fixture()
        self.assertEqual(set(sample), SAMPLE_KEYS)
        self.assertEqual(validate(sample)['viewport_w'], 375.0)
        for bad in ({'serial':'1234'}, {'location':'37, -122'}, {'message':'hello'}, {'device_id':'phone'}):
            record=copy.deepcopy(sample);record.update(bad)
            with self.assertRaises(ValueError):validate(record)

    def test_rejects_bad_numeric_and_booleans(self):
        for key,value in [('viewport_w',float('nan')),('link_rtt_ms',-1),
                          ('frame_rate_hz',1000),('visible',1),('schema',True),
                          ('motion_rms',51.0),('motion_samples',1001)]:
            record=fixture();record[key]=value
            with self.subTest(key=key):
                with self.assertRaises(ValueError):validate(record)

    def test_none_is_absence_not_invented(self):
        record=fixture();record['frame_rate_hz']=None
        self.assertIsNone(validate(record)['frame_rate_hz'])

    def test_persistent_phone_samples_and_erase(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)/'private'
            monitor=Monitor(root,lambda x:(0,None,None),lambda:None,lambda:[])
            sample=fixture()
            self.assertIsNone(monitor.phone_record(sample,now=999999))
            monitor.phone_consent(True)
            self.assertTrue(monitor.phone_record(sample,now=1000000))
            self.assertFalse(monitor.phone_record(sample,now=1000001))
            self.assertTrue(monitor.phone_record(sample,now=1000005))
            self.assertEqual(monitor.phone_status(now=1000006)['age_seconds'],1)
            self.assertTrue(monitor.phone_status(now=1000027)['present'])
            self.assertFalse(monitor.phone_status(now=1000027)['fresh'])
            new=Monitor(root,lambda x:(0,None,None),lambda:None,lambda:[])
            self.assertEqual(new.phone_status(now=1000006)['sample']['link_rtt_ms'],25.4)
            new.phone_clear()
            self.assertFalse(new.phone_status()['present'])
            with new._db() as con:
                self.assertEqual(con.execute('PRAGMA secure_delete').fetchone()[0],1)
                self.assertEqual(con.execute('SELECT COUNT(*) FROM phone_samples').fetchone()[0],0)
            self.assertEqual((root/'telemetry.sqlite3').stat().st_mode&0o077,0)
            raw=(root/'telemetry.sqlite3').read_bytes()
            self.assertNotIn(b'location',raw)  # no named fields containing location

class PhoneHTTPTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory()
        cls.monitor=Monitor(Path(cls.temp.name)/'private',lambda x:(0,None,None),lambda:None,lambda:[])
        server.MONITOR=cls.monitor
        cls.web=ThreadingHTTPServer(('127.0.0.1',0),server.Handler)
        cls.web.auth_token='very-long-unit-test-pairing-token-0001'
        cls.thread=threading.Thread(target=cls.web.serve_forever,daemon=True);cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.web.shutdown();cls.web.server_close();cls.thread.join(timeout=3)
        server.MONITOR=None
        cls.temp.cleanup()

    def call(self,path,method='GET',value=None,auth=True,headers=None):
        c=http.client.HTTPConnection('127.0.0.1',self.web.server_port,timeout=5)
        h=dict(headers or {})
        if auth:h['Authorization']='Bearer '+self.web.auth_token
        body=None
        if value is not None:
            body=json.dumps(value);h['Content-Type']='application/json'
        c.request(method,path,body=body,headers=h)
        r=c.getresponse();status=r.status;result=json.loads(r.read());header=dict(r.getheaders());c.close()
        return status,result,header

    def test_requires_token_and_same_origin(self):
        self.assertEqual(self.call('/api/phone',auth=False)[0],401)
        self.assertEqual(self.call('/api/phone-sample','POST',fixture(),auth=False)[0],403)
        self.assertEqual(self.call('/api/phone-sample','POST',fixture(),headers={'Origin':'https://evil.example'})[0],403)

    def test_submit_and_summary(self):
        self.assertEqual(self.call('/api/phone-consent','POST',{'enabled':True})[0],200)
        status,returned,_=self.call('/api/phone-sample','POST',fixture())
        self.assertEqual(status,200)
        self.assertIn(returned['status'],('accepted','throttled'))
        code,result,header=self.call('/api/phone')
        self.assertEqual(code,200)
        self.assertEqual(result['sample']['viewport_w'],375)
        self.assertEqual(header['Cache-Control'],'no-store')
        self.assertNotIn('IP',json.dumps(result))
        self.assertNotIn('user_agent',json.dumps(result))

    def test_malformed_samples_blocked(self):
        data=fixture();data['location']='secret'
        status,body,_=self.call('/api/phone-sample','POST',data)
        self.assertEqual(status,400)
        self.assertNotIn('secret',json.dumps(body))
        data=fixture();data['viewport_w']=900000
        self.assertEqual(self.call('/api/phone-sample','POST',data)[0],400)
        data=fixture();data['junk']='a'*4096
        self.assertEqual(self.call('/api/phone-sample','POST',data)[0],413)

    def test_clear_requires_explicit_confirm(self):
        self.assertEqual(self.call('/api/phone-clear','POST',{'confirm':False})[0],400)
        self.assertEqual(self.call('/api/phone-clear','POST',{'confirm':True})[0],200)
        self.assertFalse(self.call('/api/phone')[1]['present'])
        self.assertEqual(self.call('/api/phone-sample','POST',fixture())[0],409)

    def test_host_revoke_prevents_delayed_uploads(self):
        self.assertEqual(self.call('/api/phone-consent','POST',{'enabled':1})[0],400)
        self.assertEqual(self.call('/api/phone-consent','POST',{'enabled':True})[0],200)
        self.assertEqual(self.call('/api/phone-consent','POST',{'enabled':False})[0],200)
        self.assertEqual(self.call('/api/phone-sample','POST',fixture())[0],409)
        self.assertEqual(self.call('/api/phone-consent','POST',{'enabled':True},auth=False)[0],403)
        self.assertEqual(self.call('/api/phone-consent','POST',{'enabled':True},headers={'Origin':'https://evil.example'})[0],403)

    def test_consent_revocation_survives_restart(self):
        with tempfile.TemporaryDirectory() as temp:
            first=Monitor(Path(temp)/'private',lambda x:(0,None,None),lambda:None,lambda:[])
            first.phone_consent(True)
            self.assertTrue(first.phone_record(fixture(),now=1000000))
            first.phone_clear()
            second=Monitor(Path(temp)/'private',lambda x:(0,None,None),lambda:None,lambda:[])
            self.assertIsNone(second.phone_record(fixture(),now=1000100))
            self.assertFalse(second.phone_status()['present'])
