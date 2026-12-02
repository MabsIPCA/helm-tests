# Corpus replay with the current KICS fixer

## Completed pinned replay

The checked 20 November 2026 aggregate contains 9,861 scheduled chart directories and 9,859 successful baseline/enhanced pairs. On those pairs, KICS result occurrences rose from **254,641** to **1,084,267** (**+829,626; +325.8%**); charts with findings rose from **6,062** to **7,514**. The integrated fixer recovered **5,927 / 17,551** initially failed render configurations with complete reporting (**33.77%**) and applied **10,503** fix actions. Two cases have no successful pair. The full host reconciliation, severity counts, exclusions, and caveats are in [the pinned result](10-kics-pinned-corpus-replay.md), with a local [machine-readable aggregate](scan_out/pinned-kics-corpus-20261120/aggregate.json). The older native-Windows totals in `09-kics-corpus-baseline-enhanced.md` describe a separate historical run.

This runner uses the real KICS executable with its integrated Helm fixer.
The local KICS source revision, executable build revision, binary hash, and
runner hash are recorded. No separate copy of the production fixer is maintained.
The older `kics-render-mock` and `helmfix` remain historical harnesses;
their recovery statistics must not be presented as current KICS measurements.

Build the instrumented local KICS source with retained build evidence:

```powershell
python thesis_assets/scripts/kics_build.py --repo ../kics --out ../thesis/output/kics-recovery-build-001
```

Selection defaults to the first **100 GitHub and 100 Artifact Hub entries**
in the saved May source-run seed files. Ranking is preserved: select 100 first,
then deduplicate repository URLs. Overlapping repositories are scanned once,
with both source memberships recorded. Missing repositories are not replaced
with lower-ranked entries.

The catalog supplies clone locations. Charts are rediscovered with
`helm_fetcher/cmd/listcharts` / `helm.FindCharts`, including charts the original
dependency-aborting collection did not process. Vendored subcharts and local
file-dependency components are excluded by the existing discovery code.
No repository is fetched or updated.

Preview the selection without running KICS:

```powershell
python thesis_assets/scripts/kics_corpus_replay.py --catalog helm_fetcher/catalog_sources_v2.json --prepare-only --out thesis_assets/runs/top200-selection
```

Inspect `selection.json` for source file hashes, seed ranks, overlaps, missing
catalog entries, unavailable clones, and chart-bearing repositories.
`selected-charts.json` gives the actual scan list. The scan repeats discovery;
its own retained selection is authoritative if local inputs have changed.
Use `--github-seeds`, `--artifacthub-seeds`, and `--top` only for a deliberately
different experiment. `--limit` limits pilot charts after full seed selection;
it never changes which seed entries are eligible.

Run a small pilot from Helm Tests (choose a new output directory each time):

```powershell
python thesis_assets/scripts/kics_corpus_replay.py --catalog helm_fetcher/catalog_sources_v2.json --kics-repo ../kics --kics-bin ../thesis/output/kics-recovery-build-001/kics.exe --build-evidence ../thesis/output/kics-recovery-build-001/build.json --out thesis_assets/runs/pilot-001 --limit 2 --timeout 600 --work-dir D:\ --collection-evidence "Original source runs: 20260528_215041_github and 20260529_135859_artifacthub; per-repository fetch timestamps require original logs"
```

Remove `--limit` for the selected full catalog after reviewing pilot results.
The corpus is not fetched or updated. Each chart gets a full repository snapshot
(to preserve relative file dependencies), then independent baseline/enhanced
copies. This can be disk intensive for catalog monorepositories. Repeated source
membership for the same local chart is retained but scanned once.

Baseline and enhanced use the same binary and query assets. Enhanced adds
`--experimental-helm-scan`; both collect `--image-bom`. Each mode uses its own
native values discovery. These chart-level scans measure integrated KICS
behavior; they are not the historical paired CLI/SDK execution comparison.
No 874/895 recovery percentage is inferred from report presence or finding counts.

Outputs:
- `manifest.json`: original collection evidence, actual replay timestamps,
  catalog hash, versions, timeout, pilot scope and completion status.
- `executions.jsonl`: one record per selected chart, repository commit and local
  state, source membership, input hash, exit status and report counts.
- `raw/<case>/input-files.json`: every starting file and hash.
- `raw/<case>/<mode>/`: full KICS JSON, BoM, debug logs, command and status,
  filesystem change hashes, and retained new/modified dependency files.
- `final/summary.json` and `final/report.md`: same-denominator comparison and
  explicit exclusions. These are suitable inputs for thesis tables and figures.

An existing output directory is rejected to prevent mixing builds and runs.
Interruptions retain completed JSONL rows. Continue in a **new** output directory
so partial raw files from the interrupted run remain untouched. The runner reads
the saved chart list, checks the catalog and binary hashes, skips completed case
IDs, and records the prior manifest, execution-log, and chart-list hashes. Final
summaries combine the previous and continuation records; raw files remain in
their respective run directories. Multiple continuations are supported.

To continue the 2026-10-26 run with ten chart jobs, run from Helm Tests:

```powershell
python thesis_assets/scripts/kics_corpus_replay.py --catalog helm_fetcher/catalog_sources_v2.json --kics-repo ../kics --kics-bin ../thesis/output/kics-recovery-build-001/kics.exe --build-evidence ../thesis/output/kics-recovery-build-001/build.json --resume-from ../thesis/output/kics-top200-full-20261026 --out ../thesis/output/kics-top200-full-20261030-10workers --workers 10 --kics-parallel 1 --timeout 600 --work-dir D:\helm-replay-work --collection-evidence May2026_saved_source_runs_local_D_clones_no_refresh
```

`--workers` controls simultaneous chart jobs. Each chart still runs baseline
then enhanced sequentially on independent copies. With ten jobs,
`--kics-parallel 1` limits KICS query workers per platform within each scan;
it does not cap all operating-system threads. Completion rows may appear out
of case-ID order and are flushed and synced to disk individually.

After an interruption, use the most recent run as `--resume-from` and a fresh
`--out`. Add `--retry-errors` to rerun cases whose baseline or enhanced scan
failed or whose recovery report was incomplete. The earlier failed attempts
remain in their raw run directory and JSONL log. The new manifest lists the
retried case IDs; the final aggregate uses the latest result for each ID and
the completed prior cases exactly once. A later interruption can be continued
again using the same option.

Findings are misconfiguration result occurrences, not unique vulnerabilities.
The image inventory does not scan image CVEs; that requires HCS/Trivy separately.
Recovery reporting is enabled automatically through `KICS_HELM_RENDER_REPORT`.
The instrumented KICS binary writes `recovery.jsonl` alongside each finding
report. It records starts, attempts, applied/blocked fixes and final outcomes
for every values combination reaching the renderer. The runner validates schema,
unique starts/finishes and recovery flags, then writes
`final/recovery.json` and a per-type recovery table in `final/report.md`.

Recovery rate = recovered initial failures / completed initial failures.
Repeated resolver calls for an identical chart/options/input configuration are
retained but counted once, using the first observed outcome per scan. The
summary separately reports invocation counts, distinct configurations,
repeated invocations, and any changed outcomes on repetition.
Initial successes, missing reports, invalid reports, interrupted renders and
failed/timed-out scans are never treated as recovered cases. Exclusion counts
are explicit. Failure groups use the first observed error; all later error
transitions and fixes remain in the trace. `type_mismatch` includes cases the
fixer cannot parse into a patch, so its denominator is not restricted to
repairable failures.

The enhanced renderer discovers additional values combinations; baseline
renders defaults. Report their rendering denominators separately. This
measures integrated KICS recovery, not historical CLI/SDK agreement. In a given
scan, dependencies fetched for one combination can affect later combinations;
this is the actual production behavior and is documented in the run evidence.

The build helper records the source revision, every tracked/untracked source
file hash, working-tree patch, untracked source files, Go build information,
and binary hash. `--build-evidence` validates that the instrumented executable
and current local source still match. These working-tree modifications need
not be committed to establish provenance. Builds without this evidence must
still match a clean KICS revision.

Isolated Helm caches use no private registry configuration by default.
Dependency failures remain visible in the retained logs. Network-dependent
results can change; the changed files record what was actually downloaded.
Raw chart contents and findings may contain secrets: keep the evidence local
and review it before publishing.

Tests:
```powershell
python -m unittest discover -s thesis_assets/scripts -p test_kics_corpus_replay.py -v
python -m unittest discover -s thesis_assets/scripts -p test_recovery_results.py -v
```
