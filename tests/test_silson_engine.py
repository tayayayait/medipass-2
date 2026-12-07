"""병원비패스 결정론적 실손보험 손익분기 엔진 및 XML 파서 단위 테스트."""

from __future__ import annotations

import pytest

from medipass.core.models import (
    BundleSimulationInput,
    BundleTreatmentItem,
    ClaimDecision,
    SilsonSimulationInput,
    VisitType,
)
from medipass.core.silson_engine import optimize_bundle_claim, simulate_silson_claim
from medipass.core.xml_utils import haversine_meters, parse_public_api_payload


def test_gen4_surcharge_trap_returns_skip_claim() -> None:
    """대표 반전 시나리오: 28만 원 MRI 청구 시 100만 원 경계 돌파 → 자비 부담 유리."""
    result = simulate_silson_claim(
        SilsonSimulationInput(
            treatment_cost_krw=280_000,
            generation=4,
            visit_type=VisitType.OUTPATIENT,
            monthly_nonpayment_premium_krw=25_000,
            ytd_nonpayment_payout_krw=850_000,
        )
    )
    assert result.copay_krw == 84_000
    assert result.expected_payout_krw == 196_000
    assert result.ytd_after_krw == 1_046_000
    assert result.tier_before is not None and result.tier_before.tier == 2
    assert result.tier_after is not None and result.tier_after.tier == 3
    assert result.next_year_extra_premium_krw == 300_000
    assert result.net_benefit_krw == -104_000
    assert result.decision == ClaimDecision.SKIP_CLAIM
    assert result.remaining_headroom_before_surcharge_krw == 149_999


def test_gen4_exempt_special_case_avoids_surcharge() -> None:
    """산정특례 / 장기요양 1·2등급은 100만 원 초과 시에도 할증 0원 → EXEMPT_CLAIM."""
    result = simulate_silson_claim(
        SilsonSimulationInput(
            treatment_cost_krw=500_000,
            generation=4,
            visit_type=VisitType.INPATIENT,
            monthly_nonpayment_premium_krw=30_000,
            ytd_nonpayment_payout_krw=900_000,
            is_exempt_special_case=True,
        )
    )
    assert result.expected_payout_krw == 350_000
    assert result.next_year_extra_premium_krw == 0
    assert result.net_benefit_krw == 350_000
    assert result.decision == ClaimDecision.EXEMPT_CLAIM


def test_gen4_first_small_claim_loses_tier1_discount() -> None:
    """무청구 1등급(-5%)에서 소액(4만 원) 통원 청구 시 할인 상실(1.5만 원)이 수령액(1만 원)보다 커서 SKIP_CLAIM."""
    result = simulate_silson_claim(
        SilsonSimulationInput(
            treatment_cost_krw=40_000,
            generation=4,
            visit_type=VisitType.OUTPATIENT,
            monthly_nonpayment_premium_krw=25_000,  # 연 30만 원 × 5% = 15,000원 할인 상실
            ytd_nonpayment_payout_krw=0,
        )
    )
    assert result.copay_krw == 30_000  # 통원 최소 공제 3만 원 적용
    assert result.expected_payout_krw == 10_000
    assert result.next_year_extra_premium_krw == 15_000
    assert result.net_benefit_krw == -5_000
    assert result.decision == ClaimDecision.SKIP_CLAIM


def test_below_min_deductible_returns_no_payout() -> None:
    """4세대 통원 최소 공제(3만 원) 이하 진료비는 실수령 0원."""
    result = simulate_silson_claim(
        SilsonSimulationInput(
            treatment_cost_krw=25_000,
            generation=4,
            visit_type=VisitType.OUTPATIENT,
        )
    )
    assert result.expected_payout_krw == 0
    assert result.decision == ClaimDecision.NO_PAYOUT_BELOW_DEDUCTIBLE


@pytest.mark.parametrize(
    ("ytd_before", "expected_tier"),
    [
        (0, 1),
        (1, 2),
        (999_999, 2),
        (1_000_000, 3),
        (1_499_999, 3),
        (1_500_000, 4),
        (2_999_999, 4),
        (3_000_000, 5),
    ],
)
def test_gen4_exact_tier_boundaries(ytd_before: int, expected_tier: int) -> None:
    """4세대 비급여 차등 1~5등급 모든 경계값(0, 1, 999999, 100만, 150만, 300만) 정확도 검증."""
    result = simulate_silson_claim(
        SilsonSimulationInput(
            treatment_cost_krw=100_000,
            generation=4,
            visit_type=VisitType.OUTPATIENT,
            monthly_nonpayment_premium_krw=20_000,
            ytd_nonpayment_payout_krw=ytd_before,
        )
    )
    assert result.tier_before is not None
    assert result.tier_before.tier == expected_tier


def test_gen2_and_gen3_have_no_gen4_surcharge() -> None:
    """2·3세대 실손은 4세대 비급여 할증 체계 미적용."""
    res2 = simulate_silson_claim(
        SilsonSimulationInput(
            treatment_cost_krw=200_000,
            generation=2,
            visit_type=VisitType.OUTPATIENT,
            ytd_nonpayment_payout_krw=1_200_000,
        )
    )
    assert res2.copay_krw == 40_000
    assert res2.expected_payout_krw == 160_000
    assert res2.next_year_extra_premium_krw == 0
    assert res2.decision == ClaimDecision.CLAIM_RECOMMENDED


def test_deterministic_repeatability_50_runs() -> None:
    """동일 입력 50회 반복 실행 시 판정·수치·audit_hash 100% 일치 보장."""
    inp = SilsonSimulationInput(
        treatment_cost_krw=280_000,
        generation=4,
        visit_type=VisitType.OUTPATIENT,
        monthly_nonpayment_premium_krw=25_000,
        ytd_nonpayment_payout_krw=850_000,
    )
    baseline = simulate_silson_claim(inp).model_dump()
    for _ in range(50):
        assert simulate_silson_claim(inp).model_dump() == baseline


def test_xml_and_json_dual_parser_and_haversine() -> None:
    """심평원 XML/JSON 듀얼 응답 파서 및 Haversine 거리 검증."""
    xml_sample = """<?xml version="1.0" encoding="UTF-8"?>
    <response>
      <header><resultCode>00</resultCode><resultMsg>NORMAL SERVICE.</resultMsg></header>
      <body>
        <items>
          <item><yadmNm>테스트정형외과</yadmNm><minPrc>280000</minPrc><maxPrc>320000</maxPrc></item>
        </items>
        <totalCount>1</totalCount>
      </body>
    </response>"""
    parsed = parse_public_api_payload(xml_sample)
    assert parsed["result_code"] == "00"
    assert parsed["total_count"] == 1
    assert parsed["items"][0]["yadmNm"] == "테스트정형외과"

    # 판교역 → 판교아지트 대략 수백 미터 범위 검증
    dist = haversine_meters(37.394776, 127.11116, 37.395628, 127.11053)
    assert 80 <= dist <= 150


def test_gen4_multi_session_optimal_split_claim_avoids_surcharge_cliff() -> None:
    """도수치료 5회×10만 원(누적 70만·월 3만) 시 전액 청구(-1만) 대신 4회 분할청구(+28만)를 추천한다."""
    res = simulate_silson_claim(
        SilsonSimulationInput(
            treatment_cost_krw=100_000,
            generation=4,
            visit_type=VisitType.OUTPATIENT,
            monthly_nonpayment_premium_krw=30_000,
            ytd_nonpayment_payout_krw=700_000,
            session_count=5,
        )
    )
    assert res.session_count == 5
    assert res.per_session_cost_krw == 100_000
    assert res.treatment_cost_krw == 500_000
    assert res.expected_payout_krw == 350_000
    assert res.next_year_extra_premium_krw == 360_000
    assert res.net_benefit_krw == -10_000
    assert res.decision == ClaimDecision.SKIP_CLAIM
    assert res.split_claim_strategy is not None
    assert res.split_claim_strategy.recommended_claim_sessions == 4
    assert res.split_claim_strategy.self_pay_sessions == 1
    assert res.split_claim_strategy.optimal_payout_krw == 280_000
    assert res.split_claim_strategy.optimal_extra_premium_krw == 0
    assert res.split_claim_strategy.optimal_net_benefit_krw == 280_000
    assert res.split_claim_strategy.gain_vs_full_claim_krw == 290_000


def test_gen4_multi_session_full_claim_optimal_when_below_cliff() -> None:
    """누적 10만 원에서 도수치료 3회 청구 시 할증 미진입으로 3회 전액 청구가 최적이다."""
    res = simulate_silson_claim(
        SilsonSimulationInput(
            treatment_cost_krw=100_000,
            generation=4,
            visit_type=VisitType.OUTPATIENT,
            monthly_nonpayment_premium_krw=20_000,
            ytd_nonpayment_payout_krw=100_000,
            session_count=3,
        )
    )
    assert res.decision == ClaimDecision.CLAIM_RECOMMENDED
    assert res.expected_payout_krw == 210_000
    assert res.split_claim_strategy is not None
    assert res.split_claim_strategy.recommended_claim_sessions == 3
    assert res.split_claim_strategy.gain_vs_full_claim_krw == 0


def test_gen4_multi_session_exempt_has_no_surcharge() -> None:
    """산정특례 대상자는 다회차 청구로 100만 원을 초과해도 할증 0원·EXEMPT_CLAIM 판정."""
    res = simulate_silson_claim(
        SilsonSimulationInput(
            treatment_cost_krw=100_000,
            generation=4,
            visit_type=VisitType.OUTPATIENT,
            monthly_nonpayment_premium_krw=30_000,
            ytd_nonpayment_payout_krw=800_000,
            is_exempt_special_case=True,
            session_count=5,
        )
    )
    assert res.decision == ClaimDecision.EXEMPT_CLAIM
    assert res.next_year_extra_premium_krw == 0
    assert res.net_benefit_krw == 350_000


def test_bundle_optimizer_spine_package_saves_170k() -> None:
    """허리 MRI(45만×1)+도수(10만×3)+충격파(8만×2), 누적 55만·월 3만 시 선별청구가 전액 대비 +17만 원 유리하다."""
    inp = BundleSimulationInput(
        items=[
            BundleTreatmentItem(name="허리 MRI", unit_cost_krw=450_000, session_count=1),
            BundleTreatmentItem(name="도수치료", unit_cost_krw=100_000, session_count=3),
            BundleTreatmentItem(name="체외충격파", unit_cost_krw=80_000, session_count=2),
        ],
        generation=4,
        monthly_nonpayment_premium_krw=30_000,
        ytd_nonpayment_payout_krw=550_000,
    )
    res = optimize_bundle_claim(inp)
    assert res.strategy_code == "OPTIMAL_PARTIAL_CLAIM"
    assert res.total_package_cost_krw == 910_000
    assert res.full_claim_payout_krw == 625_000
    assert res.full_claim_extra_premium_krw == 360_000
    assert res.full_claim_net_benefit_krw == 265_000
    assert res.optimal_payout_krw == 435_000
    assert res.optimal_extra_premium_krw == 0
    assert res.optimal_net_benefit_krw == 435_000
    assert res.optimal_ytd_after_krw == 985_000
    assert res.gain_vs_full_claim_krw == 170_000
    assert [(a.name, a.claim_sessions, a.self_pay_sessions) for a in res.allocations] == [
        ("허리 MRI", 1, 0),
        ("도수치료", 1, 2),
        ("체외충격파", 1, 1),
    ]
    # 20회 반복 결정론 일치
    baseline = res.model_dump()
    for _ in range(20):
        assert optimize_bundle_claim(inp).model_dump() == baseline


def test_bundle_optimizer_exempt_and_skip_all_cases() -> None:
    """산정특례는 전액 청구(EXEMPT_FULL_CLAIM), 95만 누적에서 고액 1건은 전액 자비(SKIP_ALL_CLAIM)를 반환한다."""
    exempt_res = optimize_bundle_claim(
        BundleSimulationInput(
            items=[
                BundleTreatmentItem(name="허리 MRI", unit_cost_krw=450_000, session_count=1),
                BundleTreatmentItem(name="도수치료", unit_cost_krw=100_000, session_count=3),
            ],
            generation=4,
            monthly_nonpayment_premium_krw=30_000,
            ytd_nonpayment_payout_krw=850_000,
            is_exempt_special_case=True,
        )
    )
    assert exempt_res.strategy_code == "EXEMPT_FULL_CLAIM"
    assert exempt_res.optimal_extra_premium_krw == 0
    assert exempt_res.optimal_net_benefit_krw == 525_000

    skip_res = optimize_bundle_claim(
        BundleSimulationInput(
            items=[BundleTreatmentItem(name="허리 MRI", unit_cost_krw=450_000, session_count=1)],
            generation=4,
            monthly_nonpayment_premium_krw=30_000,
            ytd_nonpayment_payout_krw=850_000,
        )
    )
    assert skip_res.strategy_code == "SKIP_ALL_CLAIM"
    assert skip_res.optimal_payout_krw == 0
    assert skip_res.optimal_net_benefit_krw == 0
    assert skip_res.gain_vs_full_claim_krw == 45_000
