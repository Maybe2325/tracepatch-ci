from __future__ import annotations

from fastapi.testclient import TestClient

from tracepatch.agent import clear_conversation_memory
from tracepatch.server import app, rate_limiter


def test_health_and_fixtures_endpoints() -> None:
    rate_limiter.reset()
    client = TestClient(app)

    health = client.get("/api/health")
    assert health.status_code == 200
    hdata = health.json()
    assert hdata["status"] == "ok"
    assert hdata["sentry_sdk_version"].startswith("3.")
    assert hdata["fixture_count"] == 4
    assert "sentry_cloud_enabled" in hdata
    assert "llm_mode" in hdata

    fixtures_resp = client.get("/api/fixtures")
    assert fixtures_resp.status_code == 200
    fdata = fixtures_resp.json()
    assert len(fdata["fixtures"]) == 4


def test_compare_endpoint_ab_metrics_across_all_fixtures() -> None:
    rate_limiter.reset()
    clear_conversation_memory()
    client = TestClient(app)

    fixtures = client.get("/api/fixtures").json()["fixtures"]
    for spec in fixtures:
        fid = spec["id"]
        resp1 = client.post(
            "/api/compare",
            json={"fixture_id": fid, "turn_index": 1, "mode": "deterministic"},
        )
        assert resp1.status_code == 200
        d1 = resp1.json()
        assert d1["fixture_id"] == fid
        assert d1["v1"]["release"] == "tracepatch-ci@v1-baseline"
        assert d1["v2"]["release"] == "tracepatch-ci@v2-remediated"
        assert d1["comparison"]["input_token_reduction_pct"] >= 70.0
        assert d1["comparison"]["broken_tools_eliminated"] >= 1
        assert d1["comparison"]["both_verified_in_sandbox"] is True
        assert d1["v2"]["metrics"]["broken_tool_calls"] == 0

        # Turn 2 follow-up reusing conversation_id (omitting turn_index like frontend)
        resp2 = client.post(
            "/api/compare",
            json={
                "fixture_id": fid,
                "conversation_id": d1["conversation_id"],
                "followup_prompt": spec["suggested_followup"],
                "mode": "deterministic",
            },
        )
        assert resp2.status_code == 200
        d2 = resp2.json()
        assert d2["conversation_id"] == d1["conversation_id"]
        assert d2["v2"]["turn_index"] == 2
        assert d2["comparison"]["input_token_reduction_pct"] >= 70.0
        assert d2["comparison"]["broken_tools_eliminated"] >= 1
        assert d2["comparison"]["both_verified_in_sandbox"] is True


def test_run_endpoint_and_error_guards(monkeypatch) -> None:
    rate_limiter.reset()
    clear_conversation_memory()
    client = TestClient(app)

    # Single v2 run with custom_ci_log override
    ok_resp = client.post(
        "/api/run",
        json={
            "fixture_id": "py_config_schema_drift",
            "variant": "v2",
            "custom_ci_log": "FAILED tests/test_config_loader.py::test_parse_false_debug_string_is_falsy\n/github/workspace/src/config_loader.py:16: AssertionError",
            "mode": "deterministic",
        },
    )
    assert ok_resp.status_code == 200
    assert ok_resp.json()["sandbox_verification"]["passed"] is True

    # Unknown fixture -> 404
    not_found = client.post(
        "/api/run",
        json={"fixture_id": "unknown_fixture", "variant": "v2", "mode": "deterministic"},
    )
    assert not_found.status_code == 404

    # Live mode without OPENAI_API_KEY -> 400
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    no_key = client.post(
        "/api/run",
        json={"fixture_id": "py_config_schema_drift", "variant": "v2", "mode": "live"},
    )
    assert no_key.status_code == 400

    # Live mode with OPENAI_API_KEY + JUDGE_PASSCODE guard -> 403 when missing passcode
    monkeypatch.setenv("OPENAI_API_KEY", "sk-dummy-test-key-123456")
    monkeypatch.setenv("JUDGE_PASSCODE", "secret-judge-code")
    forbidden = client.post(
        "/api/run",
        json={"fixture_id": "py_config_schema_drift", "variant": "v2", "mode": "live"},
    )
    assert forbidden.status_code == 403

    # Rate limit guard -> 429 when limit exceeded
    monkeypatch.setenv("TRACEPATCH_RATE_LIMIT", "1")
    rate_limiter.reset()
    first = client.post(
        "/api/run",
        json={"fixture_id": "py_config_schema_drift", "variant": "v2", "mode": "deterministic"},
    )
    assert first.status_code == 200
    second = client.post(
        "/api/run",
        json={"fixture_id": "py_config_schema_drift", "variant": "v2", "mode": "deterministic"},
    )
    assert second.status_code == 429
    rate_limiter.reset()
