# Current CI/CD status

## Workflows

Every workflow in `.github/workflows/`. "Paths" means the pull request trigger
runs only when a listed path changes. Main only requires the `personal-data`,
`plain-text` and `scan-pr-commits` checks.

| Workflow | Runs on | What it checks |
|---|---|---|
| `ap-approvals-tests.yml` | Pull request (paths), manual | AP approvals n8n Code-node contracts and export validation |
| `autocount-ap-poster-tests.yml` | Pull request (paths), manual | AP poster engine with a fake book (Linux); Windows bridge tests and task installer dry runs |
| `consignment-invoice-check-tests.yml` | Pull request (paths), manual | Consignment invoice check n8n Code-node contracts and export validation |
| `courier-statement-downloader-tests.yml` | Pull request (paths), manual | Courier statement downloader on Windows: unit, synthetic browser and set-up script tests, sign-in alert contract |
| `dependency-auto-merge.yml` | Pull request | Toolkit template: turns on auto-merge for Dependabot patch and minor updates when the binding allows it |
| `energygrid-bill-downloader-tests.yml` | Pull request (paths), manual | EnergyGrid bill downloader on Windows, five legs |
| `member-create-uat-tests.yml` | Pull request (paths), manual | Member creation UAT: Ubuntu focused tests and the Windows full suite in the member-gateway workflow's ten legs |
| `member-gateway-tests.yml` | Pull request and main push (paths), weekly, manual | Member gateway, DirectLocal and member-sync tests, plus the repository offline suite in four legs |
| `n8n-export-guards.yml` | Pull request (paths), manual | Repo-wide n8n export guards and the live-import helper's offline dry run |
| `personal-data-guard.yml` | Pull request, main push | Toolkit template: email addresses, phone numbers and WhatsApp links in what a change adds |
| `personal-data-push.yml` | Push to other branches and tags | Toolkit template: the same scan for pushes outside main |
| `personal-data-sweep.yml` | Manual | Toolkit template: a report-only scan of everything already here |
| `pii-guard.yml` | Pull request | This repository's personal-data guard over every commit of the pull request |
| `plain-text.yml` | Pull request, main push | Toolkit template: references outside readers cannot follow in user-facing docs |
| `simba-invoice-intake-tests.yml` | Pull request (paths), manual | SIMBA invoice intake n8n Code-node contracts and export validation |
| `toolkit-programme-sweep-gate.yml` | Schedule, issues, comments, pull request, manual | Toolkit template: starts the programme sweep only when there is work |
| `toolkit-programme-sweep.yml` | Main push, schedule, manual | Toolkit template: the programme records refresh |
| `town-council-notice-intake-tests.yml` | Pull request (paths), manual | Town council notice intake n8n Code-node contracts and export validation |
| `xb-kit-retagger-tests.yml` | Pull request (paths), manual | Kit re-tagger n8n Code-node contracts and export validation |
| `xt-trip-discount-codes-tests.yml` | Pull request (paths), manual | XT trip discount codes and XT till status email contracts, intake sheet script tests, export validation |

Job-time budgets are in `.github/ci-checkup.json`: 12 minutes per job (hosted
Windows runners vary up to about 2x from run to run), and a test job with no
matrix that reaches 10 minutes gets shards.

Last CI check-up: 18 Dec 2026, on the member-gateway and member-create-uat
changes. The path filters on both pull request triggers stay: none of their jobs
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
- The hosted jobs are `gateway-tests`, `powershell-static`,
  `powershell-worker-tooling`, `bounded-import-security`, `n8n-offline`,
  `existing-member-regression`, and `full-offline-regression`; no PostgreSQL
  service container is introduced. `powershell-worker-tooling` runs only
  `tests.test_member_gateway_worker_deployment`, the largest single module, in
  parallel with `powershell-static` (CI speed-up).
- `powershell-static`, `powershell-worker-tooling` and `bounded-import-security`
  each run as a two-leg `fail-fast: false` matrix (`leg: [1, 2]`, CI speed-up, owner
  18 Dec). Each leg runs
  `tests/_ci_annotated_unittest.py --member-gateway-shard <job> <leg>`, which
  loads the job's modules and keeps that leg's tests:
  `MEMBER_GATEWAY_TARGETED_SHARDS` in `tests/_run_ci_full_suite.py` names leg 1
  (whole modules for `powershell-static`, the slowest worker-deployment test and
  five mid-size ones for `powershell-worker-tooling`, the 20 slowest forms-importer
  tests for `bounded-import-security`) and leg 2 takes the rest, so a new test or class
  always runs. A stale selector, a test two legs select or an empty leg fails
  the leg. `tests/test_member_gateway_ci.py` proves the matrix equals the
  runner's legs and that the legs run every test of the job's modules exactly
  once. Measured on hosted Windows before the split (Dec 2026): about 7-9.5 min,
  5.5-9 min and 6.5-13.5 min per job. Split by measured per-test times, the
  legs hold about 4.4/4.4, 4/4 (re-split after three main runs showed
  5-6.5 min against 2-4.5 min) and 5.7/5.7 min of test time.
- `full-offline-regression` runs in parallel with the targeted jobs as a four-leg
  `fail-fast: false` matrix (`leg: [1, 2, 3, 4]`, CI speed-up). Each leg runs
  `tests/_run_ci_full_suite.py --full-offline-leg <leg>`, which skips only the
  whole modules that the windows-latest `powershell-static`,
  `powershell-worker-tooling` and `bounded-import-security` jobs run on the same
  asserted exact head (same OS and Python), then keeps that leg's tests:
  `FULL_OFFLINE_SHARDS` names legs 1 to 3 and leg 4 (`rest`) takes every other
  test, so a new module always runs. Modules run only by the ubuntu jobs stay in
  the Windows legs. A stale selector, a test two legs select, an empty leg or a
  targeted module that contributes no test fails the leg. Each leg ends with a
  `seconds per module` line, the input for the next rebalance. Unsplit it took
  about 23-32 min on hosted Windows (Dec 2026); the legs are split by those
  per-module seconds to about 7.5 min of test time each. The AP poster bridge
  module (each test starts Windows PowerShell 5.1; 5-9 min in all) is split by
  test across legs 1 and 2.
  `tests/test_member_gateway_ci.py` proves the skip list equals those jobs'
  module lists, the matrix equals the runner's legs, and the targeted jobs plus
  the four legs run every accepted test exactly once.
- `tests/test_member_gateway_ci.py` pins the whole workflow file, not job by
  job: a condition, env or defaults block, comment or quoted key anywhere fails
  it. Only the trigger path list (the same under pull request and push), each
  action's full commit SHA and version comment (one per action, so a Dependabot
  bump passes) and the matrix legs (from the runner) come from outside the
  pinned text.
- Every action in the workflow is pinned to a full commit SHA with its version
  in a comment. A concurrency group cancels a pull request's older run when a
  new commit is pushed; main pushes, the weekly run and manual runs are never
  cancelled.
- `tests/_run_ci_full_suite.py` is in both member-gateway path filters, so a
  runner change triggers the workflow (CI speed-up). The workflow also runs every job
  weekly on main (`cron: "17 14 * * 0"`, Sunday 22:17 SGT) and on manual
  dispatch, so modules outside the path filters still get a full run.
  `tests/test_member_gateway_ci.py` pins the path entries and the single cron.
- The member-create-uat workflow runs the Windows full suite as the same ten
  legs (CI speed-up): `powershell-static`, `powershell-worker-tooling` and
  `bounded-import-security` (two legs each, through
  `tests/_ci_annotated_unittest.py --member-gateway-shard <job> <leg>`) and
  `full-offline-regression` (four legs, through
  `tests/_run_ci_full_suite.py --full-offline-leg <leg>`), every leg on the same
  asserted exact head with the PowerShell parse check. Its old four whole-module
  shards (`windows-full-suite`: `focused`, `mg-deployment`, `bounded-import`,
  `rest`) and the runner's `--shard` flag are gone. Before (8 runs, 17-18 Dec):
  `rest` took 1630-2277 s (27-38 min), `bounded-import` 432-831 s,
  `mg-deployment` 329-634 s, `focused` 249-414 s, against the 720 s job budget.
  After (first run, 18 Dec): legs 234-573 s, slowest `full-offline-regression`
  leg 4; `ubuntu-focused` 293 s.
  The workflow has read-only top-level permissions, full-SHA action pins and the
  member-gateway concurrency group. `tests/test_member_create_uat_ci.py` pins
  the whole file the same way (only the path list, one SHA per action and the
  runner's legs come from outside the pinned text), fails if the runner gains a
  targeted job this workflow does not run, and proves test by test against a
  plain discover that the ten legs run every accepted test exactly once.

- Shopify M1 (#155 G3) adds the four Shopify schemas, the Shopify example
  config, migration 0006 and `tests/test_member_gateway_shopify_ps.py` to the
  path filters. `gateway-tests` installs exactly `cryptography==46.0.7` (the
  protected-payload AEAD); it is the only permitted install besides tzdata.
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
  full-history checkout; the shallow full-suite shards skip it) on 1,000
  generated inputs and fails if any input `main` flags or fails closed passes
  clean (#270). The tracked `.githooks/pre-commit` hook
  needs the one-time `git config core.hooksPath .githooks` per clone; see
  `docs/data_policy.md`.

- n8n export guards (#334 G2 L2) add `.github/workflows/n8n-export-guards.yml`.
  The repo-wide guards `tests/test_no_telegram_nodes.py` (#288 T2) and
  `tests/test_n8n3_always_output_data_guard.py` (#332 T4) also run in the
  member-create-uat-tests Windows legs, but that workflow triggers on listed
  paths only. This job runs both on any pull request that changes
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
