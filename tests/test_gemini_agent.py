"""Gemini 3.8 Flash Interactions API 멀티모달 영수증 스캐너 & 실시간 AI 상담 단위·계약 테스트."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from medipass.adapters.api_server import app
from medipass.config import Settings
from medipass.core.gemini_agent import (
    MEDIPASS_TOOL_DECLARATIONS,
    run_gemini_agent_chat,
    scan_receipt_and_audit,
)
from medipass.core.models import (
    AiChatRequest,
    NonPaymentBenchmark,
    QuoteAuditResult,
    QuoteFairnessGrade,
)
from medipass.core.pipeline import _representative_hospital_price


def _settings_without_gemini() -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        medipass_gemini_api_key="",
        gemini_api_key="",
        gemini_model="gemini-3.8-flash",
    )


def test_representative_hospital_price_clamps_wide_range_mini_option() -> None:
    bench = NonPaymentBenchmark(
        npay_cd="MX1220000",
        canonical_name="도수치료",
        official_name="도수치료",
        sido_median_krw=100_000,
    )
    # 2만~40만 광폭 구간(미니 옵션 포함)은 중간가 10만 원을 보수적 대표가로 사용
    assert _representative_hospital_price(20_000, 400_000, bench) == 100_000
    # 일반 단일·좁은 구간(MRI 45만~48만)은 최저가 그대로 사용
    assert _representative_hospital_price(450_000, 480_000, bench) == 450_000


@pytest.mark.asyncio
async def test_scan_receipt_rejects_unsupported_mime_and_missing_key() -> None:
    bad = await scan_receipt_and_audit(
        b"hello", "text/plain", settings=_settings_without_gemini()
    )
    assert bad.status == "ERROR"

    no_key = await scan_receipt_and_audit(
        b"\x89PNG\r\n\x1a\nfake", "image/png", settings=_settings_without_gemini()
    )
    assert no_key.status == "UNAVAILABLE"


@pytest.mark.asyncio
async def test_scan_receipt_multimodal_stateless_and_chains_audit_and_bundle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_calls: list[dict] = []

    def fake_creator(**kwargs):
        captured_calls.append(kwargs)
        payload = {
            "document_type": "병원 비급여 견적서",
            "hospital_name": "분당OO정형외과의원",
            "location_hint": "성남시 분당구",
            "items": [
                {
                    "raw_name": "척추 MRI (요천추 일반, 3.0T)",
                    "treatment_query": "허리 MRI",
                    "unit_price_krw": 650_000,
                    "session_count": 1,
                    "total_price_krw": 650_000,
                    "options_note": "3.0T",
                },
                {
                    "raw_name": "근골격계 도수치료 (40분)",
                    "treatment_query": "도수치료",
                    "unit_price_krw": 100_000,
                    "session_count": 3,
                    "total_price_krw": 300_000,
                    "options_note": "40분",
                },
                {
                    "raw_name": "체외충격파 (ESWT)",
                    "treatment_query": "체외충격파",
                    "unit_price_krw": 80_000,
                    "session_count": 2,
                    "total_price_krw": 160_000,
                    "options_note": "",
                },
            ],
            "total_nonpayment_krw": 1_110_000,
            "detected_option_warnings": ["MRI 조영제 80,000원 별도"],
            "summary_note": "비급여 3개 항목 확인",
        }
        return SimpleNamespace(
            id="int_scan_1",
            status="completed",
            output_text=json.dumps(payload, ensure_ascii=False),
        )

    async def fake_audit(**kwargs) -> QuoteAuditResult:
        return QuoteAuditResult(
            status="OK",
            fairness_grade=QuoteFairnessGrade.OVERPRICED_WARNING,
            fairness_label="고가 주의 (지역 평균 +20% 초과)",
            headline="허리 MRI 650,000원 견적은 분당 평균 대비 +32.1%입니다.",
            quoted_price_krw=kwargs["quoted_price_krw"],
            reference_price_krw=492_021,
            diff_vs_reference_krw=157_979,
            diff_vs_reference_pct=32.1,
            potential_max_saving_krw=200_000,
            audit_hash="abc123def456",
        )

    monkeypatch.setattr("medipass.core.gemini_agent.audit_hospital_quote", fake_audit)

    result = await scan_receipt_and_audit(
        b"\x89PNG\r\n\x1a\nfake-image-bytes",
        "image/png",
        silson_generation=4,
        monthly_nonpayment_premium_krw=30_000,
        ytd_nonpayment_payout_krw=750_000,
        settings=_settings_without_gemini(),
        interaction_creator=fake_creator,
    )

    assert result.status == "OK"
    assert result.privacy_mode == "stateless_no_store"
    # store=False 무저장 프라이버시 및 신형 response_format 스키마 검증
    assert len(captured_calls) == 1
    assert captured_calls[0]["store"] is False
    assert captured_calls[0]["model"] == "gemini-3.8-flash"
    assert captured_calls[0]["response_format"]["type"] == "text"
    assert captured_calls[0]["response_format"]["mime_type"] == "application/json"

    assert result.extraction is not None
    assert len(result.extraction.items) == 3
    assert result.extraction.total_nonpayment_krw == 1_110_000
    assert result.primary_quote_audit is not None
    assert result.primary_quote_audit.fairness_grade == QuoteFairnessGrade.OVERPRICED_WARNING
    assert result.bundle_optimization is not None
    assert result.bundle_optimization.gain_vs_full_claim_krw > 0


@pytest.mark.asyncio
async def test_gemini_agent_chat_function_calling_loop() -> None:
    calls: list[dict] = []

    def fake_creator(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            return SimpleNamespace(
                id="int_turn_1",
                status="requires_action",
                output_text=None,
                steps=[
                    SimpleNamespace(
                        type="function_call",
                        id="fc_bundle_1",
                        name="medipass_optimize_bundle_claim",
                        arguments={
                            "items": [
                                {"name": "허리 MRI", "unit_cost_krw": 450_000, "session_count": 1},
                                {"name": "도수치료", "unit_cost_krw": 100_000, "session_count": 3},
                                {"name": "체외충격파", "unit_cost_krw": 80_000, "session_count": 2},
                            ],
                            "generation": 4,
                            "monthly_nonpayment_premium_krw": 30_000,
                            "ytd_nonpayment_payout_krw": 550_000,
                        },
                    )
                ],
            )
        return SimpleNamespace(
            id="int_turn_2",
            status="completed",
            output_text="결정론 DP 최적화 결과, MRI 1회 + 도수 1회 + 충격파 1회만 청구하면 전액 청구 대비 **+170,000원** 더 유리합니다.",
            steps=[],
        )

    resp = await run_gemini_agent_chat(
        AiChatRequest(
            message="허리 MRI 45만 + 도수 10만 3회 + 충격파 8만 2회 묶음 최적 조합 알려줘",
            silson_generation=4,
            monthly_nonpayment_premium_krw=30_000,
            ytd_nonpayment_payout_krw=550_000,
        ),
        settings=_settings_without_gemini(),
        interaction_creator=fake_creator,
    )

    assert resp.status == "OK"
    assert resp.interaction_id == "int_turn_2"
    assert len(resp.tool_traces) == 1
    assert resp.tool_traces[0].tool_name == "medipass_optimize_bundle_claim"
    assert resp.sync_bundle is not None
    assert resp.sync_bundle.gain_vs_full_claim_krw == 170_000
    assert "+170,000원" in resp.reply

    # 2번째 턴에서 previous_interaction_id, function_result 및 tools 재전송 규칙 준수 검증
    assert len(calls) == 2
    assert calls[1]["previous_interaction_id"] == "int_turn_1"
    assert len(calls[1]["tools"]) == len(MEDIPASS_TOOL_DECLARATIONS)
    assert calls[1]["input"][0]["type"] == "function_result"
    assert calls[1]["input"][0]["call_id"] == "fc_bundle_1"


def test_api_healthz_exposes_gemini_status_without_secret() -> None:
    client = TestClient(app)
    r = client.get("/healthz")
    assert r.status_code == 200
    body = r.json()
    assert "gemini_ai" in body["configured_apis"]
    assert body["configured_apis"]["gemini_model"] == "gemini-3.8-flash"
    # API 키 문자열이 절대 노출되지 않아야 함
    assert "AQ." not in r.text
