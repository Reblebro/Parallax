"""Controller v97 source-contract regression fixtures, not claimed live inference."""
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock
import server
import monitor

OID='a'*40
OID2='b'*40
EXPERIMENT='c'*32
NOW=1785550000

def write(path,obj):
    path.write_text(json.dumps(obj,sort_keys=True)+'\n')

class ControllerV97Tests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.summary={'format':'seth-development-status-v2','cycles':1,'verified':1,
                      'statuses':['verified_candidate'],'targets':['python-traceback'],
                      'initial_source':OID,'experimental_head':OID2,'current_source':OID,
                      'source_advanced':False,'backend':'mutation','production_activated':False,
                      'overall_intelligence':'not measured'}
        self.last={'policy':'selfdev-v2-review-only','id':EXPERIMENT,'baseline':OID,
                   'next_baseline':OID2,'candidate_commit':OID2,'target':'python-traceback',
                   'status':'verified_candidate','backend':'mutation',
                   'waypoint_checkpoint':19,'finished_at':NOW-120,'production_activated':False,
                   'secret':'private model prompt','raw_path':'/home/private'}
        write(self.root/'summary.json',self.summary);write(self.root/'last.json',self.last)
        write(self.root/'observation.json',{'format':'seth-development-observation-v2',
          'policy':'selfdev-v2-review-only','phase':'awaiting_review','status':'verified_candidate',
          'baseline':OID,'observed_at':NOW-100,'active':False})

    def observe(self):return server.self_development_evidence(self.root,NOW)
    def test_real_v97_schema_compatibility_and_redaction(self):
        r=self.observe()
        self.assertEqual(r['controller'],'v97')
        self.assertEqual(r['backend'],'mutation')
        self.assertEqual(r['engine_origin'],'deterministic_mutation')
        self.assertEqual(r['phase'],'awaiting_review')
        self.assertFalse(r['active'])
        self.assertEqual(r['experiment_id'],EXPERIMENT)
        self.assertEqual(r['waypoint_checkpoint'],19)
        self.assertEqual(r['verified_cycles'],1)
        self.assertEqual(r['experimental_head'],OID2[:12])
        self.assertNotIn('private',json.dumps(r))

    def test_stale_or_recent_active_marker_is_never_liveness(self):
        write(self.root/'active.json',{'id':'d'*32,'started':NOW,'baseline':OID,'backend':'mutation'})
        # filesystem modification timestamp reflects current host time, not
        # the fixture's reported NOW; use injected wall clock consistently.
        self.assertFalse(self.observe()['active'])
        self.assertIn(self.observe().get('activity'),('stale_marker','unverified_marker'))
        self.assertNotIn('running',str(self.observe()))

    def test_cross_session_status_mismatch_rejected(self):
        self.summary['statuses']=['rejected'];write(self.root/'summary.json',self.summary)
        self.assertEqual(self.observe()['state'],'inconsistent')

    def test_unknown_and_oversized_receipts_fail_closed(self):
        self.summary['format']='new-unsupported-contract';write(self.root/'summary.json',self.summary)
        self.assertEqual(self.observe()['state'],'unsupported_schema')
        write(self.root/'summary.json',{'format':'seth-development-status-v2','private':'z'*150000})
        self.assertEqual(self.observe()['state'],'unavailable')

    def test_symlink_receipt_rejected(self):
        (self.root/'last.json').unlink();(self.root/'last.json').symlink_to('/etc/passwd')
        self.assertEqual(self.observe()['state'],'unavailable')

    def test_read_only_v96_fallback(self):
        (self.root/'summary.json').unlink()
        write(self.root/'last.json',{'policy':'selfdev-v1-review-only',
                    'status':'verified_candidate','waypoint_checkpoint':7,'baseline':OID})
        r=self.observe()
        self.assertEqual(r['controller'],'v96')
        self.assertFalse(r['active'])

    def test_transient_ages_do_not_change_waypoint_identity(self):
        doc=self.observe()
        second=dict(doc,age_seconds=doc['age_seconds']+100,observed_at=doc['observed_at']+100)
        self.assertEqual(server.stable_evidence_digest('observe_self_development',doc),
                         server.stable_evidence_digest('observe_self_development',second))

class ManagedConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.main=self.root/'Seth Main';self.main.mkdir()
        self.state=self.root/'State Directory';self.state.mkdir()
        self.confdir=self.root/'private';self.confdir.mkdir(mode=0o700)
        self.db=self.root/'waypoints.sqlite'
        for file in ('self_evolve97.py','topics.py','waypoints.py'):(self.main/file).write_text('# fixture source\n')
        self.override=mock.patch.object(server,'INTEGRATION_FILE',self.confdir/'integration.json')
        self.override.start();self.addCleanup(self.override.stop)

    def test_config_persists_with_private_permissions(self):
        r=server.configure_integration(self.main,self.state,self.db,True)
        self.assertEqual(r['state'],'configured')
        self.assertTrue(r['review_requests'])
        self.assertEqual(server.INTEGRATION_FILE.stat().st_mode & 0o077,0)
        self.assertEqual(server.operator_paths()['repo'],self.main)
        self.assertEqual(server.operator_paths()['state'],self.state)
        self.assertEqual(server.operator_paths()['db'],self.db)
        self.assertNotIn(str(self.main),json.dumps(r))

    def test_tamper_or_insecure_mode_blocks_config(self):
        server.configure_integration(self.main,self.state,self.db)
        server.INTEGRATION_FILE.chmod(0o644)
        self.assertEqual(server.integration_preflight()['state'],'invalid_configuration')
        self.assertFalse(server.integration_preflight()['review_requests'])

    def test_readonly_review_request_is_inert(self):
        self.assertFalse(server.integration_preflight()['review_requests'])
        self.assertFalse(server.process_mobile_dev_task('request_development_review')['executed'])
        with tempfile.TemporaryDirectory() as state:
            queue=monitor.MobileDevQueue(monitor.Monitor(Path(state),lambda _: (None,None,None),lambda:None,lambda:[]))
            request=queue.submit('e'*32,'request_development_review')
            self.assertEqual(request['state'],'queued')
            taken=queue.claim();self.assertEqual(taken['kind'],'request_development_review')
            final=queue.finish(taken['request_id'],'awaiting_authorization',server.process_mobile_dev_task(taken['kind']))
            self.assertEqual(final['state'],'awaiting_authorization')
            self.assertTrue(queue.submit('e'*32,'request_development_review')['duplicate'])

if __name__=='__main__':unittest.main()
