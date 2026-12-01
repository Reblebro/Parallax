"""Network-free tests for Parallax's read-only host-link preflight."""
from __future__ import annotations
import importlib.util
import pathlib
import unittest
from unittest import mock
import urllib.error

SRC = pathlib.Path(__file__).resolve().parents[1] / "tools" / "connection_preflight.py"
spec = importlib.util.spec_from_file_location("connection_preflight", SRC)
doctor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(doctor)


class PreflightTests(unittest.TestCase):
    def test_valid_loopback(self):
        self.assertEqual(doctor.validate_base_url("http://127.0.0.1:8765"), "http://127.0.0.1:8765")

    def test_valid_private_network(self):
        self.assertEqual(doctor.validate_base_url("http://192.168.1.30:8000"), "http://192.168.1.30:8000")

    def test_no_public_host_without_consent(self):
        with self.assertRaises(ValueError):
            doctor.validate_base_url("https://example.com")

    def test_no_inline_passwords(self):
        with self.assertRaises(ValueError):
            doctor.validate_base_url("https://user:password@192.168.1.1")

    def test_reject_scheme_confusion(self):
        for url in ("file:///etc/passwd", "http://127.0.0.1@evil.test", "http://localhost/path"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                doctor.validate_base_url(url)

    def test_ok_response(self):
        response = mock.MagicMock()
        response.status = 200
        response.__enter__.return_value = response
        with mock.patch.object(doctor.urllib.request, "urlopen", return_value=response):
            got = doctor.probe("http://127.0.0.1:8000", "/health")
        self.assertTrue(got["reachable"])
        self.assertEqual(got["status"], "ok")
        self.assertEqual(got["http_status"], 200)

    def test_http_error_is_reachable(self):
        err = urllib.error.HTTPError("http://localhost", 401, "Unauthorized", {}, None)
        with mock.patch.object(doctor.urllib.request, "urlopen", side_effect=err):
            got = doctor.probe("http://localhost", "/status")
        self.assertEqual(got["status"], "http_error")
        self.assertTrue(got["reachable"])
        self.assertEqual(got["http_status"], 401)

    def test_network_error_is_unreachable(self):
        with mock.patch.object(doctor.urllib.request, "urlopen", side_effect=urllib.error.URLError("unavailable")):
            got = doctor.probe("http://localhost")
        self.assertFalse(got["reachable"])
        self.assertEqual(got["status"], "unreachable")

    def test_disallow_external_redirect_path(self):
        with self.assertRaises(ValueError):
            doctor.probe("http://localhost", "//evil.test/secret")


if __name__ == "__main__":
    unittest.main()
