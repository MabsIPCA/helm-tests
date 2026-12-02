import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("replay", Path(__file__).with_name("kics_corpus_replay.py"))
replay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(replay)


class ReplayTests(unittest.TestCase):
    def test_null_chart_list(self):
        self.assertEqual(replay.select_charts([{
            "cloned_dir": str(Path("repo").resolve()), "charts": None
        }]), [])

    def test_deduplicate_chart_but_preserve_membership(self):
        root = str(Path("repo").resolve())
        catalog = [{"cloned_dir": root, "repo_url": "example", "charts": [
            {"chart_path": str(Path(root) / "chart"), "runs": []}]}]
        charts = replay.select_charts(catalog * 2)
        self.assertEqual(len(charts), 1)
        self.assertEqual(len(charts[0]["sources"]), 2)

    def test_reject_chart_outside_repository(self):
        with self.assertRaises(ValueError):
            replay.select_charts([{"cloned_dir": str(Path("repo").resolve()),
                                   "charts": [{"chart_path": str(Path("outside").resolve())}]}])

    def test_paired_denominator_excludes_failed_scans(self):
        records = [
            {"scans": {"baseline": {"status": "ok", "total": 2},
                       "enhanced": {"status": "ok", "total": 5}}},
            {"scans": {"baseline": {"status": "ok", "total": 100},
                       "enhanced": {"status": "timeout"}}},
        ]
        result = replay.summarize(records)
        self.assertEqual(result["paired_findings"], {"baseline": 2, "enhanced": 5})
        self.assertEqual(result["paired_finding_gain"], 3)
        self.assertEqual(result["excluded_from_paired_comparison"], 1)

    def test_real_report_required_and_finding_count_validated(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            def fake(command, **kwargs):
                output = Path(command[command.index("-o") + 1])
                (output / "results.json").write_text(json.dumps({
                    "total_counter": 1, "queries": [{"query_id": "q", "files": [{}]}]
                }))
                return subprocess.CompletedProcess(command, 0)
            with patch.object(replay.subprocess, "run", side_effect=fake):
                result = replay.scan_chart(root / "kics", root, root, root / "out", True, 1, {}, 1)
            self.assertEqual(result["status"], "ok")
            self.assertIn("--experimental-helm-scan", result["command"])
            self.assertIn("--image-bom", result["command"])
            self.assertEqual(result["command"][-2:], ["--parallel", "1"])

    def test_resume_accepts_completed_cases_out_of_order(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            prior = root / "prior"
            prior.mkdir()
            binary, catalog = root / "kics", root / "catalog"
            binary.write_bytes(b"binary")
            catalog.write_bytes(b"catalog")
            charts = [{"chart": "a"}, {"chart": "b"}]
            (prior / "selected-charts.json").write_text(json.dumps(charts))
            (prior / "manifest.json").write_text(json.dumps({
                "scheduled_chart_directories": 2,
                "kics_binary_sha256": replay.digest(binary),
                "catalog_sha256": replay.digest(catalog),
            }))
            (prior / "executions.jsonl").write_text(
                json.dumps({"case_id": "000001", "chart": "b"}) + "\n" +
                json.dumps({"case_id": "000000", "chart": "a"}) + "\n")
            records, evidence = replay.load_prior_run(prior, charts, binary, catalog)
            self.assertEqual([r["case_id"] for r in records], ["000000", "000001"])
            self.assertEqual(evidence["records"], 2)
            with (prior / "executions.jsonl").open("a") as stream:
                stream.write(json.dumps({"case_id": "000001", "chart": "b"}) + "\n")
            with self.assertRaisesRegex(ValueError, "duplicate"):
                replay.load_prior_run(prior, charts, binary, catalog)

    def test_retry_replaces_failed_ancestor_but_keeps_its_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            binary, catalog = root / "kics", root / "catalog"
            binary.write_bytes(b"binary")
            catalog.write_bytes(b"catalog")
            charts = [{"chart": "chart"}]
            base, continuation = root / "base", root / "continuation"
            for run in (base, continuation):
                run.mkdir()
                (run / "selected-charts.json").write_text(json.dumps(charts))
            bad = {"case_id": "000000", "chart": "chart", "scans": {
                "baseline": {"status": "error"}, "enhanced": {"status": "error"}}}
            good = {"case_id": "000000", "chart": "chart", "scans": {
                mode: {"status": "ok", "recovery": {"status": "complete"}}
                for mode in ("baseline", "enhanced")}}
            (base / "executions.jsonl").write_text(json.dumps(bad) + "\n")
            common = {"scheduled_chart_directories": 1,
                      "kics_binary_sha256": replay.digest(binary),
                      "catalog_sha256": replay.digest(catalog)}
            (base / "manifest.json").write_text(json.dumps(common))
            _, evidence = replay.load_prior_run(base, charts, binary, catalog)
            (continuation / "manifest.json").write_text(json.dumps(dict(
                common, continued_from=evidence, retried_cases=["000000"])))
            (continuation / "executions.jsonl").write_text(json.dumps(good) + "\n")
            self.assertFalse(replay.complete_pair(bad))
            self.assertTrue(replay.complete_pair(good))
            records, _ = replay.load_prior_run(continuation, charts, binary, catalog)
            self.assertEqual(records, [good])
            (continuation / "manifest.json").write_text(json.dumps(dict(
                common, continued_from=evidence, retried_cases=[])))
            with self.assertRaisesRegex(ValueError, "duplicate"):
                replay.load_prior_run(continuation, charts, binary, catalog)

    def test_chart_workers_journal_each_completion_and_skip_prior_cases(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "executions.jsonl"
            charts = [{"chart": str(i)} for i in range(4)]
            records = [{"case_id": "000000", "chart": "0"}]
            new_records = []
            barrier = threading.Barrier(2, timeout=3)
            active = 0
            peak = 0
            lock = threading.Lock()

            def task(index, chart):
                nonlocal active, peak
                with lock:
                    active += 1
                    peak = max(peak, active)
                if index in (1, 2):
                    barrier.wait()
                with lock:
                    active -= 1
                return {"case_id": f"{index:06d}", "chart": chart["chart"]}

            with out.open("x", encoding="utf-8") as stream:
                replay.execute_remaining(charts, records, new_records, stream, 2, task)
            self.assertEqual(peak, 2)
            self.assertEqual({r["case_id"] for r in new_records},
                             {"000001", "000002", "000003"})
            self.assertEqual(len(out.read_text().splitlines()), 3)

    def test_error_exit_not_counted_as_success_even_with_report(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            def fake(command, **kwargs):
                output = Path(command[command.index("-o") + 1])
                (output / "results.json").write_text('{"total_counter":0,"queries":[]}')
                return subprocess.CompletedProcess(command, 1)
            with patch.object(replay.subprocess, "run", side_effect=fake):
                result = replay.scan_chart(root / "kics", root, root, root / "out", False, 1, {})
            self.assertEqual(result["status"], "error")

    def test_timeout_retains_terminal_record(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.object(replay.subprocess, "run", side_effect=subprocess.TimeoutExpired("kics", 1)):
                result = replay.scan_chart(root / "kics", root, root, root / "out", True, 1, {})
            self.assertEqual(result["status"], "timeout")
            self.assertTrue((root / "out" / "execution.json").exists())


    def test_seed_slice_precedes_deduplication_and_preserves_rank(self):
        from corpus_selection import choose_repositories
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            clone = root / "clone"
            clone.mkdir()
            gh, ah = root / "gh.json", root / "ah.json"
            gh.write_text(json.dumps({"repos": [
                {"repo_url": "https://github.com/Org/Shared.git"},
                {"repo_url": "https://github.com/org/missing"},
                {"repo_url": "https://github.com/org/outside"}]}))
            ah.write_text(json.dumps({"repos": [
                {"repo_url": "git@github.com:org/shared.git"},
                {"repo_url": "https://github.com/org/absent"}]}))
            catalog = [
                {"repo_url": "https://github.com/org/shared", "cloned_dir": str(clone)},
                {"repo_url": "https://github.com/org/shared", "cloned_dir": str(clone)},
                {"repo_url": "https://github.com/org/absent", "cloned_dir": str(root / "gone")},
                {"repo_url": "https://github.com/org/outside", "cloned_dir": str(clone)}]
            selected, evidence = choose_repositories(catalog, gh, ah, 2)
            self.assertEqual(len(selected), 1)
            self.assertEqual(evidence["seed_entries"], 4)
            self.assertEqual(evidence["distinct_seed_repositories"], 3)
            self.assertEqual(evidence["duplicate_seed_entries"], 1)
            self.assertEqual(selected[0]["seed_memberships"],
                             [{"source": "github", "rank": 1}, {"source": "artifacthub", "rank": 1}])
            self.assertEqual([r["status"] for r in evidence["repositories"]],
                             ["available", "missing_catalog_repository", "missing_local_clone"])

    def test_short_seed_list_is_rejected(self):
        from corpus_selection import choose_repositories
        with tempfile.TemporaryDirectory() as folder:
            seeds = Path(folder) / "seeds.json"
            seeds.write_text('{"repos":[]}')
            with self.assertRaises(ValueError):
                choose_repositories([], seeds, seeds, 100)

    def test_discovery_does_not_reuse_truncated_catalog_chart_rows(self):
        from corpus_selection import prepare_corpus
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            seeds = root / "seeds.json"
            seeds.write_text('{"repos":[{"repo_url":"https://github.com/org/repo"}]}')
            catalog = [{"repo_url": "https://github.com/org/repo", "cloned_dir": str(root),
                        "charts": [{"chart_path": str(root / "old")}]}]
            found = str(root / "new")
            with patch("corpus_selection.subprocess.run",
                       return_value=subprocess.CompletedProcess([], 0, found + "\n", "discovered")):
                selected, evidence = prepare_corpus(catalog, seeds, seeds, 1, root)
            self.assertEqual(selected[0]["charts"], [{"chart_path": found, "runs": []}])
            self.assertEqual(evidence["repositories_with_charts"], 1)
            self.assertEqual(evidence["chart_directories"], 1)


if __name__ == "__main__":
    unittest.main()
