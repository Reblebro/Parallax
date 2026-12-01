"""Real local HTTP boundary and durable storage tests for Parallax Synapse.

These tests use disposable loopback HTTP and SQLite state, never owner Naroth,
live model inference, an operating service, or production credentials.
"""
import http.client
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import secrets
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer

import monitor
import server
import synapse


class SynapseRegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.mon=monitor.Monitor(Path(self.tmp.name)/"state",
                                 lambda _: (None,None,None),lambda:None,lambda:[])
        self.registry=synapse.NodeRegistry(self.mon)

    def test_issued_keys_are_secret_and_scoped(self):
        node=self.registry.issue("My iPhone",["status:read","task:observe"],now=100)
        self.assertTrue(node["token"].startswith("px1_"))
        self.assertEqual(len(node["node_id"]),32)
        self.assertIsNotNone(self.registry.authenticate("Bearer "+node["token"],now=101))
        self.assertIsNone(self.registry.authenticate("Bearer "+node["token"],required="task:review",now=101))
        self.assertIsNone(self.registry.authenticate("Bearer "+node["token"],now=100+synapse.TOKEN_TTL_SECONDS))
        with self.mon._db() as db:
            row=db.execute("SELECT token_sha256 FROM parallax_nodes").fetchone()[0]
        self.assertNotEqual(row,node["token"])
        self.assertEqual(len(row),64)

    def test_per_node_revocation_survives_restart(self):
        first=self.registry.issue("Phone",["status:read"])
        other=self.registry.issue("Laptop",["status:read"])
        self.assertTrue(self.registry.revoke(first["node_id"]))
        self.assertFalse(self.registry.revoke(first["node_id"]))
        reopened=synapse.NodeRegistry(self.mon)
        self.assertIsNone(reopened.authenticate("Bearer "+first["token"]))
        self.assertIsNotNone(reopened.authenticate("Bearer "+other["token"]))

    def test_fail_closed_enrollment(self):
        for label,scopes in [
            ("bad/slash",["status:read"]),
            ("Phone",[]),
            ("Phone",["exec:shell"]),
            ("Phone",["status:read","status:read"]),
            ("Phone",["task:review"]),
        ]:
            with self.subTest(label=label,scopes=scopes),self.assertRaises((ValueError,PermissionError)):
                self.registry.issue(label,scopes)

    def test_supervisor_truth_and_stale_heartbeat(self):
        state=Path(self.tmp.name)/"supervisor"
        state.mkdir()
        now=int(time.time())
        status=state/"supervisor-status.json"
        base={"format":"seth-development-supervisor-v1",
              "phase":"session_running","observed_at":now,"backend":"mutation",
              "production_activated":False,"child_observed":True,
              "source_commit":"a"*40,"private_token":"MUST_NOT_LEAK"}
        status.write_text(json.dumps(base))
        os.chmod(status,0o600)
        current=synapse.supervisor_observation(state,now=now)
        self.assertEqual(current["state"],"recent_heartbeat")
        self.assertTrue(current["controller_running"])
        self.assertFalse(current["native_model_inference"])
        self.assertNotIn("MUST_NOT_LEAK",json.dumps(current))
        self.assertEqual(synapse.supervisor_observation(state,now=now+30)["state"],"stale")
        self.assertEqual(synapse.supervisor_observation(state,now=now-9)["reason"],"future_heartbeat")
        os.chmod(status,0o644)
        self.assertEqual(synapse.supervisor_observation(state,now=now)["reason"],"unsafe_heartbeat")
        status.unlink()
        status.symlink_to("/etc/passwd")
        self.assertEqual(synapse.supervisor_observation(state,now=now)["state"],"unavailable")

    def test_concurrent_same_node_request_is_exactly_once(self):
        queue=monitor.MobileDevQueue(self.mon)
        node=self.registry.issue("Race",["status:read","task:observe"])
        rid=secrets.token_hex(16)
        def submit(_):
            return queue.submit(rid,"observe_self_development",node_id=node["node_id"])
        with ThreadPoolExecutor(max_workers=6) as pool:
            receipts=list(pool.map(submit,range(6)))
        self.assertEqual(sum(1 for r in receipts if not r["duplicate"]),1)
        self.assertEqual(sum(1 for r in receipts if r["duplicate"]),5)
        self.assertEqual(len(queue.list_recent()),1)

    def test_other_node_cannot_cancel_or_read_receipt(self):
        queue=monitor.MobileDevQueue(self.mon)
        owner=self.registry.issue("Owner",["status:read","task:observe"])
        stranger=self.registry.issue("Stranger",["status:read","task:observe"])
        rid=secrets.token_hex(16)
        queue.submit(rid,"observe_self_development",node_id=owner["node_id"])
        self.assertIsNone(queue.cancel(rid,node_id=stranger["node_id"]))
        self.assertEqual(queue.read(rid,node_id=owner["node_id"])["state"],"queued")
        self.assertEqual(queue.cancel(rid,node_id=owner["node_id"])["state"],"cancelled")

    def test_node_owned_queue_receipts(self):
        queue=monitor.MobileDevQueue(self.mon)
        one=self.registry.issue("One",["status:read","task:observe"])
        two=self.registry.issue("Two",["status:read","task:observe"])
        key=secrets.token_hex(16)
        queue.submit(key,"observe_self_development",node_id=one["node_id"])
        self.assertIsNone(queue.read(key,node_id=two["node_id"]))
        self.assertEqual(queue.read(key,node_id=one["node_id"])["state"],"queued")
        with self.assertRaises(ValueError):
            queue.submit(key,"observe_self_development",node_id=two["node_id"])
        self.assertTrue(queue.submit(key,"observe_self_development",node_id=one["node_id"])["duplicate"])
        resumed=monitor.MobileDevQueue(self.mon)
        self.assertEqual(resumed.read(key,node_id=one["node_id"])["state"],"queued")


class SynapseHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory()
        cls.mon=monitor.Monitor(Path(cls.tmp.name)/"state",
                                lambda _: (None,None,None),lambda:None,lambda:[])
        cls.queue=monitor.MobileDevQueue(cls.mon)
        cls.registry=synapse.NodeRegistry(cls.mon)
        cls.prior=(server.DEV_QUEUE,server.NODE_REGISTRY)
        server.DEV_QUEUE=cls.queue
        server.NODE_REGISTRY=cls.registry
        cls.web=ThreadingHTTPServer(("127.0.0.1",0),server.Handler)
        cls.web.auth_token="owner-test-token-012345678901234567890"
        cls.thread=threading.Thread(target=cls.web.serve_forever,daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.web.shutdown()
        cls.web.server_close()
        cls.thread.join(timeout=3)
        server.DEV_QUEUE,server.NODE_REGISTRY=cls.prior
        cls.tmp.cleanup()

    def request(self,method,path,body=None,token=None):
        conn=http.client.HTTPConnection("127.0.0.1",self.web.server_address[1],timeout=5)
        headers={"Connection":"close"}
        if token:
            headers["Authorization"]="Bearer "+token
        data=None
        if body is not None:
            data=json.dumps(body)
            headers["Content-Type"]="application/json"
        try:
            conn.request(method,path,body=data,headers=headers)
            response=conn.getresponse()
            return response.status,json.loads(response.read())
        finally:
            conn.close()

    def enroll(self,scopes=None):
        scopes=["status:read","task:observe"] if scopes is None else scopes
        result=self.request("POST","/api/node/enroll",
                            {"label":"Integration Test Phone","scopes":scopes},
                            token=self.web.auth_token)
        self.assertEqual(result[0],201,result)
        return result[1]

    def test_explicit_enrollment_and_real_http_handshake(self):
        node=self.enroll()
        status,data=self.request("GET","/api/node/handshake",token=node["token"])
        self.assertEqual(status,200)
        self.assertEqual(data["format"],synapse.PROTOCOL)
        self.assertEqual(data["node"]["node_id"],node["node_id"])
        self.assertFalse(data["capabilities"]["development_execution"])
        self.assertFalse(data["capabilities"]["native_model_inference"])
        self.assertNotIn("token",data["node"])

    def test_master_and_node_credentials_do_not_cross(self):
        node=self.enroll(["status:read"])
        status,_=self.request("GET","/api/node/handshake",token=self.web.auth_token)
        self.assertEqual(status,401)
        status,_=self.request("GET","/api/overview",token=node["token"])
        self.assertEqual(status,401)
        status,_=self.request("POST","/api/node/enroll",
                              {"label":"Bad","scopes":["status:read"]},node["token"])
        self.assertEqual(status,403)
        status,_=self.request("POST","/api/node/task",
                              {"request_id":secrets.token_hex(16),"kind":"inspect_mobile_source"},node["token"])
        self.assertEqual(status,403)

    def test_real_http_receipt_isolation_idempotency_and_revocation(self):
        first=self.enroll()
        second=self.enroll()
        rid=secrets.token_hex(16)
        body={"request_id":rid,"kind":"observe_self_development"}
        status,receipt=self.request("POST","/api/node/task",body,first["token"])
        self.assertEqual(status,202,receipt)
        self.assertEqual(receipt["node_id"],first["node_id"])
        status,again=self.request("POST","/api/node/task",body,first["token"])
        self.assertEqual(status,202)
        self.assertTrue(again["duplicate"])
        status,_=self.request("POST","/api/node/task",body,second["token"])
        self.assertEqual(status,400)
        status,_=self.request("GET","/api/node/task?id="+rid,token=second["token"])
        self.assertEqual(status,404)
        status,same=self.request("GET","/api/node/task?id="+rid,token=first["token"])
        self.assertEqual(status,200)
        self.assertEqual(same["request_id"],rid)
        status,revoked=self.request("POST","/api/node/revoke",
                                    {"node_id":first["node_id"]},self.web.auth_token)
        self.assertEqual(status,200)
        self.assertTrue(revoked["revoked"])
        status,_=self.request("GET","/api/node/task?id="+rid,token=first["token"])
        self.assertEqual(status,401)
        self.assertFalse(self.registry.active(first["node_id"]))

    def test_node_only_cancel_its_own_queue_receipt(self):
        first=self.enroll()
        second=self.enroll()
        rid=secrets.token_hex(16)
        body={"request_id":rid,"kind":"observe_self_development"}
        self.assertEqual(self.request("POST","/api/node/task",body,first["token"])[0],202)
        status,_=self.request("POST","/api/node/cancel",{"request_id":rid},second["token"])
        self.assertEqual(status,404)
        status,receipt=self.request("POST","/api/node/cancel",{"request_id":rid},first["token"])
        self.assertEqual(status,200)
        self.assertEqual(receipt["state"],"cancelled")

    def test_review_does_not_auto_approve_or_execute(self):
        status,response=self.request("POST","/api/node/enroll",
            {"label":"Phone","scopes":["status:read","task:review"]},self.web.auth_token)
        self.assertEqual(status,403)
        self.assertEqual(response["error"],"review_enrollment_disabled")

    def test_no_untrusted_command_endpoints(self):
        node=self.enroll()
        for bad_kind in ("shell","eval","promote_release","restart_host"):
            with self.subTest(bad_kind=bad_kind):
                status,_=self.request("POST","/api/node/task",
                    {"request_id":secrets.token_hex(16),"kind":bad_kind},node["token"])
                self.assertEqual(status,400)


if __name__=="__main__":
    unittest.main()
