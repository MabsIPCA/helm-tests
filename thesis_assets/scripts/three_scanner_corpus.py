#!/usr/bin/env python3
"""Split and run the three non-KICS misconfiguration scanners on a frozen corpus.

The tool is deliberately stdlib-only. It reads saved chart sources from the NAS,
copies each chart and its local file:// dependencies onto the host's OS disk,
runs each scanner on a separate copy, and archives raw evidence back to the NAS.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath


PINNED_SELECTION_SHA256 = "3b91ce06ccd9a63e1a4981070e5d9a98e303457f0a2e578f3ddf72b30351ada8"
PINNED_CASES = 9861
ENGINES = ("kubescape", "trivy", "kube-linter")
GROUPS = ("helm_clones_github", "helm_clones_artifacthub")
FILE_DEPENDENCY = re.compile(r"\brepository\s*:\s*['\"]?file://([^\s'\"#]+)")
GIB = 1024**3


class DiskLow(RuntimeError):
    pass


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def atomic_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, indent=2, sort_keys=True)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def contained(path: Path, root: Path) -> Path:
    resolved = path.resolve()
    if not resolved.is_relative_to(root.resolve()):
        raise ValueError(f"Path escapes allowed root: {path}")
    return resolved


def safe_remove(path: Path, root: Path) -> None:
    resolved_root = root.resolve()
    resolved_path = contained(path, resolved_root)
    if resolved_path == resolved_root:
        raise ValueError("Refusing to remove the work root")
    if resolved_path.is_dir():
        shutil.rmtree(resolved_path)
    elif resolved_path.exists():
        resolved_path.unlink()


def normalize_case(item: dict, index: int) -> dict:
    repo_root = PureWindowsPath(item["repo_root"])
    parts = repo_root.parts
    if len(parts) != 3 or parts[0].lower() != "d:\\" or parts[1] not in GROUPS:
        raise ValueError(f"Unsupported saved repo root at {index}: {repo_root}")
    repo_name = parts[2]
    if repo_name in ("", ".", "..") or "\\" in repo_name or "/" in repo_name:
        raise ValueError(f"Invalid repository name at {index}")
    relative = PurePosixPath(str(item["chart_relative"]).replace("\\", "/"))
    if relative.is_absolute() or any(p in ("", "..") for p in relative.parts):
        raise ValueError(f"Invalid chart path at {index}: {relative}")
    expected_chart = repo_root.joinpath(*relative.parts)
    if PureWindowsPath(item["chart"]) != expected_chart:
        raise ValueError(f"Chart path disagrees with repo and relative path at {index}")
    return {
        "case_id": f"{index:06d}",
        "group": parts[1],
        "repo": repo_name,
        "chart_relative": relative.as_posix(),
    }


def load_selection(path: Path, allow_other: bool = False) -> tuple[str, list[dict]]:
    digest = sha256_file(path)
    if not allow_other and digest != PINNED_SELECTION_SHA256:
        raise ValueError(f"Selection SHA-256 mismatch: {digest}")
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list) or (not allow_other and len(raw) != PINNED_CASES):
        raise ValueError("Unexpected selected-chart count")
    return digest, [normalize_case(item, i) for i, item in enumerate(raw)]


def assign_cases(cases: list[dict], force_windows: set[str] | None = None,
                 force_linux: set[str] | None = None) -> dict:
    force_windows = set({"rancher__partner-charts"} if force_windows is None else force_windows)
    force_linux = set({"rancher__charts"} if force_linux is None else force_linux)
    if force_windows & force_linux:
        raise ValueError("A repository cannot be forced to both hosts")
    grouped: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for case in cases:
        grouped[(case["group"], case["repo"])].append(case)
    unknown = (force_windows | force_linux) - {repo for _, repo in grouped}
    if unknown:
        raise ValueError(f"Forced repository not in selection: {sorted(unknown)}")
    totals = {"windows": 0, "linux": 0}
    assigned: list[dict] = []
    for (group, repo), members in sorted(grouped.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        host = ("windows" if repo in force_windows else "linux" if repo in force_linux
                else min(totals, key=lambda name: (totals[name], name)))
        totals[host] += len(members)
        assigned.extend({**case, "host": host} for case in members)
    assigned.sort(key=lambda case: case["case_id"])
    if len(assigned) != len(cases) or len({c["case_id"] for c in assigned}) != len(cases):
        raise ValueError("Case assignment lost or duplicated an ID")
    return {"cases": assigned, "host_counts": totals,
            "repository_counts": {host: len({(c["group"], c["repo"]) for c in assigned
                                             if c["host"] == host}) for host in totals}}


def source_path(nas_root: Path, case: dict) -> tuple[Path, Path]:
    if case["group"] not in GROUPS:
        raise ValueError("Unknown source group")
    repo = nas_root / case["group"] / case["repo"]
    chart = repo.joinpath(*PurePosixPath(case["chart_relative"]).parts)
    if not repo.is_dir() or not chart.is_dir() or not (chart / "Chart.yaml").is_file():
        raise FileNotFoundError(f"Missing saved chart: {chart}")
    contained(chart, repo)
    return repo, chart


def repository_digest(root: Path) -> tuple[str, int, int]:
    """Hash a repository tree excluding Git metadata, including relative names."""
    digest = hashlib.sha256()
    count = size = 0
    for base, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(name for name in dirs if name != ".git")
        for name in dirs + files:
            if (Path(base) / name).is_symlink():
                raise ValueError(f"Symlink in source repository: {Path(base) / name}")
        for name in sorted(files):
            path = Path(base) / name
            relative = path.relative_to(root).as_posix()
            digest.update(relative.encode("utf-8"))
            digest.update(b"\0")
            digest.update(bytes.fromhex(sha256_file(path)))
            count += 1
            size += path.stat().st_size
    return digest.hexdigest(), count, size


def command_sources(args: argparse.Namespace) -> None:
    _, cases = load_selection(args.selection, args.allow_other_selection)
    repos = sorted({(case["group"], case["repo"]) for case in cases})
    report = {"created_at": now(), "selection_sha256": sha256_file(args.selection),
              "nas_root": str(args.nas_root), "reference_root": str(args.reference_root or ""),
              "repositories": [], "missing": [], "mismatched": []}
    for group, name in repos:
        target = args.nas_root / group / name
        reference = args.reference_root / group / name if args.reference_root else None
        entry = {"group": group, "repo": name, "nas_present": target.is_dir()}
        if not target.is_dir() and args.copy_missing:
            if reference is None or not reference.is_dir():
                raise FileNotFoundError(f"Missing reference repository: {reference}")
            args.nas_root.mkdir(parents=True, exist_ok=True)
            copy_tree_guarded(reference, target, args.nas_root,
                              int(args.min_nas_free_gib * GIB), threading.Lock())
            entry["copied_from_reference"] = True
            entry["nas_present"] = True
        if not target.is_dir():
            report["missing"].append(f"{group}/{name}")
        elif args.verify_hash or entry.get("copied_from_reference"):
            if reference is None or not reference.is_dir():
                raise FileNotFoundError(f"Missing reference repository: {reference}")
            source_hash, source_files, source_bytes = repository_digest(reference)
            nas_hash, nas_files, nas_bytes = repository_digest(target)
            entry.update({"reference_sha256": source_hash, "nas_sha256": nas_hash,
                          "files": source_files, "bytes": source_bytes})
            if (source_hash, source_files, source_bytes) != (nas_hash, nas_files, nas_bytes):
                report["mismatched"].append(f"{group}/{name}")
        report["repositories"].append(entry)
    if args.out:
        atomic_json(args.out, report)
    print(json.dumps({"repositories": len(repos), "missing": report["missing"],
                      "mismatched": report["mismatched"]}, indent=2))
    if report["missing"] or report["mismatched"]:
        raise SystemExit(2)


def command_plan(args: argparse.Namespace) -> None:
    selection_sha, cases = load_selection(args.selection, args.allow_other_selection)
    if args.nas_root:
        for case in cases:
            source_path(args.nas_root, case)
    force_windows = set(args.force_windows_repo)
    force_linux = set(args.force_linux_repo)
    if not args.no_default_pins:
        force_windows.add("rancher__partner-charts")
        force_linux.add("rancher__charts")
    assignment = assign_cases(cases, force_windows, force_linux)
    plan = {
        "schema": 1, "created_at": now(), "selection_sha256": selection_sha,
        "selection_count": len(cases), "assignment_policy": "whole repositories, greedy chart count",
        **assignment,
    }
    args.out.mkdir(parents=True, exist_ok=True)
    plan_path = args.out / "assignment.json"
    if plan_path.exists():
        raise FileExistsError(f"Assignment already exists; preserve it: {plan_path}")
    atomic_json(plan_path, plan)
    with (args.out / "assignment.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=("case_id", "host", "group", "repo", "chart_relative"))
        writer.writeheader()
        writer.writerows(assignment["cases"])
    print(json.dumps({"assignment": str(plan_path), "sha256": sha256_file(plan_path),
                      "host_counts": assignment["host_counts"]}, indent=2))


def load_plan(path: Path, allow_other: bool = False) -> dict:
    plan = json.loads(path.read_text(encoding="utf-8"))
    cases = plan.get("cases", [])
    if not allow_other and (plan.get("selection_sha256") != PINNED_SELECTION_SHA256
                            or len(cases) != PINNED_CASES):
        raise ValueError("Assignment does not match the frozen 9,861-case selection")
    ids = [case["case_id"] for case in cases]
    if len(ids) != len(set(ids)) or ids != [f"{i:06d}" for i in range(len(ids))]:
        raise ValueError("Assignment case IDs are missing, duplicated, or out of order")
    if any(case.get("host") not in ("windows", "linux") for case in cases):
        raise ValueError("Invalid assigned host")
    return plan


def check_free(root: Path, minimum_bytes: int, incoming_bytes: int = 0) -> None:
    free = shutil.disk_usage(root).free
    if free - incoming_bytes < minimum_bytes:
        raise DiskLow(f"Free disk would fall below {minimum_bytes / GIB:.1f} GiB at {root}: "
                      f"{free / GIB:.2f} GiB free")


def copy_tree_guarded(source: Path, target: Path, work_root: Path,
                      minimum_bytes: int, copy_lock: threading.Lock) -> None:
    if source.is_symlink():
        raise ValueError(f"Symlink in saved source: {source}")
    for base, dirs, files in os.walk(source, followlinks=False):
        dirs[:] = [name for name in dirs if name != ".git"]
        base_path = Path(base)
        relative = base_path.relative_to(source)
        destination = target / relative
        destination.mkdir(parents=True, exist_ok=True)
        for name in dirs + files:
            if (base_path / name).is_symlink():
                raise ValueError(f"Symlink in saved source: {base_path / name}")
        for name in files:
            src = base_path / name
            dst = destination / name
            if dst.exists():
                continue
            with copy_lock:
                check_free(work_root, minimum_bytes, src.stat().st_size)
                shutil.copy2(src, dst)


def stage_chart(repo: Path, chart: Path, target_repo: Path, work_root: Path,
                minimum_bytes: int, copy_lock: threading.Lock) -> Path:
    visited: set[Path] = set()

    def visit(current: Path) -> None:
        current = contained(current, repo)
        if current in visited:
            return
        visited.add(current)
        if not (current / "Chart.yaml").is_file():
            raise ValueError(f"Local dependency has no Chart.yaml: {current}")
        relative = current.relative_to(repo)
        copy_tree_guarded(current, target_repo / relative, work_root, minimum_bytes, copy_lock)
        chart_text = (current / "Chart.yaml").read_text(encoding="utf-8", errors="replace")
        for value in FILE_DEPENDENCY.findall(chart_text):
            dependency = (current / value).resolve()
            contained(dependency, repo)
            visit(dependency)

    visit(chart)
    return target_repo / chart.relative_to(repo)


def tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(bytes.fromhex(sha256_file(path)))
    return digest.hexdigest()


def executable_info(name: str, provided: str | None) -> dict:
    candidate = provided or shutil.which(name)
    if not candidate:
        raise FileNotFoundError(f"Scanner binary not found: {name}")
    path = Path(candidate).resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    version = ""
    for flag in ("--version", "version"):
        try:
            result = subprocess.run([str(path), flag], capture_output=True,
                                    timeout=15, check=False)
            output = (result.stdout or result.stderr).decode("utf-8", errors="replace").strip()
            if output and result.returncode == 0:
                version = output[:1000]
                break
        except (OSError, subprocess.TimeoutExpired):
            pass
    if not version:
        raise RuntimeError(f"Could not read scanner version from {path}")
    parsed = re.search(r"\bv?\d+\.\d+\.\d+\b", version)
    if not parsed:
        raise RuntimeError(f"Could not parse scanner version from {path}: {version[:100]}")
    return {"path": str(path), "sha256": sha256_file(path),
            "version": version, "version_number": parsed.group(0).lstrip("v")}


def scanner_command(name: str, binary: str, chart: Path, output: Path) -> list[str]:
    if name == "kubescape":
        return [binary, "scan", str(chart), "--format", "json", "--output", str(output / "report.json")]
    if name == "trivy":
        return [binary, "config", str(chart), "--format", "json", "--output", str(output / "report.json")]
    if name == "kube-linter":
        return [binary, "lint", str(chart), "--format", "json"]
    raise ValueError(name)


def parse_report(name: str, output: Path) -> tuple[int, list[str], dict[str, int]]:
    report = output / ("stdout.bin" if name == "kube-linter" else "report.json")
    data = json.loads(report.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Scanner report is not a JSON object")
    if name == "kubescape":
        controls = data.get("summaryDetails", {}).get("controls")
        if not isinstance(controls, dict):
            raise ValueError("Kubescape report has no controls map")
        findings = sum(int((value.get("ResourceCounters") or {}).get("failedResources", 0))
                       for value in controls.values())
        rules = [str(value.get("controlID") or key) for key, value in controls.items()
                 if int((value.get("ResourceCounters") or {}).get("failedResources", 0)) > 0]
        return findings, sorted(set(rules)), {}
    if name == "trivy":
        if not any(key in data for key in ("Results", "SchemaVersion", "ArtifactName")):
            raise ValueError("Trivy report lacks expected top-level keys")
        results = data.get("Results") or []
        if not isinstance(results, list):
            raise ValueError("Trivy Results is not a list")
        misconfigurations = [finding for result in results
                             for finding in (result.get("Misconfigurations") or [])]
        return (len(misconfigurations),
                sorted({str(x.get("ID") or x.get("AVDID")) for x in misconfigurations
                        if x.get("ID") or x.get("AVDID")}),
                dict(Counter(str(x.get("Severity", "UNKNOWN")).upper() for x in misconfigurations)))
    reports = data.get("Reports")
    if not isinstance(reports, list):
        raise ValueError("kube-linter report has no Reports list")
    return len(reports), sorted({str(x.get("Check")) for x in reports if x.get("Check")}), {}


def run_scanner(name: str, info: dict, chart: Path, output: Path,
                timeout: int) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    command = scanner_command(name, info["path"], chart, output)
    result = {"command": command, "started_at": now(), "timeout_seconds": timeout,
              "binary_sha256": info["sha256"], "version": info["version"]}
    environment = os.environ.copy()
    if name == "kubescape":
        environment["KUBESCAPE_SKIP_UPDATE_CHECK"] = "true"
    started = time.monotonic()
    try:
        process = subprocess.run(command, capture_output=True, timeout=timeout,
                                 env=environment, check=False)
        result["exit_code"] = process.returncode
        stdout, stderr = process.stdout, process.stderr
        result["status"] = "reported"
    except subprocess.TimeoutExpired as exc:
        stdout, stderr = exc.stdout or b"", exc.stderr or b""
        result.update({"status": "timeout", "exit_code": None})
    except OSError as exc:
        stdout, stderr = b"", str(exc).encode("utf-8", errors="replace")
        result.update({"status": "execution_error", "exit_code": None})
    (output / "stdout.bin").write_bytes(stdout)
    (output / "stderr.bin").write_bytes(stderr)
    result["seconds"] = round(time.monotonic() - started, 3)
    result["finished_at"] = now()
    if result["status"] == "reported":
        try:
            count, rules, severity = parse_report(name, output)
            result.update({"findings": count, "rules": rules, "severity": severity})
        except (OSError, ValueError, TypeError, KeyError) as exc:
            result.update({"status": "no_valid_report", "parse_error": str(exc)[:500]})
    report = output / ("stdout.bin" if name == "kube-linter" else "report.json")
    if report.is_file():
        result["report_sha256"] = sha256_file(report)
    return result


def create_archive(case_dir: Path, archive: Path) -> str:
    archive.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED,
                         compresslevel=4, allowZip64=True) as bundle:
        for path in sorted(p for p in case_dir.rglob("*") if p.is_file()):
            if "scratch" in path.relative_to(case_dir).parts or "input" in path.relative_to(case_dir).parts:
                continue
            bundle.write(path, arcname=path.relative_to(case_dir).as_posix())
    return sha256_file(archive)


def offload_archive(archive: Path, sha: str, nas_results: Path,
                    host: str, case_id: str, attempt: int) -> Path:
    destination_dir = nas_results / host / case_id
    destination_dir.mkdir(parents=True, exist_ok=True)
    destination = destination_dir / f"attempt_{attempt:03d}.zip"
    if destination.exists():
        if sha256_file(destination) != sha:
            raise ValueError(f"Conflicting NAS archive: {destination}")
        return destination
    temporary = destination.with_suffix(".zip.part")
    shutil.copy2(archive, temporary)
    if sha256_file(temporary) != sha:
        raise IOError(f"NAS archive hash mismatch: {temporary}")
    os.replace(temporary, destination)
    if sha256_file(destination) != sha:
        raise IOError(f"Final NAS archive hash mismatch: {destination}")
    atomic_json(destination_dir / f"attempt_{attempt:03d}.receipt.json",
                {"archive": destination.name, "sha256": sha, "size": destination.stat().st_size,
                 "verified_at": now()})
    return destination


def read_journal(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    with path.open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid journal line {number}: {path}") from exc
    return rows


def journal_attempt(rows: list[dict], case_id: str, raw_root: Path) -> int:
    existing = [int(row["attempt"]) for row in rows if row["case_id"] == case_id]
    for path in (raw_root / case_id).glob("attempt_*"):
        try:
            existing.append(int(path.name.split("_")[-1]))
        except ValueError:
            pass
    return max(existing, default=0) + 1


def verify_done(rows: list[dict], nas_results: Path, host: str) -> dict[str, dict]:
    done = {}
    for row in rows:
        if row.get("host") != host or row.get("case_status") != "complete":
            continue
        case_id = row["case_id"]
        archive = nas_results / host / case_id / f"attempt_{int(row['attempt']):03d}.zip"
        if archive.is_file() and sha256_file(archive) == row.get("archive_sha256"):
            if case_id not in done or row["attempt"] > done[case_id]["attempt"]:
                done[case_id] = row
    return done


def process_case(case: dict, host: str, nas_root: Path, local_root: Path,
                 nas_results: Path, binaries: dict, timeout: int,
                 minimum_bytes: int, copy_lock: threading.Lock,
                 previous_rows: list[dict]) -> dict:
    check_free(local_root, minimum_bytes)
    attempt = journal_attempt(previous_rows, case["case_id"], local_root / "raw")
    case_dir = local_root / "raw" / case["case_id"] / f"attempt_{attempt:03d}"
    case_dir.mkdir(parents=True)
    row = {"case_id": case["case_id"], "host": host, "attempt": attempt,
           "group": case["group"], "repo": case["repo"],
           "chart_relative": case["chart_relative"], "started_at": now(),
           "scanners": {}, "case_status": "complete"}
    try:
        repo, chart = source_path(nas_root, case)
        input_repo = case_dir / "input" / case["repo"]
        staged_chart = stage_chart(repo, chart, input_repo, local_root, minimum_bytes, copy_lock)
        row["input_sha256"] = tree_digest(case_dir / "input")
        for name in ENGINES:
            check_free(local_root, minimum_bytes)
            scratch = case_dir / "scratch" / name
            copy_tree_guarded(case_dir / "input", scratch, local_root, minimum_bytes, copy_lock)
            scan_chart = scratch / case["repo"] / staged_chart.relative_to(input_repo)
            try:
                row["scanners"][name] = run_scanner(name, binaries[name], scan_chart,
                                                     case_dir / name, timeout)
            finally:
                safe_remove(scratch, local_root)
    except DiskLow:
        raise
    except Exception as exc:
        row["case_status"] = "input_error"
        row["error"] = f"{type(exc).__name__}: {exc}"[:1000]
        for name in ENGINES:
            row["scanners"].setdefault(name, {"status": "not_run"})
    row["finished_at"] = now()
    atomic_json(case_dir / "case.json", row)
    archive = local_root / "archives" / case["case_id"] / f"attempt_{attempt:03d}.zip"
    sha = create_archive(case_dir, archive)
    destination = offload_archive(archive, sha, nas_results, host, case["case_id"], attempt)
    row.update({"archive_sha256": sha, "archive_size": archive.stat().st_size,
                "archive_path": str(destination)})
    safe_remove(case_dir, local_root)
    safe_remove(archive, local_root)
    return row


def command_run(args: argparse.Namespace) -> None:
    plan = load_plan(args.assignment, args.allow_other_selection)
    if args.host not in ("windows", "linux"):
        raise ValueError("Host must be windows or linux")
    nas_root = args.nas_root.resolve()
    local_root = args.local_root.resolve()
    if local_root.is_relative_to(nas_root) or nas_root.is_relative_to(local_root):
        raise ValueError("Local work/output and NAS source must be on separate roots")
    local_root.mkdir(parents=True, exist_ok=True)
    nas_results = nas_root / "Run" / args.run_name
    if not nas_root.is_dir() or not (nas_root / GROUPS[0]).is_dir():
        raise FileNotFoundError(f"NAS corpus root unavailable: {nas_root}")
    binaries = {
        "kubescape": executable_info("kubescape", args.kubescape_bin),
        "trivy": executable_info("trivy", args.trivy_bin),
        "kube-linter": executable_info("kube-linter", args.kube_linter_bin),
    }
    manifest = {"schema": 1, "host": args.host, "run_name": args.run_name,
                "assignment_sha256": sha256_file(args.assignment),
                "selection_sha256": plan["selection_sha256"],
                "nas_root": str(nas_root), "local_root": str(local_root),
                "binaries": binaries, "timeout_seconds": args.timeout,
                "min_free_gib": args.min_free_gib}
    manifest_path = local_root / "manifest.json"
    if manifest_path.exists():
        previous = json.loads(manifest_path.read_text(encoding="utf-8"))
        for key in ("host", "run_name", "assignment_sha256", "selection_sha256",
                    "nas_root", "binaries", "timeout_seconds", "min_free_gib"):
            if previous.get(key) != manifest[key]:
                raise ValueError(f"Run manifest changed on resume: {key}")
    else:
        manifest["started_at"] = now()
        atomic_json(manifest_path, manifest)
    journal_path = local_root / "journal.jsonl"
    previous_rows = read_journal(journal_path)
    done = verify_done(previous_rows, nas_results, args.host)
    cases = [case for case in plan["cases"] if case["host"] == args.host]
    if args.case_ids:
        requested = set(args.case_ids.split(","))
        cases = [case for case in cases if case["case_id"] in requested]
        if len(cases) != len(requested):
            raise ValueError("A requested pilot case ID is not assigned to this host")
    if args.retry_case_ids:
        requested = set(args.retry_case_ids.split(","))
        cases = [case for case in cases if case["case_id"] in requested and case["case_id"] in done]
        if len(cases) != len(requested):
            raise ValueError("A requested retry case is not a verified completed case on this host")
    elif args.retry_timeouts:
        cases = [case for case in cases if case["case_id"] in done and any(
            item.get("status") == "timeout" for item in done[case["case_id"]]["scanners"].values())]
    else:
        cases = [case for case in cases if case["case_id"] not in done]
    if args.limit:
        cases = cases[:args.limit]
    if not cases:
        print("No cases pending for this selection")
        return
    print(f"{args.host}: {len(cases)} pending cases; {len(done)} verified completed", flush=True)
    pending: queue.Queue[dict] = queue.Queue()
    for case in cases:
        pending.put(case)
    stop = threading.Event()
    journal_lock = threading.Lock()
    copy_lock = threading.Lock()
    completed = 0
    started = time.monotonic()
    minimum_bytes = int(args.min_free_gib * GIB)

    def worker() -> None:
        nonlocal completed
        while not stop.is_set():
            try:
                case = pending.get_nowait()
            except queue.Empty:
                return
            try:
                effective_timeout = args.retry_timeout if args.retry_timeouts else args.timeout
                row = process_case(case, args.host, nas_root, local_root, nas_results,
                                   binaries, effective_timeout, minimum_bytes, copy_lock,
                                   previous_rows)
                with journal_lock:
                    with journal_path.open("a", encoding="utf-8", newline="\n") as stream:
                        stream.write(json.dumps(row, sort_keys=True) + "\n")
                        stream.flush()
                        os.fsync(stream.fileno())
                    previous_rows.append(row)
                    completed += 1
                    if completed % 10 == 0 or completed == len(cases):
                        elapsed = max(time.monotonic() - started, 1)
                        rate = completed * 3600 / elapsed
                        free = shutil.disk_usage(local_root).free / GIB
                        print(f"{args.host}: {completed}/{len(cases)} new cases, "
                              f"{rate:.0f}/h, {free:.2f} GiB free", flush=True)
                    if completed % 25 == 0:
                        shutil.copy2(journal_path, nas_results / args.host / "journal.jsonl")
                        shutil.copy2(manifest_path, nas_results / args.host / "manifest.json")
            except DiskLow as exc:
                print(f"STOP: {exc}", file=sys.stderr, flush=True)
                stop.set()
            except Exception as exc:
                print(f"STOP at {case['case_id']}: {type(exc).__name__}: {exc}",
                      file=sys.stderr, flush=True)
                stop.set()
            finally:
                pending.task_done()

    threads = [threading.Thread(target=worker, name=f"scanner-{i}") for i in range(args.workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    (nas_results / args.host).mkdir(parents=True, exist_ok=True)
    if journal_path.exists():
        shutil.copy2(journal_path, nas_results / args.host / "journal.jsonl")
    shutil.copy2(manifest_path, nas_results / args.host / "manifest.json")
    print(f"{args.host}: completed {completed}/{len(cases)} requested; "
          f"elapsed {(time.monotonic() - started) / 3600:.2f} h", flush=True)
    if stop.is_set():
        raise SystemExit(2)


def command_status(args: argparse.Namespace) -> None:
    plan = load_plan(args.assignment, args.allow_other_selection)
    rows = read_journal(args.local_root / "journal.jsonl")
    counts = Counter(row["case_id"] for row in rows if row.get("case_status") == "complete")
    assigned = [case for case in plan["cases"] if case["host"] == args.host]
    latest = {row["case_id"]: row for row in rows}
    statuses = {name: Counter(latest[c["case_id"]]["scanners"][name]["status"]
                              for c in assigned if c["case_id"] in latest)
                for name in ENGINES}
    print(json.dumps({"host": args.host, "assigned": len(assigned),
                      "journaled_unique": len(counts), "pending": len(assigned) - len(counts),
                      "scanner_statuses": statuses}, indent=2))


def command_merge(args: argparse.Namespace) -> None:
    plan = load_plan(args.assignment, args.allow_other_selection)
    selected = {}
    seen_attempts = set()
    manifests = []
    for host, root in (("windows", args.windows_root), ("linux", args.linux_root)):
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        if (manifest["host"] != host
                or manifest["assignment_sha256"] != sha256_file(args.assignment)
                or manifest["selection_sha256"] != plan["selection_sha256"]):
            raise ValueError(f"Manifest/assignment mismatch on {host}")
        manifests.append(manifest)
        for row in read_journal(root / "journal.jsonl"):
            case_id = row["case_id"]
            attempt_key = (case_id, int(row["attempt"]))
            if attempt_key in seen_attempts:
                raise ValueError(f"Duplicate case attempt in journals: {attempt_key}")
            seen_attempts.add(attempt_key)
            if plan["cases"][int(case_id)]["host"] != host or row["host"] != host:
                raise ValueError(f"Host assignment mismatch: {case_id}")
            if set(row.get("scanners", {})) != set(ENGINES):
                raise ValueError(f"Case has missing scanner statuses: {case_id}")
            if case_id not in selected or row["attempt"] > selected[case_id]["attempt"]:
                selected[case_id] = row
    if manifests[0]["run_name"] != manifests[1]["run_name"]:
        raise ValueError("Run name differs between hosts")
    for name in ENGINES:
        if (manifests[0]["binaries"][name]["version_number"]
                != manifests[1]["binaries"][name]["version_number"]):
            raise ValueError(f"Scanner version differs between hosts: {name}")
    for case_id, row in selected.items():
        archive = (args.nas_root / "Run" / manifests[0]["run_name"] /
                   row["host"] / case_id / f"attempt_{int(row['attempt']):03d}.zip")
        if not archive.is_file() or sha256_file(archive) != row.get("archive_sha256"):
            raise ValueError(f"Missing or corrupted archive: {case_id}")
    if not args.allow_partial and (len(selected) != len(plan["cases"])
                                   or any(row.get("case_status") != "complete" for row in selected.values())):
        raise ValueError("Run is incomplete; use --allow-partial only for a checkpoint summary")
    measures = {}
    for name in ENGINES:
        usable = [row for row in selected.values() if row.get("scanners", {}).get(name, {}).get("status") == "reported"]
        measures[name] = {
            "reported_cases": len(usable),
            "findings": sum(row["scanners"][name]["findings"] for row in usable),
            "cases_with_findings": sum(row["scanners"][name]["findings"] > 0 for row in usable),
            "statuses": dict(Counter(row.get("scanners", {}).get(name, {}).get("status", "missing")
                                     for row in selected.values())),
        }
    merged = {"schema": 1, "created_at": now(), "selection_sha256": plan["selection_sha256"],
              "scheduled_cases": len(plan["cases"]), "journaled_cases": len(selected),
              "missing_case_ids": [case["case_id"] for case in plan["cases"]
                                   if case["case_id"] not in selected],
              "common_successful_cases": sum(all(row["scanners"][name]["status"] == "reported"
                                                 for name in ENGINES) for row in selected.values()),
              "scanners": measures, "host_counts": plan["host_counts"],
              "counting_unit": "scanner report occurrences per chart-directory case; no image CVEs"}
    atomic_json(args.out, merged)
    print(json.dumps({key: value for key, value in merged.items() if key != "missing_case_ids"}, indent=2))


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    planned = commands.add_parser("plan", help="freeze a disjoint Windows/Linux case assignment")
    planned.add_argument("--selection", type=Path, required=True)
    planned.add_argument("--out", type=Path, required=True)
    planned.add_argument("--nas-root", type=Path, help="verify every selected source exists")
    planned.add_argument("--force-windows-repo", action="append", default=[])
    planned.add_argument("--force-linux-repo", action="append", default=[])
    planned.add_argument("--no-default-pins", action="store_true",
                         help="override the default Rancher repository split")
    planned.add_argument("--allow-other-selection", action="store_true", help="test-only alternate corpus")
    planned.set_defaults(func=command_plan)
    sources = commands.add_parser("sources", help="audit NAS repositories; optionally copy missing ones")
    sources.add_argument("--selection", type=Path, required=True)
    sources.add_argument("--nas-root", type=Path, required=True)
    sources.add_argument("--reference-root", type=Path,
                         help="saved local corpus root, normally D: on Windows")
    sources.add_argument("--copy-missing", action="store_true",
                         help="copy only absent repositories from the reference root")
    sources.add_argument("--verify-hash", action="store_true",
                         help="compare every file against the reference root, excluding .git")
    sources.add_argument("--min-nas-free-gib", type=float, default=4.0)
    sources.add_argument("--out", type=Path)
    sources.add_argument("--allow-other-selection", action="store_true", help="test-only alternate corpus")
    sources.set_defaults(func=command_sources)
    running = commands.add_parser("run", help="scan this host's assigned cases and offload evidence")
    running.add_argument("--assignment", type=Path, required=True)
    running.add_argument("--host", choices=("windows", "linux"), required=True)
    running.add_argument("--nas-root", type=Path, required=True)
    running.add_argument("--local-root", type=Path, required=True)
    running.add_argument("--run-name", default="three-scanner-corpus-20261123")
    running.add_argument("--kubescape-bin")
    running.add_argument("--trivy-bin")
    running.add_argument("--kube-linter-bin")
    running.add_argument("--workers", type=int, default=3)
    running.add_argument("--timeout", type=int, default=180)
    running.add_argument("--retry-timeout", type=int, default=600,
                         help="per-engine cap for --retry-timeouts")
    running.add_argument("--min-free-gib", type=float, default=4.0)
    running.add_argument("--case-ids", help="comma-separated pilot case IDs")
    running.add_argument("--retry-case-ids", help="rerun listed verified completed cases")
    running.add_argument("--limit", type=int, default=0)
    running.add_argument("--retry-timeouts", action="store_true")
    running.add_argument("--allow-other-selection", action="store_true", help="test-only alternate corpus")
    running.set_defaults(func=command_run)
    status = commands.add_parser("status", help="summarize a local host journal")
    status.add_argument("--assignment", type=Path, required=True)
    status.add_argument("--host", choices=("windows", "linux"), required=True)
    status.add_argument("--local-root", type=Path, required=True)
    status.add_argument("--allow-other-selection", action="store_true")
    status.set_defaults(func=command_status)
    merged = commands.add_parser("merge", help="check both journals and summarize scanners")
    merged.add_argument("--assignment", type=Path, required=True)
    merged.add_argument("--windows-root", type=Path, required=True)
    merged.add_argument("--linux-root", type=Path, required=True)
    merged.add_argument("--nas-root", type=Path, required=True)
    merged.add_argument("--allow-partial", action="store_true")
    merged.add_argument("--out", type=Path, required=True)
    merged.add_argument("--allow-other-selection", action="store_true")
    merged.set_defaults(func=command_merge)
    return root


def main() -> None:
    args = parser().parse_args()
    if (getattr(args, "workers", 1) < 1 or getattr(args, "timeout", 1) < 1
            or getattr(args, "retry_timeout", 1) < 1):
        raise SystemExit("Workers and timeout must be positive")
    if (getattr(args, "min_free_gib", 0) < 0
            or getattr(args, "min_nas_free_gib", 0) < 0):
        raise SystemExit("Free-space thresholds cannot be negative")
    args.func(args)


if __name__ == "__main__":
    main()
