"""Cheap checks for app shell wiring and privacy before an iOS-specific run."""
from pathlib import Path
import re
from unittest import TestCase

ROOT=Path(__file__).resolve().parents[1]

class BrowserContractTests(TestCase):
    def test_all_direct_dom_references_exist(self):
        html=(ROOT/'index.html').read_text()
        js=(ROOT/'app.js').read_text()
        declared=set(re.findall(r'id="([^"]+)"',html))
        referenced=set(re.findall(r"\$\('([^']+)'\)",js))
        self.assertEqual(referenced-declared,set())

    def test_updater_label_name_is_intentionally_mapped(self):
        html=(ROOT/'index.html').read_text();js=(ROOT/'app.js').read_text()
        self.assertIn('id="update-status"',html)
        self.assertIn("id === 'updater' ? 'update-status'",js)

    def test_telemetry_is_explicitly_disabled_by_default(self):
        html=(ROOT/'index.html').read_text();js=(ROOT/'app.js').read_text()
        self.assertIn('id="phone-optin"',html)
        self.assertNotIn('id="phone-optin" checked',html)
        self.assertIn("safeGet(PHONE_DIAG_KEY) === 'yes'",js)
        self.assertIn("document.visibilityState!=='visible'",js)
        self.assertNotIn('navigator.geolocation.getCurrentPosition(',js)
        self.assertNotIn('navigator.mediaDevices.getUserMedia(',js)

    def test_unpair_blocks_late_results_and_clears_host_details(self):
        js=(ROOT/'app.js').read_text()
        self.assertIn('function clearPrivateView()',js)
        self.assertIn('if (identity !== identityEpoch || !token) return;',js)
        self.assertIn('if (identity!==identityEpoch || conversation!==conversationEpoch) return;',js)
        self.assertIn('sharingEpoch++;hostPhoneReady=false;',js)
        self.assertIn('const revoke=revokeHostConsent(priorToken);',js)
        self.assertIn('clearPrivateView();',js)

    def test_stale_pairing_and_deleted_chat_response_are_rejected(self):
        js=(ROOT/'app.js').read_text()
        self.assertIn('if (epoch!==identityEpoch || token!==candidate) return;',js)
        self.assertIn('if (identity!==identityEpoch || conversation!==conversationEpoch) return;',js)
        self.assertIn('conversationEpoch++;conversations[mode]=emptySession()',js)

    def test_unpair_clears_mobile_development_evidence(self):
        js=(ROOT/'app.js').read_text()
        self.assertIn("$('dev-controller').textContent = 'Not connected';",js)
        self.assertIn("$('dev-last').textContent = 'No verified development result received.';",js)
        self.assertIn("safeRemove(DEV_PENDING_KEY);safeRemove(NODE_TOKEN_KEY);safeRemove(NODE_ID_KEY);",js)
        self.assertIn("token='';nodeToken='';nodeId='';ready=false;",js)
        self.assertIn("const revokeNode=revokeNodeOnHost(priorToken,priorNodeId);",js)
        self.assertIn("if(event.key===NODE_TOKEN_KEY||event.key===NODE_ID_KEY)",js)

    def test_other_tabs_observe_revocation(self):
        js=(ROOT/'app.js').read_text()
        self.assertIn("window.addEventListener('storage',event=>{",js)
        self.assertIn('if(event.key===PHONE_DIAG_KEY)',js)
        self.assertIn('if(event.key===TOKEN_KEY)',js)
        self.assertIn('if(event.key===HISTORY_KEY)',js)
        self.assertIn('Host revocation was NOT confirmed',js)
