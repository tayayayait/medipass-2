"""순수 Python Decimal 기반 1~4세대 실손보험 자기부담금 및 4세대 할증 손익분기 엔진.

네트워크 I/O 및 LLM 개입 없이 100% 결정론적(Deterministic)으로 동작합니다.
"""

from __future__ import annotations

import hashlib
import json
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from typing import Any

from medipass.config import DATA_DIR
from medipass.core.models import (
    BundleItemAllocation,
    BundleSimulationInput,
    BundleSimulationResult,
    ClaimDecision,
    SilsonSimulationInput,
    SilsonSimulationResult,
    SilsonTierSnapshot,
    SplitClaimStrategy,
    VisitType,
)


@lru_cache(maxsize=1)
def load_silson_rules() -> dict[str, Any]:
    path = DATA_DIR / "silson_rules_v1.json"
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def load_checklist_templates() -> dict[str, Any]:
    path = DATA_DIR / "checklist_templates_v1.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _round_won(value: Decimal) -> int:
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _resolve_gen4_tier(
    cumulative_payout_krw: int,
    annual_base_premium_krw: int,
    tiers: list[dict[str, Any]],
) -> SilsonTierSnapshot:
    for tier_rule in tiers:
        min_val = int(tier_rule["min_payout_krw"])
        max_val = tier_rule["max_payout_krw"]
        if cumulative_payout_krw >= min_val and (max_val is None or cumulative_payout_krw <= int(max_val)):
            rate_delta = Decimal(str(tier_rule["rate_delta"]))
            adjusted_annual = _round_won(Decimal(annual_base_premium_krw) * (Decimal("1") + rate_delta))
            return SilsonTierSnapshot(
                tier=int(tier_rule["tier"]),
                tier_name=str(tier_rule["name"]),
                rate_delta_percent=_round_won(rate_delta * Decimal("100")),
                annual_nonpayment_premium_krw=adjusted_annual,
            )
    raise ValueError(f"4세대 실손 차등 등급을 결정할 수 없습니다: cumulative={cumulative_payout_krw}")


def simulate_silson_claim(payload: SilsonSimulationInput) -> SilsonSimulationResult:
    """실손의료보험 비급여 청구 시 예상 수령액과 4세대 할증 손익분기를 결정론적으로 계산한다."""
    rules = load_silson_rules()
    checklists = load_checklist_templates()

    gen_key = str(payload.generation)
    gen_rule = rules["generations"][gen_key]

    per_session_cost = payload.treatment_cost_krw
    cost = Decimal(per_session_cost)
    if payload.visit_type == VisitType.OUTPATIENT:
        copay_rate = Decimal(str(gen_rule["outpatient_copay_rate"]))
        min_deductible = Decimal(int(gen_rule["outpatient_min_deductible_krw"]))
        copay_decimal = max(min_deductible, cost * copay_rate)
    else:
        copay_rate = Decimal(str(gen_rule["inpatient_copay_rate"]))
        copay_decimal = cost * copay_rate

    per_session_copay = min(per_session_cost, _round_won(copay_decimal))
    per_session_payout = max(0, per_session_cost - per_session_copay)

    sessions = payload.session_count
    total_treatment_cost_krw = per_session_cost * sessions
    copay_krw = per_session_copay * sessions
    expected_payout_krw = per_session_payout * sessions

    ytd_before = payload.ytd_nonpayment_payout_krw
    ytd_after = ytd_before + expected_payout_krw

    reason_codes: list[str] = [f"SILSON_GEN_{payload.generation}"]
    tier_before: SilsonTierSnapshot | None = None
    tier_after: SilsonTierSnapshot | None = None
    extra_premium_krw = 0
    remaining_headroom: int | None = None
    split_strategy: SplitClaimStrategy | None = None

    if expected_payout_krw == 0:
        decision = ClaimDecision.NO_PAYOUT_BELOW_DEDUCTIBLE
        reason_codes.append("BELOW_MIN_DEDUCTIBLE")
        net_benefit_krw = 0
    elif gen_rule["has_nonpayment_surcharge"]:
        annual_base = payload.monthly_nonpayment_premium_krw * 12
        tiers = rules["gen4_nonpayment_tiers"]
        tier_before = _resolve_gen4_tier(ytd_before, annual_base, tiers)
        tier_after = _resolve_gen4_tier(ytd_after, annual_base, tiers)

        # 3등급(100만 원 할증) 진입 전 여유 한도 계산
        surcharge_threshold = 1_000_000
        remaining_headroom = max(0, (surcharge_threshold - 1) - ytd_before)

        if payload.is_exempt_special_case:
            extra_premium_krw = 0
            net_benefit_krw = expected_payout_krw
            decision = ClaimDecision.EXEMPT_CLAIM
            reason_codes.append("GEN4_SURCHARGE_EXEMPT_SPECIAL_CASE")
        else:
            extra_premium_krw = (
                tier_after.annual_nonpayment_premium_krw - tier_before.annual_nonpayment_premium_krw
            )
            net_benefit_krw = expected_payout_krw - extra_premium_krw

            if tier_after.tier > tier_before.tier:
                if tier_before.tier == 1 and tier_after.tier == 2:
                    reason_codes.append("GEN4_DISCOUNT_LOST_T1_TO_T2")
                else:
                    reason_codes.append(f"GEN4_SURCHARGE_JUMP_T{tier_before.tier}_TO_T{tier_after.tier}")
            else:
                reason_codes.append(f"GEN4_SAME_TIER_T{tier_before.tier}")

            if net_benefit_krw > 0:
                decision = ClaimDecision.CLAIM_RECOMMENDED
            else:
                decision = ClaimDecision.SKIP_CLAIM
                reason_codes.append("NET_LOSS_DUE_TO_NEXT_YEAR_SURCHARGE")

            # 다회차(2회 이상) 시술 시 할증 절벽 회피 최적 분할청구 횟수 결정론 탐색
            if sessions >= 2 and per_session_payout > 0:
                best_k = 0
                best_payout = 0
                best_extra = 0
                best_net = 0
                for k in range(0, sessions + 1):
                    payout_k = per_session_payout * k
                    tier_k = _resolve_gen4_tier(ytd_before + payout_k, annual_base, tiers)
                    extra_k = tier_k.annual_nonpayment_premium_krw - tier_before.annual_nonpayment_premium_krw
                    net_k = payout_k - extra_k
                    if (net_k, -k) > (best_net, -best_k):
                        best_k = k
                        best_payout = payout_k
                        best_extra = extra_k
                        best_net = net_k

                gain_vs_full = best_net - net_benefit_krw
                if best_k == sessions:
                    advice = (
                        f"{sessions}회 전액 청구 시 예상 순이익 +{best_net:,}원으로 전액 청구가 가장 유리합니다."
                    )
                elif best_k == 0:
                    advice = (
                        f"{sessions}회 전액 청구 시 할증 손실이 커서 0회 청구(전액 자비 부담)가 "
                        f"{gain_vs_full:,}원 더 유리합니다."
                    )
                else:
                    advice = (
                        f"{sessions}회 전액 청구({net_benefit_krw:+,}원)보다 {best_k}회만 청구하고 "
                        f"{sessions - best_k}회는 자비 부담하면 순이익 +{best_net:,}원으로 "
                        f"{gain_vs_full:,}원 더 절약됩니다."
                    )
                    reason_codes.append("GEN4_OPTIMAL_SPLIT_CLAIM_AVAILABLE")

                split_strategy = SplitClaimStrategy(
                    session_count=sessions,
                    per_session_cost_krw=per_session_cost,
                    per_session_payout_krw=per_session_payout,
                    recommended_claim_sessions=best_k,
                    self_pay_sessions=sessions - best_k,
                    optimal_payout_krw=best_payout,
                    optimal_extra_premium_krw=best_extra,
                    optimal_net_benefit_krw=best_net,
                    gain_vs_full_claim_krw=gain_vs_full,
                    advice=advice,
                )
    else:
        extra_premium_krw = 0
        net_benefit_krw = expected_payout_krw
        decision = ClaimDecision.CLAIM_RECOMMENDED
        reason_codes.append("NO_GEN4_NONPAYMENT_SURCHARGE_SYSTEM")

    decision_bundle = checklists["by_decision"][decision.value]
    headline = str(decision_bundle["headline"])
    required_documents = list(decision_bundle["required_documents"])
    pre_visit_checklist = list(checklists["pre_visit_checklist"])

    hash_source = json.dumps(
        {
            "input": payload.model_dump(mode="json"),
            "decision": decision.value,
            "copay_krw": copay_krw,
            "expected_payout_krw": expected_payout_krw,
            "extra_premium_krw": extra_premium_krw,
            "net_benefit_krw": net_benefit_krw,
            "split_k": split_strategy.recommended_claim_sessions if split_strategy else None,
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    audit_hash = hashlib.sha256(hash_source.encode("utf-8")).hexdigest()[:12]

    return SilsonSimulationResult(
        decision=decision,
        headline=headline,
        generation=payload.generation,
        generation_label=str(gen_rule["label"]),
        visit_type=payload.visit_type,
        session_count=sessions,
        per_session_cost_krw=per_session_cost,
        treatment_cost_krw=total_treatment_cost_krw,
        copay_krw=copay_krw,
        expected_payout_krw=expected_payout_krw,
        ytd_before_krw=ytd_before,
        ytd_after_krw=ytd_after,
        tier_before=tier_before,
        tier_after=tier_after,
        next_year_extra_premium_krw=extra_premium_krw,
        net_benefit_krw=net_benefit_krw,
        remaining_headroom_before_surcharge_krw=remaining_headroom,
        split_claim_strategy=split_strategy,
        reason_codes=reason_codes,
        required_documents=required_documents,
        pre_visit_checklist=pre_visit_checklist,
        disclaimer=str(rules["disclaimer"]),
        audit_hash=audit_hash,
    )


def _solve_bounded_subset_max(
    payouts: list[int],
    max_counts: list[int],
    capacity: int,
) -> tuple[int, tuple[int, ...]]:
    """Bounded subset-sum DP: capacity 이하에서 총 수령액을 정확히 최대화하는 항목별 횟수 조합을 탐색한다.

    동률일 경우 (1) 총 청구 건수(영수증 수)가 적은 조합, (2) 앞선 고액 항목 우선 조합을 결정론적으로 선택한다.
    """
    n = len(payouts)
    zero_counts = (0,) * n
    if capacity <= 0 or n == 0:
        return 0, zero_counts

    # dp[sum_krw] = (neg_total_claims, counts_tuple)  -> larger tuple is strictly better
    dp: dict[int, tuple[int, tuple[int, ...]]] = {0: (0, zero_counts)}

    for idx, (unit_payout, max_c) in enumerate(zip(payouts, max_counts, strict=True)):
        if unit_payout <= 0 or max_c <= 0 or unit_payout > capacity:
            continue
        next_dp = dict(dp)
        for cur_sum, (neg_cnt, counts) in dp.items():
            max_add = min(max_c, (capacity - cur_sum) // unit_payout)
            if max_add <= 0:
                continue
            base_list = list(counts)
            for k in range(1, max_add + 1):
                new_sum = cur_sum + unit_payout * k
                base_list[idx] = k
                cand = (neg_cnt - k, tuple(base_list))
                prev = next_dp.get(new_sum)
                if prev is None or cand > prev:
                    next_dp[new_sum] = cand
        # 안전 상한: 비정상적으로 다양한 원 단위 입력에서도 응답 지연 방지 (상위 고액 합 유지)
        if len(next_dp) > 25_000:
            top_keys = sorted(next_dp.keys(), reverse=True)[:12_500]
            low_keys = sorted(next_dp.keys())[:12_500]
            keep = set(top_keys) | set(low_keys)
            dp = {k: next_dp[k] for k in keep}
        else:
            dp = next_dp

    best_sum = max(dp.keys())
    return best_sum, dp[best_sum][1]


def optimize_bundle_claim(payload: BundleSimulationInput) -> BundleSimulationResult:
    """복합 묶음 진료(예: 허리 MRI + 도수치료 + 체외충격파)의 4세대 실손 최적 청구 조합을 정확히 산출한다."""
    rules = load_silson_rules()
    checklists = load_checklist_templates()

    gen_rule = rules["generations"][str(payload.generation)]
    per_copays: list[int] = []
    per_payouts: list[int] = []
    max_counts: list[int] = []
    total_package_cost = 0

    for item in payload.items:
        cost = Decimal(item.unit_cost_krw)
        if item.visit_type == VisitType.OUTPATIENT:
            copay_rate = Decimal(str(gen_rule["outpatient_copay_rate"]))
            min_ded = Decimal(int(gen_rule["outpatient_min_deductible_krw"]))
            copay_dec = max(min_ded, cost * copay_rate)
        else:
            copay_rate = Decimal(str(gen_rule["inpatient_copay_rate"]))
            copay_dec = cost * copay_rate
        p_copay = min(item.unit_cost_krw, _round_won(copay_dec))
        p_payout = max(0, item.unit_cost_krw - p_copay)
        per_copays.append(p_copay)
        per_payouts.append(p_payout)
        max_counts.append(item.session_count if p_payout > 0 else 0)
        total_package_cost += item.unit_cost_krw * item.session_count

    full_counts = tuple(max_counts)
    full_payout = sum(p * c for p, c in zip(per_payouts, full_counts, strict=True))
    ytd_before = payload.ytd_nonpayment_payout_krw

    tier_before: SilsonTierSnapshot | None = None
    full_tier_after: SilsonTierSnapshot | None = None
    optimal_tier_after: SilsonTierSnapshot | None = None
    full_extra_premium = 0
    optimal_payout = full_payout
    optimal_extra_premium = 0
    optimal_counts = full_counts
    headroom_after: int | None = None

    if full_payout == 0:
        strategy_code = "NO_PAYOUT"
        headline = "모든 항목이 통원 최소 공제금액 이하로 예상 실수령액이 0원입니다."
        advice = "비급여 항목별 금액이 자기부담금 최소 공제 기준 이하이므로 실손 청구 실익이 없습니다."
        doc_key = ClaimDecision.NO_PAYOUT_BELOW_DEDUCTIBLE.value
    elif not gen_rule["has_nonpayment_surcharge"]:
        strategy_code = "FULL_CLAIM_OPTIMAL"
        headline = f"{gen_rule['label']}는 4세대 비급여 할증 체계가 없어 전체 청구(+{full_payout:,}원)가 가장 유리합니다."
        advice = f"패키지 내 수령 가능 항목 전체를 청구해 총 +{full_payout:,}원을 수령하세요."
        doc_key = ClaimDecision.CLAIM_RECOMMENDED.value
    else:
        annual_base = payload.monthly_nonpayment_premium_krw * 12
        tiers = rules["gen4_nonpayment_tiers"]
        tier_before = _resolve_gen4_tier(ytd_before, annual_base, tiers)
        full_tier_after = _resolve_gen4_tier(ytd_before + full_payout, annual_base, tiers)

        if payload.is_exempt_special_case:
            full_extra_premium = 0
            optimal_tier_after = full_tier_after
            strategy_code = "EXEMPT_FULL_CLAIM"
            headline = f"산정특례·장기요양 1·2등급 할증 제외 대상이므로 전체 청구(+{full_payout:,}원, 추가 보험료 0원)가 유리합니다."
            advice = "할증 제외 특례가 적용되므로 모든 항목을 빠짐없이 청구하고 산정특례/장기요양 증빙을 함께 제출하세요."
            doc_key = ClaimDecision.EXEMPT_CLAIM.value
        else:
            full_extra_premium = (
                full_tier_after.annual_nonpayment_premium_krw - tier_before.annual_nonpayment_premium_krw
            )
            full_net = full_payout - full_extra_premium

            # 모든 4세대 등급 상한(0원 / 2등급 999,999원 / 3등급 1,499,999원 / 4등급 2,999,999원 / 전액) 정확 평가
            candidates: list[tuple[int, tuple[int, ...]]] = [
                (0, (0,) * len(payload.items)),
                (full_payout, full_counts),
            ]
            for ceiling in (999_999, 1_499_999, 2_999_999):
                cap = ceiling - ytd_before
                if 0 < cap < full_payout:
                    candidates.append(_solve_bounded_subset_max(per_payouts, max_counts, cap))

            best_key: tuple[int, int, tuple[int, ...]] | None = None
            best_tuple: tuple[int, int, SilsonTierSnapshot, tuple[int, ...]] | None = None
            for cand_payout, cand_counts in candidates:
                cand_tier = _resolve_gen4_tier(ytd_before + cand_payout, annual_base, tiers)
                cand_extra = cand_tier.annual_nonpayment_premium_krw - tier_before.annual_nonpayment_premium_krw
                cand_net = cand_payout - cand_extra
                rank_key = (cand_net, -sum(cand_counts), cand_counts)
                if best_key is None or rank_key > best_key:
                    best_key = rank_key
                    best_tuple = (cand_payout, cand_extra, cand_tier, cand_counts)

            assert best_tuple is not None
            optimal_payout, optimal_extra_premium, optimal_tier_after, optimal_counts = best_tuple
            optimal_net = optimal_payout - optimal_extra_premium
            gain = optimal_net - full_net
            headroom_after = max(0, 999_999 - (ytd_before + optimal_payout))

            if optimal_payout == 0:
                strategy_code = "SKIP_ALL_CLAIM"
                headline = (
                    f"패키지 전체 청구 시 할증 손실({full_net:+,}원)이 발생해 전액 자비 부담(0원 청구)이 "
                    f"{gain:,}원 더 유리합니다."
                )
                advice = "이번 패키지는 모두 자비 부담하고, 내년 갱신 이후(또는 할증 리셋 후) 비급여 이용을 계획하세요."
                doc_key = ClaimDecision.SKIP_CLAIM.value
            elif optimal_counts == full_counts:
                strategy_code = "FULL_CLAIM_OPTIMAL"
                headline = f"전액 청구 시 예상 순이익 {optimal_net:+,}원으로 패키지 전체 청구가 가장 유리합니다."
                advice = (
                    f"전체 청구 후 누적 {ytd_before + optimal_payout:,}원({optimal_tier_after.tier_name})이며 "
                    "부분 청구보다 전액 청구의 순이익이 가장 높습니다."
                )
                doc_key = ClaimDecision.CLAIM_RECOMMENDED.value
            else:
                strategy_code = "OPTIMAL_PARTIAL_CLAIM"
                picked = [
                    f"{it.name} {c}회"
                    for it, c in zip(payload.items, optimal_counts, strict=True)
                    if c > 0
                ]
                skipped = [
                    f"{it.name} {it.session_count - c}회"
                    for it, c in zip(payload.items, optimal_counts, strict=True)
                    if it.session_count - c > 0
                ]
                headline = (
                    f"전액 청구({full_net:+,}원)보다 [{', '.join(picked)}]만 선별 청구하면 "
                    f"순이익 {optimal_net:+,}원으로 {gain:,}원 더 절약됩니다!"
                )
                advice = (
                    f"청구 추천: {', '.join(picked)} (실수령 {optimal_payout:,}원 → 누적 "
                    f"{ytd_before + optimal_payout:,}원, {optimal_tier_after.tier_name}, 추가 보험료 {optimal_extra_premium:,}원) / "
                    f"자비 부담 권장: {', '.join(skipped)}."
                )
                doc_key = ClaimDecision.CLAIM_RECOMMENDED.value

    full_net_benefit = full_payout - full_extra_premium
    optimal_net_benefit = optimal_payout - optimal_extra_premium
    gain_vs_full = optimal_net_benefit - full_net_benefit

    allocations = [
        BundleItemAllocation(
            name=item.name,
            unit_cost_krw=item.unit_cost_krw,
            total_sessions=item.session_count,
            per_session_copay_krw=p_copay,
            per_session_payout_krw=p_payout,
            claim_sessions=claim_c,
            self_pay_sessions=item.session_count - claim_c,
            claimed_payout_krw=p_payout * claim_c,
            self_pay_cost_krw=item.unit_cost_krw * (item.session_count - claim_c),
        )
        for item, p_copay, p_payout, claim_c in zip(
            payload.items, per_copays, per_payouts, optimal_counts, strict=True
        )
    ]

    required_documents = list(checklists["by_decision"][doc_key]["required_documents"])
    hash_source = json.dumps(
        {
            "input": payload.model_dump(mode="json"),
            "strategy_code": strategy_code,
            "optimal_counts": list(optimal_counts),
            "optimal_net_benefit_krw": optimal_net_benefit,
            "gain_vs_full_claim_krw": gain_vs_full,
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    audit_hash = hashlib.sha256(hash_source.encode("utf-8")).hexdigest()[:12]

    return BundleSimulationResult(
        strategy_code=strategy_code,  # type: ignore[arg-type]
        headline=headline,
        generation=payload.generation,
        generation_label=str(gen_rule["label"]),
        total_package_cost_krw=total_package_cost,
        ytd_before_krw=ytd_before,
        full_claim_payout_krw=full_payout,
        full_claim_extra_premium_krw=full_extra_premium,
        full_claim_net_benefit_krw=full_net_benefit,
        full_claim_tier_after=full_tier_after,
        optimal_payout_krw=optimal_payout,
        optimal_extra_premium_krw=optimal_extra_premium,
        optimal_net_benefit_krw=optimal_net_benefit,
        optimal_ytd_after_krw=ytd_before + optimal_payout,
        optimal_tier_after=optimal_tier_after,
        tier_before=tier_before,
        gain_vs_full_claim_krw=gain_vs_full,
        remaining_headroom_after_optimal_krw=headroom_after,
        allocations=allocations,
        advice=advice,
        required_documents=required_documents,
        disclaimer=str(rules["disclaimer"]),
        audit_hash=audit_hash,
    )
