from __future__ import annotations

import csv
import importlib.util
import inspect
import io
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from tracepatch.agent import clear_conversation_memory, run_agent
from tracepatch.fixtures import list_fixtures
from tracepatch.tools import (
    ToolPathResolutionError,
    apply_unified_diff,
    inspect_repo_source,
    slice_ci_log,
)


def test_all_four_fixtures_exist_and_fail_pytest_unpatched() -> None:
    fixtures = list_fixtures()
    assert len(fixtures) == 4
    fixture_ids = {f.id for f in fixtures}
    assert fixture_ids == {
        "py_pagination_offbyone",
        "py_config_schema_drift",
        "py_retry_timeout_leak",
        "py_csv_unicode_export",
    }

    for spec in fixtures:
        raw_log = spec.read_ci_log()
        assert len(raw_log.encode("utf-8")) >= 28_000
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-c", "/dev/null", "-q", "tests"],
            cwd=str(spec.repo_dir),
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert proc.returncode != 0, f"Expected {spec.id} to fail before patching"


def test_slice_ci_log_and_inspect_repo_source_behavior() -> None:
    for spec in list_fixtures():
        raw_log = spec.read_ci_log()
        compact = slice_ci_log(raw_log, mode="compact")
        assert len(compact) < len(raw_log) * 0.15
        assert "Collecting " not in compact
        assert "\x1b[" not in compact
        assert "FAILED " in compact

        container_path = f"/github/workspace/{spec.target_file}"
        with pytest.raises(ToolPathResolutionError):
            inspect_repo_source(
                spec.repo_dir,
                container_path,
                center_line=10,
                window=20,
                normalize_paths=False,
            )

        with pytest.raises(ToolPathResolutionError):
            inspect_repo_source(
                spec.repo_dir,
                spec.target_file,
                center_line=-5,
                window=20,
                normalize_paths=False,
            )

        ast_res = inspect_repo_source(
            spec.repo_dir,
            container_path,
            center_line=None,
            window=25,
            normalize_paths=True,
        )
        assert ast_res["file_path"] == spec.target_file
        assert ast_res["mode"] in ("ast_block", "clamped_window")
        assert ast_res["snippet"]


def test_all_four_fixtures_pass_sandbox_for_turn_1_and_turn_2() -> None:
    clear_conversation_memory()
    for spec in list_fixtures():
        conv_id = f"conv-sandbox-{spec.id}"
        t1 = run_agent(
            fixture_id=spec.id,
            variant="v2",
            conversation_id=conv_id,
            turn_index=1,
            mode="deterministic",
        )
        assert t1.sandbox_verification.pre_patch_failed is True
        assert t1.sandbox_verification.passed is True
        assert t1.sandbox_verification.exit_code == 0

        t2 = run_agent(
            fixture_id=spec.id,
            variant="v2",
            conversation_id=conv_id,
            turn_index=2,
            followup_prompt=spec.suggested_followup,
            mode="deterministic",
        )
        assert t2.sandbox_verification.pre_patch_failed is True
        assert t2.sandbox_verification.passed is True
        assert t2.sandbox_verification.exit_code == 0
        assert t2.patch_diff != t1.patch_diff


def _load_patched_module(spec_id: str, patch_diff: str, module_name: str):
    spec = next(f for f in list_fixtures() if f.id == spec_id)
    tmp_dir = Path(tempfile.mkdtemp(prefix=f"verify_{spec_id}_"))
    repo_copy = tmp_dir / "repo"
    shutil.copytree(spec.repo_dir, repo_copy)
    apply_unified_diff(repo_copy, patch_diff)
    mod_path = repo_copy / spec.target_file
    module_spec = importlib.util.spec_from_file_location(module_name, mod_path)
    assert module_spec is not None and module_spec.loader is not None
    mod = importlib.util.module_from_spec(module_spec)
    sys.modules[module_name] = mod
    module_spec.loader.exec_module(mod)
    return mod, tmp_dir


def test_turn_2_followup_refinements_preserve_contracts() -> None:
    clear_conversation_memory()

    # 1. py_pagination_offbyone: clamp_page=False optional param & preserved default behavior
    res_pag = run_agent(
        fixture_id="py_pagination_offbyone",
        variant="v2",
        turn_index=2,
        followup_prompt="Support optional clamp_page=False",
        mode="deterministic",
    )
    mod_pag, tmp1 = _load_patched_module(
        "py_pagination_offbyone", res_pag.patch_diff, "_test_mod_pag"
    )
    try:
        clamped = mod_pag.paginate_items([1, 2, 3], page=99, page_size=2, clamp_page=True)
        assert clamped["page"] == 2
        assert clamped["items"] == [3]
        default_res = mod_pag.paginate_items([1, 2, 3], page=1, page_size=2)
        assert set(default_res.keys()) == {
            "items",
            "page",
            "page_size",
            "total_items",
            "total_pages",
            "has_next",
            "has_prev",
        }
    finally:
        shutil.rmtree(tmp1, ignore_errors=True)

    # 2. py_config_schema_drift: whitespace/case normalization + strict ValueError on port
    res_cfg = run_agent(
        fixture_id="py_config_schema_drift",
        variant="v2",
        turn_index=2,
        followup_prompt="Normalize whitespace and case while preserving port ValueError",
        mode="deterministic",
    )
    mod_cfg, tmp2 = _load_patched_module(
        "py_config_schema_drift", res_cfg.patch_diff, "_test_mod_cfg"
    )
    try:
        cfg = mod_cfg.parse_service_config(
            {
                "APP_ENV": " Staging ",
                "APP_DEBUG": " FALSE ",
                "APP_PORT": " 8080 ",
                "ALLOWED_HOSTS": " a.example.com , b.example.com ",
            }
        )
        assert cfg.app_env == "staging"
        assert cfg.debug is False
        assert cfg.port == 8080
        assert cfg.allowed_hosts == ["a.example.com", "b.example.com"]
        with pytest.raises(ValueError):
            mod_cfg.parse_service_config({"APP_PORT": "bad"})
    finally:
        shutil.rmtree(tmp2, ignore_errors=True)

    # 3. py_retry_timeout_leak: backoff cap without altering compute_backoff signature
    res_ret = run_agent(
        fixture_id="py_retry_timeout_leak",
        variant="v2",
        turn_index=2,
        followup_prompt="Add max backoff cap without altering compute_backoff signature",
        mode="deterministic",
    )
    mod_ret, tmp3 = _load_patched_module(
        "py_retry_timeout_leak", res_ret.patch_diff, "_test_mod_ret"
    )
    try:
        sig = list(inspect.signature(mod_ret.compute_backoff).parameters.keys())
        assert sig == ["attempt", "base_delay", "jitter"]
        assert mod_ret.compute_backoff(20, base_delay=1.0, jitter=0.0) <= 30.0
    finally:
        shutil.rmtree(tmp3, ignore_errors=True)

    # 4. py_csv_unicode_export: formula injection guard + NFC while keeping CSV_COLUMNS order
    res_csv = run_agent(
        fixture_id="py_csv_unicode_export",
        variant="v2",
        turn_index=2,
        followup_prompt="Guard CSV formulas while preserving CSV_COLUMNS",
        mode="deterministic",
    )
    mod_csv, tmp4 = _load_patched_module(
        "py_csv_unicode_export", res_csv.patch_diff, "_test_mod_csv"
    )
    try:
        assert mod_csv.CSV_COLUMNS == [
            "invoice_id",
            "customer",
            "currency",
            "amount",
            "tax",
            "total",
        ]
        exported = mod_csv.export_invoices_csv(
            [
                {
                    "invoice_id": "INV-1",
                    "customer": "=cmd|'/C calc'!A0",
                    "currency": "USD",
                    "amount": "10.00",
                    "tax": None,
                }
            ]
        )
        rows = list(csv.DictReader(io.StringIO(exported)))
        assert rows[0]["customer"].startswith("'")
    finally:
        shutil.rmtree(tmp4, ignore_errors=True)
