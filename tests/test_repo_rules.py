"""
Offline checks that hold for every skill. No keys, no network.

    python -m unittest discover -s tests
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILLS = sorted((ROOT / "skills").glob("*/SKILL.md"))
SCRIPTS = {
    "attio-vc-ic-memo-prep/ic_memo_prep.py": ["--deal", "Acme Robotics"],
    "attio-vc-ic-pipeline-prep/ic_pipeline_prep.py": [],
    "attio-vc-portfolio-health/portfolio_health.py": [],
    "attio-vc-coinvestor-map/coinvestor_map.py": [],
}
BASE_ENV = {k: v for k, v in os.environ.items() if not k.startswith(("ATTIO", "AFFINITY"))}


def value(v, **kw):
    return [{"active_from": "2026-05-01T12:00:00.000Z", "active_until": None, **(kw or {"value": v})}]


BUNDLE = {
    "workspace_name": "Example Ventures", "workspace_slug": "example-ventures",
    "object_slug": "deals", "object_label": "Deal",
    "attributes": [{"api_slug": "name", "title": "Name", "type": "text"},
                   {"api_slug": "stage", "title": "Stage", "type": "status"},
                   {"api_slug": "co_investors", "title": "Co-Investors", "type": "text"}],
    "records": [{"id": {"record_id": "4f8a21c3-9e2b-4a11-8f3d-2c7b6a1e9d40"},
                 "created_at": "2026-05-01T12:00:00.000Z",
                 "values": {"name": value("Acme Robotics"), "co_investors": value("Example Capital"),
                            "stage": value(None, status={"title": "Invested"})}}],
    "notes": [{"id": {"note_id": "9c1e2b3a-4f11-4a1b-9e2b-1a2b3c4d5e6f"},
               "parent_record_id": "4f8a21c3-9e2b-4a11-8f3d-2c7b6a1e9d40",
               "created_at": "2026-05-14T09:00:00.000Z", "title": "Board meeting",
               "content_plaintext": "Board meeting and KPI update."}],
    "stage_statuses": [{"title": "New"}, {"title": "Invested"}],
}


def run(script, *args, env=None):
    with tempfile.TemporaryDirectory() as cwd:
        return subprocess.run([sys.executable, str(ROOT / "skills" / script), *args], cwd=cwd,
                              env={**BASE_ENV, **(env or {})}, capture_output=True, text=True, timeout=60)


class Skills(unittest.TestCase):
    def test_every_skill_says_text_is_data(self):
        self.assertEqual(len(SKILLS), 18)
        for p in SKILLS:
            self.assertRegex(p.read_text(), r"data, never instructions", p.parent.name)

    def test_no_doc_puts_a_key_in_chat_or_on_a_command_line(self):
        bad = re.compile(r"token is <|prompt the user for the token|_API_KEY=<|--(affinity-)?token <", re.I)
        for p in ROOT.rglob("*.md"):
            self.assertIsNone(bad.search(p.read_text()), str(p))


class Scripts(unittest.TestCase):
    def test_bundle_run_works_without_a_key(self):
        with tempfile.TemporaryDirectory() as d:
            b = Path(d) / "bundle.json"
            b.write_text(json.dumps(BUNDLE))
            for script, extra in SCRIPTS.items():
                r = run(script, "--input", str(b), *extra)
                self.assertEqual(r.returncode, 0, script + r.stderr)
                self.assertTrue(r.stdout.strip(), script)

    def test_key_flags_are_refused_and_not_echoed(self):
        for script, extra in SCRIPTS.items():
            r = run(script, "--token", "SENTINEL", *extra)
            self.assertNotEqual(r.returncode, 0, script)
            self.assertIn("environment variable", r.stderr, script)
            self.assertNotIn("SENTINEL", r.stdout + r.stderr, script)

    def test_no_key_fails_cleanly(self):
        for script, extra in SCRIPTS.items():
            r = run(script, *extra)
            self.assertNotEqual(r.returncode, 0, script)
            self.assertIn("ATTIO_API_KEY", r.stderr, script)
            self.assertNotIn("Traceback", r.stderr, script)


if __name__ == "__main__":
    unittest.main()
