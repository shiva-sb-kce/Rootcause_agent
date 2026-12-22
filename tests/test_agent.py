import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from rca.agent import diagnose
from rca.llm_agent import diagnose_with_llm
from rca.simulator import FAULTS, Platform
from rca.tools import ReadOnlyPlatform


def build(tmp, fault, seed=7):
    platform = Platform(Path(tmp) / f"{fault}.db", seed=seed)
    platform.inject(fault)
    platform.tick(3)
    return Path(platform.path)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class AgentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db = {f: build(cls.tmp.name, f) for f in FAULTS}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_diagnoses(self):
        for fault, path in self.db.items():
            with self.subTest(fault=fault):
                expected = "inconclusive" if fault == "silent_delete" else fault
                self.assertEqual(diagnose(path)["cause"], expected)

    def test_agent_does_not_modify_the_database(self):
        for path in self.db.values():
            before = digest(path)
            diagnose(path)
            self.assertEqual(digest(path), before)

    def test_writes_are_rejected(self):
        ro = ReadOnlyPlatform(self.db["healthy"])
        for query in ("DELETE FROM logs", "UPDATE mart_hourly SET revenue=0", "DROP TABLE logs",
                      "INSERT INTO logs(hour) VALUES(1)", "ATTACH ':memory:' AS x",
                      "PRAGMA query_only=0", "CREATE TEMP TABLE t(x)"):
            with self.subTest(query=query), self.assertRaises(sqlite3.Error):
                ro.run_sql(query)
        ro.close()

    def test_llm_loop_uses_real_evidence(self):
        replies = iter([
            json.dumps({"tool": "schema_changes", "args": {}}),
            json.dumps({"final": {"cause": "schema_drift", "confidence": 0.9,
                                  "why": "column renamed", "evidence": ["T1"]}})])
        r = diagnose_with_llm(self.db["schema_drift"], chat_fn=lambda m: next(replies))
        self.assertEqual((r["cause"], r["confidence"]), ("schema_drift", 0.9))
        self.assertEqual(r["evidence"][0]["tool"], "schema_changes")

    def test_llm_invented_evidence_falls_back(self):
        reply = json.dumps({"final": {"cause": "unit_change", "confidence": 1, "evidence": ["T9"]}})
        r = diagnose_with_llm(self.db["schema_drift"], chat_fn=lambda m: reply)
        self.assertEqual(r["cause"], "schema_drift")
        self.assertIn("LLM failed", r["planner"])

    def test_llm_disagreement_caps_confidence(self):
        replies = iter([
            json.dumps({"tool": "logs", "args": {}}),
            json.dumps({"final": {"cause": "unit_change", "confidence": 0.95, "evidence": ["T1"]}})])
        r = diagnose_with_llm(self.db["schema_drift"], chat_fn=lambda m: next(replies))
        self.assertEqual((r["cause"], r["confidence"]), ("inconclusive", 0.5))


if __name__ == "__main__":
    unittest.main()
