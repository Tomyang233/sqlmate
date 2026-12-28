import json
from time import monotonic
from types import SimpleNamespace

import httpx2
import pytest
from openai import APITimeoutError, OpenAI

from scripts.report_model_http import summarize
from sqlmate import model_pacing
from sqlmate.llm import call_model_before
from sqlmate.observability.model_http import (
    _Trace, _TracingClient, model_http_case, model_http_phase,
)
from sqlmate.settings import Settings


def test_http_trace_counts_sdk_retries_and_keeps_case_across_deadline_thread(tmp_path):
    def gateway(request):
        if request.headers["x-stainless-retry-count"] == "0":
            return httpx2.Response(429, headers={"Retry-After": "0.001"}, json={
                "error": {"message": "limited"},
            })
        return httpx2.Response(200, json={
            "id": "reply", "object": "chat.completion", "created": 0,
            "model": "fake", "choices": [],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
        })

    path = tmp_path / "model-http.jsonl"
    transport = httpx2.MockTransport(gateway)
    with OpenAI(
        api_key="dummy-key", base_url="https://example.invalid/v1", max_retries=1,
        http_client=_TracingClient(_Trace(path), 2, transport=transport),
    ) as client:
        with model_http_case("v2-planning", "edge_003"), model_http_phase("fallback"):
            call_model_before(monotonic() + 2, lambda: client.chat.completions.create(
                model="fake", messages=[{"role": "user", "content": "private prompt"}],
            ))

    encoded = path.read_text()
    assert "dummy-key" not in encoded and "private prompt" not in encoded
    report = summarize(map(json.loads, encoded.splitlines()))
    first, second = report["requests_in_start_order"]
    assert report["requests"] == 2 and report["sdk_retries"] == 1
    assert report["by_phase"] == {"fallback": 2}
    assert first["status"] == 429 and first["retry_after"] == "0.001" and first["usage"] is None
    assert second["status"] == 200 and second["usage"]["total_tokens"] == 5
    assert second["sample_id"] == "edge_003" and second["stage"] == "v2-planning"


def test_cadence_spans_use_request_start_order_and_include_failed_requests():
    starts = [{
        "session": "experiment", "request": index, "event": "start",
        "monotonic_ns": index * 2_000_000_000, "unix_ns": index,
        "gateway": "example.invalid", "stage": "control", "sample_id": "edge_003",
        "phase": "clarification", "sdk_retry": 0,
    } for index in range(1, 12)]
    terminal = {
        "session": "experiment", "request": 11, "event": "error",
        "monotonic_ns": 34_000_000_000, "error_type": "ReadTimeout",
    }
    report = summarize([*reversed(starts), terminal])
    assert report["without_observed_end"] == 10
    assert report["slow"]["n"] == 1
    row = report["requests_in_start_order"][-1]
    assert row["previous_5_starts_s"] == 10
    assert row["previous_10_starts_s"] == 20
    assert row["elapsed_s"] == 12


def test_http_trace_preserves_timeout_without_response_headers(tmp_path):
    def gateway(request):
        raise httpx2.ReadTimeout("private detail", request=request)

    path = tmp_path / "timeout.jsonl"
    with OpenAI(
        api_key="dummy-key", base_url="https://example.invalid/v1", max_retries=0,
        http_client=_TracingClient(_Trace(path), 1, transport=httpx2.MockTransport(gateway)),
    ) as client, pytest.raises(APITimeoutError):
        client.chat.completions.create(model="fake", messages=[{"role": "user", "content": "hi"}])

    encoded = path.read_text()
    row, = summarize(map(json.loads, encoded.splitlines()))["requests_in_start_order"]
    assert row["error_type"] == "ReadTimeout"
    assert row["status"] is None and row["elapsed_s"] is not None
    assert "private detail" not in encoded


def test_gateway_pacing_is_shared_across_clients_and_sdk_retries(tmp_path, monkeypatch):
    now = 100.0

    def sleep(seconds):
        nonlocal now
        now += seconds

    monkeypatch.setattr(model_pacing, "time", SimpleNamespace(
        monotonic_ns=lambda: round(now * 1e9), sleep=sleep,
    ))
    phases = []

    def gateway(request):
        phases.append(now)
        if len(phases) == 1:
            return httpx2.Response(429, json={"error": {"message": "limited"}})
        return httpx2.Response(200, json={"id": "reply", "choices": []})

    path = tmp_path / "paced.jsonl"
    logger = _Trace(path)
    pacer = model_pacing.GatewayPacer(rpm=20)
    transport = httpx2.MockTransport(gateway)
    with OpenAI(
        api_key="dummy-key", base_url="https://example.invalid/v1", max_retries=1,
        http_client=_TracingClient(logger, 2, pacer=pacer, transport=transport),
    ) as classifier, OpenAI(
        api_key="dummy-key", base_url="https://example.invalid/v1", max_retries=1,
        http_client=_TracingClient(logger, 3, pacer=pacer, transport=transport),
    ) as planner:
        monkeypatch.setattr(classifier, "_sleep_for_retry", lambda **kwargs: None)
        with model_http_phase("clarification"):
            classifier.chat.completions.create(model="fake", messages=[])
        with model_http_phase("planning"):
            planner.chat.completions.create(model="fake", messages=[])

        with model_pacing.model_request_deadline(now + 0.5), pytest.raises(model_pacing.GatewayPacingDeadline):
            planner.chat.completions.create(model="fake", messages=[])

    assert phases == pytest.approx([100, 110, 113])
    rows = summarize(map(json.loads, path.read_text().splitlines()))["requests_in_start_order"]
    assert [row["sdk_retry"] for row in rows] == [0, 1, 0]
    assert [row["phase"] for row in rows] == ["clarification", "clarification", "planning"]
    assert rows[0]["pacing_cooldown_s"] == 10
    assert rows[1]["pacing_wait_s"] == 10
    assert rows[1]["pacing_rpm"] == 20


def test_gateway_pacing_honors_retry_after_and_keeps_existing_longer_cooldown(monkeypatch):
    monkeypatch.setattr(model_pacing, "time", SimpleNamespace(monotonic_ns=lambda: 100_000_000_000))
    pacer = model_pacing.GatewayPacer(rpm=20)
    assert pacer.on_rate_limit({"retry-after-ms": "12500"}) == 12.5
    assert pacer.on_rate_limit({"retry-after": "2"}) == 12.5


def test_model_clients_for_same_gateway_share_gate_across_different_timeouts(monkeypatch):
    from sqlmate.observability.model_http import model_http_client

    monkeypatch.setenv(model_pacing.PACING_ENV, "1")
    clarify = model_http_client("https://example.invalid/v1", 60, rpm=20)["http_client"]
    planning = model_http_client("https://example.invalid/v1", 30, rpm=20)["http_client"]
    fallback = model_http_client("https://example.invalid/v1", 15, rpm=20)["http_client"]
    assert clarify.pacer is planning.pacer is fallback.pacer is not None


def test_gateway_pacing_enforces_rolling_window_and_does_not_charge_blocked_request(monkeypatch):
    now = 100_000_000_000

    def sleep(seconds):
        nonlocal now
        now += round(seconds * 1e9)

    monkeypatch.setattr(model_pacing, "time", SimpleNamespace(monotonic_ns=lambda: now, sleep=sleep))
    pacer = model_pacing.GatewayPacer(rpm=20)
    starts = [pacer.wait_for_request()[0] for _ in range(20)]
    with model_pacing.model_request_deadline(159), pytest.raises(model_pacing.GatewayPacingDeadline):
        pacer.wait_for_request()
    starts.extend(pacer.wait_for_request()[0] for _ in range(25))

    assert starts[19:21] == [157_000_000_000, 160_000_000_000]
    assert all(later - earlier >= 60_000_000_000 for earlier, later in zip(starts, starts[20:]))


def test_gateway_rpm_defaults_to_twenty_and_accepts_environment_override(monkeypatch):
    monkeypatch.delenv("LLM_HTTP_RPM", raising=False)
    assert Settings(_env_file=None).llm_http_rpm == 20
    monkeypatch.setenv("LLM_HTTP_RPM", "12")
    assert Settings(_env_file=None).llm_http_rpm == 12
