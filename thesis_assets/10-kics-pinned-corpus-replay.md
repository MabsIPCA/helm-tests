<!-- Synchronized from the thesis repository's checked 2026-11-20 result. -->
# Pinned KICS corpus replay: final before/after data

Computed 20 November 2026 from the saved top-100 GitHub and top-100 Artifact
Hub chart selection. The selected corpus has **9,861 chart-directory cases**.
This replay uses KICS source revision
`a8159859575b51567adbcb7124e0c5401144ec49` on the saved local repository
trees. “Before” is baseline KICS; “after” enables the experimental Helm scan
and render fixer. Findings are **KICS result occurrences**, including
occurrences from multiple Helm value configurations. They are not unique
vulnerabilities or verified true positives. Image CVEs are outside this
comparison.

The reproducible calculation is
[`scripts/aggregate_kics_corpus_20261120.py`](https://github.com/MabsIPCA/thesis/blob/master/scripts/aggregate_kics_corpus_20261120.py),
with machine-readable output
[`aggregate.json`](scan_out/pinned-kics-corpus-20261120/aggregate.json).
It checks the frozen source chain, the two VM release receipts and journals,
the completed Linux and Windows manifests, assignment case sets, KICS source
revision, and the selected chart IDs before summing. The script chooses one
record per case ID. Each report below uses the same selected records.

## Coverage and findings

| Measure | Before: baseline | After: enhanced | Difference |
|---|---:|---:|---:|
| Scheduled chart directories | 9,861 | 9,861 | — |
| Successful scans, each mode independently | 9,860 | 9,859 | −1 |
| **Successful paired cases** | **9,859** | **9,859** | — |
| **Findings on those 9,859 pairs** | **254,641** | **1,084,267** | **+829,626** |
| Charts with at least one finding on paired cases | 6,062 | 7,514 | +1,452 |
| Distinct query IDs that fired on paired cases | 153 | 160 | +7 |

The paired finding increase is **325.8%** relative to baseline, or **4.26×**
as many result occurrences. On the same 9,859 cases, 1,469 charts changed
from zero to at least one finding, while 17 changed from at least one to zero.
Findings increased on 3,142 cases, decreased on 54, and were unchanged on
6,663. The baseline-only successful-scan total is **254,782** because case
`007603` has 141 baseline findings but no successful enhanced scan; the
paired total of 254,641 is the valid before/after denominator.

| Severity on paired cases | Before | After | Difference |
|---|---:|---:|---:|
| Critical | 0 | 0 | 0 |
| High | 27,657 | 100,907 | +73,250 |
| Medium | 95,955 | 397,442 | +301,487 |
| Low | 119,247 | 537,004 | +417,757 |
| Informational | 11,782 | 48,914 | +37,132 |
| **Total** | **254,641** | **1,084,267** | **+829,626** |

Two cases remain outside the paired comparison: `007035` timed out in both
modes on Windows and a longer Linux retry; `007603` has a successful baseline
but its enhanced scan failed on both hosts. The Linux retry resolved `009275`
and supplies its sole selected scan pair. That case contributes 24 baseline
and 14,231 enhanced occurrences, a gain of 14,207. Its input hash matches the
Windows attempt and its two raw Linux `results.json` files match the hashes
recorded in the journal. The enhanced report has 50 parsed files and repeats
findings across Helm value configurations. The high count is therefore an
observed result occurrence total, not 14,231 distinct weaknesses.

## Render fixer and recovery

Recovery uses **distinct chart and ordered-values configurations**, taking
the first observation within each scan. A “recovered” configuration initially
failed to render and ultimately rendered successfully. An applied fix action
is a recorded intervention; several actions may belong to one configuration,
and an action need not result in recovery.

| Measure | Before: baseline | After: enhanced |
|---|---:|---:|
| Scans with complete render reports | 9,858 | 9,857 |
| Distinct completed render configurations | 16,278 | 32,563 |
| Initially successful configurations | 7,238 | 15,012 |
| Initially failed configurations | 9,040 | 17,551 |
| Recovered configurations | 0 | **5,927** |
| Unresolved configurations | 9,040 | **11,624** |
| Recovery rate among initially failed | 0% | **33.77%** |

Baseline runs with the fixer disabled. Enhanced KICS observed **11,580 fix
actions**, of which **10,503 were applied**: 5,839 Kubernetes-version, 2,977
nil-pointer, 1,307 required-value, 213 dependency-fetch, and 167 type-mismatch
actions. The 5,927 recovered configurations comprise 4,926 initially failing
with Kubernetes-version errors, 539 nil-pointer, 260 required-value, 191
missing-dependency, and 11 type-mismatch errors. These categories describe
the **initial** failure, not necessarily the action later applied.

The enhanced scan logged **68,315 render invocations**, including **35,752**
repeat invocations of already seen configurations. **354** repeats had a
changed outcome. This is a repeatability caveat; the recovery denominator
uses first observations. Successful findings scans `000119` and `007052`
lacked complete render reports in both modes, so they remain in the finding
totals but are excluded from the recovery-rate denominator. The two failed
cases are also excluded from recovery where their scans or reports are
incomplete.

## Selected evidence by execution host

| Selected evidence | Unique cases | Successful pairs | Before findings | After findings |
|---|---:|---:|---:|---:|
| Frozen source continuation | 5,999 | 5,999 | 153,594 | 765,407 |
| vSphere VM: first 959 plus 42 new cases | 1,001 | 1,001 | 14,903 | 36,312 |
| Linux PC: 621 + 540 + 200 + one valid retry | 1,362 | 1,362 | 52,518 | 214,784 |
| Windows: 541 corrective + 958 VM gaps | 1,499 | 1,497 | 33,626 | 67,764 |
| **Total** | **9,861** | **9,859** | **254,641** | **1,084,267** |

The frozen source had 6,000 case rows. Its failed baseline case `005702` was
replaced by the valid Linux Rancher run, leaving 5,999 selected source rows.
The completed 542-case Windows corrective run supplied 541 selected rows
because the successful Linux `009275` retry replaces its timed-out enhanced
scan. The second 810-case VM release repeated 768 IDs from the first 959-case
release; only its 42 new IDs contribute. Four repeated VM cases have different
enhanced counts between releases. This aggregate selects the first release
for those IDs; selecting the second release for just those four would add
**10** enhanced findings to the total. Keep both raw archives for the
repeatability analysis.

Collection and execution dates differ: the ranked source lists and retained
clones were saved in May 2026, while these pinned KICS replay runs completed
in November 2026. The result combines native Windows scans with Linux scans
on the PC and VM, all built from the pinned source revision. Linux overlayfs
used verified repository trees; Windows used per-chart copy snapshots. These
platform and execution differences should accompany the new thesis numbers.
