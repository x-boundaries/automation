from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from energygrid_bill_downloader import cli
from energygrid_bill_downloader import portal as portal_module
from energygrid_bill_downloader.cli import build_parser, main
from energygrid_bill_downloader.config import RuntimeConfig
from energygrid_bill_downloader.errors import (
    ACTION_REQUIRED,
    DOWNLOAD_FAILED,
    LOGIN_FAILED,
    NO_NEW_BILLS,
    PORTAL_LAYOUT_CHANGED,
    AppError,
    ConfigError,
    DependencyError,
    DownloadError,
    LayoutChangedError,
    LoginError,
)
from energygrid_bill_downloader.publication import FileInfo
from energygrid_bill_downloader.state import StateStore, migrate_state_database


def _dual_cli_fixture(root: Path, *, initialize_v2: bool = True) -> tuple[Path, Path, Path]:
    example = Path(__file__).parents[1] / "config" / "energygrid.dual_stream.example.json"
    raw = json.loads(example.read_text(encoding="utf-8"))
    archive = root / "archive"
    archive.mkdir()
    state_path = root / "state" / "bills.sqlite3"
    temp_root = root / "temp"
    log_root = root / "logs"
    raw.update(
        archive_root=str(archive),
        state_path=str(state_path),
        temp_root=str(temp_root),
        log_root=str(log_root),
    )
    # The committed example is v3 (#226 G3); historical v2 CLI coverage keeps
    # the earlier closed v2 shape derived from it.
    raw.update(schema="energygrid.runtime.v2", drive={"mode": "unbound", "root": None, "binding_id": None})
    config_path = root / "config.json"
    config_path.write_text(json.dumps(raw), encoding="utf-8")
    if initialize_v2:
        migrate_state_database(state_path, apply=True)
    return config_path, state_path, root


def _v3_cli_fixture(root: Path) -> tuple[Path, Path]:
    from fixtures.synthetic_dual_stream import create_v3_database

    example = Path(__file__).parents[1] / "config" / "energygrid.dual_stream.example.json"
    raw = json.loads(example.read_text(encoding="utf-8"))
    (root / "archive").mkdir()
    state_path = root / "state" / "bills.sqlite3"
    raw.update(archive_root=str(root / "archive"), state_path=str(state_path),
               temp_root=str(root / "temp"), log_root=str(root / "logs"))
    config_path = root / "config.json"
    config_path.write_text(json.dumps(raw), encoding="utf-8")
    create_v3_database(state_path, bound=())
    return config_path, state_path


class CoreCommandCliTests(unittest.TestCase):
    """#226 G3 public CLI boundary for the deterministic core commands."""

    def invoke(self, argv: list[str]) -> tuple[int, str]:
        stdout = io.StringIO()
        with mock.patch.dict(os.environ, {"ENERGYGRID_RUN_ID": "00000000-0000-4000-8000-000000000123"}), \
                contextlib.redirect_stdout(stdout):
            code = main(argv)
        return code, stdout.getvalue()

    def test_plan_and_status_emit_one_strict_json_line_of_fixed_words(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            config_path, _state = _v3_cli_fixture(Path(temporary))
            code, out = self.invoke(["plan", "--config", str(config_path)])
            self.assertEqual(0, code)
            self.assertEqual(1, len(out.strip().splitlines()))
            plan = json.loads(out)
            self.assertEqual("energygrid.core.plan.v3", plan["schema"])
            self.assertEqual({"action": "ACQUIRE_LATEST", "stream": None, "argv": "egcore.cmd acquire"}, plan["next"])
            self.assertNotIn(temporary.replace("\\", "\\\\"), out)
            code, out = self.invoke(["status", "--config", str(config_path)])
            self.assertEqual((0, "INCOMPLETE"), (code, json.loads(out)["business_outcome"]))

    def test_unbound_streams_acquire_records_holds_and_status_is_terminal_hold(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            config_path, _state = _v3_cli_fixture(Path(temporary))
            code, out = self.invoke(["acquire", "--config", str(config_path)])
            self.assertEqual(0, code, out)
            code, out = self.invoke(["status", "--config", str(config_path)])
            status = json.loads(out)
            self.assertEqual((True, "HOLD", False), (status["terminal"], status["business_outcome"], status["uncertainty_outstanding"]))

    def test_caller_cannot_supply_ids_paths_or_extra_arguments(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            config_path, _state = _v3_cli_fixture(Path(temporary))
            for argv in (
                ["deliver", "--config", str(config_path)],
                ["deliver", "--config", str(config_path), "--stream", "OTHER"],
                ["drive-upload", "--config", str(config_path), "--stream", "EB_BILL", "--file-id", "x"],
                ["plan", "--config", str(config_path), "--stream", "EB_BILL"],
                ["submit-drive-result", "--config", str(config_path)],
            ):
                with self.subTest(argv=argv[0]):
                    self.assertEqual(64, self.invoke(argv)[0])

    def test_unplanned_stream_command_is_refused_without_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            config_path, state_path = _v3_cli_fixture(Path(temporary))
            before = state_path.read_bytes()
            code, out = self.invoke(["drive-upload", "--config", str(config_path), "--stream", "EB_BILL"])
            self.assertEqual(64, code)
            self.assertEqual(("REFUSED", "EG_CORE_ACTION_NOT_PLANNED", False),
                             (json.loads(out)["outcome"], json.loads(out)["support_ref"], json.loads(out)["mutated"]))
            self.assertEqual(before, state_path.read_bytes())

    def test_v2_config_is_refused_by_core_commands(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            config_path, _state, _ = _dual_cli_fixture(Path(temporary))
            code, out = self.invoke(["plan", "--config", str(config_path)])
            self.assertEqual((64, "EG_CORE_CONFIG_INVALID"), (code, json.loads(out)["support_ref"]))

    def test_fallback_and_refusal_documents_carry_run_stop(self) -> None:
        """#226 G2 fairness reclosure R15: every CLI fallback is one RUN_STOP result document."""
        from energygrid_bill_downloader.errors import DependencyError, SourceTransportError, StateError

        keys = {"schema", "command", "stream", "outcome", "support_ref", "mutated", "disposition"}
        with tempfile.TemporaryDirectory() as temporary:
            config_path, _state = _v3_cli_fixture(Path(temporary))
            (Path(temporary) / "v2").mkdir()
            v2_config, _v2_state, _ = _dual_cli_fixture(Path(temporary) / "v2")
            code, out = self.invoke(["plan", "--config", str(v2_config)])
            refused = json.loads(out)
            self.assertEqual(keys, set(refused))
            self.assertEqual((64, "REFUSED", "EG_CORE_CONFIG_INVALID", False, "RUN_STOP"),
                             (code, refused["outcome"], refused["support_ref"], refused["mutated"], refused["disposition"]))
            code, out = self.invoke(["drive-upload", "--config", str(config_path), "--stream", "EB_BILL"])
            self.assertEqual((64, "EG_CORE_ACTION_NOT_PLANNED", "RUN_STOP"),
                             (code, json.loads(out)["support_ref"], json.loads(out)["disposition"]))
            for error, expected_code in ((StateError("forced"), 20), (SourceTransportError("EG_SYNTHETIC_DOWN"), 10),
                                         (DependencyError("forced"), 20)):
                with self.subTest(error=type(error).__name__), \
                        mock.patch("energygrid_bill_downloader.orchestration.run_command", side_effect=error):
                    code, out = self.invoke(["deliver", "--config", str(config_path), "--stream", "TENANT_BILL"])
                    self.assertEqual(1, len(out.strip().splitlines()))
                    failed = json.loads(out)
                    self.assertEqual(keys, set(failed))
                    self.assertEqual((expected_code, "FAILED", None, "RUN_STOP", "TENANT_BILL"),
                                     (code, failed["outcome"], failed["mutated"], failed["disposition"], failed["stream"]))

    def test_plan_and_status_keep_their_schemas_and_gain_only_stopped_for_run(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            config_path, _state = _v3_cli_fixture(Path(temporary))
            self.assertEqual(0, self.invoke(["acquire", "--config", str(config_path)])[0])
            for command, stream_keys in (
                ("plan", {"action", "archive", "drive", "email", "support_ref", "stopped_for_run"}),
                ("status", {"latest_present", "action", "archive", "drive", "drive_verification_method", "drive_attempts",
                            "email", "legacy_local_stage", "support_ref", "outcome", "fully_handled", "stopped_for_run"}),
            ):
                with self.subTest(command=command):
                    code, out = self.invoke([command, "--config", str(config_path)])
                    document = json.loads(out)
                    self.assertEqual(0, code)
                    self.assertNotIn("disposition", document)
                    for item in document["streams"].values():
                        self.assertEqual(stream_keys, set(item))
                        self.assertIs(False, item["stopped_for_run"])

    def test_drive_bind_without_apply_is_a_plan_with_no_network(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            config_path, state_path = _v3_cli_fixture(Path(temporary))
            before = state_path.read_bytes()
            code, out = self.invoke(["drive-bind", "--config", str(config_path)])
            self.assertEqual(0, code)
            self.assertEqual({"EB_BILL": "UNBOUND", "TENANT_BILL": "UNBOUND"}, json.loads(out)["streams"])
            self.assertEqual(before, state_path.read_bytes())


def _cli_tree_snapshot(root: Path) -> dict[str, tuple[bool, int, bytes | None]]:
    if not root.exists():
        return {}
    paths = [root, *sorted(root.rglob("*"))]
    return {
        path.relative_to(root).as_posix() or ".": (
            path.is_dir(), path.stat().st_mtime_ns, None if path.is_dir() else path.read_bytes()
        )
        for path in paths
    }


class CliTests(unittest.TestCase):
    def test_run_id_is_shared_only_as_a_lowercase_uuid(self) -> None:
        with mock.patch.dict(os.environ, {"ENERGYGRID_RUN_ID": "00000000-0000-0000-0000-000000000123"}):
            self.assertEqual("00000000-0000-0000-0000-000000000123", cli.resolve_run_id())
        for value in ("", "00000000-0000-0000-0000-00000000012A", "not-a-uuid"):
            with self.subTest(value=value), mock.patch.dict(os.environ, {"ENERGYGRID_RUN_ID": value}):
                with self.assertRaises(ConfigError):
                    cli.resolve_run_id()
        with mock.patch.dict(os.environ, {"ENERGYGRID_RUN_ID": ""}):
            del os.environ["ENERGYGRID_RUN_ID"]
            generated = cli.resolve_run_id()
        self.assertRegex(generated, r"\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")

    def test_retired_dual_stream_list_is_a_read_only_refusal(self) -> None:
        """#226 G3: the combined archive + filesystem Drive + email run is retired."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config_path, _state_path, _ = _dual_cli_fixture(root)
            before = _cli_tree_snapshot(root)
            stdout = io.StringIO()
            with mock.patch.dict(os.environ, {"ENERGYGRID_RUN_ID": "00000000-0000-0000-0000-000000000123"}), \
                    contextlib.redirect_stdout(stdout):
                exit_code = main(["list", "--config", str(config_path)])
            self.assertEqual(64, exit_code)
            self.assertEqual(
                {"error_class": "DUAL_RUN_RETIRED", "status": "ACTION_REQUIRED", "support_ref": "EG_DUAL_RUN_RETIRED_USE_CORE"},
                json.loads(stdout.getvalue()),
            )
            self.assertEqual(before, _cli_tree_snapshot(root))

    def test_migration_plan_is_read_only_and_non_object_config_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config_path, state_path, _ = _dual_cli_fixture(root, initialize_v2=False)
            with StateStore(state_path):
                pass
            mapping_path = root / "mapping.json"
            mapping_path.write_text(
                json.dumps({"schema": "energygrid.state_migration_mapping.v2", "entries": []}),
                encoding="utf-8",
            )
            before = _cli_tree_snapshot(root)
            stdout = io.StringIO()
            with mock.patch.dict(os.environ, {"ENERGYGRID_RUN_ID": "00000000-0000-0000-0000-000000000123"}), \
                    contextlib.redirect_stdout(stdout):
                exit_code = main([
                    "migrate-state", "--config", str(config_path), "--mapping", str(mapping_path),
                ])
            self.assertEqual(0, exit_code)
            self.assertEqual({"legacy_rows": 0, "status": "PLAN_READY"}, json.loads(stdout.getvalue()))
            self.assertEqual(before, _cli_tree_snapshot(root))
            self.assertFalse(list(root.glob("*.bak")))
            malformed_config = root / "array-config.json"
            malformed_config.write_text("[]", encoding="utf-8")
            rejected = io.StringIO()
            with contextlib.redirect_stdout(rejected):
                self.assertEqual(
                    64,
                    main([
                        "migrate-state", "--config", str(malformed_config), "--mapping", str(mapping_path),
                    ]),
                )
            self.assertEqual("CONFIG_OR_DEPENDENCY", json.loads(rejected.getvalue())["error_class"])

    def test_legacy_run_is_refused_before_runtime_side_effects(self) -> None:
        examples = Path(__file__).parents[1] / "config"
        effects = (
            "SafeLogger",
            "_ReadOnlyLogger",
            "StateStore",
            "StateV2Store",
            "RunLock",
            "cleanup_stale_owned_temp",
            "PlaywrightPortal",
            "DirectHttpSource",
            "run_direct_http",
            "reconcile_inventory",
            "reconcile_listed_inventory",
            "reconcile_dual_stream",
            "notify_failure",
            "send_alert",
            "migrate_state_database",
        )
        archived_bytes = b"%PDF-1.4\nhistorical invoice\n%%EOF\n"

        for source, example_name in (
            ("browser", "energygrid.example.json"),
            ("direct_http", "energygrid.direct_http.example.json"),
        ):
            with self.subTest(source=source), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                raw = json.loads((examples / example_name).read_text(encoding="utf-8"))
                archive_root = root / "archive"
                archive_root.mkdir()
                (archive_root / "historical.pdf").write_bytes(archived_bytes)
                state_path = root / "state" / "state.sqlite3"
                raw.update(
                    archive_root=str(archive_root),
                    state_path=str(state_path),
                    temp_root=str(root / "temp"),
                    log_root=str(root / "logs"),
                )
                config_path = root / "config.json"
                config_path.write_text(json.dumps(raw), encoding="utf-8")
                with StateStore(state_path) as state:
                    state.record_archived(
                        "historical.pdf",
                        "historical.pdf",
                        FileInfo(len(archived_bytes), "a" * 64),
                        now="2026-10-03T00:00:00+00:00",
                    )

                before = _cli_tree_snapshot(root)
                with contextlib.ExitStack() as stack:
                    boundaries = {
                        name: stack.enter_context(mock.patch.object(cli, name))
                        for name in effects
                    }
                    for _attempt in range(2):
                        stdout = io.StringIO()
                        with contextlib.redirect_stdout(stdout):
                            exit_code = main(["run", "--config", str(config_path)])
                        self.assertEqual(64, exit_code)
                        self.assertEqual(
                            {
                                "error_class": "LEGACY_RUN_DISABLED",
                                "status": "ACTION_REQUIRED",
                                "support_ref": "EG_LEGACY_RUN_DISABLED",
                            },
                            json.loads(stdout.getvalue()),
                        )
                    for boundary in boundaries.values():
                        boundary.assert_not_called()
                self.assertEqual(before, _cli_tree_snapshot(root))

    def test_legacy_run_invalid_configuration_keeps_its_bounded_failure(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config_path = root / "invalid.json"
            config_path.write_text("{}", encoding="utf-8")
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(["run", "--config", str(config_path)])
            self.assertEqual(64, exit_code)
            self.assertEqual(
                {"status": ACTION_REQUIRED, "error_class": "CONFIG_OR_DEPENDENCY"},
                json.loads(stdout.getvalue()),
            )

    def test_only_locked_commands_and_overrides_are_exposed(self) -> None:
        args = build_parser().parse_args(
            [
                "list",
                "--config",
                "C:/private/energygrid.json",
                "--headed",
                "--timeout-seconds",
                "7",
            ]
        )
        self.assertEqual(args.command, "list")
        self.assertTrue(args.headed)
        self.assertEqual(args.timeout_seconds, 7)
    def test_root_readme_keeps_existing_surface_and_adds_isolated_link(self) -> None:
        readme = (Path(__file__).parents[2] / "README.md").read_text(encoding="utf-8")
        self.assertIn("## Current Automation Surfaces", readme)
        self.assertIn("[energygrid-bill-downloader/](energygrid-bill-downloader/README.md)", readme)
        self.assertIn("does not change the AutoCount integration surfaces", readme)
        self.assertIn("This repository contains AutoCount 2 automation work:", readme)
        self.assertIn("It also contains the isolated Energy@Grid bill downloader", readme)
        self.assertNotIn("AutoCount 2 automation work only:", readme)
        gitignore = (Path(__file__).parents[2] / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("\n/_MandarinGallery/\n", gitignore)
        self.assertNotIn("*.pdf", gitignore)




    def test_energygrid_workflow_proves_committed_delta_and_disposable_browser_cache(self) -> None:
        workflow = (Path(__file__).parents[2] / ".github" / "workflows" / "energygrid-bill-downloader-tests.yml").read_text(
            encoding="utf-8"
        )
        lines = workflow.splitlines()

        def indentation(line: str) -> int:
            return len(line) - len(line.lstrip(" "))

        def block_for(source: list[str], marker: str, line_indent: int) -> list[str]:
            start = next(
                index for index, line in enumerate(source)
                if indentation(line) == line_indent and line.strip() == marker
            )
            end = next(
                (
                    index
                    for index in range(start + 1, len(source))
                    if source[index].strip() and indentation(source[index]) <= line_indent
                ),
                len(source),
            )
            return source[start:end]

        job_lines = block_for(lines, "synthetic-windows:", 2)
        pull_request = block_for(lines, "pull_request:", 2)
        self.assertEqual(
            block_for(pull_request, "paths:", 4),
            [
                "    paths:",
                '      - "energygrid-bill-downloader/**"',
                '      - "scripts/energygrid_one_shot_supervisor.ps1"',
                '      - ".github/workflows/energygrid-bill-downloader-tests.yml"',
                "      # EnergyGrid n8n exports and their focused offline tests, with exact entries, not a broad",
                "      # n8n-workflows/** or tests/** glob, which would widen the reviewed trigger surface beyond",
                "      # what this workflow owns. Run monitor (#288 T1): the export and its package folder.",
                '      - "n8n-workflows/energygrid_local_failure_monitor.workflow.json"',
                '      - "n8n-workflows/energygrid_local_failure_monitor/**"',
                "      # Monitor error log (#288 option (c)): the monitor's error workflow and its focused test.",
                '      - "n8n-workflows/energygrid_monitor_error_log.workflow.json"',
                '      - "tests/test_energygrid_monitor_error_log_workflow.py"',
                "      # Invoice delivery (#226/#228): inactive sanitized export and focused offline test.",
                '      - "n8n-workflows/energygrid_invoice_delivery.workflow.json"',
                '      - "tests/test_energygrid_invoice_delivery_workflow.py"',
                "      # Drive upload and destination setup (#226 G3): inactive exports and focused offline tests.",
                '      - "n8n-workflows/energygrid_drive_upload.workflow.json"',
                '      - "n8n-workflows/energygrid_drive_destination_setup.workflow.json"',
                '      - "tests/test_energygrid_drive_upload_workflow.py"',
                '      - "tests/test_energygrid_drive_destination_setup_workflow.py"',
                "      # Claude-free daily run (#226 V3 G1): inactive Drive Verify and Owner Email exports and focused tests.",
                '      - "n8n-workflows/energygrid_drive_verify.workflow.json"',
                '      - "n8n-workflows/energygrid_owner_email.workflow.json"',
                '      - "tests/test_energygrid_drive_verify_workflow.py"',
                '      - "tests/test_energygrid_owner_email_workflow.py"',
                '      - "n8n-workflows/README.md"',
                '      - "README.md"',
                '      - ".gitignore"',
            ],
        )
        for retired in ("energygrid_download_error_handler.workflow.json", "energygrid_alert_ingress.workflow.json",
                        "test_energygrid_n8n_error_handler.py"):
            self.assertNotIn(retired, "\n".join(pull_request), "#288 T1: retired paths no longer trigger")
        self.assertNotIn('-p "test_energygrid_n8n_error_handler.py"', workflow, "#288 T1: the retired test step is gone")
        self.assertNotIn("- name: EnergyGrid n8n error handler focused test", workflow)
        monitor_step = block_for(job_lines, "- name: EnergyGrid n8n run monitor focused offline tests", 6)
        self.assertIn("        working-directory: n8n-workflows/energygrid_local_failure_monitor", monitor_step)
        self.assertIn("          python -m unittest -v test_energygrid_monitor.py", monitor_step)
        self.assertIn("          node test_n8n_workflow_code.js", monitor_step)
        error_log_step = block_for(job_lines, "- name: EnergyGrid n8n monitor error log focused offline test", 6)
        self.assertIn(
            '        run: python -m unittest discover -s tests -p "test_energygrid_monitor_error_log_workflow.py" -v',
            error_log_step,
        )
        invoice_delivery_step = block_for(
            job_lines, "- name: EnergyGrid n8n invoice delivery focused offline test", 6
        )
        self.assertIn(
            '        run: python -m unittest discover -s tests -p "test_energygrid_invoice_delivery_workflow.py" -v',
            invoice_delivery_step,
        )

        scope_guard = block_for(lines, "foreach ($file in $files) {", 12)
        scope_text = "\n".join(scope_guard)
        self.assertIn("$file -notmatch '^energygrid-bill-downloader/'", scope_text)
        self.assertEqual(
            [line.strip() for line in scope_guard if "$file -notmatch " in line],
            [
                "if ($file -notmatch '^energygrid-bill-downloader/' -and",
                "$file -notmatch '^n8n-workflows/energygrid_local_failure_monitor/' -and",
            ],
        )
        self.assertEqual(
            [line.strip() for line in scope_guard if "$file -ne " in line],
            [
                "$file -ne 'scripts/energygrid_one_shot_supervisor.ps1' -and",
                "$file -ne '.github/workflows/energygrid-bill-downloader-tests.yml' -and",
                "$file -ne 'n8n-workflows/energygrid_local_failure_monitor.workflow.json' -and",
                "$file -ne 'n8n-workflows/energygrid_monitor_error_log.workflow.json' -and",
                "$file -ne 'tests/test_energygrid_monitor_error_log_workflow.py' -and",
                "$file -ne 'n8n-workflows/energygrid_download_error_handler.workflow.json' -and",
                "$file -ne 'n8n-workflows/energygrid_alert_ingress.workflow.json' -and",
                "$file -ne 'tests/test_energygrid_n8n_error_handler.py' -and",
                "$file -ne 'n8n-workflows/energygrid_invoice_delivery.workflow.json' -and",
                "$file -ne 'tests/test_energygrid_invoice_delivery_workflow.py' -and",
                "$file -ne 'n8n-workflows/energygrid_drive_upload.workflow.json' -and",
                "$file -ne 'n8n-workflows/energygrid_drive_destination_setup.workflow.json' -and",
                "$file -ne 'tests/test_energygrid_drive_upload_workflow.py' -and",
                "$file -ne 'tests/test_energygrid_drive_destination_setup_workflow.py' -and",
                "$file -ne 'n8n-workflows/energygrid_drive_verify.workflow.json' -and",
                "$file -ne 'n8n-workflows/energygrid_owner_email.workflow.json' -and",
                "$file -ne 'tests/test_energygrid_drive_verify_workflow.py' -and",
                "$file -ne 'tests/test_energygrid_owner_email_workflow.py' -and",
                "$file -ne 'n8n-workflows/README.md' -and",
                "$file -ne 'README.md' -and",
                "$file -ne '.gitignore') {",
            ],
        )
        self.assertNotIn("$file -notmatch '.*'", scope_text)
        self.assertNotIn("*.pdf", scope_text)

        # DL-XB-134-001: ownership is decided from EnergyGrid-owned paths ONLY. The shared
        # companions still trigger the workflow, so they must not appear in the classification -
        # otherwise an unrelated pull request editing a shared file is judged as if it were an
        # EnergyGrid change, which is the contradiction this repair removes.
        ownership = block_for(lines, "$owned = @($files | Where-Object {", 10)
        ownership_text = " ".join(ownership)
        self.assertEqual(
            [line.strip() for line in ownership],
            [
                "$owned = @($files | Where-Object {",
                "$_ -match '^energygrid-bill-downloader/' -or",
                "$_ -match '^n8n-workflows/energygrid_local_failure_monitor/' -or",
                "$_ -eq 'scripts/energygrid_one_shot_supervisor.ps1' -or",
                "$_ -eq '.github/workflows/energygrid-bill-downloader-tests.yml' -or",
                "$_ -eq 'n8n-workflows/energygrid_local_failure_monitor.workflow.json' -or",
                "$_ -eq 'n8n-workflows/energygrid_monitor_error_log.workflow.json' -or",
                "$_ -eq 'tests/test_energygrid_monitor_error_log_workflow.py' -or",
                "$_ -eq 'n8n-workflows/energygrid_download_error_handler.workflow.json' -or",
                "$_ -eq 'n8n-workflows/energygrid_alert_ingress.workflow.json' -or",
                "$_ -eq 'tests/test_energygrid_n8n_error_handler.py' -or",
                "$_ -eq 'n8n-workflows/energygrid_invoice_delivery.workflow.json' -or",
                "$_ -eq 'tests/test_energygrid_invoice_delivery_workflow.py' -or",
                "$_ -eq 'n8n-workflows/energygrid_drive_upload.workflow.json' -or",
                "$_ -eq 'n8n-workflows/energygrid_drive_destination_setup.workflow.json' -or",
                "$_ -eq 'tests/test_energygrid_drive_upload_workflow.py' -or",
                "$_ -eq 'tests/test_energygrid_drive_destination_setup_workflow.py' -or",
                "$_ -eq 'n8n-workflows/energygrid_drive_verify.workflow.json' -or",
                "$_ -eq 'n8n-workflows/energygrid_owner_email.workflow.json' -or",
                "$_ -eq 'tests/test_energygrid_drive_verify_workflow.py' -or",
                "$_ -eq 'tests/test_energygrid_owner_email_workflow.py'",
            ],
        )
        # The EnergyGrid n8n exports and focused tests are owned paths. The workflow
        # directory README is a shared companion: permitted, but never an ownership signal.
        self.assertNotIn("README.md", ownership_text)
        self.assertNotIn(".gitignore", ownership_text)
        self.assertIn("if ($owned.Count -eq 0) {", workflow)

        # The whitespace check stays UNCONDITIONAL: it must precede the applicability branch.
        self.assertLess(
            next(i for i, l in enumerate(lines) if l.strip() == "git diff --check $base HEAD"),
            next(i for i, l in enumerate(lines) if l.strip().startswith("$owned = @(")),
            "git diff --check must run before the EnergyGrid applicability decision",
        )
        job_level_env = (
            block_for(job_lines, "env:", 4)
            if any(indentation(line) == 4 and line.strip() == "env:" for line in job_lines)
            else []
        )
        self.assertNotIn("runner.temp", "\n".join(job_level_env))

        browser_path = "PLAYWRIGHT_BROWSERS_PATH: ${{ runner.temp }}/energygrid-playwright"
        expected_env = ["        env:", f"          {browser_path}"]
        for step_name in (
            "Provision Chromium with official Playwright mechanism",
            "Project synthetic test suite",
        ):
            step = block_for(job_lines, f"- name: {step_name}", 6)
            self.assertEqual(block_for(step, "env:", 8), expected_env)
        self.assertIn("ref: ${{ github.event.pull_request.head.sha || github.sha }}", workflow)
        self.assertIn("EXPECTED_SHA", workflow)
        self.assertIn("$base = (git merge-base HEAD origin/main).Trim()", workflow)
        self.assertIn("git diff --check $base HEAD", workflow)
        self.assertNotIn("git diff --check\n", workflow)
        self.assertIn("git diff --name-only $base HEAD", workflow)
        self.assertIn("PLAYWRIGHT_BROWSERS_PATH: ${{ runner.temp }}/energygrid-playwright", workflow)
        self.assertNotIn("ENERGYGRID_USERNAME:", workflow)
        self.assertNotIn("ENERGYGRID_PASSWORD:", workflow)
        self.assertNotIn("secrets.", workflow)

    # ---- DL-XB-134-001: shared-trigger scope applicability ---- #
    #
    # The workflow triggers on shared `README.md` and `.gitignore`, so an unrelated pull request
    # that legitimately edits one of them runs this workflow too. Ownership therefore has to be
    # decided from EnergyGrid-owned paths only, and the strict scope guard applied solely when
    # the candidate really does own an EnergyGrid change. The three cases below execute the
    # COMMITTED decision logic rather than restating the rule, so the guard and its tests cannot
    # drift apart.

    def _scope_decision_script(self) -> str:
        """Return the committed scope-guard decision logic with git data-gathering removed.

        Only the four `git`-reading lines are dropped; every classification and guard line is
        kept verbatim from the committed workflow, which is what binds these cases to it.
        """
        workflow = (
            Path(__file__).parents[2] / ".github" / "workflows"
            / "energygrid-bill-downloader-tests.yml"
        ).read_text(encoding="utf-8")
        lines = workflow.splitlines()
        start = next(
            index for index, line in enumerate(lines)
            if line.strip() == "- name: Scope and whitespace check"
        )
        run_at = next(
            index for index in range(start, len(lines)) if lines[index].strip() == "run: |"
        )
        body: list[str] = []
        for line in lines[run_at + 1:]:
            if line.strip() and (len(line) - len(line.lstrip(" "))) <= 8:
                break
            body.append(line[10:])
        decision = [
            line for line in body
            if not line.startswith("$base = ")
            and not line.startswith("git diff --check ")
            and not line.startswith("$files = @(git ")
            and not line.startswith("$deleted = @(git ")
        ]
        self.assertEqual(len(body) - len(decision), 4, "only the lines that read git are dropped")
        script = "\n".join(decision)
        self.assertIn("$owned", script, "the committed guard must classify EnergyGrid ownership")
        self.assertIn("Out-of-scope changed path", script)
        return script

    def _run_scope_case(self, changed: list[str], deleted: tuple[str, ...] = ()) -> subprocess.CompletedProcess[str]:
        """Execute the committed decision logic against a synthetic changed-file set.

        `deleted` stands for what Git reports as deleted; those paths are changed paths too.
        """
        # `pwsh` is the shell the workflow declares and is what runs on the Windows runner.
        # Windows PowerShell is accepted as an equivalent local host because the guard uses
        # only constructs both editions share, so these cases stay executable off-runner
        # instead of silently skipping.
        shell = shutil.which("pwsh") or shutil.which("powershell")
        if shell is None:  # pragma: no cover - no PowerShell host available
            self.skipTest("a PowerShell host is required to run the committed scope guard")
        listing, removed = (",".join("'{}'".format(path) for path in paths) for paths in ((*changed, *deleted), deleted))
        script = "$files = @({})\n$deleted = @({})\n{}".format(listing, removed, self._scope_decision_script())
        return subprocess.run(
            [shell, "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, check=False,
        )

    def test_shared_trigger_only_change_is_not_judged_by_the_energygrid_scope_guard(self) -> None:
        """Case A: `.gitignore` triggered the workflow, but nothing EnergyGrid-owned changed."""
        result = self._run_scope_case([".gitignore", "scripts/member_create_uat_approval.py"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Out-of-scope changed path", result.stdout + result.stderr)
        self.assertIn("not applicable", result.stdout)

    def test_readme_only_shared_trigger_does_not_confer_energygrid_ownership(self) -> None:
        """Case A, second shared companion: `README.md` alone must not arm the guard either."""
        result = self._run_scope_case(["README.md", "docs/autocount2-automation/some_runbook.md"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Out-of-scope changed path", result.stdout + result.stderr)

    def test_energygrid_owned_change_with_an_unrelated_path_still_fails_closed(self) -> None:
        """Case B: a real EnergyGrid change may not smuggle an unrelated path in with it."""
        result = self._run_scope_case([
            "energygrid-bill-downloader/energygrid_bill_downloader/cli.py",
            "scripts/member_create_uat_approval.py",
        ])
        self.assertNotEqual(result.returncode, 0, "an out-of-scope path must fail closed")
        self.assertIn("Out-of-scope changed path", result.stdout + result.stderr)
        self.assertIn("scripts/member_create_uat_approval.py", result.stdout + result.stderr)

    def test_workflow_only_change_with_an_unrelated_path_still_fails_closed(self) -> None:
        """Case B via the other ownership arm: the workflow file itself also arms the guard."""
        result = self._run_scope_case([
            ".github/workflows/energygrid-bill-downloader-tests.yml",
            "scripts/member_create_uat_approval.py",
        ])
        self.assertNotEqual(result.returncode, 0, "an out-of-scope path must fail closed")
        self.assertIn("Out-of-scope changed path", result.stdout + result.stderr)

    def test_energygrid_owned_change_with_permitted_shared_companions_is_accepted(self) -> None:
        """Case C: subtree plus the two permitted shared files remains in scope."""
        result = self._run_scope_case([
            "energygrid-bill-downloader/energygrid_bill_downloader/cli.py",
            "energygrid-bill-downloader/tests/test_cli.py",
            ".gitignore",
            "README.md",
        ])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Out-of-scope changed path", result.stdout + result.stderr)

    # ---- #288 T1: the run monitor arm of the same ownership rule ---- #

    def test_run_monitor_change_with_its_package_and_directory_readme_is_accepted(self) -> None:
        """The run monitor export and its package folder are EnergyGrid-owned paths."""
        result = self._run_scope_case([
            "n8n-workflows/energygrid_local_failure_monitor.workflow.json",
            "n8n-workflows/energygrid_local_failure_monitor/test_n8n_workflow_code.js",
            "n8n-workflows/energygrid_local_failure_monitor/README.md",
            "n8n-workflows/README.md",
        ])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Out-of-scope changed path", result.stdout + result.stderr)
        self.assertNotIn("not applicable", result.stdout)

    def test_run_monitor_change_with_an_unrelated_path_still_fails_closed(self) -> None:
        """The monitor arm arms the guard just as the subtree arm does, for either monitor path."""
        for owned in ("n8n-workflows/energygrid_local_failure_monitor.workflow.json",
                      "n8n-workflows/energygrid_local_failure_monitor/energygrid_monitor_report.py"):
            with self.subTest(owned=owned):
                result = self._run_scope_case([owned, "n8n-workflows/xb_daily_health.workflow.json"])
                self.assertNotEqual(result.returncode, 0, "an out-of-scope path must fail closed")
                self.assertIn("Out-of-scope changed path", result.stdout + result.stderr)

    def test_monitor_lookalike_paths_are_not_owned(self) -> None:
        """Only the exact export and the package folder are owned, not a same-prefix sibling."""
        result = self._run_scope_case([
            "n8n-workflows/energygrid_local_failure_monitor_copy.workflow.json",
            "n8n-workflows/energygrid_local_failure_monitorx/README.md",
        ])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("not applicable", result.stdout)

    def test_deleting_the_retired_handler_and_ingress_stays_in_scope(self) -> None:
        """#288 T1's own shape: the retired exports and tests are deleted next to the monitor change."""
        result = self._run_scope_case([
            "n8n-workflows/energygrid_download_error_handler.workflow.json",
            "n8n-workflows/energygrid_alert_ingress.workflow.json",
            "tests/test_energygrid_n8n_error_handler.py",
            "energygrid-bill-downloader/tests/test_alert_ingress_workflow.py",
            "n8n-workflows/energygrid_local_failure_monitor.workflow.json",
            "tests/test_energygrid_owner_email_workflow.py",
            "n8n-workflows/README.md",
            "README.md",
        ])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Out-of-scope changed path", result.stdout + result.stderr)

    def test_n8n_invoice_delivery_change_with_test_and_directory_readme_is_accepted(self) -> None:
        result = self._run_scope_case([
            "n8n-workflows/energygrid_invoice_delivery.workflow.json",
            "tests/test_energygrid_invoice_delivery_workflow.py",
            "n8n-workflows/README.md",
        ])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Out-of-scope changed path", result.stdout + result.stderr)

    def test_n8n_invoice_delivery_change_with_an_unrelated_path_still_fails(self) -> None:
        result = self._run_scope_case([
            "n8n-workflows/energygrid_invoice_delivery.workflow.json",
            "scripts/member_create_uat_approval.py",
        ])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Out-of-scope changed path", result.stdout + result.stderr)

    def test_n8n_directory_readme_alone_does_not_confer_energygrid_ownership(self) -> None:
        """It triggers the workflow as a shared companion, but owns nothing on its own."""
        result = self._run_scope_case([
            "n8n-workflows/README.md",
            "n8n-workflows/member_create_uat_result_mapping.workflow.json",
        ])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Out-of-scope changed path", result.stdout + result.stderr)
        self.assertIn("not applicable", result.stdout)

    # ---- #244 row 44: five shared files open only in the pull request that removes the old route ---- #

    _OLD_ROUTE_EXPORTS = (
        "n8n-workflows/energygrid_invoice_delivery.workflow.json",
        "n8n-workflows/energygrid_drive_upload.workflow.json",
        "n8n-workflows/energygrid_drive_destination_setup.workflow.json",
    )
    _OLD_ROUTE_SHARED = [
        "tests/test_n8n3_always_output_data_guard.py",
        "tests/test_n8n_code_step_runtime.py",
        "tests/test_xb_email_subjects.py",
        "docs/email_subjects.md",
        ".github/plain-text-baseline.json",
    ]

    def _assert_refused(self, result: subprocess.CompletedProcess[str], path: str) -> None:
        self.assertNotEqual(result.returncode, 0, "an out-of-scope path must fail closed")
        # PowerShell may wrap the message at the console width.
        shown = "".join((result.stdout + result.stderr).split())
        self.assertIn(f"Out-of-scopechangedpath:{path}", shown)

    def test_removing_all_three_old_exports_may_change_the_five_shared_files(self) -> None:
        result = self._run_scope_case(self._OLD_ROUTE_SHARED, deleted=self._OLD_ROUTE_EXPORTS)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("not applicable", result.stdout)

    def test_removing_only_two_old_exports_opens_no_shared_file(self) -> None:
        for kept in self._OLD_ROUTE_EXPORTS:
            with self.subTest(kept=kept):
                deleted = tuple(path for path in self._OLD_ROUTE_EXPORTS if path != kept)
                self._assert_refused(self._run_scope_case(self._OLD_ROUTE_SHARED[:1], deleted=deleted), self._OLD_ROUTE_SHARED[0])

    def test_editing_the_three_old_exports_opens_no_shared_file(self) -> None:
        for shared in self._OLD_ROUTE_SHARED:
            with self.subTest(shared=shared):
                self._assert_refused(self._run_scope_case([*self._OLD_ROUTE_EXPORTS, shared]), shared)

    def test_removing_the_old_exports_opens_no_other_shared_file(self) -> None:
        for other in ("tests/test_n8n_export_guards_ci.py", "docs/email_design.md", ".github/workflows/pii-guard.yml"):
            with self.subTest(other=other):
                self._assert_refused(self._run_scope_case([*self._OLD_ROUTE_SHARED, other], deleted=self._OLD_ROUTE_EXPORTS), other)

    def test_a_later_energygrid_change_opens_no_shared_file(self) -> None:
        """Once the exports are gone from main no pull request can delete them, so the rule stays shut."""
        self._assert_refused(self._run_scope_case(
            ["energygrid-bill-downloader/energygrid_bill_downloader/native_daily.py", self._OLD_ROUTE_SHARED[0]],
            deleted=("energygrid-bill-downloader/docs/v3_claude_n8n_drive_contract.md",),
        ), self._OLD_ROUTE_SHARED[0])

    def test_the_removal_rule_reads_deletions_from_git_and_names_exact_files(self) -> None:
        workflow = self._CI_WORKFLOW.read_text(encoding="utf-8")
        exports, shared = (",\n".join(f"              '{path}'" for path in paths)
                           for paths in (self._OLD_ROUTE_EXPORTS, self._OLD_ROUTE_SHARED))
        self.assertIn("\n".join([
            "          $deleted = @(git diff --name-only --diff-filter=D --no-renames $base HEAD)",
            "          $oldExports = @(", exports, "          )",
            "          $oldRouteRemoved = @($oldExports | Where-Object { $deleted -ccontains $_ }).Count -eq 3",
            "          $removalFiles = @(", shared, "          )", "",
        ]), workflow)
        self.assertEqual(workflow.count("$oldRouteRemoved"), 2)
        self.assertEqual(workflow.count("              if ($oldRouteRemoved -and $removalFiles -ccontains $file) { continue }\n"), 1)

    # ---- #226: supervisor custody applicability routing ---- #
    #
    # The hosted supervisor custody tests bind an exact approved candidate branch. A shared
    # trigger (for example n8n-workflows/README.md in the #249 monitor PR) or any other
    # non-supervisor change must run every other suite without them, while a change to the
    # supervisor or its protected harness still runs them and stays branch-bound. These cases
    # execute the COMMITTED decision logic, as the scope-guard cases above do.

    def _supervisor_custody_case(self, changed: list[str], event: str = "pull_request") -> bool:
        workflow = (
            Path(__file__).parents[2] / ".github" / "workflows"
            / "energygrid-bill-downloader-tests.yml"
        ).read_text(encoding="utf-8")
        lines = workflow.splitlines()
        start = next(
            index for index, line in enumerate(lines)
            if line.strip() == "- name: Decide supervisor custody applicability"
        )
        run_at = next(index for index in range(start, len(lines)) if lines[index].strip() == "run: |")
        body: list[str] = []
        for line in lines[run_at + 1:]:
            if line.strip() and (len(line) - len(line.lstrip(" "))) <= 8:
                break
            body.append(line[10:])
        decision = [
            line for line in body
            if not line.startswith("$base = ")
            and not line.startswith("$files = @(git ")
            and not line.startswith("if ($LASTEXITCODE")
            and "GITHUB_OUTPUT" not in line
        ]
        self.assertEqual(len(body) - len(decision), 5, "only data-gathering and output lines are dropped")
        shell = shutil.which("pwsh") or shutil.which("powershell")
        if shell is None:  # pragma: no cover - no PowerShell host available
            self.skipTest("a PowerShell host is required to run the committed decision")
        listing = ",".join("'{}'".format(path) for path in changed)
        script = "$env:EVENT_NAME = '{}'\n$files = @({})\n{}\nWrite-Output \"RESULT=$value\"".format(
            event, listing, "\n".join(decision)
        )
        result = subprocess.run(
            [shell, "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        verdicts = [line for line in result.stdout.splitlines() if line.startswith("RESULT=")]
        self.assertEqual(len(verdicts), 1, result.stdout)
        return verdicts[0] == "RESULT=true"

    def test_monitor_only_readme_change_does_not_run_supervisor_custody(self) -> None:
        """PR #249's shape: n8n README plus the monitor package."""
        self.assertFalse(self._supervisor_custody_case([
            "n8n-workflows/README.md",
            "n8n-workflows/energygrid_local_failure_monitor.workflow.json",
            "n8n-workflows/energygrid_local_failure_monitor/energygrid_monitor_report.py",
        ]))
        self.assertFalse(self._supervisor_custody_case(["n8n-workflows/README.md"]))

    def test_core_and_ci_routing_changes_do_not_run_supervisor_custody(self) -> None:
        """Core or workflow edits still run the whole project suite, minus custody only."""
        self.assertFalse(self._supervisor_custody_case([
            "energygrid-bill-downloader/energygrid_bill_downloader/native_bridge.py",
            "energygrid-bill-downloader/tests/test_native_bridge.py",
        ]))
        self.assertFalse(self._supervisor_custody_case([
            ".github/workflows/energygrid-bill-downloader-tests.yml",
            "energygrid-bill-downloader/tests/test_cli.py",
            "energygrid-bill-downloader/tests/run_project_suite.py",
        ]))

    def test_every_supervisor_owned_path_runs_supervisor_custody(self) -> None:
        for path in (
            "scripts/energygrid_one_shot_supervisor.ps1",
            "energygrid-bill-downloader/tests/test_one_shot_supervisor.py",
            "energygrid-bill-downloader/tests/fixtures/one_shot_supervisor_harness.ps1",
            "energygrid-bill-downloader/tests/fixtures/one_shot_supervisor_functions.ps1",
            "energygrid-bill-downloader/tests/fixtures/one_shot_supervisor_support.cs",
            "energygrid-bill-downloader/tests/fixtures/energygrid_bill_downloader.py",
            "energygrid-bill-downloader/tests/fixtures/supervisor_launcher/launcher.ps1",
            "energygrid-bill-downloader/tests/fixtures/supervisor_launcher/launcher_lib.ps1",
        ):
            with self.subTest(path=path):
                self.assertTrue(self._supervisor_custody_case(["README.md", path]))

    def test_supervisor_custody_matching_over_includes_and_dispatch_always_applies(self) -> None:
        # Case variants could alias the real file on a Windows checkout: they must still apply.
        self.assertTrue(self._supervisor_custody_case(["SCRIPTS/Energygrid_One_Shot_Supervisor.ps1"]))
        # Lookalikes that are not the supervisor stay outside custody.
        self.assertFalse(self._supervisor_custody_case(["scripts/energygrid_one_shot_supervisor.ps1.orig"]))
        self.assertFalse(self._supervisor_custody_case(["energygrid-bill-downloader/tests/fixtures/other.ps1"]))
        self.assertTrue(self._supervisor_custody_case([], event="workflow_dispatch"))

    def test_supervisor_custody_routing_is_wired_and_never_skips_the_rest(self) -> None:
        workflow = (
            Path(__file__).parents[2] / ".github" / "workflows"
            / "energygrid-bill-downloader-tests.yml"
        ).read_text(encoding="utf-8")
        # Deletions and renames list both sides, and a failed git call fails the job.
        self.assertIn("git diff --name-only --no-renames $base HEAD", workflow)
        self.assertEqual(workflow.count('if ($LASTEXITCODE -ne 0) { throw '), 2)
        self.assertIn("            python tests/run_project_suite.py --shard ${{ matrix.shard }}\n          } else {\n"
                      "            python tests/run_project_suite.py --shard ${{ matrix.shard }}"
                      " --exclude-module test_one_shot_supervisor\n",
                      workflow)
        # The native PS 5.1 custody run stays alongside the pwsh run, once, on the rest leg.
        self.assertIn("        if: matrix.shard == 'rest' && steps.supervisor_custody.outputs.applicable == 'true'\n"
                      "        shell: powershell\n"
                      '        run: python -m unittest discover -s energygrid-bill-downloader/tests '
                      '-p "test_one_shot_supervisor.py" -v', workflow)
        # Routing is the only conditional: no other step is skipped by it.
        self.assertEqual(workflow.count("steps.supervisor_custody.outputs.applicable"), 2)
        # The branch-bound custody guard itself is untouched by routing.
        supervisor_tests = (Path(__file__).parent / "test_one_shot_supervisor.py").read_text(encoding="utf-8")
        self.assertIn(
            "APPROVED_CANDIDATE_BRANCHES = frozenset({TARGET_BRANCH, OFFLINE_V4_BRANCH, HARDENING_BRANCH})",
            supervisor_tests,
        )

    def test_project_suite_runner_leaves_out_exactly_the_named_module(self) -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "run_project_suite", Path(__file__).parent / "run_project_suite.py"
        )
        run_project_suite = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(run_project_suite)

        names = run_project_suite.module_names()
        self.assertIn("test_one_shot_supervisor", names)
        self.assertIn("test_orchestration", names)  # a same-prefix sibling must stay in
        suite = run_project_suite.build_suite({"test_one_shot_supervisor"})

        def modules(item) -> set[str]:
            if isinstance(item, unittest.TestSuite):
                return set().union(*(modules(child) for child in item)) if item.countTestCases() else set()
            return {type(item).__module__}

        found = modules(suite)
        self.assertNotIn("test_one_shot_supervisor", found)
        self.assertTrue(set(names).difference({"test_one_shot_supervisor"}).issubset(found), found)
        with self.assertRaises(SystemExit):
            run_project_suite.build_suite({"test_no_such_module"})

    def test_project_suite_runner_imports_the_package_when_run_as_the_workflow_runs_it(self) -> None:
        """Run exactly as the workflow does (script path, project folder as cwd) on one module."""
        project = Path(__file__).parents[1]
        names = sorted(path.stem for path in (project / "tests").glob("test_*.py"))
        excluded = [arg for name in names if name != "test_naming" for arg in ("--exclude-module", name)]
        environment = {**os.environ, "PYTHONPATH": ""}
        result = subprocess.run(
            [sys.executable, "tests/run_project_suite.py", "--shard", "rest", *excluded],
            cwd=project, capture_output=True, text=True, check=False, env=environment,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        self.assertRegex(result.stderr, r"Ran [1-9]\d* tests")
        self.assertNotIn("Failed to import test module", result.stderr)

    # ---- #211: CI shards ---- #
    #
    # The guard below and the runner union check are what stop a later edit from narrowing
    # or masking the sharded suite. Each mutation case is an edit a G2 review showed could
    # otherwise land unnoticed; every one must be rejected.

    _CI_WORKFLOW = Path(__file__).parents[2] / ".github" / "workflows" / "energygrid-bill-downloader-tests.yml"
    _CI_RUNNER = Path(__file__).parent / "run_project_suite.py"

    # Steps every leg must run: no `if:` anywhere in their block.
    _CI_UNCONDITIONAL_STEPS = (
        "- uses: actions/checkout@v7",
        "- name: Assert literal exact-head checkout",
        "- name: Assert native Windows PowerShell 5.1 supervisor boundary",
        "- uses: actions/setup-python@v7",
        "- name: Install pinned test dependency",
        "- name: Provision Chromium with official Playwright mechanism",
        "- name: Decide supervisor custody applicability",
        "- name: Project synthetic test suite",
    )
    # Exact non-comment text of the steps whose exit status is the evidence.
    _CI_PINNED_STEPS = {
        "- name: Assert literal exact-head checkout": [
            "      - name: Assert literal exact-head checkout",
            "        shell: bash",
            "        env:",
            "          EXPECTED_SHA: ${{ github.event.pull_request.head.sha || github.sha }}",
            "        run: |",
            '          ACTUAL_SHA="$(git rev-parse HEAD)"',
            '          test "${ACTUAL_SHA}" = "${EXPECTED_SHA}"',
        ],
        "- name: Project synthetic test suite": [
            "      - name: Project synthetic test suite",
            "        env:",
            "          PLAYWRIGHT_BROWSERS_PATH: ${{ runner.temp }}/energygrid-playwright",
            "        shell: pwsh",
            "        working-directory: energygrid-bill-downloader",
            "        run: |",
            "          if ('${{ steps.supervisor_custody.outputs.applicable }}' -eq 'true') {",
            "            python tests/run_project_suite.py --shard ${{ matrix.shard }}",
            "          } else {",
            "            python tests/run_project_suite.py --shard ${{ matrix.shard }}"
            " --exclude-module test_one_shot_supervisor",
            "          }",
            "          exit $LASTEXITCODE",
        ],
        "- name: EnergyGrid one-shot supervisor focused test suite": [
            "      - name: EnergyGrid one-shot supervisor focused test suite",
            "        if: matrix.shard == 'rest' && steps.supervisor_custody.outputs.applicable == 'true'",
            "        shell: powershell",
            '        run: python -m unittest discover -s energygrid-bill-downloader/tests'
            ' -p "test_one_shot_supervisor.py" -v',
        ],
        "- name: EnergyGrid n8n run monitor focused offline tests": [
            "      - name: EnergyGrid n8n run monitor focused offline tests",
            "        if: matrix.shard == 'rest'",
            "        shell: pwsh",
            "        working-directory: n8n-workflows/energygrid_local_failure_monitor",
            "        run: |",
            "          python -m unittest -v test_energygrid_monitor.py",
            "          if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }",
            "          node test_n8n_workflow_code.js",
            "          if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }",
        ],
        "- name: EnergyGrid n8n invoice delivery focused offline test": [
            "      - name: EnergyGrid n8n invoice delivery focused offline test",
            "        if: matrix.shard == 'rest'",
            "        shell: pwsh",
            '        run: python -m unittest discover -s tests -p "test_energygrid_invoice_delivery_workflow.py" -v',
        ],
        "- name: EnergyGrid n8n Drive upload and destination setup focused offline tests": [
            "      - name: EnergyGrid n8n Drive upload and destination setup focused offline tests",
            "        if: matrix.shard == 'rest'",
            "        shell: pwsh",
            "        run: |",
            '          python -m unittest discover -s tests -p "test_energygrid_drive_upload_workflow.py" -v',
            "          if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }",
            '          python -m unittest discover -s tests -p "test_energygrid_drive_destination_setup_workflow.py" -v',
            "          if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }",
        ],
        "- name: EnergyGrid n8n Drive Verify and Owner Email focused offline tests": [
            "      - name: EnergyGrid n8n Drive Verify and Owner Email focused offline tests",
            "        if: matrix.shard == 'rest'",
            "        shell: pwsh",
            "        run: |",
            '          python -m unittest discover -s tests -p "test_energygrid_drive_verify_workflow.py" -v',
            "          if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }",
            '          python -m unittest discover -s tests -p "test_energygrid_owner_email_workflow.py" -v',
            "          if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }",
        ],
        # #316 C2: the offline validator, so a change to the Owner Email export is validated in CI.
        "- name: EnergyGrid n8n exports offline validator": [
            "      - name: EnergyGrid n8n exports offline validator",
            "        if: matrix.shard == 'rest'",
            "        shell: pwsh",
            "        run: |",
            "          $output = @(node n8n-workflows/scripts/validate-n8n-workflows.cjs)",
            "          $code = $LASTEXITCODE",
            "          $output | ForEach-Object { Write-Host $_ }",
            "          if ($code -ne 0) { exit $code }",
            "          if (-not ($output -match "
            "'^Checked n8n-workflows[\\\\/]energygrid_owner_email\\.workflow\\.json: ')) {",
            '            throw "The validator did not check the EnergyGrid Owner Email export."',
            "          }",
        ],
    }
    # One-off steps gated to the rest leg; the artifact name must not repeat across legs.
    _CI_REST_ONLY_STEPS = {
        "- name: PowerShell parse-only check": "if: matrix.shard == 'rest'",
        "- name: Scope and whitespace check": "if: matrix.shard == 'rest'",
        "- name: Write bounded supervisor synthetic summary": "if: always() && matrix.shard == 'rest'",
        "- name: Upload supervisor synthetic summary": "if: always() && matrix.shard == 'rest'",
    }

    @staticmethod
    def _load_project_suite_runner(source: str | None = None):
        """Load the committed runner, or a mutated copy of its source bound to the same path."""
        import types

        path = Path(__file__).parent / "run_project_suite.py"
        runner = types.ModuleType("run_project_suite_under_test")
        runner.__file__ = str(path)
        text = path.read_text(encoding="utf-8") if source is None else source
        exec(compile(text, str(path), "exec"), runner.__dict__)
        return runner

    @staticmethod
    def _test_ids(item) -> list[str]:
        if isinstance(item, unittest.TestSuite):
            return [test_id for child in item for test_id in CliTests._test_ids(child)]
        return [item.id()]

    def _plain_discover_ids(self) -> list[str]:
        """Independent of the runner: what `python -m unittest discover -s tests` loads."""
        tests_dir = str(Path(__file__).parent)
        with mock.patch.object(sys, "path", list(sys.path)):
            return self._test_ids(unittest.TestLoader().discover(tests_dir, top_level_dir=tests_dir))

    @classmethod
    def _ci_shard_guard_violations(cls, workflow: str, shards) -> list[str]:
        lines = workflow.splitlines()
        violations: list[str] = []

        def indentation(line: str) -> int:
            return len(line) - len(line.lstrip(" "))

        def block_for(source: list[str], marker: str, line_indent: int) -> list[str]:
            starts = [i for i, line in enumerate(source) if indentation(line) == line_indent and line.strip() == marker]
            if len(starts) != 1:
                violations.append(f"expected exactly one {marker!r}, found {len(starts)}")
                return []
            end = next(
                (i for i in range(starts[0] + 1, len(source))
                 if source[i].strip() and indentation(source[i]) <= line_indent),
                len(source),
            )
            return source[starts[0]:end]

        def code(block: list[str]) -> list[str]:
            return [line for line in block if line.strip() and not line.strip().startswith("#")]

        def step_ifs(block: list[str]) -> list[str]:
            return [line.strip() for line in block if indentation(line) == 8 and line.strip().startswith("if:")]

        if "continue-on-error" in workflow:
            violations.append("continue-on-error masks a failed leg or step")
        jobs = block_for(lines, "jobs:", 0)
        if [line.strip() for line in code(jobs) if indentation(line) == 2] != ["synthetic-windows:"]:
            violations.append("jobs must be exactly synthetic-windows")
        job = block_for(lines, "synthetic-windows:", 2)
        if [line.strip().split(":")[0] for line in code(job) if indentation(line) == 4] != ["runs-on", "strategy", "steps"]:
            violations.append("job keys must be exactly runs-on, strategy, steps")
        expected_strategy = [
            "    strategy:", "      fail-fast: false", "      matrix:", "        shard:",
            *(f"          - {shard}" for shard in shards),
        ]
        if code(block_for(job, "strategy:", 4)) != expected_strategy:
            violations.append("strategy must be fail-fast false with exactly one leg per shard")
        for marker in cls._CI_UNCONDITIONAL_STEPS:
            step = block_for(job, marker, 6)
            if step and step_ifs(step):
                violations.append(f"{marker} must run on every leg")
        for marker, expected in cls._CI_PINNED_STEPS.items():
            if code(block_for(job, marker, 6)) != expected:
                violations.append(f"{marker} differs from its pinned text")
        for marker, gate in cls._CI_REST_ONLY_STEPS.items():
            step = code(block_for(job, marker, 6))
            if step_ifs(step) != [gate] or len(step) < 2 or step[1].strip() != gate:
                violations.append(f"{marker} must be gated exactly by {gate!r}")
        return violations

    def _runner_union_violations(self, runner, plain: list[str], excluded: tuple[str, ...] = ()) -> list[str]:
        """Drive main() leg by leg, as CI does, and compare the union with plain discover."""
        collected: dict[str, list[str]] = {}
        violations: list[str] = []
        current: list[str] = []

        class RecordingRunner:
            def __init__(self, *args, **kwargs) -> None:
                pass

            def run(self, suite):
                collected[current[-1]] = CliTests._test_ids(suite)
                return mock.Mock(wasSuccessful=mock.Mock(return_value=True))

        for shard in runner.SHARDS:
            current.append(shard)
            argv = ["--shard", shard, *(arg for name in excluded for arg in ("--exclude-module", name))]
            with mock.patch.object(unittest, "TextTestRunner", RecordingRunner), \
                    mock.patch.object(sys, "path", list(sys.path)):
                if runner.main(argv) != 0:
                    violations.append(f"main() failed for shard {shard}")
        sharded = [test_id for ids in collected.values() for test_id in ids]
        expected = [test_id for test_id in plain if test_id.split(".")[0] not in excluded]
        if set(collected) != set(runner.SHARDS):
            violations.append("not every shard ran")
        if len(sharded) != len(set(sharded)):
            violations.append("a test runs in more than one shard")
        if sorted(set(sharded)) != sorted(expected):
            violations.append(
                "shard union differs from plain discover: "
                f"{len(set(expected) - set(sharded))} missing, {len(set(sharded) - set(expected))} extra"
            )
        return violations

    def test_ci_shard_union_is_exactly_the_full_accepted_suite(self) -> None:
        runner = self._load_project_suite_runner()
        names = runner.module_names()
        per_shard = {shard: runner.shard_modules(shard) for shard in runner.SHARDS}
        claimed = [name for modules in per_shard.values() for name in modules]
        self.assertEqual(len(claimed), len(set(claimed)), "a module is in more than one shard")
        self.assertEqual(sorted(claimed), names)
        # New modules land in rest, and rest carries the custody module routing may leave out.
        self.assertIn("test_one_shot_supervisor", per_shard[runner.REST_SHARD])
        self.assertIn("test_cli", per_shard[runner.REST_SHARD])

        # Test by test against an independent plain discover (which also recurses into
        # packages): with custody applicable nothing is excluded, otherwise only custody is.
        plain = self._plain_discover_ids()
        self.assertGreater(len(plain), 0)
        self.assertFalse([test_id for test_id in plain if "_FailedTest" in test_id], plain[:5])
        self.assertEqual(self._runner_union_violations(runner, plain), [])
        self.assertEqual(self._runner_union_violations(runner, plain, ("test_one_shot_supervisor",)), [])

    def test_ci_shard_union_rejects_runner_mutations(self) -> None:
        source = self._CI_RUNNER.read_text(encoding="utf-8")
        plain = self._plain_discover_ids()
        mutations = {
            "main() ignores --shard": (
                "build_suite(set(args.exclude_module), shard=args.shard)",
                "build_suite(set(args.exclude_module), shard=REST_SHARD)",
            ),
            "build_suite drops a module": (
                "        if name not in excluded:\n",
                '        if name not in excluded and name != "test_naming":\n',
            ),
            "rest drops a module": (
                "return [name for name in available if name not in claimed]",
                "return [name for name in available if name not in claimed][1:]",
            ),
        }
        for label, (old, new) in mutations.items():
            with self.subTest(mutation=label):
                self.assertEqual(source.count(old), 1, label)
                mutant = self._load_project_suite_runner(source.replace(old, new))
                self.assertNotEqual(self._runner_union_violations(mutant, plain), [], label)

    def test_ci_shards_fail_closed_on_unknown_or_drifted_groups(self) -> None:
        runner = self._load_project_suite_runner()
        with self.assertRaises(SystemExit):
            runner.shard_modules("no-such-shard")
        with self.assertRaises(SystemExit) as raised, contextlib.redirect_stderr(io.StringIO()):
            runner.main(["--shard", "no-such-shard"])
        self.assertEqual(raised.exception.code, 2)
        with self.assertRaises(SystemExit) as raised, contextlib.redirect_stderr(io.StringIO()):
            runner.main(["--exclude-module", "test_naming"])
        self.assertEqual(raised.exception.code, 2, "a run must name its shard")
        with mock.patch.dict(runner.NAMED_SHARDS, {"renamed": ("test_no_such_module",)}):
            with self.assertRaises(SystemExit):
                runner.shard_modules(runner.REST_SHARD)
        with mock.patch.dict(runner.NAMED_SHARDS, {"duplicate": ("test_runtime_launcher",)}):
            with self.assertRaises(SystemExit):
                runner.shard_modules("runtime-launcher")
        with self.assertRaises(SystemExit):
            runner.build_suite({"test_runtime_launcher"}, shard="runtime-launcher")

    def test_ci_matrix_and_gates_are_exactly_the_declared_shards(self) -> None:
        runner = self._load_project_suite_runner()
        workflow = self._CI_WORKFLOW.read_text(encoding="utf-8")
        self.assertEqual(self._ci_shard_guard_violations(workflow, runner.SHARDS), [])

    def test_ci_shard_guard_rejects_narrowing_or_masking_edits(self) -> None:
        runner = self._load_project_suite_runner()
        workflow = self._CI_WORKFLOW.read_text(encoding="utf-8")
        suite_tail = "        shell: pwsh\n        working-directory: energygrid-bill-downloader\n        run: |\n"
        mutations = {
            "drop a leg": ("          - portal-hardening\n", ""),
            "duplicate a leg": ("          - rest\n", "          - rest\n          - rest\n"),
            "matrix exclude": (
                "          - rest\n", "          - rest\n        exclude:\n          - shard: portal-hardening\n",
            ),
            "matrix include": (
                "          - rest\n", "          - rest\n        include:\n          - shard: rest\n            extra: true\n",
            ),
            "suite if after name": (
                "      - name: Project synthetic test suite\n",
                "      - name: Project synthetic test suite\n        if: false\n",
            ),
            "suite if after env": (suite_tail, "        if: false\n" + suite_tail),
            "exact-head if after shell": (
                "      - name: Assert literal exact-head checkout\n        shell: bash\n",
                "      - name: Assert literal exact-head checkout\n        shell: bash\n        if: false\n",
            ),
            "exact-head if after env": (
                "          EXPECTED_SHA: ${{ github.event.pull_request.head.sha || github.sha }}\n",
                "          EXPECTED_SHA: ${{ github.event.pull_request.head.sha || github.sha }}\n        if: false\n",
            ),
            "PS 5.1 boundary gated to rest": (
                "      - name: Assert native Windows PowerShell 5.1 supervisor boundary\n",
                "      - name: Assert native Windows PowerShell 5.1 supervisor boundary\n"
                "        if: matrix.shard == 'rest'\n",
            ),
            "custody decision if: false": (
                "        id: supervisor_custody\n", "        id: supervisor_custody\n        if: false\n",
            ),
            "suite exit 0": ("          }\n          exit $LASTEXITCODE\n", "          }\n          exit 0\n"),
            "suite applicable line ; exit 0": (
                "--shard ${{ matrix.shard }}\n", "--shard ${{ matrix.shard }}; exit 0\n",
            ),
            "suite excluded line ; exit 0": (
                "--exclude-module test_one_shot_supervisor\n          }",
                "--exclude-module test_one_shot_supervisor; exit 0\n          }",
            ),
            "PS 5.1 custody ; exit 0": (
                '-p "test_one_shot_supervisor.py" -v\n', '-p "test_one_shot_supervisor.py" -v; exit 0\n',
            ),
            "run monitor node ; exit 0": (
                "          node test_n8n_workflow_code.js\n",
                "          node test_n8n_workflow_code.js; exit 0\n",
            ),
            "run monitor step dropped to every leg": (
                "      - name: EnergyGrid n8n run monitor focused offline tests\n        if: matrix.shard == 'rest'\n",
                "      - name: EnergyGrid n8n run monitor focused offline tests\n        if: false\n",
            ),
            "continue-on-error on the suite step": (
                "      - name: Project synthetic test suite\n",
                "      - name: Project synthetic test suite\n        continue-on-error: true\n",
            ),
            "continue-on-error on the job": (
                "    runs-on: windows-latest\n", "    runs-on: windows-latest\n    continue-on-error: true\n",
            ),
            "job-level if": ("    runs-on: windows-latest\n", "    runs-on: windows-latest\n    if: false\n"),
            "upload on every leg": (
                "      - name: Upload supervisor synthetic summary\n        if: always() && matrix.shard == 'rest'\n",
                "      - name: Upload supervisor synthetic summary\n        if: always()\n",
            ),
            "parse check on every leg": (
                "      - name: PowerShell parse-only check\n        if: matrix.shard == 'rest'\n",
                "      - name: PowerShell parse-only check\n",
            ),
            # #316 C2: the offline validator step cannot be skipped, masked or narrowed.
            "validator step on no leg": (
                "      - name: EnergyGrid n8n exports offline validator\n        if: matrix.shard == 'rest'\n",
                "      - name: EnergyGrid n8n exports offline validator\n        if: false\n",
            ),
            "validator ; exit 0": (
                "validate-n8n-workflows.cjs)\n", "validate-n8n-workflows.cjs); exit 0\n",
            ),
            "validator exit code ignored": ("          if ($code -ne 0) { exit $code }\n", ""),
            "validator owner email check dropped": (
                '            throw "The validator did not check the EnergyGrid Owner Email export."\n', "",
            ),
            "validator step renamed away": (
                "      - name: EnergyGrid n8n exports offline validator\n",
                "      - name: EnergyGrid n8n exports offline check\n",
            ),
        }
        for label, (old, new) in mutations.items():
            with self.subTest(mutation=label):
                self.assertEqual(workflow.count(old), 1, label)
                mutated = workflow.replace(old, new)
                self.assertNotEqual(self._ci_shard_guard_violations(mutated, runner.SHARDS), [], label)

    def test_owner_email_export_change_runs_the_offline_validator(self) -> None:
        """#316 C2: a change to the Owner Email export triggers this workflow, and its job runs the
        offline n8n validator and requires the export to be among the checked files."""
        import re

        export = "n8n-workflows/energygrid_owner_email.workflow.json"
        workflow = self._CI_WORKFLOW.read_text(encoding="utf-8")
        lines = workflow.splitlines()
        trigger = lines[lines.index("  pull_request:"):lines.index("  workflow_dispatch:")]
        self.assertIn(f'      - "{export}"', trigger)
        step = self._CI_PINNED_STEPS["- name: EnergyGrid n8n exports offline validator"]
        self.assertIn("          $output = @(node n8n-workflows/scripts/validate-n8n-workflows.cjs)", step)
        self.assertEqual(self._ci_shard_guard_violations(workflow, self._load_project_suite_runner().SHARDS), [])

        # The step's check, applied to validator output lines (Windows and POSIX separators).
        pattern = re.search(r"-match '([^']+)'", "\n".join(step)).group(1)
        for line in (
            r"Checked n8n-workflows\energygrid_owner_email.workflow.json: 27 node(s).",
            "Checked n8n-workflows/energygrid_owner_email.workflow.json: 27 node(s).",
        ):
            self.assertRegex(line, pattern)
        for line in (
            r"Checked n8n-workflows\energygrid_drive_verify.workflow.json: 12 node(s).",
            r"Checked n8n-workflows\energygrid_owner_emailXworkflow.json: 27 node(s).",
            r"Review before any test or run: n8n-workflows\energygrid_owner_email.workflow.json has 5 node(s)",
            "Summary: workflows checked 19, errors 0, warnings 16, result PASS.",
        ):
            self.assertNotRegex(line, pattern)

    def test_invalid_cli_returns_contract_exit_code(self) -> None:
        self.assertEqual(main([]), 64)


# ---- DL-XB-141-OBS-001: terminal failure evidence ---- #
#
# Before this repair a caught AppError produced a coarse stdout line and nothing
# in the JSONL, so a failed run left no local record of WHERE it failed. These
# cases drive the committed handler and mapping rather than restating them, and
# they hold the privacy line: the raw exception message is never an output.


def stub_portal(error: BaseException | None = None, bills: tuple = ()):
    """Return a portal class that satisfies the CLI's contract without a browser.

    No Playwright, no network, no credentials: `login` either succeeds or raises
    the failure under test, which is the only behaviour these cases need.
    """

    class StubPortal:
        def __init__(self, config, headed: bool = False) -> None:
            self.config = config

        def __enter__(self) -> "StubPortal":
            return self

        def __exit__(self, exc_type, exc, tb) -> None:
            return None

        def login(self) -> None:
            if error is not None:
                raise error

        def inventory(self, safety_ceiling: int) -> list:
            return list(bills)

    return StubPortal


class TerminalFailureEvidenceTests(unittest.TestCase):
    HOSTILE_FRAGMENTS = (
        "hunter2",
        "tok_live_abcd1234",
        "C:/private/energygrid/secrets.json",
        "https://portal.example.invalid/session",
        "2026-05-01_account_a.pdf",
    )
    HOSTILE_MESSAGE = (
        "unmapped future failure: password=hunter2 token=tok_live_abcd1234 "
        "config C:/private/energygrid/secrets.json at "
        "https://portal.example.invalid/session downloading 2026-05-01_account_a.pdf"
    )

    def write_config(self, root: Path) -> Path:
        """Use the public v2 command boundary with only a synthetic worker seam."""
        return _dual_cli_fixture(root)[0]

    def run_cli(self, root: Path, portal_cls, command: str = "run") -> tuple[int, str]:
        config_path = self.write_config(root)
        run_id = "00000000-0000-0000-0000-000000000123"

        def synthetic_run(config, logger, supplied_run_id, *, list_only):
            self.assertEqual(run_id, supplied_run_id)
            self.assertFalse(list_only)
            logger.event("login_start")
            with portal_cls(config) as portal:
                portal.login()
            logger.event("login_complete")
            logger.event("run_complete", status=NO_NEW_BILLS)
            print(json.dumps(cli.RunSummary(run_id, NO_NEW_BILLS, 0).as_dict(), sort_keys=True))
            return 0

        buffer = io.StringIO()
        with mock.patch.dict(os.environ, {"ENERGYGRID_RUN_ID": run_id}), \
                mock.patch.object(cli, "run_dual_stream", side_effect=synthetic_run), \
                contextlib.redirect_stdout(buffer):
                exit_code = cli.main([command, "--config", str(config_path)])
        return exit_code, buffer.getvalue()

    @staticmethod
    def log_text(root: Path) -> str:
        return "".join(
            path.read_text(encoding="utf-8") for path in sorted((root / "logs").glob("run-*.jsonl"))
        )

    def events(self, root: Path) -> list[dict]:
        return [json.loads(line) for line in self.log_text(root).splitlines() if line.strip()]

    def phases(self, root: Path) -> list[str]:
        return [event["phase"] for event in self.events(root)]

    def terminal_events(self, root: Path) -> list[dict]:
        return [event for event in self.events(root) if event["phase"] == cli.RUN_FAILED_PHASE]

    # ---- B: the handler itself ---- #

    def test_caught_app_error_logs_one_terminal_event_and_preserves_exit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            exit_code, stdout = self.run_cli(
                root,
                stub_portal(LayoutChangedError("post-activation Login control is hidden or disabled")),
            )

            self.assertEqual(exit_code, 20)
            self.assertEqual(
                json.loads(stdout),
                {"status": PORTAL_LAYOUT_CHANGED, "error_class": PORTAL_LAYOUT_CHANGED},
            )

            terminal = self.terminal_events(root)
            self.assertEqual(len(terminal), 1)
            self.assertEqual(terminal[0]["status"], PORTAL_LAYOUT_CHANGED)
            self.assertEqual(terminal[0]["support_ref"], "EG_LOGIN_POST_ACTIVATION_NOT_READY")
            self.assertEqual(
                set(terminal[0]), {"run_id", "phase", "status", "support_ref"},
                "the terminal event carries no payload beyond the locked public-safe fields",
            )

            # It records a login that started and never completed, and the raw
            # structural message stays out of both surfaces.
            self.assertIn("login_start", self.phases(root))
            self.assertNotIn("login_complete", self.phases(root))
            self.assertNotIn("hidden or disabled", self.log_text(root))
            self.assertNotIn("hidden or disabled", stdout)

    def test_login_failure_and_retryable_failure_keep_their_own_status_and_exit(self) -> None:
        for error, status, expected_exit, expected_ref in (
            (LoginError("portal rejected the login"), LOGIN_FAILED, 20, "EG_LOGIN_PORTAL_REJECTED"),
            (LoginError("runtime credentials are unavailable"), LOGIN_FAILED, 20, "EG_LOGIN_CREDENTIALS_UNAVAILABLE"),
            (DownloadError("browser download timed out"), DOWNLOAD_FAILED, 10, cli.UNCLASSIFIED_SUPPORT_REF),
            # One per-step layout reference, end to end: the finer reference
            # changes nothing about the status or the exit code it travels with.
            (
                LayoutChangedError("portal navigation did not complete"),
                PORTAL_LAYOUT_CHANGED,
                20,
                "EG_LOGIN_NAVIGATION_FAILED",
            ),
            (
                LayoutChangedError("Billing Manager entry did not appear after login"),
                PORTAL_LAYOUT_CHANGED,
                20,
                "EG_LOGIN_BILLING_MANAGER_WAIT_FAILED",
            ),
            (
                LayoutChangedError("login submit dispatch outcome uncertain"),
                PORTAL_LAYOUT_CHANGED,
                20,
                "EG_LOGIN_SUBMIT_DISPATCH_UNCERTAIN",
            ),
        ):
            with self.subTest(status=status, exit_code=expected_exit):
                with tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    exit_code, stdout = self.run_cli(root, stub_portal(error))

                    self.assertEqual(exit_code, expected_exit)
                    self.assertEqual(json.loads(stdout)["status"], status)
                    terminal = self.terminal_events(root)
                    self.assertEqual(len(terminal), 1)
                    self.assertEqual(terminal[0]["status"], status)
                    self.assertEqual(terminal[0]["support_ref"], expected_ref)

    # ---- C: unknown and hostile future messages ---- #

    def test_unknown_hostile_message_is_classified_generically_and_never_echoed(self) -> None:
        error = AppError(self.HOSTILE_MESSAGE, status=PORTAL_LAYOUT_CHANGED, exit_code=20)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            exit_code, stdout = self.run_cli(root, stub_portal(error))

            self.assertEqual(exit_code, 20)
            self.assertEqual(json.loads(stdout)["status"], PORTAL_LAYOUT_CHANGED)

            terminal = self.terminal_events(root)
            self.assertEqual(len(terminal), 1)
            self.assertEqual(terminal[0]["support_ref"], cli.UNCLASSIFIED_SUPPORT_REF)

            log_text = self.log_text(root)
            for fragment in self.HOSTILE_FRAGMENTS:
                self.assertNotIn(fragment, log_text, fragment)
                self.assertNotIn(fragment, stdout, fragment)
            self.assertNotIn(self.HOSTILE_MESSAGE, log_text)
            self.assertNotIn(self.HOSTILE_MESSAGE, stdout)

    def test_unknown_message_never_reaches_the_log_file_name(self) -> None:
        error = AppError(self.HOSTILE_MESSAGE, status=PORTAL_LAYOUT_CHANGED, exit_code=20)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.run_cli(root, stub_portal(error))
            for path in (root / "logs").iterdir():
                for fragment in self.HOSTILE_FRAGMENTS:
                    self.assertNotIn(fragment, path.name)

    # ---- D: the evidence write itself fails ---- #

    def test_failure_to_write_the_terminal_event_preserves_the_canonical_result(self) -> None:
        original_event = cli.SafeLogger.event

        def failing_event(self, phase, status=None, **fields):
            if phase == cli.RUN_FAILED_PHASE:
                raise OSError("synthetic log write failure")
            return original_event(self, phase, status=status, **fields)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cli.SafeLogger.event = failing_event
            try:
                exit_code, stdout = self.run_cli(
                    root,
                    stub_portal(LayoutChangedError("Flutter semantics placeholder remained after activation")),
                )
            finally:
                cli.SafeLogger.event = original_event

            # The lost evidence line must not become a different outcome.
            self.assertEqual(exit_code, 20)
            self.assertEqual(json.loads(stdout)["status"], PORTAL_LAYOUT_CHANGED)
            self.assertEqual(self.terminal_events(root), [])
            self.assertNotIn("placeholder remained", self.log_text(root))
            self.assertNotIn("synthetic log write failure", stdout)

    # ---- E: failing before a logger exists ---- #

    def test_failure_before_the_logger_exists_does_not_invent_a_log(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                exit_code = cli.main(["run", "--config", str(root / "absent.json")])
            stdout = buffer.getvalue()

            self.assertEqual(exit_code, 64)
            self.assertEqual(
                json.loads(stdout),
                {"status": ACTION_REQUIRED, "error_class": "CONFIG_OR_DEPENDENCY"},
            )
            # No log root was established, so none may be fabricated to carry evidence.
            self.assertEqual(list(root.iterdir()), [])
            self.assertNotIn("absent.json", stdout)
            self.assertNotIn("Traceback", stdout)

    # ---- F: the successful path is untouched ---- #

    def test_successful_run_keeps_its_phases_and_adds_no_terminal_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            exit_code, stdout = self.run_cli(root, stub_portal())

            self.assertEqual(exit_code, 0)
            self.assertEqual(json.loads(stdout)["status"], NO_NEW_BILLS)

            phases = self.phases(root)
            self.assertEqual(phases[:2], ["login_start", "login_complete"])
            self.assertEqual(phases[-1], "run_complete")
            self.assertEqual(self.terminal_events(root), [])

    # ---- G: exactly one terminal event per caught AppError ---- #

    def test_one_caught_app_error_produces_exactly_one_terminal_event(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.run_cli(root, stub_portal(LayoutChangedError("login submit dispatch outcome uncertain")))

            phases = self.phases(root)
            self.assertEqual(
                phases.count(cli.RUN_FAILED_PHASE), 1,
                "a single caught AppError must not be recorded twice",
            )
            self.assertNotIn("run_complete", phases)
            self.assertEqual(
                self.terminal_events(root)[0]["support_ref"],
                "EG_LOGIN_SUBMIT_DISPATCH_UNCERTAIN",
            )


class SupportReferenceContractTests(unittest.TestCase):
    """The reference vocabulary itself must stay bounded and disclosure-free."""

    IDENTIFIER = re.compile(r"\A[A-Z][A-Z0-9_]{0,63}\Z")

    def test_every_reference_is_a_bounded_ascii_identifier(self) -> None:
        for message, ref in cli.SUPPORT_REFS_BY_MESSAGE.items():
            with self.subTest(ref=ref):
                self.assertRegex(ref, self.IDENTIFIER)
                self.assertTrue(ref.isascii())
                # A reference must be a code, not a restatement of the message.
                self.assertNotIn(ref.casefold(), message.casefold())
        self.assertRegex(cli.UNCLASSIFIED_SUPPORT_REF, self.IDENTIFIER)

    def test_known_messages_map_to_distinct_non_generic_references(self) -> None:
        refs = list(cli.SUPPORT_REFS_BY_MESSAGE.values())
        self.assertEqual(len(refs), len(set(refs)), "each known failure needs its own reference")
        self.assertNotIn(cli.UNCLASSIFIED_SUPPORT_REF, refs)

    def test_retired_references_stay_mapped_and_stay_out_of_the_live_vocabulary(self) -> None:
        """A retired reference reads old evidence; it never classifies new work.

        Keeping the mapping is what lets an operator interpret a log written
        before the login steps were told apart. Declaring it retired is what
        stops a future step from quietly reusing the coarse reference instead
        of earning its own.
        """
        committed = set(cli.SUPPORT_REFS_BY_MESSAGE.values())
        self.assertTrue(cli.RETIRED_SUPPORT_REFS.issubset(committed))
        self.assertIn("EG_LOGIN_REQUIRED_CONTROL_UNRESOLVED", cli.RETIRED_SUPPORT_REFS)
        self.assertIn("EG_LOGIN_SUBMIT_FAILED", cli.RETIRED_SUPPORT_REFS)
        # DL-XB-141-AUTH-LANDING-NAV-SEPARATION-G2-001. Billing Manager is no
        # longer an authentication oracle, so no login step waits on it.
        self.assertIn("EG_LOGIN_BILLING_MANAGER_WAIT_FAILED", cli.RETIRED_SUPPORT_REFS)
        for ref in cli.RETIRED_SUPPORT_REFS:
            with self.subTest(ref=ref):
                self.assertRegex(ref, self.IDENTIFIER)
        # The per-step references that replaced it are all live, and distinct.
        replacements = {
            "EG_LOGIN_NAVIGATION_FAILED",
            "EG_LOGIN_SEMANTICS_ACTIVATION_DISPATCH_FAILED",
            "EG_LOGIN_ENTRY_CLICK_FAILED",
            "EG_LOGIN_USERNAME_FILL_FAILED",
            "EG_LOGIN_PASSWORD_FILL_FAILED",
            "EG_LOGIN_SUBMIT_NOT_APPEAR",
            "EG_LOGIN_SUBMIT_AMBIGUOUS",
            "EG_LOGIN_SUBMIT_NOT_READY",
            "EG_LOGIN_SUBMIT_UNRESOLVED",
            "EG_LOGIN_SUBMIT_DISPATCH_UNCERTAIN",
            # What replaced the retired Billing Manager login wait: the login
            # half now names the authentication contract, and the navigation
            # half names the business route separately -- since DL-XB-199 the
            # live EB Bill tab rather than the retired Billing Manager link.
            "EG_LOGIN_AUTHENTICATION_UNPROVED",
            "EG_NAV_EB_BILL_TAB_NOT_READY",
        }
        self.assertTrue(replacements.issubset(committed))
        self.assertTrue(replacements.isdisjoint(cli.RETIRED_SUPPORT_REFS))

    def test_the_retired_billing_manager_wait_stays_readable_but_unreachable(self) -> None:
        """Old evidence still reads; no current build can record it again."""
        error = LayoutChangedError("Billing Manager entry did not appear after login")
        self.assertEqual(
            cli.support_ref_for(error), "EG_LOGIN_BILLING_MANAGER_WAIT_FAILED"
        )
        self.assertIn("EG_LOGIN_BILLING_MANAGER_WAIT_FAILED", cli.RETIRED_SUPPORT_REFS)
        self.assertNotIn(
            "EG_LOGIN_BILLING_MANAGER_WAIT_FAILED", cli.NAVIGATION_SUPPORT_REFS
        )

    def test_the_navigation_half_is_declared_mapped_and_separate(self) -> None:
        """Business navigation has its own references, disjoint from login."""
        committed = set(cli.SUPPORT_REFS_BY_MESSAGE.values())
        self.assertTrue(cli.NAVIGATION_SUPPORT_REFS.issubset(committed))
        self.assertTrue(
            cli.NAVIGATION_SUPPORT_REFS.isdisjoint(cli.RETIRED_SUPPORT_REFS)
        )
        self.assertEqual(
            cli.NAVIGATION_SUPPORT_REFS,
            {
                # DL-XB-199 (G2-076). The live single surface: the exact EB
                # Bill tab, the account witness, one Search and the one results
                # table. Each is reachable only from the production inventory.
                "EG_NAV_EB_BILL_TAB_NOT_READY",
                "EG_NAV_EB_BILL_TAB_DISPATCH_UNCERTAIN",
                "EG_NAV_EB_BILL_TAB_UNPROVED",
                "EG_NAV_ACCOUNT_WITNESS_UNPROVED",
                "EG_NAV_ACCOUNT_WITNESS_AMBIGUOUS",
                "EG_NAV_SEARCH_NOT_READY",
                "EG_NAV_SEARCH_DISPATCH_UNCERTAIN",
                "EG_NAV_PAGE_TOPOLOGY",
                "EG_NAV_RESULTS_UNSETTLED",
                "EG_NAV_RESULTS_HEADER_ONLY",
                "EG_NAV_RESULTS_PAGINATION_PRESENT",
                "EG_NAV_RESULTS_ROWCOUNT_CONTRADICTORY",
                "EG_NAV_RESULTS_ROW_IDENTITY_INVALID",
                "EG_NAV_RESULTS_SAFETY_CEILING",
                "EG_NAV_RESULTS_INVENTORY_CONSUMED",
            },
        )
        self.assertTrue(cli.NAVIGATION_SUPPORT_REFS.isdisjoint(cli.DIAGNOSTIC_EMS_ENTRY_SUPPORT_REFS))
        self.assertTrue(
            cli.NAVIGATION_SUPPORT_REFS.isdisjoint(cli.NAVIGATION_DIAGNOSTIC_ALLOWED_SUPPORT_REFS),
            "no production reference can appear in a navigation diagnostic document",
        )
        for ref in cli.NAVIGATION_SUPPORT_REFS:
            with self.subTest(ref=ref):
                self.assertRegex(ref, self.IDENTIFIER)
                self.assertTrue(
                    ref.startswith("EG_NAV_"),
                    "a navigation failure never borrows the login vocabulary",
                )

    def test_the_ems_entry_references_are_mapped_exactly_and_stay_navigation(self) -> None:
        """The application entry has its own two references, and no others.

        Since DL-XB-199 production never actuates EMS, so only the separate
        navigation diagnostic's one EMS dispatch can raise them.
        """
        for message, ref in (
            (
                "EMS application entry control is not ready",
                "EG_NAV_EMS_ENTRY_NOT_READY",
            ),
            (
                "EMS application entry dispatch outcome uncertain",
                "EG_NAV_EMS_ENTRY_DISPATCH_UNCERTAIN",
            ),
        ):
            with self.subTest(ref=ref):
                self.assertEqual(
                    cli.support_ref_for(LayoutChangedError(message)), ref
                )
                self.assertIn(ref, cli.DIAGNOSTIC_EMS_ENTRY_SUPPORT_REFS)
                self.assertIn(ref, cli.NAVIGATION_DIAGNOSTIC_ALLOWED_SUPPORT_REFS)
                self.assertNotIn(ref, cli.NAVIGATION_SUPPORT_REFS)
                self.assertNotIn(ref, cli.RETIRED_SUPPORT_REFS)
                self.assertFalse(ref.startswith("EG_LOGIN_"))
        # The wording is owned by portal.py, so a reword there fails here
        # rather than silently degrading to the generic reference.
        self.assertEqual(
            portal_module.NAV_EMS_ENTRY_NOT_READY_MESSAGE,
            "EMS application entry control is not ready",
        )
        self.assertEqual(
            portal_module.NAV_EMS_ENTRY_UNCERTAIN_MESSAGE,
            "EMS application entry dispatch outcome uncertain",
        )

    def test_the_retired_link_route_references_stay_readable_but_unreachable(self) -> None:
        """DL-XB-199 retired the Billing Manager / EB Bill link route."""
        retired = {
            "Billing Manager navigation control is not ready": "EG_NAV_BILLING_MANAGER_NOT_READY",
            "Billing Manager navigation dispatch outcome uncertain": "EG_NAV_BILLING_MANAGER_DISPATCH_UNCERTAIN",
            "EB Bill navigation control is not ready": "EG_NAV_EB_BILL_NOT_READY",
            "EB Bill navigation dispatch outcome uncertain": "EG_NAV_EB_BILL_DISPATCH_UNCERTAIN",
            "EB Bill results route was not proven": "EG_NAV_RESULTS_ROUTE_UNPROVED",
        }
        for message, ref in retired.items():
            with self.subTest(ref=ref):
                self.assertEqual(cli.support_ref_for(LayoutChangedError(message)), ref)
                self.assertIn(ref, cli.RETIRED_SUPPORT_REFS)
                self.assertNotIn(ref, cli.NAVIGATION_SUPPORT_REFS)
                self.assertNotIn(ref, cli.NAVIGATION_DIAGNOSTIC_ALLOWED_SUPPORT_REFS)
        # The producing constants are gone, so nothing in portal.py can raise them.
        for name in (
            "NAV_BILLING_MANAGER_NOT_READY_MESSAGE",
            "NAV_BILLING_MANAGER_UNCERTAIN_MESSAGE",
            "NAV_EB_BILL_NOT_READY_MESSAGE",
            "NAV_EB_BILL_UNCERTAIN_MESSAGE",
            "NAV_RESULTS_ROUTE_UNPROVED_MESSAGE",
        ):
            self.assertFalse(hasattr(portal_module, name), name)
        source = Path(portal_module.__file__).read_text(encoding="utf-8")
        for message in retired:
            self.assertNotIn(message, source)

    def test_the_navigation_diagnostic_allowlist_is_unchanged(self) -> None:
        """The diagnostic's own allowlist stays exactly what it was."""
        login = {ref for ref in cli.SUPPORT_REFS_BY_MESSAGE.values() if ref.startswith("EG_LOGIN_")}
        self.assertEqual(
            cli.NAVIGATION_DIAGNOSTIC_ALLOWED_SUPPORT_REFS,
            login
            | {
                "EG_NAV_EMS_ENTRY_NOT_READY",
                "EG_NAV_EMS_ENTRY_DISPATCH_UNCERTAIN",
                "EG_NAV_DIAGNOSTIC_PAGE_TOPOLOGY",
                "EG_NAV_DIAGNOSTIC_FRAME_TOPOLOGY",
                "EG_NAV_DIAGNOSTIC_CROSS_ORIGIN",
                "EG_NAV_DIAGNOSTIC_OBSERVATION_UNREADABLE",
                "EG_NAV_DIAGNOSTIC_OUTPUT_REJECTED",
                "EG_LOGIN_DIAGNOSTIC_UNCLASSIFIED",
            },
        )
        self.assertEqual(
            cli.NAVIGATION_DIAGNOSTIC_SUPPORT_REFS,
            {
                "EG_NAV_DIAGNOSTIC_PAGE_TOPOLOGY",
                "EG_NAV_DIAGNOSTIC_FRAME_TOPOLOGY",
                "EG_NAV_DIAGNOSTIC_CROSS_ORIGIN",
                "EG_NAV_DIAGNOSTIC_OBSERVATION_UNREADABLE",
                "EG_NAV_DIAGNOSTIC_OUTPUT_REJECTED",
            },
        )

    def test_historical_submit_message_remains_mapped_but_retired(self) -> None:
        error = LayoutChangedError("login submission did not complete")
        self.assertEqual(cli.support_ref_for(error), "EG_LOGIN_SUBMIT_FAILED")
        self.assertIn("EG_LOGIN_SUBMIT_FAILED", cli.RETIRED_SUPPORT_REFS)

    def test_classification_is_exact_so_a_longer_future_message_stays_generic(self) -> None:
        known = "post-activation Login control did not appear"
        self.assertEqual(
            cli.support_ref_for(LayoutChangedError(known)), "EG_LOGIN_POST_ACTIVATION_NOT_APPEAR"
        )
        for near_miss in (known + " within the configured timeout", "  " + known, known.upper()):
            with self.subTest(near_miss=near_miss):
                self.assertEqual(
                    cli.support_ref_for(LayoutChangedError(near_miss)), cli.UNCLASSIFIED_SUPPORT_REF
                )


# ---- DL-XB-141-RUNTIME-005-SOURCE-DURABILITY-A1: the bounded diagnostic command ---- #
#
# The diagnostic is a separate command with its own closed argument surface, its
# own closed result document, and its own exit codes. These cases hold that it
# cannot be widened by an argument, cannot create a filesystem artefact, and
# cannot leak a private value.

# The same bounded-reference shape SupportReferenceContractTests enforces.
SUPPORT_REFERENCE_PATTERN = re.compile(r"\A[A-Z][A-Z0-9_]{0,63}\Z")

DIAGNOSTIC_SENTINEL_USERNAME = "synthetic-diagnostic-user"
DIAGNOSTIC_SENTINEL_PASSWORD = "synthetic-diagnostic-hunter2"


def diagnostic_witnesses(**overrides):
    """A pre- or post-submit observation in the shape the portal produces."""
    observation = portal_module.unobserved_login_witnesses(
        include_url=overrides.pop("include_url", False)
    )
    observation["hosts"] = {tag: 0 for tag in portal_module.DIAGNOSTIC_HOST_TAGS}
    observation["semantics_placeholder"] = {"count": 0, "present": False}
    for name in ("billing_manager", "username", "password", "ems", "rejection"):
        observation[name] = {"count": 0, "visible": False}
    for name in ("login", "enable_accessibility"):
        observation[name] = {"count": 0, "visible": False, "actionable": False}
    observation["visible_alert"] = False
    if "url_changed" in observation:
        observation["url_changed"] = False
    observation.update(overrides)
    return observation


def diagnostic_portal(
    result=None,
    error: BaseException | None = None,
    recorder: list | None = None,
):
    """A portal class that records how it was constructed and returns a result.

    No Playwright, no browser, no network and no credential: the diagnostic
    contract under test is the CLI's, not the portal's.
    """

    class StubDiagnosticPortal:
        def __init__(self, config, headed: bool = False) -> None:
            self.config = config
            if recorder is not None:
                recorder.append(headed)

        def __enter__(self) -> "StubDiagnosticPortal":
            return self

        def __exit__(self, exc_type, exc, tb) -> None:
            return None

        def login_diagnostic(self):
            if error is not None:
                raise error
            return result

        def login(self) -> None:
            raise AssertionError("the diagnostic must never run the login path")

        def inventory(self, safety_ceiling: int) -> list:
            raise AssertionError("the diagnostic must never reach inventory")

    return StubDiagnosticPortal


def complete_result(
    classification="SEMANTICS_HOST_PRESENT_WITHOUT_APP_CONTROLS",
    authentication_outcome=portal_module.AUTHENTICATION_UNPROVED,
):
    return portal_module.LoginDiagnosticResult(
        classification=classification,
        submit_dispatched=True,
        submit_outcome=portal_module.SUBMIT_DISPATCHED,
        pre_submit=diagnostic_witnesses(),
        post_submit=diagnostic_witnesses(include_url=True),
        failure=None,
        authentication_outcome=authentication_outcome,
    )


class LoginDiagnosticCliTests(unittest.TestCase):
    """The command surface, the closed document, and the exit-code mapping."""

    # ---- argument surface ---- #

    def test_the_diagnostic_accepts_only_a_config_argument(self) -> None:
        args = build_parser().parse_args(["login-diagnostic", "--config", "C:/private/eg.json"])
        self.assertEqual(args.command, "login-diagnostic")
        self.assertEqual(vars(args).keys(), {"command", "config"})

    def test_the_diagnostic_rejects_every_other_argument(self) -> None:
        for extra in (
            ["--headed"],
            ["--archive-root", "C:/private/archive"],
            ["--state-path", "C:/private/state.sqlite3"],
            ["--temp-root", "C:/private/temp"],
            ["--log-root", "C:/private/logs"],
            ["--timeout-seconds", "9"],
            ["--max-attempts", "3"],
            ["--portal-url", "http://example.invalid"],
            ["extra-positional"],
        ):
            with self.subTest(extra=extra):
                with self.assertRaises(ConfigError):
                    build_parser().parse_args(
                        ["login-diagnostic", "--config", "C:/private/eg.json", *extra]
                    )

    def test_the_diagnostic_requires_its_config_argument(self) -> None:
        with self.assertRaises(ConfigError):
            build_parser().parse_args(["login-diagnostic"])

    def test_run_and_list_keep_their_existing_option_surface(self) -> None:
        """The new command must not have narrowed the two established ones."""
        for command in ("run", "list"):
            with self.subTest(command=command):
                args = build_parser().parse_args(
                    [command, "--config", "C:/private/eg.json", "--headed"]
                )
                self.assertTrue(args.headed)

    def test_the_command_allowlist_keeps_existing_operations_and_adds_the_direct_diagnostic(self) -> None:
        actions = [
            action
            for action in build_parser()._subparsers._group_actions
            if hasattr(action, "choices")
        ]
        self.assertEqual(
            list(actions[0].choices),
            [
                "run",
                "list",
                "login-diagnostic",
                "navigation-diagnostic",
                "download-preflight-diagnostic",
                "migrate-state",
                "plan",
                "status",
                "acquire",
                "drive-intent",
                "drive-upload",
                "drive-reconcile",
                "deliver",
                "drive-bind",
            ],
        )

    # ---- the run itself ---- #

    def write_diagnostic_config(self, root: Path) -> Path:
        (root / "archive").mkdir()
        config_path = root / "config.json"
        config_path.write_text(
            json.dumps(
                {
                    # Never contacted: every case replaces the portal class.
                    "portal_url": "http://127.0.0.1:1/synthetic",
                    "account_identity": "SYNTHETIC-INTENDED-ACCOUNT",
                    "archive_root": str(root / "archive"),
                    "state_path": str(root / "state" / "state.sqlite3"),
                    "temp_root": str(root / "temp"),
                    "log_root": str(root / "logs"),
                    "timeout_seconds": 5,
                    "max_attempts": 2,
                    "inventory_safety_ceiling": 50,
                }
            ),
            encoding="utf-8",
        )
        return config_path

    def run_diagnostic(self, root: Path, portal_cls, config_path: Path | None = None):
        if config_path is None:
            config_path = self.write_diagnostic_config(root)
        original = cli.PlaywrightPortal
        cli.PlaywrightPortal = portal_cls
        out = io.StringIO()
        err = io.StringIO()
        environment = {
            "ENERGYGRID_USERNAME": DIAGNOSTIC_SENTINEL_USERNAME,
            "ENERGYGRID_PASSWORD": DIAGNOSTIC_SENTINEL_PASSWORD,
        }
        previous = {name: os.environ.get(name) for name in environment}
        os.environ.update(environment)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                exit_code = cli.main(["login-diagnostic", "--config", str(config_path)])
        finally:
            cli.PlaywrightPortal = original
            for name, value in previous.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
        return exit_code, out.getvalue(), err.getvalue()

    def test_the_portal_is_always_constructed_headed(self) -> None:
        recorder: list = []
        with tempfile.TemporaryDirectory() as name:
            exit_code, _out, _err = self.run_diagnostic(
                Path(name), diagnostic_portal(complete_result(), recorder=recorder)
            )
        self.assertEqual(exit_code, 0)
        self.assertEqual(recorder, [True], "headed is a property, not a choice")

    def test_the_diagnostic_creates_no_filesystem_artefact(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            config_path = self.write_diagnostic_config(root)
            before = sorted(path.relative_to(root).as_posix() for path in root.rglob("*"))
            self.run_diagnostic(root, diagnostic_portal(complete_result()), config_path)
            after = sorted(path.relative_to(root).as_posix() for path in root.rglob("*"))
        self.assertEqual(before, after, "no state, log, temp or archive artefact")
        for absent in ("logs", "temp", "state"):
            self.assertNotIn(absent, after)

    def test_the_run_path_machinery_is_unreachable(self) -> None:
        """Preflight, the logger, temp cleanup, the state store and reconcile never run."""

        def explode(*_args, **_kwargs):
            raise AssertionError("the diagnostic reached the run path")

        with tempfile.TemporaryDirectory() as name:
            with mock.patch.object(cli, "SafeLogger", explode), \
                    mock.patch.object(cli, "StateStore", explode), \
                    mock.patch.object(cli, "cleanup_stale_owned_temp", explode), \
                    mock.patch.object(cli, "reconcile_inventory", explode), \
                    mock.patch.object(RuntimeConfig, "preflight", explode):
                exit_code, out, _err = self.run_diagnostic(
                    Path(name), diagnostic_portal(complete_result())
                )
        self.assertEqual(exit_code, 0)
        self.assertEqual(json.loads(out)["status"], cli.DIAGNOSTIC_COMPLETE)

    # ---- the document ---- #

    def document(self, out: str) -> dict:
        self.assertEqual(len(out.strip().splitlines()), 1, "exactly one document")
        return json.loads(out)

    def test_a_classified_run_is_complete_and_exits_zero(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            exit_code, out, _err = self.run_diagnostic(
                Path(name), diagnostic_portal(complete_result())
            )
        document = self.document(out)
        self.assertEqual(exit_code, 0)
        self.assertEqual(document["schema"], "energygrid.login_diagnostic.v2")
        self.assertEqual(document["status"], "DIAGNOSTIC_COMPLETE")
        self.assertEqual(
            document["classification"], "SEMANTICS_HOST_PRESENT_WITHOUT_APP_CONTROLS"
        )
        # A historical shell classification is diagnostically complete and
        # still says nothing about authentication.
        self.assertEqual(document["authentication_outcome"], "AUTHENTICATION_UNPROVED")
        self.assertEqual(document["navigation_status"], "NOT_TESTED")
        self.assertIs(document["submit_dispatched"], True)
        self.assertEqual(document["submit_outcome"], "DISPATCHED")
        self.assertNotIn("support_ref", document, "a complete result carries no reference")
        self.assertEqual(
            set(document),
            {
                "schema",
                "status",
                "classification",
                "authentication_outcome",
                "navigation_status",
                "submit_dispatched",
                "submit_outcome",
                "pre_submit",
                "post_submit",
            },
        )

    # ---- DL-XB-141-AUTH-LANDING-NAV-SEPARATION-G2-001: the v2 additions ---- #

    def test_the_active_schema_is_v2_and_v1_is_historical_only(self) -> None:
        """v1 stays readable as documentation; no build emits it."""
        self.assertEqual(cli.LOGIN_DIAGNOSTIC_SCHEMA, "energygrid.login_diagnostic.v2")
        self.assertIn(
            "energygrid.login_diagnostic.v1", cli.HISTORICAL_LOGIN_DIAGNOSTIC_SCHEMAS
        )
        self.assertNotIn(
            cli.LOGIN_DIAGNOSTIC_SCHEMA, cli.HISTORICAL_LOGIN_DIAGNOSTIC_SCHEMAS
        )
        with tempfile.TemporaryDirectory() as name:
            _exit_code, out, _err = self.run_diagnostic(
                Path(name), diagnostic_portal(complete_result())
            )
        for historical in cli.HISTORICAL_LOGIN_DIAGNOSTIC_SCHEMAS:
            self.assertNotIn(historical, out)

    def test_a_clean_authenticated_landing_is_reported_as_authenticated(self) -> None:
        result = complete_result(
            "AUTHENTICATED_LANDING_PROVEN",
            authentication_outcome=portal_module.AUTHENTICATED,
        )
        with tempfile.TemporaryDirectory() as name:
            exit_code, out, _err = self.run_diagnostic(
                Path(name), diagnostic_portal(result)
            )
        document = self.document(out)
        self.assertEqual(exit_code, 0)
        self.assertEqual(document["classification"], "AUTHENTICATED_LANDING_PROVEN")
        self.assertEqual(document["authentication_outcome"], "AUTHENTICATED")
        self.assertEqual(document["navigation_status"], "NOT_TESTED")

    def test_a_clean_rejection_is_reported_as_rejected(self) -> None:
        result = complete_result(
            "VISIBLE_ALERT", authentication_outcome=portal_module.REJECTED
        )
        with tempfile.TemporaryDirectory() as name:
            exit_code, out, _err = self.run_diagnostic(
                Path(name), diagnostic_portal(result)
            )
        document = self.document(out)
        self.assertEqual(exit_code, 0)
        self.assertEqual(document["classification"], "VISIBLE_ALERT")
        self.assertEqual(document["authentication_outcome"], "REJECTED")

    def test_the_authentication_outcome_vocabulary_is_closed(self) -> None:
        """Exactly three values, and an unauthorised one is never emitted."""
        self.assertEqual(
            portal_module.AUTHENTICATION_OUTCOMES,
            ("AUTHENTICATED", "REJECTED", "AUTHENTICATION_UNPROVED"),
        )
        for outcome in portal_module.AUTHENTICATION_OUTCOMES:
            with self.subTest(outcome=outcome):
                document = cli.login_diagnostic_document(
                    status=cli.DIAGNOSTIC_COMPLETE,
                    classification="VISIBLE_ALERT",
                    submit_dispatched=True,
                    submit_outcome=portal_module.SUBMIT_DISPATCHED,
                    pre_submit=diagnostic_witnesses(),
                    post_submit=diagnostic_witnesses(include_url=True),
                    authentication_outcome=outcome,
                )
                self.assertEqual(document["authentication_outcome"], outcome)
        rogue = complete_result(authentication_outcome="SOME_FUTURE_OUTCOME")
        with tempfile.TemporaryDirectory() as name:
            _exit_code, out, _err = self.run_diagnostic(
                Path(name), diagnostic_portal(rogue)
            )
        document = self.document(out)
        self.assertEqual(document["authentication_outcome"], "AUTHENTICATION_UNPROVED")
        self.assertNotIn("SOME_FUTURE_OUTCOME", out)

    def test_navigation_is_never_tested_on_any_emitted_document(self) -> None:
        """The invariant holds on every result shape the command can emit."""
        cases = (
            diagnostic_portal(complete_result()),
            diagnostic_portal(complete_result(None)),
            diagnostic_portal(error=LoginError("portal rejected the login")),
            diagnostic_portal(
                error=DependencyError("Playwright Python is not installed")
            ),
            diagnostic_portal(error=RuntimeError("unmapped future failure")),
        )
        for portal_cls in cases:
            with self.subTest(portal=portal_cls):
                with tempfile.TemporaryDirectory() as name:
                    _exit_code, out, _err = self.run_diagnostic(Path(name), portal_cls)
                document = self.document(out)
                self.assertEqual(document["navigation_status"], "NOT_TESTED")
                self.assertIn(
                    document["authentication_outcome"],
                    portal_module.AUTHENTICATION_OUTCOMES,
                )

    def test_every_accepted_classification_is_emitted_verbatim(self) -> None:
        for classification in portal_module.LOGIN_DIAGNOSTIC_CLASSIFICATIONS:
            with self.subTest(classification=classification):
                with tempfile.TemporaryDirectory() as name:
                    exit_code, out, _err = self.run_diagnostic(
                        Path(name), diagnostic_portal(complete_result(classification))
                    )
                document = self.document(out)
                self.assertEqual(exit_code, 0)
                self.assertEqual(document["classification"], classification)
                self.assertEqual(document["status"], "DIAGNOSTIC_COMPLETE")

    def test_an_unclassified_run_fails_closed_with_its_own_reference(self) -> None:
        unclassified = portal_module.LoginDiagnosticResult(
            classification=None,
            submit_dispatched=True,
            submit_outcome=portal_module.SUBMIT_DISPATCH_UNCERTAIN,
            pre_submit=diagnostic_witnesses(),
            post_submit=diagnostic_witnesses(include_url=True),
            failure=None,
        )
        with tempfile.TemporaryDirectory() as name:
            exit_code, out, _err = self.run_diagnostic(
                Path(name), diagnostic_portal(unclassified)
            )
        document = self.document(out)
        self.assertEqual(exit_code, 20)
        self.assertEqual(document["status"], ACTION_REQUIRED)
        self.assertIsNone(document["classification"])
        self.assertEqual(document["submit_outcome"], "DISPATCH_UNCERTAIN")
        self.assertEqual(document["support_ref"], "EG_LOGIN_DIAGNOSTIC_UNCLASSIFIED")

    def test_an_unauthorised_classification_is_never_emitted(self) -> None:
        """The emitted vocabulary stays closed even against an unknown value."""
        rogue = complete_result("SOME_FUTURE_CLASSIFICATION")
        with tempfile.TemporaryDirectory() as name:
            exit_code, out, _err = self.run_diagnostic(Path(name), diagnostic_portal(rogue))
        document = self.document(out)
        self.assertEqual(exit_code, 20)
        self.assertIsNone(document["classification"])
        self.assertNotIn("SOME_FUTURE_CLASSIFICATION", out)

    def test_a_pre_dispatch_failure_reports_its_step_reference(self) -> None:
        failed = portal_module.LoginDiagnosticResult(
            classification=None,
            submit_dispatched=False,
            submit_outcome=portal_module.SUBMIT_NOT_DISPATCHED,
            pre_submit=diagnostic_witnesses(),
            post_submit=diagnostic_witnesses(include_url=True),
            failure=LayoutChangedError("login submit control did not appear"),
        )
        with tempfile.TemporaryDirectory() as name:
            exit_code, out, _err = self.run_diagnostic(Path(name), diagnostic_portal(failed))
        document = self.document(out)
        self.assertEqual(exit_code, 20)
        self.assertIs(document["submit_dispatched"], False)
        self.assertEqual(document["submit_outcome"], "NOT_DISPATCHED")
        self.assertEqual(document["support_ref"], "EG_LOGIN_SUBMIT_NOT_APPEAR")

    def test_a_raised_application_error_still_emits_one_bounded_document(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            exit_code, out, _err = self.run_diagnostic(
                Path(name),
                diagnostic_portal(error=LoginError("runtime credentials are unavailable")),
            )
        document = self.document(out)
        self.assertEqual(exit_code, 20)
        self.assertEqual(document["status"], ACTION_REQUIRED)
        self.assertEqual(document["support_ref"], "EG_LOGIN_CREDENTIALS_UNAVAILABLE")
        self.assertEqual(document["submit_outcome"], "NOT_DISPATCHED")

    def test_a_dependency_failure_is_a_contract_failure(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            exit_code, out, _err = self.run_diagnostic(
                Path(name),
                diagnostic_portal(error=DependencyError("Playwright Python is not installed")),
            )
        document = self.document(out)
        self.assertEqual(exit_code, 64)
        self.assertEqual(document["schema"], "energygrid.login_diagnostic.v2")
        self.assertEqual(document["status"], ACTION_REQUIRED)
        self.assertEqual(document["authentication_outcome"], "AUTHENTICATION_UNPROVED")
        self.assertEqual(document["navigation_status"], "NOT_TESTED")

    def test_an_unreadable_configuration_is_a_contract_failure(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            missing = root / "absent.json"
            exit_code, out, _err = self.run_diagnostic(
                root, diagnostic_portal(complete_result()), missing
            )
        document = self.document(out)
        self.assertEqual(exit_code, 64)
        self.assertEqual(document["status"], ACTION_REQUIRED)
        self.assertIsNone(document["classification"])

    def test_the_diagnostic_never_returns_the_retryable_code(self) -> None:
        """`10` belongs to the download and network band, which is unreachable here."""
        cases = (
            diagnostic_portal(complete_result()),
            diagnostic_portal(error=LoginError("runtime credentials are unavailable")),
            diagnostic_portal(error=DownloadError("browser download failed")),
        )
        for index, portal_cls in enumerate(cases):
            with self.subTest(case=index):
                with tempfile.TemporaryDirectory() as name:
                    exit_code, _out, _err = self.run_diagnostic(Path(name), portal_cls)
                self.assertIn(exit_code, (0, 20, 64))
                self.assertNotEqual(exit_code, 10)

    # ---- privacy ---- #

    def test_no_private_or_free_form_value_reaches_the_document(self) -> None:
        hostile = portal_module.LoginDiagnosticResult(
            classification=None,
            submit_dispatched=False,
            submit_outcome=portal_module.SUBMIT_NOT_DISPATCHED,
            pre_submit=diagnostic_witnesses(),
            post_submit=diagnostic_witnesses(include_url=True),
            failure=LayoutChangedError(
                "unmapped future failure: password=hunter2 at "
                "https://portal.example.invalid/session for SYNTHETIC-INTENDED-ACCOUNT"
            ),
        )
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            exit_code, out, err = self.run_diagnostic(root, diagnostic_portal(hostile))
            emitted = out + err
            self.assertNotIn(str(root), emitted)
        document = self.document(out)
        self.assertEqual(exit_code, 20)
        self.assertEqual(document["support_ref"], cli.UNCLASSIFIED_SUPPORT_REF)
        for fragment in (
            "hunter2",
            "https://",
            "portal.example.invalid",
            "SYNTHETIC-INTENDED-ACCOUNT",
            "unmapped future failure",
            DIAGNOSTIC_SENTINEL_USERNAME,
            DIAGNOSTIC_SENTINEL_PASSWORD,
        ):
            with self.subTest(fragment=fragment):
                self.assertNotIn(fragment, emitted)

    def test_the_sentinel_credentials_never_reach_any_output_surface(self) -> None:
        for portal_cls in (
            diagnostic_portal(complete_result()),
            diagnostic_portal(error=LoginError("portal rejected the login")),
        ):
            with tempfile.TemporaryDirectory() as name:
                _exit_code, out, err = self.run_diagnostic(Path(name), portal_cls)
            for fragment in (DIAGNOSTIC_SENTINEL_USERNAME, DIAGNOSTIC_SENTINEL_PASSWORD):
                with self.subTest(fragment=fragment):
                    self.assertNotIn(fragment, out + err)

    def test_every_document_value_is_an_identifier_a_count_or_a_boolean(self) -> None:
        allowed = set(portal_module.LOGIN_DIAGNOSTIC_CLASSIFICATIONS) | {
            cli.LOGIN_DIAGNOSTIC_SCHEMA,
            cli.DIAGNOSTIC_COMPLETE,
            cli.NAVIGATION_NOT_TESTED,
            ACTION_REQUIRED,
            *portal_module.SUBMIT_OUTCOMES,
            *portal_module.AUTHENTICATION_OUTCOMES,
        }
        with tempfile.TemporaryDirectory() as name:
            _exit_code, out, _err = self.run_diagnostic(
                Path(name), diagnostic_portal(complete_result())
            )
        document = self.document(out)

        def check(value) -> None:
            if isinstance(value, dict):
                for item in value.values():
                    check(item)
                return
            if isinstance(value, str):
                self.assertTrue(
                    value in allowed or SUPPORT_REFERENCE_PATTERN.match(value),
                    "%r is neither a closed identifier nor a bounded reference" % value,
                )
                return
            self.assertIsInstance(value, (bool, int, type(None)))

        check(document)

    # ---- the unexpected-exception boundary ---- #

    def test_an_unexpected_exception_still_emits_one_bounded_document(self) -> None:
        """The last resort is a closed document, never a traceback and exit 1."""
        hostile = RuntimeError(
            "synthetic private hostile value: password=hunter2 at "
            "https://portal.example.invalid/session for SYNTHETIC-INTENDED-ACCOUNT"
        )
        with tempfile.TemporaryDirectory() as name:
            exit_code, out, err = self.run_diagnostic(
                Path(name), diagnostic_portal(error=hostile)
            )
        document = self.document(out)
        self.assertEqual(exit_code, 20)
        self.assertEqual(document["status"], ACTION_REQUIRED)
        self.assertIsNone(document["classification"])
        self.assertIs(document["submit_dispatched"], False)
        self.assertEqual(
            document["submit_outcome"], portal_module.SUBMIT_NOT_DISPATCHED
        )
        self.assertEqual(document["support_ref"], cli.UNCLASSIFIED_SUPPORT_REF)
        self.assertEqual(
            document["pre_submit"], portal_module.unobserved_login_witnesses()
        )
        self.assertEqual(
            document["post_submit"],
            portal_module.unobserved_login_witnesses(include_url=True),
        )
        self.assertEqual(err, "", "no traceback, and no stderr surface at all")
        for fragment in (
            "synthetic private hostile value",
            "hunter2",
            "https://",
            "portal.example.invalid",
            "SYNTHETIC-INTENDED-ACCOUNT",
            "Traceback",
            "RuntimeError",
            DIAGNOSTIC_SENTINEL_USERNAME,
            DIAGNOSTIC_SENTINEL_PASSWORD,
        ):
            with self.subTest(fragment=fragment):
                self.assertNotIn(fragment, out + err)

    def test_process_control_is_never_converted_into_a_diagnostic_result(self) -> None:
        """`KeyboardInterrupt` and `SystemExit` are process control, not an outcome."""
        for raised in (KeyboardInterrupt(), SystemExit(3)):
            with self.subTest(raised=type(raised).__name__):
                with tempfile.TemporaryDirectory() as name:
                    with self.assertRaises(type(raised)):
                        self.run_diagnostic(
                            Path(name), diagnostic_portal(error=raised)
                        )

    def test_the_boundary_leaves_no_document_behind_when_it_propagates(self) -> None:
        """A propagated interrupt must not also have emitted a result."""
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            config_path = self.write_diagnostic_config(root)
            out = io.StringIO()
            err = io.StringIO()
            original = cli.PlaywrightPortal
            cli.PlaywrightPortal = diagnostic_portal(error=KeyboardInterrupt())
            try:
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    with self.assertRaises(KeyboardInterrupt):
                        cli.main(["login-diagnostic", "--config", str(config_path)])
            finally:
                cli.PlaywrightPortal = original
        self.assertEqual(out.getvalue(), "", "no document is emitted for an interrupt")
        self.assertEqual(err.getvalue(), "")

    def test_the_diagnostic_reference_is_a_bounded_ascii_identifier(self) -> None:
        reference = cli.DIAGNOSTIC_UNCLASSIFIED_SUPPORT_REF
        self.assertEqual(reference, "EG_LOGIN_DIAGNOSTIC_UNCLASSIFIED")
        self.assertRegex(reference, SUPPORT_REFERENCE_PATTERN)
        self.assertTrue(reference.isascii())
        self.assertNotIn(reference, cli.SUPPORT_REFS_BY_MESSAGE.values())
        self.assertNotIn(reference, cli.RETIRED_SUPPORT_REFS)


def navigation_document_control(
    role: str,
    name: str,
    *,
    count: int | str | None = 0,
    visible: bool | None = False,
    enabled: bool | None = False,
    trial_actionable: bool | None = False,
) -> dict:
    return {
        "role": role,
        "name": name,
        "count": count,
        "visible": visible,
        "enabled": enabled,
        "trial_actionable": trial_actionable,
    }


def navigation_document_pre_ems() -> dict:
    return {
        "context_pages": 1,
        "bound_page_frames": 1,
        "ems": navigation_document_control(
            "button", "EMS", count=1, visible=True, enabled=True, trial_actionable=True
        ),
    }


def navigation_document_post_ems() -> dict:
    controls = {
        key: navigation_document_control(role, name)
        for role, name, key in portal_module.NAVIGATION_DIAGNOSTIC_CONTROL_SPECS
    }
    controls["link_billing_manager"] = navigation_document_control(
        "link", "Billing Manager", count=1, visible=True, enabled=True, trial_actionable=True
    )
    return {
        "context_pages": 1,
        "bound_page_frames": 1,
        "route_changed": True,
        "same_origin": True,
        "eb_bill_route_proven": False,
        "controls": controls,
    }


def navigation_complete_result(
    result: str = portal_module.NAVIGATION_DIAGNOSTIC_POST_EMS_BILLING_MANAGER_LINK_READY,
) -> portal_module.NavigationDiagnosticResult:
    return portal_module.NavigationDiagnosticResult(
        result=result,
        status=portal_module.NAVIGATION_DIAGNOSTIC_COMPLETE_STATE,
        authentication_proven=True,
        ems_dispatch_attempted=True,
        ems_dispatch_uncertain=False,
        pre_ems=navigation_document_pre_ems(),
        post_ems=navigation_document_post_ems(),
    )


def navigation_diagnostic_portal(
    result: portal_module.NavigationDiagnosticResult | None = None,
    error: BaseException | None = None,
    recorder: list[bool] | None = None,
):
    class StubNavigationDiagnosticPortal:
        def __init__(self, config, headed: bool = False) -> None:
            self.config = config
            if recorder is not None:
                recorder.append(headed)

        def __enter__(self) -> "StubNavigationDiagnosticPortal":
            return self

        def __exit__(self, exc_type, exc, tb) -> None:
            return None

        def navigation_diagnostic(self):
            if error is not None:
                raise error
            return result

        def login(self) -> None:
            raise AssertionError("CLI must call the diagnostic handler, not login directly")

        def inventory(self, *_args, **_kwargs):
            raise AssertionError("navigation diagnostic reached inventory")

        def download(self, *_args, **_kwargs):
            raise AssertionError("navigation diagnostic reached download")

    return StubNavigationDiagnosticPortal


class NavigationDiagnosticCliTests(unittest.TestCase):
    def write_config(self, root: Path) -> Path:
        (root / "archive").mkdir()
        config_path = root / "config.json"
        config_path.write_text(
            json.dumps(
                {
                    "portal_url": "http://127.0.0.1:1/synthetic",
                    "account_identity": "SYNTHETIC-INTENDED-ACCOUNT",
                    "archive_root": str(root / "archive"),
                    "state_path": str(root / "state" / "state.sqlite3"),
                    "temp_root": str(root / "temp"),
                    "log_root": str(root / "logs"),
                    "timeout_seconds": 5,
                    "max_attempts": 2,
                    "inventory_safety_ceiling": 50,
                }
            ),
            encoding="utf-8",
        )
        return config_path

    def run_navigation(self, root: Path, portal_cls, config_path: Path | None = None):
        config_path = config_path or self.write_config(root)
        original = cli.PlaywrightPortal
        cli.PlaywrightPortal = portal_cls
        out = io.StringIO()
        err = io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                exit_code = main(["navigation-diagnostic", "--config", str(config_path)])
        finally:
            cli.PlaywrightPortal = original
        return exit_code, out.getvalue(), err.getvalue()

    @staticmethod
    def document(output: str) -> dict:
        lines = output.strip().splitlines()
        if len(lines) != 1:
            raise AssertionError(f"expected one JSON document, got {len(lines)}")
        return json.loads(lines[0])

    def test_the_new_command_accepts_only_config_and_is_fixed_headed(self) -> None:
        args = build_parser().parse_args(
            ["navigation-diagnostic", "--config", "C:/private/eg.json"]
        )
        self.assertEqual(vars(args).keys(), {"command", "config"})
        for extra in (
            ["--headed"],
            ["--archive-root", "C:/private/archive"],
            ["--timeout-seconds", "9"],
            ["extra-positional"],
        ):
            with self.subTest(extra=extra):
                with self.assertRaises(ConfigError):
                    build_parser().parse_args(
                        ["navigation-diagnostic", "--config", "C:/private/eg.json", *extra]
                    )
        recorder: list[bool] = []
        with tempfile.TemporaryDirectory() as name:
            exit_code, _out, _err = self.run_navigation(
                Path(name), navigation_diagnostic_portal(navigation_complete_result(), recorder=recorder)
            )
        self.assertEqual(exit_code, 0)
        self.assertEqual(recorder, [True])

    def test_the_early_branch_never_runs_production_preflight_or_state_machinery(self) -> None:
        def explode(*_args, **_kwargs):
            raise AssertionError("navigation diagnostic reached production run machinery")

        with tempfile.TemporaryDirectory() as name:
            with mock.patch.object(cli, "SafeLogger", explode), \
                    mock.patch.object(cli, "StateStore", explode), \
                    mock.patch.object(cli, "cleanup_stale_owned_temp", explode), \
                    mock.patch.object(cli, "reconcile_inventory", explode), \
                    mock.patch.object(RuntimeConfig, "preflight", explode):
                exit_code, out, err = self.run_navigation(
                    Path(name), navigation_diagnostic_portal(navigation_complete_result())
                )
        self.assertEqual(exit_code, 0)
        self.assertEqual(err, "")
        self.assertEqual(self.document(out)["status"], "COMPLETE")

    def test_a_complete_document_has_the_fixed_schema_and_exits_zero(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            exit_code, out, err = self.run_navigation(
                Path(name), navigation_diagnostic_portal(navigation_complete_result())
            )
        document = self.document(out)
        self.assertEqual(exit_code, 0)
        self.assertEqual(err, "")
        self.assertEqual(document["schema"], cli.NAVIGATION_DIAGNOSTIC_SCHEMA)
        self.assertEqual(document["status"], "COMPLETE")
        self.assertEqual(
            set(document),
            {
                "schema",
                "status",
                "result",
                "authentication_proven",
                "ems_dispatch_attempted",
                "ems_dispatch_uncertain",
                "pre_ems",
                "post_ems",
            },
        )
        self.assertEqual(
            document["result"],
            portal_module.NAVIGATION_DIAGNOSTIC_POST_EMS_BILLING_MANAGER_LINK_READY,
        )

    def test_uncertain_dispatch_uses_the_existing_bounded_navigation_reference(self) -> None:
        failed = portal_module.NavigationDiagnosticResult(
            result=portal_module.NAVIGATION_DIAGNOSTIC_EMS_DISPATCH_UNCERTAIN,
            status=portal_module.NAVIGATION_DIAGNOSTIC_ACTION_REQUIRED_STATE,
            authentication_proven=True,
            ems_dispatch_attempted=True,
            ems_dispatch_uncertain=True,
            pre_ems=navigation_document_pre_ems(),
            post_ems=portal_module.unobserved_navigation_post_ems(),
            failure=LayoutChangedError(portal_module.NAV_EMS_ENTRY_UNCERTAIN_MESSAGE),
        )
        with tempfile.TemporaryDirectory() as name:
            exit_code, out, _err = self.run_navigation(
                Path(name), navigation_diagnostic_portal(failed)
            )
        document = self.document(out)
        self.assertEqual(exit_code, 20)
        self.assertEqual(document["support_ref"], "EG_NAV_EMS_ENTRY_DISPATCH_UNCERTAIN")

    def test_invalid_evidence_is_replaced_by_fully_unobserved_output_rejected(self) -> None:
        rogue = navigation_complete_result()
        rogue = portal_module.NavigationDiagnosticResult(
            result=rogue.result,
            status=rogue.status,
            authentication_proven=True,
            ems_dispatch_attempted=True,
            ems_dispatch_uncertain=False,
            pre_ems={"hostile": "password=hunter2 https://evil.invalid"},
            post_ems=rogue.post_ems,
        )
        with tempfile.TemporaryDirectory() as name:
            exit_code, out, err = self.run_navigation(
                Path(name), navigation_diagnostic_portal(rogue)
            )
        document = self.document(out)
        self.assertEqual(exit_code, 20)
        self.assertEqual(err, "")
        self.assertEqual(document["result"], portal_module.NAVIGATION_DIAGNOSTIC_OUTPUT_REJECTED)
        self.assertEqual(document["support_ref"], "EG_NAV_DIAGNOSTIC_OUTPUT_REJECTED")
        self.assertEqual(document["pre_ems"], portal_module.unobserved_navigation_pre_ems())
        encoded = json.dumps(document, sort_keys=True)
        self.assertNotIn("hunter2", encoded)
        self.assertNotIn("evil.invalid", encoded)

    def test_configuration_failure_exits_64_and_emits_one_document(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            missing = root / "missing.json"
            exit_code, out, err = self.run_navigation(
                root, navigation_diagnostic_portal(navigation_complete_result()), missing
            )
        document = self.document(out)
        self.assertEqual(exit_code, 64)
        self.assertEqual(err, "")
        self.assertEqual(document["result"], portal_module.NAVIGATION_DIAGNOSTIC_CONFIGURATION_FAILED)
        self.assertEqual(document["status"], "ACTION_REQUIRED")
        self.assertEqual(document["support_ref"], cli.DIAGNOSTIC_UNCLASSIFIED_SUPPORT_REF)

    def test_recursive_strings_stay_inside_the_closed_public_vocabulary(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            _exit_code, out, _err = self.run_navigation(
                Path(name), navigation_diagnostic_portal(navigation_complete_result())
            )
        document = self.document(out)
        allowed = {
            cli.NAVIGATION_DIAGNOSTIC_SCHEMA,
            "COMPLETE",
            "ACTION_REQUIRED",
            ">1",
            "button",
            "link",
            "EMS",
            "Billing Manager",
            "EB Bill",
            *portal_module.NAVIGATION_DIAGNOSTIC_RESULT_IDENTIFIERS,
            *cli.SUPPORT_REFS_BY_MESSAGE.values(),
        }

        def check(value) -> None:
            if isinstance(value, dict):
                for nested in value.values():
                    check(nested)
                return
            if isinstance(value, str):
                self.assertIn(value, allowed)
                return
            self.assertIsInstance(value, (bool, int, type(None)))

        check(document)

    def test_the_new_command_never_returns_retryable_exit_10(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            exit_code, _out, _err = self.run_navigation(
                Path(name), navigation_diagnostic_portal(error=DownloadError("private download failure"))
            )
        self.assertIn(exit_code, (20, 64))
        self.assertNotEqual(exit_code, 10)


class NavigationDiagnosticRepair1OutputValidationTests(NavigationDiagnosticCliTests):
    @staticmethod
    def valid_document() -> dict:
        return cli.navigation_diagnostic_document(navigation_complete_result())

    @staticmethod
    def malformed_result(**overrides) -> portal_module.NavigationDiagnosticResult:
        valid = navigation_complete_result()
        values = {
            "result": valid.result,
            "status": valid.status,
            "authentication_proven": valid.authentication_proven,
            "ems_dispatch_attempted": valid.ems_dispatch_attempted,
            "ems_dispatch_uncertain": valid.ems_dispatch_uncertain,
            "pre_ems": valid.pre_ems,
            "post_ems": valid.post_ems,
            "failure": valid.failure,
        }
        values.update(overrides)
        return portal_module.NavigationDiagnosticResult(**values)

    def assert_rejected_output(self, result: portal_module.NavigationDiagnosticResult) -> None:
        with tempfile.TemporaryDirectory() as name:
            exit_code, out, err = self.run_navigation(
                Path(name), navigation_diagnostic_portal(result)
            )
        document = self.document(out)
        self.assertEqual(exit_code, 20)
        self.assertEqual(err, "")
        self.assertEqual(document["schema"], cli.NAVIGATION_DIAGNOSTIC_SCHEMA)
        self.assertEqual(document["status"], "ACTION_REQUIRED")
        self.assertEqual(document["result"], portal_module.NAVIGATION_DIAGNOSTIC_OUTPUT_REJECTED)
        self.assertEqual(document["support_ref"], "EG_NAV_DIAGNOSTIC_OUTPUT_REJECTED")
        self.assertEqual(document["authentication_proven"], False)
        self.assertEqual(document["ems_dispatch_attempted"], False)
        self.assertEqual(document["ems_dispatch_uncertain"], False)
        self.assertEqual(document["pre_ems"], portal_module.unobserved_navigation_pre_ems())
        self.assertEqual(document["post_ems"], portal_module.unobserved_navigation_post_ems())

    def test_count_contract_rejects_list_dict_float_and_string_impostors(self) -> None:
        for value in ([], {}, 1.0, "1"):
            with self.subTest(value=repr(value)):
                document = self.valid_document()
                document["pre_ems"]["context_pages"] = value
                self.assertFalse(cli._valid_navigation_document(document))
                self.assert_rejected_output(
                    self.malformed_result(
                        pre_ems=document["pre_ems"], post_ems=document["post_ems"]
                    )
                )

    def test_boolean_contract_rejects_numeric_float_string_list_dict_and_custom_values(self) -> None:
        class Truthy:
            def __bool__(self):
                return True

        for value in (0, 1, 0.0, 1.0, "true", [], {}, Truthy()):
            with self.subTest(value=repr(value)):
                self.assertFalse(cli._valid_navigation_boolean(value))
                self.assert_rejected_output(
                    self.malformed_result(authentication_proven=value)
                )

    def test_exact_booleans_and_valid_nested_document_remain_accepted(self) -> None:
        document = self.valid_document()
        self.assertTrue(cli._valid_navigation_document(document))
        self.assertTrue(cli._valid_navigation_boolean(True))
        self.assertTrue(cli._valid_navigation_boolean(False))
        self.assertEqual(cli.navigation_diagnostic_document(navigation_complete_result()), document)

    def test_wrong_containers_missing_keys_unexpected_keys_and_bad_support_refs_reject(self) -> None:
        wrong_outer = self.valid_document()
        wrong_outer["post_ems"] = []
        self.assertFalse(cli._valid_navigation_document(wrong_outer))

        missing = self.valid_document()
        del missing["pre_ems"]["ems"]
        self.assertFalse(cli._valid_navigation_document(missing))

        unexpected = self.valid_document()
        unexpected["post_ems"]["unexpected"] = False
        self.assertFalse(cli._valid_navigation_document(unexpected))

        for support_ref in ("bad-ref", "EG_NAV_DIAGNOSTIC_NOT_ALLOWED", 1, [], {}):
            with self.subTest(support_ref=repr(support_ref)):
                action_required = self.valid_document()
                action_required["status"] = "ACTION_REQUIRED"
                action_required["result"] = portal_module.NAVIGATION_DIAGNOSTIC_EMS_NOT_READY
                action_required["support_ref"] = support_ref
                self.assertFalse(cli._valid_navigation_document(action_required))

        class RogueDict(dict):
            pass

        self.assertFalse(cli._valid_navigation_document(RogueDict(self.valid_document())))

    def test_validator_is_total_for_malformed_result_fields(self) -> None:
        class Hostile:
            def __eq__(self, _other):
                raise RuntimeError("private malformed value")

        result = self.malformed_result(result=Hostile(), pre_ems=Hostile())
        document = cli.navigation_diagnostic_document(result)
        self.assertEqual(document["result"], portal_module.NAVIGATION_DIAGNOSTIC_OUTPUT_REJECTED)
        self.assertTrue(cli._valid_navigation_document(document))


class NavigationDiagnosticRepair2OutputValidationTests(NavigationDiagnosticCliTests):
    @staticmethod
    def valid_document() -> dict:
        return cli.navigation_diagnostic_document(navigation_complete_result())

    @staticmethod
    def replace_key(mapping: dict, key: str, replacement) -> None:
        mapping[replacement] = mapping.pop(key)

    def assert_rejected_emission(self, document: dict) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            emitted = cli.emit_navigation_diagnostic(document)
        parsed = self.document(out.getvalue())
        expected = portal_module.unobserved_navigation_post_ems()
        self.assertEqual(emitted, parsed)
        self.assertEqual(emitted, cli._unobserved_navigation_document())
        self.assertEqual(parsed["result"], portal_module.NAVIGATION_DIAGNOSTIC_OUTPUT_REJECTED)
        self.assertEqual(parsed["post_ems"], expected)

    def test_every_public_mapping_boundary_rejects_subclass_and_non_string_keys(self) -> None:
        class StringSubclass(str):
            pass

        cases = []
        document = self.valid_document()
        self.replace_key(document, "schema", StringSubclass("schema"))
        cases.append(document)

        document = self.valid_document()
        self.replace_key(document["pre_ems"], "context_pages", StringSubclass("context_pages"))
        cases.append(document)

        document = self.valid_document()
        self.replace_key(document["post_ems"], "route_changed", StringSubclass("route_changed"))
        cases.append(document)

        document = self.valid_document()
        self.replace_key(document["post_ems"]["controls"], "link_eb_bill", StringSubclass("link_eb_bill"))
        cases.append(document)

        document = self.valid_document()
        self.replace_key(
            document["post_ems"]["controls"]["link_eb_bill"],
            "role",
            StringSubclass("role"),
        )
        cases.append(document)

        document = self.valid_document()
        self.replace_key(document, "schema", object())
        cases.append(document)

        for malformed in cases:
            with self.subTest(keys=tuple(malformed)):
                self.assertFalse(cli._valid_navigation_document(malformed))
                self.assert_rejected_emission(malformed)

    def test_exact_builtin_mapping_keys_and_values_remain_accepted(self) -> None:
        document = self.valid_document()
        self.assertTrue(cli._valid_navigation_document(document))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            emitted = cli.emit_navigation_diagnostic(document)
        self.assertEqual(emitted, document)
        self.assertEqual(self.document(out.getvalue()), document)

    def test_serialization_failure_returns_the_final_rejected_document_exit_code(self) -> None:
        real_dumps = json.dumps
        with tempfile.TemporaryDirectory() as name:
            config_path = self.write_config(Path(name))
            json_proxy = mock.Mock(wraps=cli.json)
            serialization_calls = 0

            def dumps_side_effect(*args, **kwargs):
                nonlocal serialization_calls
                if serialization_calls == 0:
                    serialization_calls += 1
                    raise TypeError("malformed serialization")
                return real_dumps(*args, **kwargs)

            json_proxy.dumps.side_effect = dumps_side_effect
            with mock.patch.object(cli, "json", json_proxy):
                exit_code, out, err = self.run_navigation(
                    Path(name),
                    navigation_diagnostic_portal(navigation_complete_result()),
                    config_path,
                )
        document = self.document(out)
        self.assertEqual(exit_code, 20)
        self.assertEqual(err, "")
        self.assertEqual(document, cli._unobserved_navigation_document())


class NavigationDiagnosticRunbookTests(unittest.TestCase):
    def test_future_live_authority_boundary_covers_every_invariant(self) -> None:
        runbook = (Path(__file__).parents[1] / "docs" / "runbook.md").read_text(
            encoding="utf-8"
        )
        runbook = " ".join(runbook.split())
        required = (
            "exact reviewed Repair-1 H/T/base",
            "exact merged authority",
            "exact reviewed diagnostic command",
            "exactly one OS process/session",
            "success/failure/crash/interruption/configuration failure",
            "at most one EMS dispatch",
            "zero Billing Manager",
            "zero EB Bill",
            "zero production `run`",
            "zero Scheduler action",
            "fixed diagnostic schema",
            "screenshots",
            "traces",
            "HAR files",
            "storage-state exports",
            "raw URLs",
            "portal text",
            "customer/private evidence",
            "automatic retry under the same authority",
            "grants no live authority",
        )
        for phrase in required:
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, runbook)


# ---- DL-XB-199 G2-083 / G3-084: the no-Download pre-dispatch diagnostic ---- #
#
# The CLI half of the contract: a closed `--config`-only surface, a fixed
# headless portal, one exact closed document, the exit mapping, the early
# return that never reaches the run machinery, and fail-closed output.


def preflight_evidence(**overrides) -> portal_module.DownloadPreflightEvidence:
    values = {
        "row_ordinal": 1,
        "reason_code": "CONTROL_NOT_ENABLED",
        "last_checkpoint": "CONTROL_ENABLED",
        "window_expired": True,
        "not_ready_looks": 7,
        "elapsed_bucket": "LT_60S",
        "control": portal_module.DownloadPreflightControl(
            count_bucket=1, visible=True, enabled=False
        ),
        "snapshot": None,
    }
    values.update(overrides)
    return portal_module.DownloadPreflightEvidence(**values)


def row_download_count_evidence(**scan_overrides) -> portal_module.DownloadPreflightEvidence:
    """The G3-090-shaped RESULTS_ROW_DOWNLOAD_COUNT failure with its v2 surface_scan."""

    scan = {
        "offending_surface_row_ordinal": 3,
        "offending_download_count_bucket": 0,
        "surface_row_count_equal_frozen": True,
        "offending_witness_looks": 7,
        "offending_row_changed_between_looks": False,
    }
    scan.update(scan_overrides)
    return preflight_evidence(
        reason_code="RESULTS_ROW_DOWNLOAD_COUNT",
        last_checkpoint="RESULTS_SURFACE",
        control=portal_module.DownloadPreflightControl(),
        surface_scan=portal_module.DownloadPreflightSurfaceScan(**scan),
    )


def preflight_portal(
    *,
    rows: int = 3,
    result=None,
    login_error: BaseException | None = None,
    inventory_error: BaseException | None = None,
    preflight_error: BaseException | None = None,
    enter_error: BaseException | None = None,
    recorder: dict | None = None,
):
    """A portal class that satisfies the diagnostic CLI contract without a browser."""

    record = recorder if recorder is not None else {}
    record.setdefault("headed", [])
    record.setdefault("calls", [])

    class StubPreflightPortal:
        def __init__(self, config, headed: bool = False) -> None:
            record["headed"].append(headed)

        def __enter__(self) -> "StubPreflightPortal":
            if enter_error is not None:
                raise enter_error
            return self

        def __exit__(self, exc_type, exc, tb) -> None:
            record["calls"].append("close")
            return None

        def login(self) -> None:
            record["calls"].append("login")
            if login_error is not None:
                raise login_error

        def inventory(self, safety_ceiling: int) -> list:
            record["calls"].append("inventory")
            if inventory_error is not None:
                raise inventory_error
            return [portal_module.InvoiceRow(ordinal=index, binding=object()) for index in range(rows)]

        def download_preflight(self, handles) -> object:
            record["calls"].append(("download_preflight", len(handles)))
            if preflight_error is not None:
                raise preflight_error
            if result is not None:
                return result
            return portal_module.DownloadPreflightDiagnosticResult(rows_passed=len(handles))

        def download(self, row, destination) -> str:
            raise AssertionError("the diagnostic must never dispatch a Download")

        def login_diagnostic(self):
            raise AssertionError("wrong diagnostic")

        def navigation_diagnostic(self):
            raise AssertionError("wrong diagnostic")

    return StubPreflightPortal


class DownloadPreflightDiagnosticCliTests(unittest.TestCase):
    COMMAND = "download-preflight-diagnostic"

    def write_config(self, root: Path) -> Path:
        (root / "archive").mkdir()
        config_path = root / "config.json"
        config_path.write_text(
            json.dumps(
                {
                    "portal_url": "http://127.0.0.1:1/synthetic",
                    "account_identity": "SYNTHETIC-INTENDED-ACCOUNT",
                    "archive_root": str(root / "archive"),
                    "state_path": str(root / "state" / "state.sqlite3"),
                    "temp_root": str(root / "temp"),
                    "log_root": str(root / "logs"),
                    "timeout_seconds": 5,
                    "max_attempts": 2,
                    "inventory_safety_ceiling": 50,
                }
            ),
            encoding="utf-8",
        )
        return config_path

    def run_preflight(self, root: Path, portal_cls, config_path: Path | None = None):
        config_path = config_path or self.write_config(root)
        original = cli.PlaywrightPortal
        cli.PlaywrightPortal = portal_cls
        out, err = io.StringIO(), io.StringIO()
        environment = {
            "ENERGYGRID_USERNAME": DIAGNOSTIC_SENTINEL_USERNAME,
            "ENERGYGRID_PASSWORD": DIAGNOSTIC_SENTINEL_PASSWORD,
        }
        previous = {name: os.environ.get(name) for name in environment}
        os.environ.update(environment)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                exit_code = main([self.COMMAND, "--config", str(config_path)])
        finally:
            cli.PlaywrightPortal = original
            for name, value in previous.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
        return exit_code, out.getvalue(), err.getvalue()

    def document(self, out: str) -> dict:
        lines = out.strip().splitlines()
        self.assertEqual(len(lines), 1, "exactly one document")
        document = json.loads(lines[0])
        self.assertEqual(set(document), set(cli._PREFLIGHT_DOCUMENT_KEYS))
        self.assertEqual(document["schema"], "energygrid.download_preflight_diagnostic.v2")
        self.assertIs(document["download_dispatched"], False)
        return document

    def outcome(self, portal_cls):
        with tempfile.TemporaryDirectory() as name:
            exit_code, out, err = self.run_preflight(Path(name), portal_cls)
        self.assertEqual(err, "", "stderr stays empty")
        return exit_code, self.document(out)

    # ---- argument surface ---- #

    def test_the_command_accepts_only_a_config_argument(self) -> None:
        args = build_parser().parse_args([self.COMMAND, "--config", "C:/private/eg.json"])
        self.assertEqual(args.command, self.COMMAND)
        self.assertEqual(vars(args).keys(), {"command", "config"})
        for extra in (
            ["--headed"],
            ["--archive-root", "C:/private/archive"],
            ["--state-path", "C:/private/state.sqlite3"],
            ["--temp-root", "C:/private/temp"],
            ["--log-root", "C:/private/logs"],
            ["--timeout-seconds", "9"],
            ["--max-attempts", "3"],
            ["--attempt", "1"],
            ["--portal-url", "http://example.invalid"],
            ["extra-positional"],
        ):
            with self.subTest(extra=extra):
                with self.assertRaises(ConfigError):
                    build_parser().parse_args([self.COMMAND, "--config", "C:/private/eg.json", *extra])
        with self.assertRaises(ConfigError):
            build_parser().parse_args([self.COMMAND])

    def test_the_portal_is_always_headless(self) -> None:
        recorder: dict = {}
        exit_code, _document = self.outcome(preflight_portal(recorder=recorder))
        self.assertEqual(exit_code, 0)
        self.assertEqual(recorder["headed"], [False], "headless is a property, not a choice")
        self.assertEqual(
            recorder["calls"], ["login", "inventory", ("download_preflight", 3), "close"]
        )

    # ---- result and exit paths ---- #

    def test_all_rows_passed_is_complete_and_exits_zero(self) -> None:
        exit_code, document = self.outcome(preflight_portal(rows=3))
        self.assertEqual(exit_code, 0)
        self.assertEqual(
            document,
            {
                "schema": cli.DOWNLOAD_PREFLIGHT_DIAGNOSTIC_SCHEMA,
                "status": cli.DIAGNOSTIC_COMPLETE,
                "result": "PREFLIGHT_ALL_ROWS_PASSED",
                "support_ref": None,
                "download_dispatched": False,
                "inventory_count": 3,
                "rows_passed": 3,
                "failure": None,
            },
        )

    def test_a_typed_row_failure_is_complete_and_names_its_closed_reason(self) -> None:
        result = portal_module.DownloadPreflightDiagnosticResult(rows_passed=1, failure=preflight_evidence())
        exit_code, document = self.outcome(preflight_portal(rows=3, result=result))
        self.assertEqual(exit_code, 0)
        self.assertEqual(document["status"], cli.DIAGNOSTIC_COMPLETE)
        self.assertEqual(document["result"], "PREFLIGHT_ROW_FAILED")
        self.assertIsNone(document["support_ref"])
        self.assertEqual((document["inventory_count"], document["rows_passed"]), (3, 1))
        self.assertEqual(
            document["failure"],
            {
                "row_ordinal": 1,
                "reason_code": "CONTROL_NOT_ENABLED",
                "last_checkpoint": "CONTROL_ENABLED",
                "window_expired": True,
                "not_ready_looks": 7,
                "elapsed_bucket": "LT_60S",
                "control": {
                    "count_bucket": 1,
                    "visible": True,
                    "enabled": False,
                    "trial_actionability": "NOT_REACHED",
                },
                "snapshot": None,
                "surface_scan": None,
            },
        )

    def test_a_snapshot_mismatch_carries_only_the_bounded_comparison(self) -> None:
        evidence = preflight_evidence(
            row_ordinal=0,
            reason_code="SNAPSHOT_MISMATCH",
            last_checkpoint="SNAPSHOT_COMPARE",
            window_expired=False,
            not_ready_looks=0,
            elapsed_bucket="LT_250MS",
            control=portal_module.DownloadPreflightControl(),
            snapshot=portal_module.DownloadPreflightSnapshot(
                row_count_equal=True, header_equal=True, rows_equal_as_set=True, changed_row_count=2
            ),
        )
        result = portal_module.DownloadPreflightDiagnosticResult(rows_passed=0, failure=evidence)
        exit_code, document = self.outcome(preflight_portal(rows=3, result=result))
        self.assertEqual(exit_code, 0)
        self.assertEqual(
            document["failure"]["snapshot"],
            {"row_count_equal": True, "header_equal": True, "rows_equal_as_set": True, "changed_row_count": 2},
        )

    def test_every_failure_to_observe_is_action_required_with_its_exit_code(self) -> None:
        cases = (
            (preflight_portal(enter_error=DependencyError("Playwright Chromium could not be started")),
             "CONFIGURATION_FAILED", 64, "APP_ERROR_UNCLASSIFIED"),
            (preflight_portal(login_error=LoginError("portal rejected the login")),
             "LOGIN_FAILED", 20, "EG_LOGIN_PORTAL_REJECTED"),
            (preflight_portal(login_error=LayoutChangedError("login submit control did not appear")),
             "LOGIN_FAILED", 20, "EG_LOGIN_SUBMIT_NOT_APPEAR"),
            (preflight_portal(inventory_error=LayoutChangedError(portal_module.RESULTS_HEADER_ONLY_MESSAGE)),
             "INVENTORY_FAILED", 20, "EG_NAV_RESULTS_HEADER_ONLY"),
            (preflight_portal(login_error=RuntimeError("private https://portal.example.invalid hunter2")),
             "UNEXPECTED_FAILURE", 20, "APP_ERROR_UNCLASSIFIED"),
            (preflight_portal(preflight_error=AppError("private ACCT-778899")),
             "UNEXPECTED_FAILURE", 20, "APP_ERROR_UNCLASSIFIED"),
            (preflight_portal(preflight_error=RuntimeError("private ACCT-778899")),
             "UNEXPECTED_FAILURE", 20, "APP_ERROR_UNCLASSIFIED"),
        )
        for portal_cls, result, exit_expected, support_ref in cases:
            with self.subTest(result=result, support_ref=support_ref):
                exit_code, document = self.outcome(portal_cls)
                self.assertEqual(exit_code, exit_expected)
                self.assertEqual(document["status"], ACTION_REQUIRED)
                self.assertEqual(document["result"], result)
                self.assertEqual(document["support_ref"], support_ref)
                self.assertIsNone(document["inventory_count"])
                self.assertIsNone(document["rows_passed"])
                self.assertIsNone(document["failure"])

    def test_an_empty_inventory_is_action_required_and_never_inspected(self) -> None:
        recorder: dict = {}
        exit_code, document = self.outcome(preflight_portal(rows=0, recorder=recorder))
        self.assertEqual(exit_code, 20)
        self.assertEqual(document["result"], "INVENTORY_EMPTY")
        self.assertEqual((document["inventory_count"], document["rows_passed"]), (0, 0))
        self.assertIsNone(document["support_ref"])
        self.assertNotIn(("download_preflight", 0), recorder["calls"])

    def test_an_unreadable_configuration_exits_64_with_one_document(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            config_path = root / "missing.json"
            exit_code, out, err = self.run_preflight(root, preflight_portal(), config_path)
        document = self.document(out)
        self.assertEqual(exit_code, 64)
        self.assertEqual(err, "")
        self.assertEqual(document["result"], "CONFIGURATION_FAILED")
        self.assertIn(document["support_ref"], cli.DOWNLOAD_PREFLIGHT_ALLOWED_SUPPORT_REFS)

    def test_a_malformed_portal_result_is_rejected_wholesale(self) -> None:
        malformed = (
            {"rows_passed": 3},
            portal_module.DownloadPreflightDiagnosticResult(rows_passed=2),
            portal_module.DownloadPreflightDiagnosticResult(rows_passed=3, download_dispatched=True),
            portal_module.DownloadPreflightDiagnosticResult(rows_passed=True),
            portal_module.DownloadPreflightDiagnosticResult(
                rows_passed=0, failure=preflight_evidence(row_ordinal=0, reason_code="PRIVATE ACCT-778899")
            ),
            portal_module.DownloadPreflightDiagnosticResult(rows_passed=1, failure=preflight_evidence(row_ordinal=2)),
            portal_module.DownloadPreflightDiagnosticResult(
                rows_passed=1, failure=preflight_evidence(last_checkpoint="CONTROL_ACTIONABLE")
            ),
            portal_module.DownloadPreflightDiagnosticResult(
                rows_passed=1, failure=preflight_evidence(window_expired=False)
            ),
            portal_module.DownloadPreflightDiagnosticResult(
                rows_passed=1,
                failure=preflight_evidence(
                    snapshot=portal_module.DownloadPreflightSnapshot(True, True, True, 0)
                ),
            ),
            portal_module.DownloadPreflightDiagnosticResult(
                rows_passed=1, failure=preflight_evidence(elapsed_bucket="12345ms")
            ),
            portal_module.DownloadPreflightDiagnosticResult(
                rows_passed=1, failure=preflight_evidence(not_ready_looks=10_000)
            ),
            portal_module.DownloadPreflightDiagnosticResult(
                rows_passed=1,
                failure=preflight_evidence(
                    control=portal_module.DownloadPreflightControl(count_bucket=0, visible=True)
                ),
            ),
        )
        for result in malformed:
            with self.subTest(result=repr(result)[:80]):
                exit_code, document = self.outcome(preflight_portal(rows=3, result=result))
                self.assertEqual(exit_code, 20)
                self.assertEqual(
                    document,
                    {
                        "schema": cli.DOWNLOAD_PREFLIGHT_DIAGNOSTIC_SCHEMA,
                        "status": ACTION_REQUIRED,
                        "result": "OUTPUT_REJECTED",
                        "support_ref": None,
                        "download_dispatched": False,
                        "inventory_count": None,
                        "rows_passed": None,
                        "failure": None,
                    },
                )
                self.assertNotIn("ACCT", json.dumps(document))

    def test_the_validator_is_exact_closed_and_total(self) -> None:
        valid = cli.download_preflight_document(
            3, portal_module.DownloadPreflightDiagnosticResult(rows_passed=1, failure=preflight_evidence())
        )
        self.assertTrue(cli._valid_preflight_document(valid))

        class SubDict(dict):
            pass

        def mutated(change):
            document = json.loads(json.dumps(valid))
            change(document)
            return document

        rejected = (
            mutated(lambda d: d.update(extra=1)),
            mutated(lambda d: d.pop("support_ref")),
            mutated(lambda d: d.update(schema="energygrid.download_preflight_diagnostic.v1")),
            mutated(lambda d: d.update(schema="energygrid.download_preflight_diagnostic.v3")),
            mutated(lambda d: d["failure"].pop("surface_scan")),
            mutated(lambda d: d.update(status="ACTION_REQUIRED")),
            mutated(lambda d: d.update(download_dispatched=0)),
            mutated(lambda d: d.update(support_ref="EG_NAV_RESULTS_HEADER_ONLY")),
            mutated(lambda d: d.update(inventory_count=3.0)),
            mutated(lambda d: d.update(rows_passed=True)),
            mutated(lambda d: d["failure"].update(row_ordinal=1.0)),
            mutated(lambda d: d["failure"].update(extra="x")),
            mutated(lambda d: d["failure"]["control"].update(visible="yes")),
            mutated(lambda d: d["failure"]["control"].update(count_bucket=2)),
            mutated(lambda d: d["failure"]["control"].update(trial_actionability="MAYBE")),
            mutated(lambda d: d["failure"].update(control=SubDict(d["failure"]["control"]))),
            SubDict(valid),
            None,
            [],
            "document",
        )
        for document in rejected:
            with self.subTest(document=repr(document)[:80]):
                self.assertFalse(cli._valid_preflight_document(document))
        # A failure object is admitted by exactly one result.
        for result in cli.DOWNLOAD_PREFLIGHT_DIAGNOSTIC_RESULTS:
            if result == "PREFLIGHT_ROW_FAILED":
                continue
            with self.subTest(result=result):
                self.assertFalse(
                    cli._valid_preflight_document(mutated(lambda d, r=result: d.update(result=r)))
                )

    # ---- DL-XB-199 G3-092: schema v2 failure.surface_scan ---- #

    def test_the_v2_failure_object_gains_exactly_surface_scan(self) -> None:
        self.assertEqual(cli.DOWNLOAD_PREFLIGHT_DIAGNOSTIC_SCHEMA, "energygrid.download_preflight_diagnostic.v2")
        self.assertEqual(
            cli._PREFLIGHT_DOCUMENT_KEYS,
            {"schema", "status", "result", "support_ref", "download_dispatched", "inventory_count", "rows_passed", "failure"},
            "the top-level document keys are unchanged",
        )
        self.assertEqual(
            cli._PREFLIGHT_FAILURE_KEYS,
            {"row_ordinal", "reason_code", "last_checkpoint", "window_expired", "not_ready_looks",
             "elapsed_bucket", "control", "snapshot", "surface_scan"},
        )
        self.assertEqual(
            cli._PREFLIGHT_SURFACE_SCAN_KEYS,
            {"offending_surface_row_ordinal", "offending_download_count_bucket", "surface_row_count_equal_frozen",
             "offending_witness_looks", "offending_row_changed_between_looks"},
        )

    def test_a_row_download_count_failure_carries_its_surface_scan(self) -> None:
        result = portal_module.DownloadPreflightDiagnosticResult(rows_passed=1, failure=row_download_count_evidence())
        exit_code, document = self.outcome(preflight_portal(rows=4, result=result))
        self.assertEqual(exit_code, 0)
        self.assertEqual(document["result"], "PREFLIGHT_ROW_FAILED")
        failure = document["failure"]
        self.assertEqual(failure["row_ordinal"], 1, "the handle ordinal keeps its meaning")
        self.assertEqual(
            failure["surface_scan"],
            {
                "offending_surface_row_ordinal": 3,
                "offending_download_count_bucket": 0,
                "surface_row_count_equal_frozen": True,
                "offending_witness_looks": 7,
                "offending_row_changed_between_looks": False,
            },
        )
        for bucket in (0, ">1"):
            with self.subTest(bucket=bucket):
                evidence = row_download_count_evidence(offending_download_count_bucket=bucket, offending_witness_looks=1)
                document = cli.download_preflight_document(
                    4, portal_module.DownloadPreflightDiagnosticResult(rows_passed=1, failure=evidence)
                )
                self.assertEqual(document["failure"]["surface_scan"]["offending_download_count_bucket"], bucket)

    def test_the_surface_scan_validator_is_exact_closed_and_fails_closed(self) -> None:
        valid = cli.download_preflight_document(
            4, portal_module.DownloadPreflightDiagnosticResult(rows_passed=1, failure=row_download_count_evidence())
        )
        self.assertTrue(cli._valid_preflight_document(valid))

        class SubDict(dict):
            pass

        def mutated(change):
            document = json.loads(json.dumps(valid))
            change(document)
            return document

        def scan(**changes):
            return mutated(lambda d: d["failure"]["surface_scan"].update(changes))

        def drop(key):
            return mutated(lambda d: d["failure"]["surface_scan"].pop(key))

        ceiling = cli.MAX_INVENTORY_CEILING
        rejected = {
            "surface_scan null for its own reason": mutated(lambda d: d["failure"].update(surface_scan=None)),
            "surface_scan missing": mutated(lambda d: d["failure"].pop("surface_scan")),
            "surface_scan not a mapping": mutated(lambda d: d["failure"].update(surface_scan=[3, 0])),
            "surface_scan subclass": mutated(lambda d: d["failure"].update(surface_scan=SubDict(d["failure"]["surface_scan"]))),
            "extra key": scan(extra=1),
            "row text key": scan(row_text="PRIVATE-ROW ACCT-778899"),
            **{f"missing {key}": drop(key) for key in cli._PREFLIGHT_SURFACE_SCAN_KEYS},
            "ordinal bool": scan(offending_surface_row_ordinal=True),
            "ordinal float": scan(offending_surface_row_ordinal=3.0),
            "ordinal string": scan(offending_surface_row_ordinal="3"),
            "ordinal negative": scan(offending_surface_row_ordinal=-1),
            "ordinal at ceiling": scan(offending_surface_row_ordinal=ceiling),
            "ordinal null": scan(offending_surface_row_ordinal=None),
            "bucket one": scan(offending_download_count_bucket=1),
            "bucket two": scan(offending_download_count_bucket=2),
            "bucket string zero": scan(offending_download_count_bucket="0"),
            "bucket false": scan(offending_download_count_bucket=False),
            "bucket float": scan(offending_download_count_bucket=0.0),
            "bucket >=1": scan(offending_download_count_bucket=">=1"),
            "bucket null": scan(offending_download_count_bucket=None),
            "row_count_equal int": scan(surface_row_count_equal_frozen=1),
            "row_count_equal null": scan(surface_row_count_equal_frozen=None),
            "changed string": scan(offending_row_changed_between_looks="false"),
            "changed null": scan(offending_row_changed_between_looks=None),
            "witness zero": scan(offending_witness_looks=0),
            "witness above not_ready_looks": scan(offending_witness_looks=8),
            "witness bool": scan(offending_witness_looks=True),
            "witness float": scan(offending_witness_looks=7.0),
            "witness null": scan(offending_witness_looks=None),
            "surface_scan on another reason": mutated(
                lambda d: d["failure"].update(reason_code="RESULTS_DOWNLOAD_COUNT_MISMATCH")
            ),
        }
        for label, document in rejected.items():
            with self.subTest(case=label):
                self.assertFalse(cli._valid_preflight_document(document))
        # Every legitimate domain edge is admitted.
        for label, document in {
            "ordinal zero": scan(offending_surface_row_ordinal=0),
            "ordinal ceiling-1": scan(offending_surface_row_ordinal=ceiling - 1),
            "bucket >1": scan(offending_download_count_bucket=">1"),
            "witness one": scan(offending_witness_looks=1),
            "row count differs, changed": scan(surface_row_count_equal_frozen=False, offending_row_changed_between_looks=True),
        }.items():
            with self.subTest(admitted=label):
                self.assertTrue(cli._valid_preflight_document(document))
        # Every other reason requires surface_scan null, and a mapping there fails closed.
        a_scan = valid["failure"]["surface_scan"]
        other = cli.download_preflight_document(
            3, portal_module.DownloadPreflightDiagnosticResult(rows_passed=1, failure=preflight_evidence())
        )
        self.assertIsNone(other["failure"]["surface_scan"])
        polluted = json.loads(json.dumps(other))
        polluted["failure"]["surface_scan"] = dict(a_scan)
        self.assertFalse(cli._valid_preflight_document(polluted))

    def test_a_malformed_surface_scan_from_the_portal_is_rejected_wholesale(self) -> None:
        malformed = (
            row_download_count_evidence(offending_download_count_bucket=1),
            row_download_count_evidence(offending_witness_looks=0),
            row_download_count_evidence(offending_witness_looks=8),
            row_download_count_evidence(offending_surface_row_ordinal=True),
            row_download_count_evidence(offending_surface_row_ordinal=cli.MAX_INVENTORY_CEILING),
            preflight_evidence(reason_code="RESULTS_ROW_DOWNLOAD_COUNT", last_checkpoint="RESULTS_SURFACE",
                               control=portal_module.DownloadPreflightControl()),
            preflight_evidence(surface_scan=row_download_count_evidence().surface_scan),
        )
        for evidence in malformed:
            with self.subTest(evidence=repr(evidence.surface_scan)[:80]):
                result = portal_module.DownloadPreflightDiagnosticResult(rows_passed=1, failure=evidence)
                exit_code, document = self.outcome(preflight_portal(rows=4, result=result))
                self.assertEqual(exit_code, 20)
                self.assertEqual(document["result"], "OUTPUT_REJECTED")
                self.assertIsNone(document["failure"])

    def test_a_v1_validator_rejects_every_v2_document(self) -> None:
        """Compatibility negative control: v2 never passes the v1 validation rules.

        The published M1 validator delegates to the checkout's
        `_valid_preflight_document`; restoring the two v1 constants reproduces
        the v1 rules. Each v1 gate rejects a v2 document on its own, so an old
        bundle can never admit a new document and must be rebuilt.
        """
        v1_schema = "energygrid.download_preflight_diagnostic.v1"
        v1_failure_keys = cli._PREFLIGHT_FAILURE_KEYS - {"surface_scan"}
        documents = (
            cli.download_preflight_document(3, portal_module.DownloadPreflightDiagnosticResult(rows_passed=3)),
            cli.download_preflight_document(
                3, portal_module.DownloadPreflightDiagnosticResult(rows_passed=1, failure=preflight_evidence())
            ),
            cli.download_preflight_document(
                4, portal_module.DownloadPreflightDiagnosticResult(rows_passed=1, failure=row_download_count_evidence())
            ),
        )
        for document in documents:
            self.assertTrue(cli._valid_preflight_document(document))
            with self.subTest(result=document["result"], gate="v1 schema and keys"):
                with mock.patch.object(cli, "DOWNLOAD_PREFLIGHT_DIAGNOSTIC_SCHEMA", v1_schema), \
                        mock.patch.object(cli, "_PREFLIGHT_FAILURE_KEYS", v1_failure_keys):
                    self.assertFalse(cli._valid_preflight_document(document))
            with self.subTest(result=document["result"], gate="v1 schema only"):
                with mock.patch.object(cli, "DOWNLOAD_PREFLIGHT_DIAGNOSTIC_SCHEMA", v1_schema):
                    self.assertFalse(cli._valid_preflight_document(document))
            if document["failure"] is not None:
                with self.subTest(result=document["result"], gate="v1 failure keys only"):
                    relabelled = dict(document, schema=cli.DOWNLOAD_PREFLIGHT_DIAGNOSTIC_SCHEMA)
                    with mock.patch.object(cli, "_PREFLIGHT_FAILURE_KEYS", v1_failure_keys):
                        self.assertFalse(cli._valid_preflight_document(relabelled))
        # And the v2 validator does not admit a v1-shaped document either.
        v1_document = json.loads(json.dumps(documents[1]))
        v1_document["schema"] = v1_schema
        v1_document["failure"].pop("surface_scan")
        self.assertFalse(cli._valid_preflight_document(v1_document))

    def test_a_serialisation_failure_emits_the_fixed_rejected_document(self) -> None:
        valid = cli.download_preflight_document(3, portal_module.DownloadPreflightDiagnosticResult(rows_passed=3))
        out = io.StringIO()
        with mock.patch.object(cli.json, "dumps", side_effect=[TypeError("private"), json.dumps(cli._preflight_rejected_document(), sort_keys=True)]):
            with contextlib.redirect_stdout(out):
                emitted = cli.emit_download_preflight_diagnostic(valid)
        self.assertEqual(emitted["result"], "OUTPUT_REJECTED")
        self.assertEqual(json.loads(out.getvalue())["result"], "OUTPUT_REJECTED")
        self.assertEqual(cli._download_preflight_exit_code(emitted), 20)

    # ---- isolation from the run path ---- #

    def test_the_run_path_machinery_is_unreachable(self) -> None:
        def explode(*_args, **_kwargs):
            raise AssertionError("the diagnostic reached the run path")

        with tempfile.TemporaryDirectory() as name:
            with mock.patch.object(cli, "SafeLogger", explode), \
                    mock.patch.object(cli, "StateStore", explode), \
                    mock.patch.object(cli, "cleanup_stale_owned_temp", explode), \
                    mock.patch.object(cli, "reconcile_inventory", explode), \
                    mock.patch.object(RuntimeConfig, "preflight", explode):
                exit_code, out, err = self.run_preflight(Path(name), preflight_portal())
        self.assertEqual(exit_code, 0)
        self.assertEqual(err, "")
        self.assertEqual(self.document(out)["result"], "PREFLIGHT_ALL_ROWS_PASSED")

    def test_the_diagnostic_creates_no_filesystem_artefact(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            config_path = self.write_config(root)
            before = sorted(path.relative_to(root).as_posix() for path in root.rglob("*"))
            for portal_cls in (
                preflight_portal(),
                preflight_portal(result=portal_module.DownloadPreflightDiagnosticResult(rows_passed=1, failure=preflight_evidence())),
                preflight_portal(login_error=LoginError("portal rejected the login")),
            ):
                self.run_preflight(root, portal_cls, config_path)
            after = sorted(path.relative_to(root).as_posix() for path in root.rglob("*"))
        self.assertEqual(before, after, "no state, log, temp or archive artefact")

    def test_the_diagnostic_never_returns_the_retryable_code(self) -> None:
        for portal_cls in (
            preflight_portal(login_error=DownloadError("synthetic network failure")),
            preflight_portal(inventory_error=DownloadError("synthetic network failure")),
            preflight_portal(preflight_error=DownloadError("synthetic network failure")),
        ):
            exit_code, document = self.outcome(portal_cls)
            self.assertNotEqual(exit_code, 10)
            self.assertIn(exit_code, (0, 20, 64))

    def test_process_control_is_never_converted_into_a_result(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            with self.assertRaises(KeyboardInterrupt):
                self.run_preflight(Path(name), preflight_portal(login_error=KeyboardInterrupt()))

    # ---- privacy ---- #

    def test_no_private_or_free_form_value_reaches_any_output(self) -> None:
        hostile = "private ACCT-778899 https://portal.example.invalid 2026-05-01_account_a.pdf"
        closed = (
            set(cli.DOWNLOAD_PREFLIGHT_DIAGNOSTIC_RESULTS)
            | set(portal_module.DOWNLOAD_PREFLIGHT_REASONS)
            | set(portal_module.DOWNLOAD_PREFLIGHT_CHECKPOINTS)
            | set(portal_module.DOWNLOAD_PREFLIGHT_ELAPSED_BUCKETS)
            | set(portal_module.DOWNLOAD_PREFLIGHT_TRIAL_OUTCOMES)
            | set(cli.DOWNLOAD_PREFLIGHT_ALLOWED_SUPPORT_REFS)
            | {cli.DOWNLOAD_PREFLIGHT_DIAGNOSTIC_SCHEMA, cli.DIAGNOSTIC_COMPLETE, ACTION_REQUIRED, ">1"}
        )

        def strings(value):
            if isinstance(value, dict):
                for item in value.values():
                    yield from strings(item)
            elif isinstance(value, str):
                yield value

        for portal_cls in (
            preflight_portal(),
            preflight_portal(result=portal_module.DownloadPreflightDiagnosticResult(rows_passed=1, failure=preflight_evidence())),
            preflight_portal(result=portal_module.DownloadPreflightDiagnosticResult(rows_passed=1, failure=row_download_count_evidence(offending_download_count_bucket=">1"))),
            preflight_portal(login_error=AppError(hostile)),
            preflight_portal(inventory_error=LayoutChangedError(hostile)),
            preflight_portal(preflight_error=RuntimeError(hostile)),
        ):
            with tempfile.TemporaryDirectory() as name:
                exit_code, out, err = self.run_preflight(Path(name), portal_cls)
            self.assertEqual(err, "")
            for fragment in ("ACCT-778899", "portal.example.invalid", "account_a", "SYNTHETIC-INTENDED-ACCOUNT",
                             DIAGNOSTIC_SENTINEL_USERNAME, DIAGNOSTIC_SENTINEL_PASSWORD, "Traceback", name):
                self.assertNotIn(fragment, out)
            self.assertTrue(set(strings(self.document(out))) <= closed)

    def test_the_existing_support_reference_vocabulary_is_unchanged(self) -> None:
        self.assertTrue(cli.DOWNLOAD_PREFLIGHT_ALLOWED_SUPPORT_REFS.isdisjoint(cli.RETIRED_SUPPORT_REFS))
        self.assertTrue(
            cli.DOWNLOAD_PREFLIGHT_ALLOWED_SUPPORT_REFS
            <= set(cli.SUPPORT_REFS_BY_MESSAGE.values()) | {cli.UNCLASSIFIED_SUPPORT_REF}
        )
        for message in (
            portal_module.RESULTS_SURFACE_CHANGED_MESSAGE,
            portal_module.RESULTS_LATCHED_MESSAGE,
            portal_module.RESULTS_ROW_HANDLE_MESSAGE,
        ):
            with self.subTest(message=message):
                self.assertNotIn(message, cli.SUPPORT_REFS_BY_MESSAGE, "download-time messages stay status-only")


if __name__ == "__main__":
    unittest.main()
