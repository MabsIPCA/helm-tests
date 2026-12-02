# Run Kubescape, Trivy, and kube-linter on the frozen corpus

`thesis_assets/scripts/three_scanner_corpus.py` is the two-host runner for the
9,861 chart-directory selection used by the November 2026 KICS replay. It
reads the saved May 2026 repository trees from the NAS, scans independent local
copies on Windows and the existing Linux PC, and archives each completed case
to the NAS with SHA-256 verification. It does **not** scan container images or
change the existing KICS evidence.

The runner requires Python 3.10 or newer and native Kubescape, Trivy, and
kube-linter binaries on each host. The historical thesis comparison used
Kubescape `v4.0.11`, Trivy `0.72.0`, and kube-linter `0.8.3`; use identical
versions on both hosts and record any policy/framework cache used. The runner
records binary SHA-256, version output, commands, exit codes, timeouts, raw
JSON, stdout/stderr, finding counts, and rule IDs. It treats missing or invalid
JSON as an explicit failure, never as zero findings. Its default per-engine
timeout is 180 seconds and its disk free-space guard is 4 GiB.

## Important NAS preflight

The authoritative selection is
`Z:\Tese\Run\kics-top200-full-20261026\selected-charts.json` (Linux:
`/mnt/kics-nas/Tese/Run/kics-top200-full-20261026/selected-charts.json`).
Its SHA-256 is
`3b91ce06ccd9a63e1a4981070e5d9a98e303457f0a2e578f3ddf72b30351ada8`.
The 23 November 2026 NAS audit found ten of the 154 selected repositories
missing from `Z:\Tese\helm_clones_github`, representing **1,463** cases.
The second NAS tree (`Z:\Tese_v2`) did not contain those missing repositories.
The runner will not silently fall back to local D: chart sources.

On Windows, copy **only missing** saved repositories from the existing D:
clones to the `Tese` NAS tree, then hash-compare all selected repository trees.
This can take substantial time for catalog repositories. Save the audit on D:.
The command does not overwrite an existing NAS repository; any mismatch must
be investigated rather than automatically repaired.

```powershell
python thesis_assets/scripts/three_scanner_corpus.py sources `
  --selection 'Z:\Tese\Run\kics-top200-full-20261026\selected-charts.json' `
  --nas-root 'Z:\Tese' --reference-root 'D:\' `
  --copy-missing --verify-hash `
  --out 'D:\three-scanner-corpus\source-audit.json'
```

Use `//truenas.local/media` mounted at `/mnt/kics-nas` on Linux. The NAS VM
owns its pool disks; use the hostname SMB share, not its IP or direct disk
access. The existing `.env.scret` can supply credentials locally. Keep those
values out of the repository, logs, and chat. No GitHub token is needed to
read the saved corpus. Confirm the NAS source paths and hashes before scanning.

## Freeze the assignment

Run this once from Helm Tests on Windows, after the NAS source audit passes:

```powershell
python thesis_assets/scripts/three_scanner_corpus.py plan `
  --selection 'Z:\Tese\Run\kics-top200-full-20261026\selected-charts.json' `
  --nas-root 'Z:\Tese' --out 'D:\three-scanner-corpus\plan'
```

The default whole-repository split assigns `rancher__partner-charts` to
Windows and `rancher__charts` to Linux; the frozen dry split is **4,930
Windows / 4,931 Linux** cases. `assignment.json` and `assignment.csv` contain
every zero-based case ID from `000000` to `009860` exactly once. If the Linux
OS disk cannot stage its assigned cases, regenerate the assignment **before
either host starts** with `--no-default-pins` and explicit
`--force-windows-repo`/`--force-linux-repo` arguments. Never change a plan
after journal rows exist.

Copy the exact `assignment.json` bytes to
`Z:\Tese\Run\three-scanner-corpus-20261123\assignment.json`, then stage that
file on the Linux OS disk. Both host manifests pin its SHA-256. The selected
chart list itself stays on the NAS; the runner does not rediscover charts.

## Pilot and full run

Choose at least ten case IDs **per host** from `assignment.csv`, covering a
simple chart, a chart with a local dependency, a render-broken chart, and a
large catalog repository. Run these with `--case-ids id,id,...` against the
frozen plan. A valid pilot is part of the production journal; the full command
skips completed, hash-verified cases.

Windows example:

```powershell
python thesis_assets/scripts/three_scanner_corpus.py run `
  --assignment 'D:\three-scanner-corpus\plan\assignment.json' `
  --host windows --nas-root 'Z:\Tese' `
  --local-root 'D:\three-scanner-corpus\windows' `
  --workers 3 --timeout 180 --min-free-gib 4
```

Linux example, after mounting SMB and copying the assignment onto the OS
disk:

```bash
python3 thesis_assets/scripts/three_scanner_corpus.py run \
  --assignment /home/miguel/three-scanner-corpus/assignment.json \
  --host linux --nas-root /mnt/kics-nas/Tese \
  --local-root /home/miguel/three-scanner-corpus/run \
  --workers 3 --timeout 180 --min-free-gib 4
```

Provide `--kubescape-bin`, `--trivy-bin`, and `--kube-linter-bin` if the
binaries are not on `PATH`. Do not point `--local-root` inside the NAS mount.
Each case is staged to local disk with its `file://` chart dependencies; every
scanner gets a separate copy so Kubescape's `Chart.lock`/`charts/` writes cannot
affect Trivy or kube-linter. The runner rejects symlinks in staged sources to
prevent a scanner from escaping the local snapshot. The per-case archive is
copied to `Run/three-scanner-corpus-20261123/<host>/<case-id>/`, hashed again
on the NAS, and only then removed from local raw output. The local JSONL
journal is flushed and synced per case; it and the run manifest are mirrored
to the NAS periodically. Resume with the same `run` command after interruption.

Check progress without starting a scan:

```powershell
python thesis_assets/scripts/three_scanner_corpus.py status `
  --assignment 'D:\three-scanner-corpus\plan\assignment.json' `
  --host windows --local-root 'D:\three-scanner-corpus\windows'
```

After the first pass, `--retry-timeouts` retries cases with at least one
timeout, using a 600-second cap and preserving the original attempt. Use
`--retry-case-ids id,id,...` to retry specific completed cases after a
documented scanner or source issue is resolved. Scanner binaries, the plan,
and the run name must remain the same within one run. For a different build or
policy, use a new run name and local work root.

## Merge and interpretation

The Linux host mirrors `journal.jsonl` and `manifest.json` under its NAS host
folder, so Windows can merge without SSH access to Linux:

```powershell
python thesis_assets/scripts/three_scanner_corpus.py merge `
  --assignment 'D:\three-scanner-corpus\plan\assignment.json' `
  --windows-root 'D:\three-scanner-corpus\windows' `
  --linux-root 'Z:\Tese\Run\three-scanner-corpus-20261123\linux' `
  --nas-root 'Z:\Tese' `
  --out 'D:\three-scanner-corpus\merged.json'
```

Merge checks the disjoint host assignment, matching scanner versions, all
9,861 cases, three statuses per case, and selected archive hashes. It refuses
an incomplete run unless `--allow-partial` is explicitly requested for a
checkpoint. The aggregate counts scanner report occurrences separately for
each engine. A cross-tool thesis table needs the intersection of cases with
usable reports; the November KICS replay had only 9,859 successful pairs and
cannot be compared to all-case totals without matching case IDs.

The previous `batch_scan.py` remains a historical lightweight harness. It
discards raw scanner reports and resumes by path, so do not use its output
journal for this evidence-preserving split run.

Tests:

```powershell
python -m unittest discover -s thesis_assets/scripts -p test_three_scanner_corpus.py -v
```
