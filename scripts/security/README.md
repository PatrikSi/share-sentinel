# Static and secret checks

CI and release validation run Bandit1.9.4 and checksum-verified Gitleaks8.30.1
against an immutable Git commit/tree. This complements dependency, image and
native authorization checks; a passing result is not exploitability clearance.

Use a separate Linux Python3.15 environment with Git and install
`requirements-linux-py315.lock` using `pip --require-hashes`. Obtain the fixed
Linux/amd64 Gitleaks release using the download/checksum steps in
`.github/workflows/ci.yml`. The helper additionally verifies the extracted binary
checksum before executing it. Then run from the repository root:

```sh
python -I scripts/check-source-security.py --revision "$(git rev-parse HEAD)" \
  --gitleaks /absolute/private/tools/gitleaks \
  --output /absolute/private/results/new-summary.json
```

The running helper must match the selected tree. Input uses raw Git blobs,
including files marked `export-ignore`/`export-subst`; archive attributes cannot
hide or rewrite scanned source. Admission validates all paths and sizes before
reading blobs, refuses tracked `.env` files, links and submodules, and bounds
file counts, bytes and deadlines. Untracked/ignored files and Git history are
outside this gate. Ignored/untracked deployment environments are not read;
literal `.env` paths are rejected before reading blobs. Other tracked env-like
files are admitted source and require normal repository hygiene.

Bandit covers API/worker application code, the collector and scripts; collector
tests are excluded from static analysis. Gitleaks covers every admitted tracked
file. Tool configuration is explicit, inline ignore comments are disabled and
inherited application/scanner configuration is discarded. Scanner errors,
missing/invalid reports and status/report disagreement fail validation. Raw code,
matches, secrets and diagnostics are private temporary data and are not uploaded.
Only bounded rule/version/path/line/source-hash counts and unreviewed metadata
can appear in the exclusive0600 summary, retained by CI for seven days.

Every MEDIUM/HIGH static finding and secret match requires an independently
reviewed disposition in `reviewed-findings.json`, bound to the exact scanner
version, file SHA256, rule and line with a reason and expiry. An edit or expiry
requires fresh review. LOW findings remain visible as informational counts.
Do not add broad path/rule suppressions or classify synthetic fixtures without
reading their actual callers and source. New findings fail before image jobs;
updating the registry is a reviewed source change.

The seven-package static environment is development/CI only, separate from
application requirements and runtime images. Installed distribution licenses
were inspected: Bandit and Stevedore use Apache-2.0; Markdown-it-py, Mdurl,
PyYAML and Rich use MIT; Pygments uses BSD-2-Clause. Retain installed LICENSE,
AUTHORS and notices when redistributing tools. Markdown-it-py retains the
Vitaly Puzrin/Alex Kocharin upstream notice; Mdurl additionally retains Joyent
and Node contributor notices. Gitleaks8.30.1 uses MIT, copyright2019
Zachary Rice. Downloaded licenses remain beside the dedicated tools; no scanner
source/binary is vendored into this repository or shipped in product images.
Exact distribution/license hashes and validation scope are recorded in the
engineering evidence. This inventory is not blanket legal clearance.
