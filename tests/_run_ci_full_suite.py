"""CI helper: run the repository unittest suite, excluding modules that require a
runtime environment a stock CI runner does not provide.

Underscore-prefixed so unittest discovery (pattern ``test*.py``) never collects it.

Only ``test_import_n8n_workflows_live_dry_run`` is excluded: those tests run the real
n8n live-import helper end to end against a stubbed ``docker`` CLI, need Windows
PowerShell and node, and take about half a minute. They run in their own
windows-latest job instead (``live-import-dry-run`` in
``.github/workflows/n8n-export-guards.yml``, #316 G2 L7), which triggers on the helper
and export paths and fails on a skipped test; no real Docker engine or n8n instance is
used there or here. Every other test, including all create-UAT tests and the
repository static guardrails, runs here.

The Windows legs live in one workflow, ``.github/workflows/windows-full-suite.yml``,
which runs when the member-gateway or the member-create-uat workflow would (#211 row 8),
so a pull request that touches both runs them once.

With ``--full-offline-leg N`` (used by that workflow's ``full-offline-regression``
matrix, which runs in parallel with the targeted jobs) the modules the targeted
windows-latest jobs of that workflow already run on the same asserted exact head are
skipped as whole modules, and the rest is split into the legs of ``FULL_OFFLINE_SHARDS``:
it names each leg's slow modules, and ``spread_leg`` gives every other module its leg by a
fixed rule on the module's name, so a new module always runs, in one leg, without an edit
here or in a workflow file. ``tests/test_windows_full_suite_ci.py`` pins that workflow to these legs
and proves, test by test against a plain discover, that the targeted jobs plus the
full-offline legs run every accepted test exactly once; ``tests/test_member_gateway_ci.py``
checks the leg selection itself. Without arguments the whole accepted set runs.

Each of those targeted jobs is itself a matrix of legs. ``MEMBER_GATEWAY_TARGETED_SHARDS``
names each job's legs and ``member_gateway_leg_tests`` picks one leg's tests; the job's
last leg (``rest``) takes every test no named leg selects. The legs run through
``tests/_ci_annotated_unittest.py --member-gateway-shard JOB LEG``, and
``tests/test_member_gateway_ci.py`` proves the legs run every test of the job's modules
exactly once.
"""

import json
import sys
import time
import unittest
import zlib
from collections import defaultdict
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
EXCLUDED_MODULES = {"test_import_n8n_workflows_live_dry_run"}
FULL_OFFLINE_LEG_FLAG = "--full-offline-leg"
# Module lists of the windows-latest targeted jobs in windows-full-suite.yml.
MEMBER_GATEWAY_TARGETED_JOBS = {
    "powershell-static": (
        "test_member_gateway_worker_static",
        "test_member_gateway_adapter_ps",
        "test_member_gateway_worker_cycle_ps",
        "test_member_gateway_shopify_ps",
        "test_directlocal_bridge_ps",
        "test_directlocal_realbridge_ps",
        "test_member_directlocal_realcore",
        "test_member_directlocal_poller",
        "test_directlocal_e7_testbook_ps",
        "test_directlocal_code_custody_ps",
        "test_member_sync_bridge_ps",
        "test_member_type_move_ps",
        "test_member_benefits_ps",
        "test_member_email_fill_ps",
        "test_member_removals_ps",
        "test_member_tags_ps",
        "test_xt_till_status_ps",
        "test_xt_till_moves_ps",
        # Not member-gateway tests: these start PowerShell too, and run here only to keep every
        # Windows leg about equally long (#211 row 17).
        "test_autocount_ap_poster_installer_ps",
        "test_autocount_item_probe_bridge_ps",
        "test_member_create_uat_runner_ps",
        "test_task_run_status_ps",
        "test_write_proof_installer_ps",
        "test_xb_pinned_clone_ps",
    ),
    "powershell-worker-tooling": (
        "test_member_gateway_worker_deployment",
        # Here only to keep every Windows leg about equally long (#211 row 17).
        "test_ac2_member_expiry_capability_probe",
        "test_mirror_main_to_drive",
    ),
    "bounded-import-security": (
        "test_member_gateway_bounded_import_security",
        "test_member_welcome_email_bounded_import_security",
    ),
}
MEMBER_GATEWAY_TARGETED_MODULES = frozenset(
    module for modules in MEMBER_GATEWAY_TARGETED_JOBS.values() for module in modules
)
# Matrix legs of those targeted jobs (#211, owner 18 Dec: about two legs each, near 5-7 min).
# Each job lists its named legs; a leg is a tuple of selectors (a module, ``module.Class`` or
# ``module.Class.test``) within the job's modules. The job's last leg is ``rest``: every test
# of the job's modules that no named leg selects, so a new test or class always runs.
# Split by measured hosted Windows times (docs/ci-cd/CURRENT_CICD_STATUS.md has the numbers).
_BOUNDED_FORMS = "test_member_gateway_bounded_import_security.MemberGatewayBoundedImportSecurityTests."
MEMBER_GATEWAY_TARGETED_SHARDS = {
    "powershell-static": (
        (
            "test_member_create_uat_runner_ps",
            "test_xb_pinned_clone_ps",
            "test_directlocal_bridge_ps",
            "test_member_directlocal_realcore",
            "test_directlocal_code_custody_ps",
            "test_member_sync_bridge_ps",
            "test_member_benefits_ps",
            "test_member_email_fill_ps",
            "test_member_removals_ps",
        ),
    ),
    # The expiry probe (about 4 min), the Drive mirror and four mid-size deployment tests; the
    # other leg (rest) holds the two slowest deployment tests (the identity matrix, about 3 min,
    # and NativeAstResultConsistencyTests, about 2.3 min) and everything else.
    "powershell-worker-tooling": (
        (
            "test_ac2_member_expiry_capability_probe",
            "test_mirror_main_to_drive",
            *(
                "test_member_gateway_worker_deployment.MemberGatewayWorkerDeploymentTests." + name
                for name in (
                    "test_g2_indirect_mutation_matrix",
                    "test_autocount_probe_binds_member_command_to_invoicing",
                    "test_g2_collection_and_method_matrix",
                    "test_g3_native_relationship_context_matrix_and_regressions",
                )
            ),
        ),
    ),
    # The 20 slowest forms-importer tests; rest is the other forms-importer tests plus the
    # whole welcome-email module (its class subclasses the forms class under its own module).
    "bounded-import-security": (
        tuple(
            _BOUNDED_FORMS + name
            for name in (
                "test_container_permission_model_and_cleanup_finality",
                "test_deleted_plan_receipt_empty_orphan_corrupt_and_extra_material_fail_closed",
                "test_testonly_dispatch_is_synthetic_and_fixture_modes_fail_closed",
                "test_cursor_v2_shape_and_cutover_binding_fail_closed",
                "test_cursor_identity_cutover_and_preimage_mismatch_block_before_dispatch",
                "test_partial_create_missing_evidence_fails_and_valid_partial_create_does_not_replay",
                "test_endpoint_and_credential_relationships_fail_closed",
                "test_reviewed_gateway_origin_is_canonical_manifest_authority",
                "test_interrupted_dispatch_persists_pending_marker_and_reconciles_without_replay",
                "test_ambiguous_dispatch_reconciles_to_exact_target_without_replay",
                "test_pre_dispatch_failure_can_retry_only_after_fresh_evidence",
                "test_absent_preimage_has_complete_metadata_receipt_and_no_replay",
                "test_completion_claims_are_typed_and_bound_to_immutable_plan",
                "test_completed_operation_is_noop_only_for_exact_target",
                "test_existing_target_capture_apply_and_completed_retry_are_no_replay",
                "test_partial_retry_rederives_changed_preparation_inputs_and_rejects_them",
                "test_completed_noop_retry_rederives_changed_preparation_inputs_and_rejects_them",
                "test_cursor_digest_and_state_version_references_block_before_dispatch",
                "test_ambiguous_dispatch_does_not_replay_when_target_is_still_preimage",
                "test_private_tokens_and_response_ids_never_reach_evidence_or_output",
            )
        ),
    ),
}
# Legs of the windows-full-suite workflow's full-offline-regression matrix (CI speed-up, owner
# 18 Dec): the suite left after the targeted modules. Each leg names its slow modules (about 15 s
# or more on hosted Windows); every other module goes to the leg ``spread_leg`` gives it. Until
# 26 Dec every module nobody had named went to the last leg, which grew to 17-30 min against the
# 12 min job budget (.github/ci-checkup.json). Split by the per-module seconds each leg's log
# ends with, averaged over six runs of 25 Dec: about 480-500 s a leg, its share of the small
# modules included. To rebalance, name a module that has become slow; the matrix in the workflow
# changes only when a leg is added or removed. The AP poster bridge module (each test starts
# Windows PowerShell 5.1; about 8 min in all) is split by test across legs 3 and 4.
_AP_BRIDGE = "test_autocount_ap_poster_bridge_ps.BridgeTests."
FULL_OFFLINE_SHARDS = (
    # Leg 1, about 500 s.
    (
        "test_member_sync",
        "test_member_tags",
        "test_pii_guard",
        "test_member_match_rule",
        "test_autocount_arap_aging",
        "test_member_birthday_fill",
        "test_write_proof_status",
    ),
    # Leg 2, about 500 s.
    (
        "test_consignment_invoice_check_workflow",
        "test_member_create_uat_approval",
        "test_marketplace_weekly",
        "test_marketplace_daily",
        "test_marketplace_sales",
        "test_member_directlocal",
        "test_xt_till_status",
    ),
    # Leg 3, about 500 s.
    (
        "test_xt_trip_discount_codes_workflow",
        "test_consignment_whole_runs",
        "test_member_benefits",
        "test_autocount_arap_tracking",
        "test_marketplace_shopee_files",
        "test_sales_weekly",
        *(
            _AP_BRIDGE + name
            for name in (
                "test_a_refused_login_answers_the_login_failure_code_at_bridge_login_before_any_claim",
                "test_an_autocount_refusal_carries_fixed_hint_names_never_its_message",
                "test_assembly_load_failure_names_the_call_and_assembly_only",
                "test_cancel_by_command_route",
                "test_cancel_by_document_route_checks_the_marker",
                "test_existing_claim_exits_3_without_save",
                "test_no_marker_column_stops_before_any_transfer",
                "test_post_maps_parameters_by_name_checks_lines_then_saves",
                "test_probe_reports_dependencies_that_will_not_load",
                "test_real_transfer_preview_runs_a_posts_steps_up_to_the_check_and_never_saves",
                "test_transfer_preview_shows_the_rows_and_the_check_without_a_claim",
                "test_transfer_that_changes_the_header_stops_before_save",
                "test_unknown_transfer_overload_is_never_called",
                "test_vendor_save_error_is_a_code_and_type_name_only",
            )
        ),
    ),
    # Leg 4, about 500 s.
    (
        "test_autocount_sales_extract",
        "test_simba_invoice_intake_workflow",
        "test_intake_year_folders",
        "test_ops_alert_email_workflow",
        "test_hub_brands",
        *(
            _AP_BRIDGE + name
            for name in (
                "test_a_transfer_mismatch_names_the_field_and_plan_line_or_the_row_counts",
                "test_an_empty_detail_cell_is_a_mismatch_not_an_unnamed_failure",
                "test_an_error_that_is_not_a_code_names_its_step_type_and_line",
                "test_cancel_refused_is_a_code",
                "test_gate_refusals",
                "test_marker_lost_in_the_master_row_stops_before_save",
                "test_probe_resolves_the_real_overloads_and_reports_them",
                "test_probe_without_a_master_table_is_not_supported",
                "test_probe_without_autocount_reports_missing_assembly",
                "test_real_mode_book_and_switch_refusals_before_stdin",
                "test_real_session_posts_through_redirects_and_a_missing_optional_assembly",
                "test_session_smoke_reaches_create_and_finds_the_post_calls_without_writing",
                "test_wrong_transferred_qty_stops_before_save",
            )
        ),
    ),
    # Leg 5, about 480 s.
    (
        "test_stock_bills_workflows",
        "test_xb_daily_health_workflow",
        "test_member_import_sitting",
        "test_autocount_consignment_month",
    ),
    # Leg 6, about 480 s.
    (
        "test_intake_whole_runs",
        "test_autocount_stock_balance_hourly",
        "test_member_email_fill",
        "test_town_council_notice_intake_workflow",
        "test_autocount_purchase_documents",
        "test_ap_bills_read_invoice_workflow",
    ),
    # Leg 7, about 500 s.
    (
        "test_ap_approvals_workflows",
        "test_member_match_everybody",
        "test_member_removals",
        "test_ap_approval_page",
        "test_xb_deliveries",
    ),
)


def _flatten(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from _flatten(test)
        else:
            yield test


def module_name(test):
    """Top-level module of a discovered test id (import failures stay under ``unittest``)."""
    return test.id().split(".", 1)[0]


def accepted_tests(discovered):
    """The accepted CI set: every discovered test outside the environment-gated module."""
    return [test for test in _flatten(discovered) if not any(module in test.id() for module in EXCLUDED_MODULES)]


def partition(tests, skip_modules):
    """Split tests into (kept, skipped) by exact top-level module name."""
    kept, skipped = [], []
    for test in tests:
        (skipped if module_name(test) in skip_modules else kept).append(test)
    return kept, skipped


def member_gateway_legs(job):
    """Leg numbers of one targeted job's matrix: its named legs, then ``rest``."""
    return tuple(range(1, len(MEMBER_GATEWAY_TARGETED_SHARDS[job]) + 2))


def full_offline_legs():
    """Leg numbers of the full-offline-regression matrix."""
    return tuple(range(1, len(FULL_OFFLINE_SHARDS) + 1))


def spread_leg(module):
    """The full-offline leg of a module no leg names: fixed by its name alone.

    CRC-32 gives the same number on every computer and Python, so adding or removing one module
    moves no other, and new modules spread over the legs instead of filling one.
    """
    return zlib.crc32(module.encode("utf-8")) % len(FULL_OFFLINE_SHARDS) + 1


def _selects(selector, test_id):
    return test_id == selector or test_id.startswith(selector + ".")


def member_gateway_leg_tests(tests, job, leg):
    """(selected tests, problems) for one leg of a targeted job's matrix (see ``leg_tests``)."""
    return leg_tests(tests, MEMBER_GATEWAY_TARGETED_SHARDS[job], leg, job)


def full_offline_leg_tests(tests, leg):
    """(selected tests, problems) for one full-offline-regression leg (see ``leg_tests``)."""
    return leg_tests(tests, FULL_OFFLINE_SHARDS, leg, "full-offline-regression", spread_leg)


def leg_tests(tests, named, leg, label, unnamed_leg=None):
    """(selected tests, problems) for one leg of a matrix whose named legs are ``named``.

    ``tests`` are the loaded tests (ids with or without the ``tests.`` prefix). A test
    goes to the one named leg that selects it, else to the leg ``unnamed_leg`` gives its
    module or, without that rule, to ``rest`` (one leg after the named ones), so the
    legs together run each test exactly once. A test that two named legs select, a
    selector that matches no test, or an empty leg is a problem: the caller fails closed.
    """
    rest = len(named) + 1
    selected, problems, used = [], [], set()
    for test in tests:
        test_id = test.id().removeprefix("tests.")
        owners = []
        for number, selectors in enumerate(named, 1):
            hits = [selector for selector in selectors if _selects(selector, test_id)]
            used.update(hits)
            if hits:
                owners.append(number)
        if len(owners) > 1:
            problems.append(f"{test_id} is selected by more than one leg: {owners}")
        if owners:
            owner = owners[0]
        else:
            owner = unnamed_leg(test_id.split(".", 1)[0]) if unnamed_leg else rest
        if owner == leg:
            selected.append(test)
    unmatched = sorted(selector for selectors in named for selector in selectors if selector not in used)
    if unmatched:
        problems.append(f"selector(s) matching no test: {unmatched}")
    if not selected:
        problems.append(f"leg {leg} of {label} selects no test")
    return selected, problems


class _ModuleTimedSuite(unittest.TestSuite):
    """A flat suite that also adds up each module's seconds, class and module fixtures included.

    The clock is read only where unittest moves from one module to the next, after the old
    module's ``tearDownClass`` and ``tearDownModule`` and before the new one's ``setUpModule``
    (and once more after the last module), so every fixture counts toward its own module
    (#211 row 11). The module seconds add up to the leg's whole test run: the numbers the legs
    are rebalanced from. The two overridden methods are unittest internals; a Python that
    renames them leaves the seconds empty, which tests/test_member_gateway_ci.py fails on.
    """

    def __init__(self, tests=()):
        super().__init__(tests)
        self.module_seconds = defaultdict(float)
        self._mark = None
        self._module = None

    def run(self, result, debug=False):
        self._mark = time.perf_counter()
        return super().run(result, debug)

    def _handleModuleFixture(self, test, result):
        super()._handleModuleFixture(test, result)
        self._module = module_name(test)

    def _handleModuleTearDown(self, result):
        super()._handleModuleTearDown(result)
        now = time.perf_counter()
        if self._module is not None:
            self.module_seconds[self._module] += now - self._mark
        self._mark = now


def run_full_offline_leg(argv):
    legs = full_offline_legs()
    if len(argv) != 2 or argv[1] not in {str(leg) for leg in legs}:
        print(f"CI suite: {FULL_OFFLINE_LEG_FLAG} takes exactly one of {list(legs)}; got {argv[1:]}")
        return 2
    leg = int(argv[1])
    loader = unittest.TestLoader()
    all_tests = list(_flatten(loader.discover(str(TESTS_DIR))))
    tests = accepted_tests(all_tests)
    print(f"CI suite: excluded {len(all_tests) - len(tests)} environment-gated test(s) from {sorted(EXCLUDED_MODULES)}")
    kept, skipped = partition(tests, MEMBER_GATEWAY_TARGETED_MODULES)
    # A targeted module that contributes no test (import failure or drifted list) fails
    # closed, after the leg has run so that log stays useful.
    missing = sorted(MEMBER_GATEWAY_TARGETED_MODULES - {module_name(test) for test in skipped})
    if missing:
        print(f"CI suite: targeted module(s) contributed no test and will fail this run: {missing}")
        for error in loader.errors:
            print(error)
    print(
        f"CI suite: skipped {len(skipped)} test(s) in {len(MEMBER_GATEWAY_TARGETED_MODULES) - len(missing)} module(s) "
        f"already run by this workflow's targeted Windows jobs on this exact head"
    )
    selected, problems = full_offline_leg_tests(kept, leg)
    print(
        f"CI suite: full-offline-regression leg {leg} of {legs[-1]} runs "
        f"{len(selected)} of {len(kept)} test(s) in {len({module_name(test) for test in selected})} module(s); "
        f"the other legs run the rest on this exact head",
        flush=True,
    )
    suite = _ModuleTimedSuite(selected)
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    # Per-module seconds, so the legs can be rebalanced from this log (CI status doc).
    seconds = sorted(suite.module_seconds.items(), key=lambda item: -item[1])
    print("CI suite: seconds per module, slowest first: " + json.dumps({name: round(value, 1) for name, value in seconds}))
    if missing or problems:
        print(f"CI suite: failing closed; full-offline-regression leg {leg}: {problems + missing}")
        return 2
    return 0 if result.wasSuccessful() else 1


def main(argv):
    if argv[:1] == [FULL_OFFLINE_LEG_FLAG]:
        return run_full_offline_leg(argv)
    if argv:
        print(f"CI suite: unknown argument(s) {argv}")
        return 2
    loader = unittest.TestLoader()
    all_tests = list(_flatten(loader.discover(str(TESTS_DIR))))
    tests = accepted_tests(all_tests)
    print(f"CI suite: excluded {len(all_tests) - len(tests)} environment-gated test(s) from {sorted(EXCLUDED_MODULES)}")
    result = unittest.TextTestRunner(verbosity=1).run(unittest.TestSuite(tests))
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
