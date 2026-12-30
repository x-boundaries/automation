# Current CI/CD status

## Workflows

Every workflow in `.github/workflows/`. "Paths" means the pull request trigger
runs only when a listed path changes. Main only requires the `personal-data`,
`plain-text` and `scan-pr-commits` checks.

| Workflow | Runs on | What it checks |
|---|---|---|
| `ap-approvals-tests.yml` | Pull request (paths), manual | AP approvals n8n Code-node contracts and export validation |
| `bill-reader-tests.yml` | Pull request (paths), manual | Bill reader n8n workflow walked offline, shared code check and export validation |
| `autocount-ap-poster-tests.yml` | Pull request (paths), manual | AP poster engine with a fake book (Linux); Windows bridge tests and task installer dry runs |
| `autocount-item-probe-tests.yml` | Pull request (paths), manual | AutoCount item probe engine with a fake test book (Linux); its bridge against stand-in DLLs (Windows) |
| `ci-area-files.yml` | Pull request | Every Hub and marketplace file is covered by a path pattern of the workflows that test it; names the file if not |
| `consignment-invoice-check-tests.yml` | Pull request (paths), manual | Consignment invoice check n8n Code-node contracts and export validation |
| `courier-statement-downloader-tests.yml` | Pull request (paths), manual | Courier statement downloader on Windows: unit, synthetic browser and set-up script tests, sign-in alert contract |
| `dependency-auto-merge.yml` | Pull request | Toolkit template: turns on auto-merge for Dependabot patch and minor updates when the binding allows it |
| `energygrid-bill-downloader-tests.yml` | Pull request (paths), manual | EnergyGrid bill downloader on Windows, five legs |
| `marketplace-match-tests.yml` | Pull request (paths), manual | Every marketplace test (`tests/test_marketplace_*.py`), made-up data |
| `member-create-uat-tests.yml` | Pull request (paths), manual | Member creation UAT: Ubuntu focused tests |
| `member-gateway-tests.yml` | Pull request and main push (paths), weekly, manual | Member gateway, DirectLocal and member-sync tests on Ubuntu |
| `n8n-export-guards.yml` | Pull request (paths), manual | Repo-wide n8n export guards and the live-import helper's offline dry run |
| `personal-data-guard.yml` | Pull request, main push | Toolkit template: email addresses, phone numbers and WhatsApp links in what a change adds |
| `personal-data-push.yml` | Push to other branches and tags | Toolkit template: the same scan for pushes outside main |
| `personal-data-sweep.yml` | Manual | Toolkit template: a report-only scan of everything already here |
| `pii-guard.yml` | Pull request | This repository's personal-data guard over every commit of the pull request |
| `plain-text.yml` | Pull request, main push | Toolkit template: references outside readers cannot follow in user-facing docs |
| `simba-invoice-intake-tests.yml` | Pull request (paths), manual | SIMBA invoice intake n8n Code-node contracts and export validation |
| `stock-bills-tests.yml` | Pull request (paths), manual | Both stock bill n8n workflows walked offline, shared code check and export validation |
| `toolkit-programme-sweep-gate.yml` | Schedule, issues, comments, pull request, manual | Toolkit template: starts the programme sweep only when there is work |
| `toolkit-programme-sweep.yml` | Main push, schedule, manual | Toolkit template: the programme records refresh |
| `town-council-notice-intake-tests.yml` | Pull request (paths), manual | Town council notice intake n8n Code-node contracts and export validation |
| `windows-full-suite.yml` | Pull request (both member workflows' paths, any workflow file), main push (member-gateway paths), weekly, manual | The repository's whole offline suite on Windows in thirteen legs |
| `xb-kit-retagger-tests.yml` | Pull request (paths), manual | Kit re-tagger n8n Code-node contracts and export validation |
| `xb-website-checks-tests.yml` | Pull request (paths), manual | Website checks: both hourly n8n workflows walked offline, shared code check and export validation |
| `xt-trip-discount-codes-tests.yml` | Pull request (paths), manual | XT trip discount codes and XT till status email contracts, intake sheet script tests, export validation |

Job-time budgets are in `.github/ci-checkup.json`: 12 minutes per job (hosted
Windows runners vary up to about 2x from run to run), and a test job with no
matrix that reaches 10 minutes gets shards.

Last CI check-up: 22 Dec 2026, on the windows-full-suite change (CI speed-up:
one run of the Windows legs, a fifth full-offline leg; seven since 26 Dec). The path filters on both pull request triggers stay: none of their jobs
is a required check, so a pull request that skips them never waits on them. The
other test workflows still use tag-pinned actions and have no concurrency group;
they are left for their own change.

## Member gateway workflow

The member gateway G3 implementation adds a narrow offline GitHub Actions
workflow at `.github/workflows/member-gateway-tests.yml`.

- Pull requests and pushes are limited to the member-gateway pathset, the three
  new cursor/operator schemas, migration 0004, and exact supporting
  test/documentation files.
- The workflow checks out the exact pull-request head and asserts that SHA
  before running checks.
- Python, PowerShell/static, JSON/schema/migration, n8n-export, regression, and
  privacy checks use synthetic/offline data only.
- The workflow has read-only repository permission and contains no deployment,
  Docker, credential, live Google, live n8n, live AutoCount, live PostgreSQL, or
  customer-data step.
- Production activation is disabled in the committed example configuration.
- The hosted jobs are `gateway-tests`, `n8n-offline` and
  `existing-member-regression`, all on Ubuntu; no PostgreSQL service container is
  introduced. Its Windows jobs moved to `windows-full-suite.yml` (below).

## Windows full suite workflow

`.github/workflows/windows-full-suite.yml` runs the repository's whole offline
suite on Windows. Until 22 Dec 2026 both member workflows ran the same ten
Windows legs, so a pull request touching both member areas ran them twice (20
jobs, the Free plan's limit; legs waited up to 13.6 min) and the two workflows
reported the same ten check names. Now only this workflow runs them.

- Its pull request paths are the member-gateway and member-create-uat path
  lists together, plus its own file and guard, so it runs whenever either member
  workflow would, plus every workflow file, so its check-name guard (below) runs
  on a pull request that adds or edits any workflow. Main pushes use the
  member-gateway paths, as before; it also runs weekly (`cron: "17 14 * * 0"`,
  Sunday 22:17 SGT) and on manual dispatch.
- The Performance Hub's and the marketplace tool's files and tests are listed by
  pattern (`dashboards/hub/*`, `tests/test_hub_*.py`, `scripts/marketplace_*.py`,
  `tests/test_marketplace_*.py` and so on), here and in the member-create-uat and
  marketplace-match workflows, so a new one changes no workflow file. Give a new
  file such a name: `tests/test_ci_area_files.py`, which `ci-area-files.yml` runs
  on every pull request, fails and names each file no pattern covers, and any
  Hub or marketplace file listed one by one again.
- Every leg checks out full history on the asserted literal head, installs
  tzdata, runs the PowerShell parse check of the create-UAT scripts and runs with
  `PYTHONPATH=member_gateway/src`: the union of the two old setups. The
  `powershell-static` legs also run the DirectLocal ACL diagnostic.
- `powershell-worker-tooling` runs
  `tests.test_member_gateway_worker_deployment`, the largest single module, in
  parallel with `powershell-static` (CI speed-up). Since 23 Dec 2026 the two jobs
  also run eight modules that `full-offline-regression` used to run, only to keep
  every Windows leg about equally long: the expiry probe and the Drive mirror in
  `powershell-worker-tooling`, and six small PowerShell modules in
  `powershell-static`.
- `powershell-static`, `powershell-worker-tooling` and `bounded-import-security`
  each run as a two-leg `fail-fast: false` matrix (`leg: [1, 2]`, CI speed-up, owner
  18 Dec). Each leg runs
  `tests/_ci_annotated_unittest.py --member-gateway-shard <job> <leg>`, which
  loads the job's modules and keeps that leg's tests:
  `MEMBER_GATEWAY_TARGETED_SHARDS` in `tests/_run_ci_full_suite.py` names leg 1
  (whole modules for `powershell-static`, the expiry probe, the Drive mirror and four
  mid-size worker-deployment tests for `powershell-worker-tooling`, the 20 slowest forms-importer
  tests for `bounded-import-security`) and leg 2 takes the rest, so a new test or class
  always runs. A stale selector, a test two legs select or an empty leg fails
  the leg. `tests/test_windows_full_suite_ci.py` proves the matrix equals the
  runner's legs and `tests/test_member_gateway_ci.py` that the legs run every
  test of the job's modules exactly once. Measured on hosted Windows before the split (Dec 2026): about 7-9.5 min,
  5.5-9 min and 6.5-13.5 min per job. Split by measured per-test times, the
  legs hold about 5.6/5.8, 6.4/6.3 and 5.4/5.7 min of test time (averages of the
  main runs of 23 Dec).
- `full-offline-regression` runs in parallel with the targeted jobs as a seven-leg
  `fail-fast: false` matrix (CI speed-up). Each leg runs
  `tests/_run_ci_full_suite.py --full-offline-leg <leg>`, which skips only the
  whole modules that the windows-latest `powershell-static`,
  `powershell-worker-tooling` and `bounded-import-security` jobs run on the same
  asserted exact head (same OS and Python), then keeps that leg's tests:
  `FULL_OFFLINE_SHARDS` names each leg's slow modules (about 15 s or more), and
  every other module goes to the leg `spread_leg` works out from its name
  (CRC-32), so a new module always runs, moves no other module and needs no edit.
  Modules run only by the ubuntu jobs stay in the Windows legs. A stale selector,
  a test two legs select, an empty leg or a targeted module that contributes no
  test fails the leg. Each leg ends with a `seconds per module` line, the input
  for the next rebalance (name a module that has become slow): each module's
  seconds include its own class and module setup and teardown, never the next
  module's, and add up to the leg's whole test run. The AP poster bridge module
  (each test starts Windows PowerShell 5.1; about 8 min in all) is split by test
  across legs 3 and 4.
  Measured: unsplit, about 23-32 min (Dec 2026). Until 26 Dec there were five
  legs and the last one took every module nobody had named: over twelve runs of 25
  Dec the five legs took a median 12.3, 9.5, 7.4, 8.4 and 22.2 min a job (the last
  one 17.4-30.0 min, against the 12 min budget), and the six legs of the other
  three jobs 6.1-8.1 min. By the average seconds of six of those runs each of the
  seven legs now holds about 8 min of test time, and a job adds about half a
  minute of set-up. The same test can take twice as long on a slow runner, so one
  run can still show a wider gap than the averages.
  `tests/test_windows_full_suite_ci.py` proves the matrix equals the runner's
  legs and, test by test against a plain discover, that the targeted jobs plus
  the seven legs run every accepted test exactly once.
- `tests/test_windows_full_suite_ci.py` pins the whole file, not job by job: a
  condition, env or defaults block, comment or quoted key anywhere fails it.
  Only the two path lists, each action's full commit SHA and version comment
  (one per action, so a Dependabot bump passes) and the matrix legs (from the
  runner) come from outside the pinned text. The path lists are checked against
  the two member workflows: a path added to either one and not here, a path of
  neither, a duplicate or a broad wildcard fails. It also fails if either member
  workflow runs a Windows leg again, or if any other file in
  `.github/workflows/` could report one of these legs' check names: a job id or
  `name:` that matches one (an expression counts as any text), or a job or name
  written in a way the check cannot read.
- Every action is pinned to a full commit SHA with its version in a comment. A
  concurrency group cancels a pull request's older run when a new commit is
  pushed; main pushes, the weekly run and manual runs are never cancelled.
- History: before 22 Dec 2026 the member-create-uat workflow ran the same ten
  legs. Its old four whole-module shards (`focused`, `mg-deployment`,
  `bounded-import`, `rest`) and the runner's `--shard` flag were removed on
  18 Dec; before that (8 runs, 17-18 Dec) `rest` took 1630-2277 s (27-38 min)
  against the 720 s job budget.

## Member gateway and member-create-uat pins

- `tests/test_member_gateway_ci.py` and `tests/test_member_create_uat_ci.py` pin
  their whole workflow files the same way (only the path lists and one SHA per
  action come from outside the pinned text) and reject a Windows leg added back.
  The member-create-uat workflow keeps its full path list: windows-full-suite
  reads it, so its notes on "the Windows job" mean those legs.
- `tests/_run_ci_full_suite.py` is in both member-gateway path filters, so a
  runner change triggers the Ubuntu jobs and the Windows legs. member-gateway
  also runs every job weekly on main (`cron: "17 14 * * 0"`) and on manual
  dispatch; `tests/test_member_gateway_ci.py` pins the path entries and the
  single cron.

- Shopify M1 (#155 G3) adds the four Shopify schemas, the Shopify example
  config, migration 0006 and `tests/test_member_gateway_shopify_ps.py` to the
  path filters. `gateway-tests` installs exactly `cryptography==46.0.7` (the
  protected-payload AEAD); it is that workflow's only install.
  The real-PostgreSQL migration tests remain local-only and skip in hosted CI.

- Personal-data guard (CI hygiene) adds `.github/workflows/pii-guard.yml`.
  It runs on every pull request with no path filter, checks out the literal
  head with full history and runs `scripts/pii_guard.py --range
  "${BASE_SHA}..${HEAD_SHA}"`, scanning each commit in the range (merge commits
  contribute only lines new to every parent), plus each commit's message (not
  author or committer identities), for likely email addresses and phone numbers outside
  `config/pii_guard_allowlist.json`. Diffs are forced to text; binary files are
  never skipped whole (printable text runs always, BOM text decoded, zips
  found by signature and expanded up to three levels, zips appended to a
  reviewed binary expanded, Office XML runs joined, PDF FlateDecode streams
  decompressed, legacy `.xls` numeric cells decoded, binary types checked
  against their signature, other archives and anything unrecognised fail
  closed; #270). It fails
  closed on a hit, a missing or empty range, an unknown commit or a parse error,
  and it redacts matched values in the log. Scope is email addresses and phone
  numbers only; merge-time commits on `main` and commit identities are not
  scanned. `tests/test_pii_guard.py` pins the trigger,
  checkout, exact run lines and allowlist, and rejects `continue-on-error`,
  `|| true`, `if:` conditions, path filters, a dropped or narrowed range and
  report-only or value-printing flags. Its seeded fuzz differential compares
  the scanner with `main`'s scanner from before #270 (`4a73583`, read from the
  full-history checkout, which the windows-full-suite legs also use) on 1,000
  generated inputs and fails if any input `main` flags or fails closed passes
  clean (#270). The tracked `.githooks/pre-commit` hook
  needs the one-time `git config core.hooksPath .githooks` per clone; see
  `docs/data_policy.md`.

- n8n export guards (#334 G2 L2) add `.github/workflows/n8n-export-guards.yml`.
  The repo-wide guards `tests/test_no_telegram_nodes.py` (#288 T2) and
  `tests/test_n8n3_always_output_data_guard.py` (#332 T4) also run in the
  windows-full-suite legs, but that workflow triggers on listed paths only. This job runs both on any pull request that changes
  `n8n-workflows/**`, on the literal head, with no secret or live system.
  `tests/test_n8n_export_guards_ci.py` pins the trigger and the run line and
  rejects masked exits and conditions, any permission beyond `contents: read`
  and any `secrets.` reference (#337 G2 L1).
- The same workflow's `live-import-dry-run` job (windows-latest, #316 G2 L7)
  runs `tests/test_import_n8n_workflows_live_dry_run.py`, the live-import
  helper's offline contract with a stubbed `docker` CLI (no Docker engine, n8n
  instance or credential), and fails if any of its tests is skipped. The full
  suites still leave that module out. It also triggers on
  `n8n-workflow-policy.json` and on the test file.
- The offline validator jobs in `simba-invoice-intake-tests.yml`,
  `xb-kit-retagger-tests.yml` and `member-gateway-tests.yml` (pull request and
  push) also trigger on `n8n-workflow-policy.json`, so a policy-only change
  runs the validator (#316 G2 L1). `tests/test_simba_invoice_intake_workflow.py`,
  `tests/test_xb_kit_retagger_workflow.py` and `tests/test_member_gateway_ci.py`
  pin those entries.

This status file records CI shape only; it is not a deployment approval or a
claim that a remote check has passed before the branch is published.
