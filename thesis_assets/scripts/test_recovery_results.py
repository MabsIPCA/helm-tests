import json
from pathlib import Path
import tempfile
import unittest
from recovery_results import load_recovery, aggregate_recovery


def trace(key, initial="failure", final="success", kind="type_mismatch"):
    return {"schema_version": 1, "id": key, "initial_outcome": initial,
            "final_outcome": final, "initial_kind": kind,
            "recovered": initial == "failure" and final == "success",
            "stop_reason": "recovered" if initial == "failure" and final == "success" else "other",
            "chart": "example", "options_sha256": key,
            "default_values": {"sha256": "default"}, "values_files": []}


class RecoveryTests(unittest.TestCase):
    def report(self, events):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "recovery.jsonl"
            path.write_text("".join(json.dumps(e) + "\n" for e in events))
            return load_recovery(path)

    def test_initial_success_is_not_recovery(self):
        traces = [trace("a"), trace("b", final="failure"),
                  trace("c", initial="success", kind="")]
        events = [e for t in traces for e in
                  ({"event": "start", "trace": t}, {"event": "finish", "trace": t})]
        evidence = self.report(events)
        result = aggregate_recovery([{"status": "ok", "recovery": evidence}])
        self.assertEqual(result["initial_successes"], 1)
        self.assertEqual(result["initial_failures"], 2)
        self.assertEqual(result["recovered"], 1)
        self.assertEqual(result["unresolved"], 1)
        self.assertEqual(result["recovery_rate_percent"], 50)
        self.assertEqual(result["by_initial_kind"]["type_mismatch"]["recovery_rate_percent"], 50)

    def test_interruption_excluded_but_retained(self):
        evidence = self.report([{"event": "start", "trace": trace("unfinished")}])
        self.assertEqual(evidence["incomplete"], 1)
        result = aggregate_recovery([{"status": "timeout", "recovery": evidence}])
        self.assertEqual(result["excluded_scans"], 1)
        self.assertEqual(result["initial_failures"], 0)
        self.assertIsNone(result["recovery_rate_percent"])

    def test_duplicate_finish_invalid(self):
        t = trace("x")
        evidence = self.report([{"event": "start", "trace": t},
                                {"event": "finish", "trace": t},
                                {"event": "finish", "trace": t}])
        self.assertEqual(evidence["status"], "invalid")

    def test_false_recovery_flag_invalid(self):
        t = trace("x", initial="success")
        t["recovered"] = True
        evidence = self.report([{"event": "start", "trace": t}, {"event": "finish", "trace": t}])
        self.assertEqual(evidence["status"], "invalid")

    def test_missing_report_not_zero_recovery(self):
        result = aggregate_recovery([{"status": "ok"}])
        self.assertEqual(result["excluded_scans"], 1)
        self.assertIsNone(result["recovery_rate_percent"])

    def test_repeat_configuration_does_not_inflate_denominator(self):
        first = trace("first")
        repeat = trace("repeat", initial="success", kind="")
        repeat["options_sha256"] = first["options_sha256"]
        events = [e for t in [first, repeat] for e in
                  ({"event": "start", "trace": t}, {"event": "finish", "trace": t})]
        result = aggregate_recovery([{"status": "ok", "recovery": self.report(events)}])
        self.assertEqual(result["render_invocations"], 2)
        self.assertEqual(result["completed_renders"], 1)
        self.assertEqual(result["initial_failures"], 1)
        self.assertEqual(result["recovered"], 1)
        self.assertEqual(result["repeated_configuration_invocations"], 1)
        self.assertEqual(result["repeat_outcome_changes"], 1)
