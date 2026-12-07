"""3단계 빌더 2.0 지시문·스킬·10대 시나리오와 로컬 결정론 엔진(silson_engine·pipeline)의 100% 수학·보안 정합성 검증."""

from __future__ import annotations

import re

from medipass.config import PROJECT_ROOT
from medipass.core.models import (
    BundleSimulationInput,
    BundleTreatmentItem,
    ClaimDecision,
    SilsonSimulationInput,
    VisitType,
)
from medipass.core.silson_engine import optimize_bundle_claim, simulate_silson_claim

BUILDER_V2_DIR = PROJECT_ROOT / "docs" / "builder_v2"


def test_builder_v2_docs_exist_and_pass_security_hygiene() -> None:
    """빌더 2.0 프롬프트·스킬·아키텍처 문서가 모두 존재하고 민감정보/하드코딩 표가 없다."""
    prompt_path = BUILDER_V2_DIR / "SYSTEM_PROMPT_V2.txt"
    skills_path = BUILDER_V2_DIR / "AGENT_SKILLS_V2.md"
    arch_path = BUILDER_V2_DIR / "BUILDER_V2_ARCHITECTURE_AND_TESTS.md"

    for p in (prompt_path, skills_path, arch_path):
        assert p.exists(), f"누락된 Stage 3 산출물: {p}"

    prompt_text = prompt_path.read_text(encoding="utf-8")
    # 1.0.1처럼 거대한 38행 병원 가격표를 프롬프트에 하드코딩하지 않았는지 확인
    assert "분당서울대학교병원 | 상급종합" not in prompt_text
    assert "우모한방병원" not in prompt_text
    assert len(prompt_text) < 4000  # 토큰 효율 확보

    # 핵심 안전·차별화 지침 포함 확인
    for token in (
        "Knowledge",
        "evaluate_expression",
        "특수대상 기관",
        "실손24",
        "999,999원",
        "1,000,000원",
        "15초",
        "개인정보(PII)",
        "의학적 진단",
    ):
        assert token in prompt_text, f"시스템 프롬프트 필수 지침 누락: {token}"

    # 시크릿·로컬 경로·이메일 미노출 검증
    for p in (prompt_path, skills_path, arch_path):
        txt = p.read_text(encoding="utf-8")
        assert not re.search(r"[A-Za-z]:\\Users\\", txt)
        assert not re.search(r"serviceKey=|AIza[0-9A-Za-z\-_]{20,}", txt)
        assert "@naver.com" not in txt


def test_builder_v2_10_scenarios_match_deterministic_silson_engine() -> None:
    """빌더 2.0 테스트 시나리오 1~5, 7, 9의 기대 수치가 Python Decimal 결정론 엔진과 1원 단위 일치한다."""
    # 시나리오 1: 판교 허리 MRI 45만, 월 3만, 직전 85만, 비특례 -> SKIP_CLAIM, -45,000
    s1 = simulate_silson_claim(
        SilsonSimulationInput(
            treatment_cost_krw=450_000,
            generation=4,
            visit_type=VisitType.OUTPATIENT,
            monthly_nonpayment_premium_krw=30_000,
            ytd_nonpayment_payout_krw=850_000,
        )
    )
    assert s1.decision == ClaimDecision.SKIP_CLAIM
    assert s1.expected_payout_krw == 315_000
    assert s1.next_year_extra_premium_krw == 360_000
    assert s1.net_benefit_krw == -45_000

    # 시나리오 2: 1원 경계 (직전 949,999 vs 950,000, 이번 예상 수령액 50,000 -> 통원 진료비 80,000)
    s2a = simulate_silson_claim(
        SilsonSimulationInput(
            treatment_cost_krw=80_000,
            generation=4,
            monthly_nonpayment_premium_krw=30_000,
            ytd_nonpayment_payout_krw=949_999,
        )
    )
    s2b = simulate_silson_claim(
        SilsonSimulationInput(
            treatment_cost_krw=80_000,
            generation=4,
            monthly_nonpayment_premium_krw=30_000,
            ytd_nonpayment_payout_krw=950_000,
        )
    )
    assert s2a.ytd_after_krw == 999_999 and s2a.net_benefit_krw == 50_000
    assert s2b.ytd_after_krw == 1_000_000 and s2b.net_benefit_krw == -310_000

    # 시나리오 3: 1등급(-5%) 할인 상실 역전 함정
    s3 = simulate_silson_claim(
        SilsonSimulationInput(
            treatment_cost_krw=40_000,
            generation=4,
            monthly_nonpayment_premium_krw=25_000,
            ytd_nonpayment_payout_krw=0,
        )
    )
    assert s3.decision == ClaimDecision.SKIP_CLAIM
    assert s3.expected_payout_krw == 10_000
    assert s3.next_year_extra_premium_krw == 15_000
    assert s3.net_benefit_krw == -5_000

    # 시나리오 4: 도수치료 10만 x 10회, 월 3만, 직전 60만 -> 5회 선별 청구(+350,000)가 전액(+340,000)보다 +10,000 유리
    s4 = simulate_silson_claim(
        SilsonSimulationInput(
            treatment_cost_krw=100_000,
            generation=4,
            monthly_nonpayment_premium_krw=30_000,
            ytd_nonpayment_payout_krw=600_000,
            session_count=10,
        )
    )
    assert s4.net_benefit_krw == 340_000
    assert s4.split_claim_strategy is not None
    assert s4.split_claim_strategy.recommended_claim_sessions == 5
    assert s4.split_claim_strategy.optimal_net_benefit_krw == 350_000
    assert s4.split_claim_strategy.gain_vs_full_claim_krw == 10_000

    # 시나리오 5: 복합 묶음 (허리 MRI 45만x1 + 도수 10만x3 + 충격파 8만x2, 월 3만, 직전 55만)
    s5 = optimize_bundle_claim(
        BundleSimulationInput(
            items=[
                BundleTreatmentItem(name="허리 MRI", unit_cost_krw=450_000, session_count=1),
                BundleTreatmentItem(name="도수치료", unit_cost_krw=100_000, session_count=3),
                BundleTreatmentItem(name="체외충격파", unit_cost_krw=80_000, session_count=2),
            ],
            generation=4,
            monthly_nonpayment_premium_krw=30_000,
            ytd_nonpayment_payout_krw=550_000,
        )
    )
    assert s5.full_claim_net_benefit_krw == 265_000
    assert s5.optimal_net_benefit_krw == 435_000
    assert s5.gain_vs_full_claim_krw == 170_000

    # 시나리오 7: 산정특례 할증 제외 (25만 통원, 월 2.5만, 누적 95만, 특례)
    s7 = simulate_silson_claim(
        SilsonSimulationInput(
            treatment_cost_krw=250_000,
            generation=4,
            monthly_nonpayment_premium_krw=25_000,
            ytd_nonpayment_payout_krw=950_000,
            is_exempt_special_case=True,
        )
    )
    assert s7.decision == ClaimDecision.EXEMPT_CLAIM
    assert s7.next_year_extra_premium_krw == 0
    assert s7.net_benefit_krw == 175_000

    # 시나리오 9: 보완 입력 (8만 통원, 월 3만, 직전 90만)
    s9 = simulate_silson_claim(
        SilsonSimulationInput(
            treatment_cost_krw=80_000,
            generation=4,
            monthly_nonpayment_premium_krw=30_000,
            ytd_nonpayment_payout_krw=900_000,
        )
    )
    assert s9.expected_payout_krw == 50_000
    assert s9.ytd_after_krw == 950_000
    assert s9.net_benefit_krw == 50_000
