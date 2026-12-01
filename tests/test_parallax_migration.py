"""Focused repository smoke checks for the dedicated Parallax codebase."""
from __future__ import annotations

import json
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
APP = ROOT / "ios-companion"


class ParallaxMigrationTests(unittest.TestCase):
    def test_pwa_shell_is_present(self):
        for name in ("index.html", "app.js", "style.css", "sw.js", "manifest.webmanifest", "server.py", "monitor.py", "synapse.py", "updater.py", "update-manifest.json"):
            with self.subTest(name=name):
                self.assertTrue((APP / name).is_file(), f"Missing PWA asset: {name}")

    def test_manifest_is_json_and_rebranded(self):
        info = json.loads((APP / "manifest.webmanifest").read_text(encoding="utf-8"))
        labels = (info.get("name", "") + " " + info.get("short_name", "")).lower()
        self.assertIn("parallax", labels)

    def test_backend_and_updater_have_valid_syntax(self):
        for name in ("server.py", "monitor.py", "synapse.py", "updater.py"):
            with self.subTest(name=name):
                source = (APP / name).read_text(encoding="utf-8")
                compile(source, str(APP / name), "exec")

    def test_updater_points_to_parallax_repository(self):
        script = (APP / "updater.py").read_text(encoding="utf-8")
        self.assertIn("Reblebro/Parallax", script)
        self.assertNotIn("REPO = 'Reblebro/Seth'", script)

    def test_no_obvious_embedded_credentials(self):
        expressions = [
            r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----",
            r"github_pat_[A-Za-z0-9_]{15,}",
            r"ghp_[A-Za-z0-9]{20,}",
        ]
        for path in APP.glob("*"):
            if path.is_file() and path.suffix in (".py", ".js", ".html", ".json", ".css"):
                content = path.read_text(encoding="utf-8")
                for expression in expressions:
                    with self.subTest(file=path.name, pattern=expression):
                        self.assertIsNone(re.search(expression, content))


if __name__ == "__main__":
    unittest.main()
