import json
from pathlib import Path
import tempfile
import threading
import unittest
import sys
from unittest.mock import patch

import three_scanner_corpus as tool

TEMP_ROOT = Path(__file__).parent


def selected(repo, relative):
    root = f"D:\\helm_clones_github\\{repo}"
    chart = root if relative == "." else root + "\\" + relative.replace("/", "\\")
    return {"repo_root": root, "chart": chart, "chart_relative": relative}


class ThreeScannerCorpusTests(unittest.TestCase):
    def test_selection_and_disjoint_assignment(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as temp:
            path = Path(temp) / "selection.json"
            path.write_text(json.dumps([selected("rancher__partner-charts", "a"),
                                        selected("rancher__charts", "b"),
                                        selected("other", ".")]), encoding="utf-8")
            _, cases = tool.load_selection(path, allow_other=True)
            assigned = tool.assign_cases(cases)
            self.assertEqual([x["case_id"] for x in assigned["cases"]],
                             ["000000", "000001", "000002"])
            self.assertEqual(assigned["cases"][0]["host"], "windows")
            self.assertEqual(assigned["cases"][1]["host"], "linux")
            self.assertEqual(sum(assigned["host_counts"].values()), 3)

    def test_reject_chart_path_traversal(self):
        record = selected("example", "../escape")
        with self.assertRaises(ValueError):
            tool.normalize_case(record, 0)

    def test_stages_local_file_dependency_without_mutating_source(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as temp:
            root = Path(temp)
            repo = root / "repo"
            chart = repo / "charts" / "main"
            dependency = repo / "charts" / "dep"
            chart.mkdir(parents=True)
            dependency.mkdir(parents=True)
            (chart / "Chart.yaml").write_text(
                "name: main\ndependencies:\n - name: dep\n   repository: file://../dep\n",
                encoding="utf-8")
            (dependency / "Chart.yaml").write_text("name: dep\n", encoding="utf-8")
            staged = tool.stage_chart(repo, chart, root / "input" / "repo", root, 0,
                                      threading.Lock())
            self.assertTrue((staged / "Chart.yaml").is_file())
            self.assertTrue((root / "input" / "repo" / "charts" / "dep" / "Chart.yaml").is_file())
            self.assertFalse((repo / "Chart.lock").exists())

    def test_source_copy_matches_reference_without_git_metadata(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as temp:
            root = Path(temp)
            source = root / "reference" / "helm_clones_github" / "example"
            target = root / "nas" / "helm_clones_github" / "example"
            (source / "chart").mkdir(parents=True)
            (source / ".git").mkdir()
            (source / "chart" / "Chart.yaml").write_text("name: example\n", encoding="utf-8")
            (source / ".git" / "HEAD").write_text("ref: main\n", encoding="utf-8")
            tool.copy_tree_guarded(source, target, root / "nas", 0, threading.Lock())
            self.assertEqual(tool.repository_digest(source), tool.repository_digest(target))
            self.assertFalse((target / ".git").exists())

    def test_report_parsers_keep_missing_report_distinct_from_zero(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as temp:
            root = Path(temp)
            (root / "report.json").write_text(json.dumps({"Results": [
                {"Misconfigurations": [{"ID": "X", "Severity": "HIGH"}]}]}), encoding="utf-8")
            self.assertEqual(tool.parse_report("trivy", root), (1, ["X"], {"HIGH": 1}))
            (root / "report.json").unlink()
            with self.assertRaises(FileNotFoundError):
                tool.parse_report("trivy", root)
            (root / "stdout.bin").write_text(json.dumps({"Reports": []}), encoding="utf-8")
            self.assertEqual(tool.parse_report("kube-linter", root), (0, [], {}))

    def test_nonzero_exit_without_report_is_not_counted_as_zero(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as temp:
            with patch.object(tool, "scanner_command", return_value=[
                    sys.executable, "-c", "import sys; sys.exit(2)"]):
                result = tool.run_scanner("trivy", {"path": sys.executable,
                                        "sha256": "test", "version": "test"},
                                        Path(temp), Path(temp) / "out", 5)
            self.assertEqual(result["exit_code"], 2)
            self.assertEqual(result["status"], "no_valid_report")
            self.assertNotIn("findings", result)

    def test_case_archive_is_verified_before_completion(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as temp:
            root = Path(temp)
            nas = root / "nas"
            repo = nas / "helm_clones_github" / "example"
            chart = repo / "chart"
            chart.mkdir(parents=True)
            (chart / "Chart.yaml").write_text("name: example\n", encoding="utf-8")
            local = root / "local"
            local.mkdir()
            case = {"case_id": "000000", "host": "windows", "group": "helm_clones_github",
                    "repo": "example", "chart_relative": "chart"}

            def fake_scan(name, info, chart_path, output, timeout):
                output.mkdir(parents=True)
                (output / "report.json").write_text("{}", encoding="utf-8")
                return {"status": "reported", "findings": 1, "rules": [name], "severity": {}}

            with patch.object(tool, "run_scanner", fake_scan):
                row = tool.process_case(case, "windows", nas, local, nas / "Run" / "three",
                                        {name: {} for name in tool.ENGINES}, 180, 0,
                                        threading.Lock(), [])
            self.assertEqual(row["case_status"], "complete")
            self.assertEqual(len(row["scanners"]), 3)
            self.assertEqual(tool.verify_done([row], nas / "Run" / "three", "windows"),
                             {"000000": row})
            self.assertFalse((local / "raw" / "000000" / "attempt_001").exists())
            self.assertTrue((chart / "Chart.yaml").is_file())


if __name__ == "__main__":
    unittest.main()
