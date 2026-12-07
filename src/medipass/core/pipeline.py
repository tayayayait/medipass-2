"""병원비패스 통합 오케스트레이션 파이프라인 (위치 + 비급여 + 품질 교차검증 + 실손 손익분기)."""

from __future__ import annotations

import asyncio
import hashlib
import json

import httpx

from medipass.config import Settings, get_settings
from medipass.core.cache import TwoTierCache, get_shared_cache
from medipass.core.catalog import get_benchmark_stats, resolve_nonpayment_item
from medipass.core.hira_client import HiraClient
from medipass.core.location import resolve_location
from medipass.core.models import (
    FullPrecheckResult,
    HospitalPriceOffer,
    HospitalQualityProfile,
    HospitalVerifiedEntry,
    NonPaymentBenchmark,
    QuoteAuditResult,
    QuoteFairnessGrade,
    SilsonSimulationInput,
)
from medipass.core.silson_engine import load_checklist_templates, simulate_silson_claim

STANDARD_DISCLAIMER = (
    "본 결과는 건강보험심사평가원 공식 비급여·의료기관·병원평가 데이터와 "
    "금융위원회 1~4세대 실손의료보험 기준에 따른 1차 사전 검증 정보입니다. "
    "의학적 진단·처방을 제공하지 않으며, 실제 진료비(옵션·조영제 포함)와 개인 약관 특약은 "
    "방문 병원 및 가입 보험사를 통해 최종 확인하세요."
)

RESTRICTED_HOSPITAL_KEYWORDS = ("국군", "군병원", "경찰병원", "교도소", "구치소", "소년원")


def is_restricted_hospital(yadm_nm: str) -> bool:
    """군병원·경찰병원·교정시설 부속기관 등 일반인 이용 제한 가능성이 있는 특수기관 여부."""
    return any(keyword in yadm_nm for keyword in RESTRICTED_HOSPITAL_KEYWORDS)


def compute_value_score(
    offer: HospitalPriceOffer,
    quality: HospitalQualityProfile,
    *,
    has_target_depts: bool,
) -> float:
    """가격 경쟁력(55) + 전문의(20) + 장비·평가등급(25)을 0~100 결정론적 점수로 산출한다."""
    # 1. 가격 경쟁력 (최대 55점): 기준가 대비 절감률 +50% → 55점, 0% → 33점, -50% → 11점
    saving_clamped = max(-50.0, min(50.0, offer.saving_vs_reference_pct))
    price_score = 33.0 + (saving_clamped * 0.44)

    # 2. 전문의 점수 (최대 20점)
    spec_cnt = quality.target_dept_specialists if has_target_depts else quality.total_specialists
    if spec_cnt >= 5:
        spec_score = 20.0
    elif spec_cnt >= 3:
        spec_score = 16.0
    elif spec_cnt >= 1:
        spec_score = 12.0
    elif quality.total_specialists >= 1:
        spec_score = 6.0
    else:
        spec_score = 0.0

    # 3. 필수 장비(10점) + 심평원 평가등급(15점)
    if quality.has_required_equipment is True:
        equip_score = 10.0
    elif quality.has_required_equipment is None:
        equip_score = 7.0
    else:
        equip_score = 0.0

    if quality.grade1_count >= 2:
        eval_score = 15.0
    elif quality.grade1_count == 1:
        eval_score = 11.0
    elif quality.evaluation_grades:
        eval_score = 6.0
    else:
        eval_score = 5.0  # 평가 미대상 소규모 병원 중립 점수

    # 군병원 등 특수대상 기관은 일반인 이용 제한을 고려해 점수 보정
    special_penalty = 25.0 if is_restricted_hospital(offer.yadm_nm) else 0.0

    return round(min(100.0, max(0.0, price_score + spec_score + equip_score + eval_score - special_penalty)), 1)


async def run_full_precheck(
    location_query: str,
    treatment_query: str,
    *,
    silson_input: SilsonSimulationInput | None = None,
    silson_generation: int | None = None,
    monthly_nonpayment_premium_krw: int | None = None,
    ytd_nonpayment_payout_krw: int | None = None,
    is_exempt_special_case: bool = False,
    session_count: int = 1,
    require_saturday: bool = False,
    require_night: bool = False,
    top_k: int = 5,
    settings: Settings | None = None,
    cache: TwoTierCache | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> FullPrecheckResult:
    """위치 정규화 → 비급여 가격 검색 → 상위 후보 ykiho 병렬 품질 검증 → 실손 손익분기 원샷 실행."""
    cfg = settings or get_settings()
    ttl_cache = cache or get_shared_cache(ttl_seconds=cfg.cache_ttl_seconds)
    checklists = load_checklist_templates()

    if not location_query.strip() or not treatment_query.strip():
        return FullPrecheckResult(
            status="NEEDS_CLARIFICATION",
            message="정확한 검증을 위해 [방문 희망 지역(동네·역명)]과 [비급여 진료 항목(예: 허리 MRI, 도수치료)]을 알려주세요.",
            pre_visit_checklist=list(checklists["pre_visit_checklist"]),
            disclaimer=STANDARD_DISCLAIMER,
        )

    # 1. 위치 정규화 + 비급여 항목 코드 매칭
    location = await resolve_location(
        location_query, settings=cfg, cache=ttl_cache, client=http_client
    )
    if location is None:
        return FullPrecheckResult(
            status="NEEDS_CLARIFICATION",
            message=f"'{location_query}' 위치를 국내 시·군·구로 확인하지 못했습니다. 예: '성남시 분당구', '강남역', '서울 마포구'처럼 입력해 주세요.",
            pre_visit_checklist=list(checklists["pre_visit_checklist"]),
            disclaimer=STANDARD_DISCLAIMER,
        )

    item_match = resolve_nonpayment_item(treatment_query)
    if item_match is None:
        return FullPrecheckResult(
            status="NO_MATCHING_ITEM",
            message=(
                f"'{treatment_query}'에 해당하는 심평원 공식 비급여 코드를 찾지 못했습니다. "
                "예: 허리 MRI, 무릎 MRI, 도수치료, 체외충격파, 증식치료, 수면내시경, 대상포진, 임플란트 등으로 입력해 주세요."
            ),
            location=location,
            pre_visit_checklist=list(checklists["pre_visit_checklist"]),
            disclaimer=STANDARD_DISCLAIMER,
        )

    npay_cd = item_match["npay_cd"]
    stats = get_benchmark_stats(npay_cd, sido_cd=location.sido_cd)
    benchmark = NonPaymentBenchmark(
        npay_cd=npay_cd,
        canonical_name=item_match["canonical_name"],
        official_name=item_match["official_name"],
        **stats,
    )
    reference_price = benchmark.sido_avg_krw or benchmark.national_avg_krw or 0

    # 2. 심평원 비급여 병원별 공시 가격 조회
    hira = HiraClient(settings=cfg, cache=ttl_cache, http_client=http_client)
    offers, warnings = await hira.search_nonpayment_hospitals(
        item_cd=npay_cd,
        sido_cd=location.sido_cd,
        sggu_cd=location.sggu_cd,
        reference_price_krw=reference_price,
        num_of_rows=60,
    )

    if not offers:
        return FullPrecheckResult(
            status="NO_HOSPITALS_FOUND",
            message=f"{location.resolved_label}({location.sido_nm})에서 '{benchmark.canonical_name}'({npay_cd}) 공시 병원을 찾지 못했습니다.",
            location=location,
            benchmark=benchmark,
            partial_warnings=warnings,
            pre_visit_checklist=list(checklists["pre_visit_checklist"]),
            disclaimer=STANDARD_DISCLAIMER,
        )

    # 가격 격차(최고 - 최저) 계산
    all_min_prices = [o.min_prc_krw for o in offers]
    price_spread = max(all_min_prices) - min(all_min_prices)

    # 3. 일반 민간 병원 우선 + 저가 후보 최대 6곳에 대해 ykiho 병렬 품질 검증 (총 지연 ~0.5초)
    prioritized_offers = sorted(
        offers,
        key=lambda o: (1 if is_restricted_hospital(o.yadm_nm) else 0, o.min_prc_krw, o.ykiho),
    )
    inspect_limit = min(max(top_k + 1, 6), len(prioritized_offers), 8)
    candidates = prioritized_offers[:inspect_limit]

    target_depts = item_match.get("target_departments") or []
    req_equip = item_match.get("required_equipment_keyword")

    owns_client = http_client is None
    shared_client = http_client or httpx.AsyncClient(
        timeout=httpx.Timeout(connect=2.5, read=5.0, write=2.5, pool=2.5)
    )
    try:
        quality_profiles = await asyncio.gather(
            *[
                hira.inspect_hospital_quality(
                    c.ykiho,
                    yadm_nm=c.yadm_nm,
                    target_departments=target_depts,
                    required_equipment_keyword=req_equip,
                    ref_lat=location.lat,
                    ref_lng=location.lng,
                    client=shared_client,
                )
                for c in candidates
            ]
        )
    finally:
        if owns_client:
            await shared_client.aclose()

    # 4. 가격 + 품질 병합 및 결정론적 랭킹
    entries: list[HospitalVerifiedEntry] = []
    for offer, q in zip(candidates, quality_profiles, strict=True):
        score = compute_value_score(offer, q, has_target_depts=bool(target_depts))
        badges = list(q.quality_badges)
        if is_restricted_hospital(offer.yadm_nm):
            badges.insert(0, "특수기관(일반인 진료 가능 여부 사전 확인)")
        top_evals = [f"{g.item_name} {g.grade}등급" for g in q.evaluation_grades if g.grade in ("1", "2")][:4]
        entries.append(
            HospitalVerifiedEntry(
                rank=0,
                ykiho=offer.ykiho,
                yadm_nm=offer.yadm_nm,
                cl_cd_nm=offer.cl_cd_nm,
                sggu_nm=offer.sggu_nm,
                addr=q.addr,
                telno=q.telno,
                lat=q.lat,
                lng=q.lng,
                distance_m=q.distance_m,
                min_prc_krw=offer.min_prc_krw,
                max_prc_krw=offer.max_prc_krw,
                saving_vs_reference_krw=offer.saving_vs_reference_krw,
                saving_vs_reference_pct=offer.saving_vs_reference_pct,
                total_specialists=q.total_specialists,
                target_dept_specialists=q.target_dept_specialists,
                has_required_equipment=q.has_required_equipment,
                grade1_count=q.grade1_count,
                top_evaluations=top_evals,
                quality_badges=badges,
                weekday_hours=q.weekday_hours,
                saturday_hours=q.saturday_hours,
                lunch_hours=q.lunch_hours,
                is_saturday_open=q.is_saturday_open,
                is_night_open=q.is_night_open,
                night_hours_note=q.night_hours_note,
                transit_summary=q.transit_summary,
                parking_qty=q.parking_qty,
                parking_fee_note=q.parking_fee_note,
                sunday_closed_note=q.sunday_closed_note,
                url_addr=offer.url_addr,
                value_score=score,
            )
        )

    filter_labels: list[str] = []
    if require_saturday or require_night:
        matched = [
            e
            for e in entries
            if (not require_saturday or e.is_saturday_open)
            and (not require_night or e.is_night_open)
        ]
        if require_saturday:
            filter_labels.append("토요일 진료")
        if require_night:
            filter_labels.append("야간 진료")
        if matched:
            entries = matched
        else:
            warnings.append(
                f"상위 공시 병원 중 '{' · '.join(filter_labels)}' 등록 기관이 확인되지 않아 전체 추천 병원을 표시합니다."
            )
            filter_labels = []

    entries.sort(
        key=lambda e: (
            1 if is_restricted_hospital(e.yadm_nm) else 0,
            -e.value_score,
            e.min_prc_krw,
            e.distance_m if e.distance_m is not None else 999_999,
            e.ykiho,
        )
    )
    top_entries = entries[:top_k]
    for idx, entry in enumerate(top_entries, start=1):
        entry.rank = idx

    # 5. 실손보험 손익분기 시뮬레이션 (입력 제공 시 추천 1순위 병원 가격 연동; 초저가 미니옵션이면 지역 중간가 적용)
    silson_result = None
    if silson_input is not None:
        silson_result = simulate_silson_claim(silson_input)
    elif silson_generation is not None and top_entries:
        top1 = top_entries[0]
        sim_cost = top1.min_prc_krw
        if top1.min_prc_krw < 30_000 and top1.max_prc_krw >= top1.min_prc_krw * 3:
            typical = benchmark.sido_median_krw or benchmark.national_median_krw or top1.max_prc_krw
            sim_cost = min(top1.max_prc_krw, max(top1.min_prc_krw, typical))
        silson_payload = SilsonSimulationInput(
            treatment_cost_krw=sim_cost,
            generation=silson_generation,  # type: ignore[arg-type]
            monthly_nonpayment_premium_krw=(
                monthly_nonpayment_premium_krw if monthly_nonpayment_premium_krw is not None else 20_000
            ),
            ytd_nonpayment_payout_krw=ytd_nonpayment_payout_krw or 0,
            is_exempt_special_case=is_exempt_special_case,
            session_count=max(1, min(50, session_count)),
        )
        silson_result = simulate_silson_claim(silson_payload)

    audit_payload = json.dumps(
        {
            "loc": location.sggu_cd or location.sido_cd,
            "npay_cd": npay_cd,
            "top": [(e.ykiho, e.min_prc_krw, e.value_score) for e in top_entries],
            "silson": silson_result.audit_hash if silson_result else None,
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    audit_hash = hashlib.sha256(audit_payload.encode("utf-8")).hexdigest()[:12]

    filter_prefix = f"[{' · '.join(filter_labels)} 검증] " if filter_labels else ""

    return FullPrecheckResult(
        status="OK",
        message=(
            f"{filter_prefix}{location.resolved_label} 기준 '{benchmark.canonical_name}' 공시 병원 {len(offers)}곳 중 "
            f"가격·전문의·장비·적정성·진료시간을 교차 검증한 상위 {len(top_entries)}곳입니다 "
            f"(동일 지역 가격 격차 {price_spread:,}원)."
        ),
        location=location,
        benchmark=benchmark,
        total_hospitals_found=len(offers),
        price_spread_krw=price_spread,
        hospitals=top_entries,
        silson_simulation=silson_result,
        pre_visit_checklist=list(checklists["pre_visit_checklist"]),
        partial_warnings=warnings,
        data_sources=[
            "건강보험심사평가원 비급여진료비정보조회서비스 (15001700)",
            "건강보험심사평가원 의료기관별상세정보서비스 v2.8 (15001699)",
            "건강보험심사평가원 병원평가정보서비스 (15094093)",
            "네이버 클라우드 플랫폼 Maps Geocoding",
        ],
        disclaimer=STANDARD_DISCLAIMER,
        audit_hash=audit_hash,
    )


def _representative_hospital_price(
    min_prc_krw: int, max_prc_krw: int, benchmark: NonPaymentBenchmark
) -> int:
    """최저가가 3만 원 미만이고 최고가가 3배 이상인 광폭 항목(예: 도수치료 5분 미니 옵션)은
    지역 중간가(공시 범위 내 클램핑)를 보수적 대표 비교가로 사용한다."""
    if min_prc_krw < 30_000 and max_prc_krw >= min_prc_krw * 3:
        typical = benchmark.sido_median_krw or benchmark.national_median_krw or max_prc_krw
        return min(max_prc_krw, max(min_prc_krw, typical))
    return min_prc_krw


def _classify_quote_fairness(diff_pct: float) -> tuple[QuoteFairnessGrade, str]:
    if diff_pct <= -15.0:
        return QuoteFairnessGrade.VERY_CHEAP, "매우 합리적 (지역 저가 구간)"
    if diff_pct <= 5.0:
        return QuoteFairnessGrade.REASONABLE, "적정 시세 구간"
    if diff_pct <= 20.0:
        return QuoteFairnessGrade.SLIGHTLY_HIGH, "평균보다 다소 높음 (옵션 확인 권장)"
    if diff_pct <= 40.0:
        return QuoteFairnessGrade.OVERPRICED_WARNING, "고가 주의 (지역 평균 +20% 초과)"
    return QuoteFairnessGrade.EXTREME_OVERPRICE_ALERT, "고액 경고 (지역 평균 +40% 초과)"


async def audit_hospital_quote(
    location_query: str,
    treatment_query: str,
    quoted_price_krw: int,
    *,
    hospital_name: str | None = None,
    top_alternatives: int = 3,
    settings: Settings | None = None,
    cache: TwoTierCache | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> QuoteAuditResult:
    """병원에서 받은 비급여 견적(또는 영수증 금액)을 심평원 지역 실가격 분포와 역검증하고 대안 병원을 제시한다."""
    cfg = settings or get_settings()
    ttl_cache = cache or get_shared_cache(ttl_seconds=cfg.cache_ttl_seconds)

    if not location_query.strip() or not treatment_query.strip():
        return QuoteAuditResult(
            status="NEEDS_CLARIFICATION",
            headline="견적 적정성을 진단하려면 [방문 지역], [비급여 진료 항목], [견적 금액]을 모두 입력해 주세요.",
            quoted_price_krw=quoted_price_krw,
            disclaimer=STANDARD_DISCLAIMER,
        )

    location = await resolve_location(
        location_query, settings=cfg, cache=ttl_cache, client=http_client
    )
    if location is None:
        return QuoteAuditResult(
            status="NEEDS_CLARIFICATION",
            headline=f"'{location_query}' 위치를 국내 시·군·구로 확인하지 못했습니다. 예: '성남시 분당구', '강남역'처럼 입력해 주세요.",
            quoted_price_krw=quoted_price_krw,
            disclaimer=STANDARD_DISCLAIMER,
        )

    item_match = resolve_nonpayment_item(treatment_query)
    if item_match is None:
        return QuoteAuditResult(
            status="NO_MATCHING_ITEM",
            headline=f"'{treatment_query}'에 해당하는 심평원 공식 비급여 코드를 찾지 못했습니다.",
            quoted_price_krw=quoted_price_krw,
            location=location,
            disclaimer=STANDARD_DISCLAIMER,
        )

    npay_cd = item_match["npay_cd"]
    stats = get_benchmark_stats(npay_cd, sido_cd=location.sido_cd)
    benchmark = NonPaymentBenchmark(
        npay_cd=npay_cd,
        canonical_name=item_match["canonical_name"],
        official_name=item_match["official_name"],
        **stats,
    )
    reference_price = (
        benchmark.sido_avg_krw
        or benchmark.national_avg_krw
        or benchmark.sido_median_krw
        or benchmark.national_median_krw
        or 0
    )

    hira = HiraClient(settings=cfg, cache=ttl_cache, http_client=http_client)
    offers, warnings = await hira.search_nonpayment_hospitals(
        item_cd=npay_cd,
        sido_cd=location.sido_cd,
        sggu_cd=location.sggu_cd,
        reference_price_krw=reference_price,
        num_of_rows=60,
    )

    local_prices = [o.min_prc_krw for o in offers if o.min_prc_krw > 0]
    if reference_price <= 0 and local_prices:
        reference_price = round(sum(local_prices) / len(local_prices))

    local_min = min(local_prices) if local_prices else (benchmark.sido_min_krw or benchmark.national_min_krw or 0)
    local_max = max(local_prices) if local_prices else (benchmark.sido_max_krw or benchmark.national_max_krw or 0)
    cheaper_count = sum(1 for p in local_prices if p < quoted_price_krw)
    total_local = len(local_prices)

    if total_local > 0:
        percentile = round((cheaper_count / total_local) * 100.0, 1)
    elif local_max > local_min:
        percentile = round(max(0.0, min(100.0, ((quoted_price_krw - local_min) / (local_max - local_min)) * 100.0)), 1)
    else:
        percentile = 50.0

    diff_krw = (quoted_price_krw - reference_price) if reference_price > 0 else 0
    diff_pct = round((diff_krw / reference_price) * 100.0, 1) if reference_price > 0 else 0.0
    grade, label = _classify_quote_fairness(diff_pct)

    # 견적보다 저렴한 민간 우선 대안 후보 상위 검증
    cheaper_offers = [
        o
        for o in offers
        if o.min_prc_krw < quoted_price_krw
        and (not hospital_name or hospital_name.strip() not in o.yadm_nm)
    ]
    cheaper_offers.sort(
        key=lambda o: (1 if is_restricted_hospital(o.yadm_nm) else 0, o.min_prc_krw, o.ykiho)
    )
    alt_limit = max(1, min(5, top_alternatives))
    alt_candidates = cheaper_offers[: min(alt_limit + 1, len(cheaper_offers))]

    target_depts = item_match.get("target_departments") or []
    req_equip = item_match.get("required_equipment_keyword")

    alternatives: list[HospitalVerifiedEntry] = []
    if alt_candidates:
        owns_client = http_client is None
        shared_client = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(connect=2.5, read=5.0, write=2.5, pool=2.5)
        )
        try:
            q_profiles = await asyncio.gather(
                *[
                    hira.inspect_hospital_quality(
                        c.ykiho,
                        yadm_nm=c.yadm_nm,
                        target_departments=target_depts,
                        required_equipment_keyword=req_equip,
                        ref_lat=location.lat,
                        ref_lng=location.lng,
                        client=shared_client,
                    )
                    for c in alt_candidates
                ]
            )
        finally:
            if owns_client:
                await shared_client.aclose()

        for offer, q in zip(alt_candidates, q_profiles, strict=True):
            score = compute_value_score(offer, q, has_target_depts=bool(target_depts))
            badges = list(q.quality_badges)
            if is_restricted_hospital(offer.yadm_nm):
                badges.insert(0, "특수기관(일반인 진료 가능 여부 사전 확인)")
            top_evals = [f"{g.item_name} {g.grade}등급" for g in q.evaluation_grades if g.grade in ("1", "2")][:4]
            alternatives.append(
                HospitalVerifiedEntry(
                    rank=0,
                    ykiho=offer.ykiho,
                    yadm_nm=offer.yadm_nm,
                    cl_cd_nm=offer.cl_cd_nm,
                    sggu_nm=offer.sggu_nm,
                    addr=q.addr,
                    telno=q.telno,
                    lat=q.lat,
                    lng=q.lng,
                    distance_m=q.distance_m,
                    min_prc_krw=offer.min_prc_krw,
                    max_prc_krw=offer.max_prc_krw,
                    saving_vs_reference_krw=offer.saving_vs_reference_krw,
                    saving_vs_reference_pct=offer.saving_vs_reference_pct,
                    total_specialists=q.total_specialists,
                    target_dept_specialists=q.target_dept_specialists,
                    has_required_equipment=q.has_required_equipment,
                    grade1_count=q.grade1_count,
                    top_evaluations=top_evals,
                    quality_badges=badges,
                    weekday_hours=q.weekday_hours,
                    saturday_hours=q.saturday_hours,
                    lunch_hours=q.lunch_hours,
                    is_saturday_open=q.is_saturday_open,
                    is_night_open=q.is_night_open,
                    night_hours_note=q.night_hours_note,
                    transit_summary=q.transit_summary,
                    parking_qty=q.parking_qty,
                    parking_fee_note=q.parking_fee_note,
                    sunday_closed_note=q.sunday_closed_note,
                    url_addr=offer.url_addr,
                    value_score=score,
                )
            )
        alternatives.sort(
            key=lambda e: (
                1 if is_restricted_hospital(e.yadm_nm) else 0,
                -e.value_score,
                e.min_prc_krw,
                e.ykiho,
            )
        )
        alternatives = alternatives[:alt_limit]
        for idx, alt in enumerate(alternatives, start=1):
            alt.rank = idx

    potential_max_saving = (
        max(
            0,
            quoted_price_krw
            - min(
                _representative_hospital_price(a.min_prc_krw, a.max_prc_krw, benchmark)
                for a in alternatives
            ),
        )
        if alternatives
        else 0
    )

    hosp_prefix = f"[{hospital_name.strip()}] " if hospital_name and hospital_name.strip() else ""
    sign_str = "+" if diff_krw >= 0 else ""
    if diff_krw > 0 and alternatives:
        top_alt = alternatives[0]
        top_alt_ref = _representative_hospital_price(
            top_alt.min_prc_krw, top_alt.max_prc_krw, benchmark
        )
        top_alt_price_label = (
            f"대표 {top_alt_ref:,}원(공시 {top_alt.min_prc_krw:,}~{top_alt.max_prc_krw:,}원)"
            if top_alt_ref != top_alt.min_prc_krw
            else f"{top_alt.min_prc_krw:,}원"
        )
        headline = (
            f"{hosp_prefix}'{benchmark.canonical_name}' {quoted_price_krw:,}원 견적은 {location.resolved_label} 평균"
            f"({reference_price:,}원) 대비 {sign_str}{diff_pct}%({sign_str}{diff_krw:,}원) 수준이며, "
            f"인근 추천 대안({top_alt.yadm_nm} {top_alt_price_label}) 대비 최대 {potential_max_saving:,}원 절약 가능합니다."
        )
    elif diff_krw <= 0:
        headline = (
            f"{hosp_prefix}'{benchmark.canonical_name}' {quoted_price_krw:,}원 견적은 {location.resolved_label} 평균"
            f"({reference_price:,}원) 대비 {diff_pct}%({diff_krw:,}원)로 합리적인 시세입니다."
        )
    else:
        headline = (
            f"{hosp_prefix}'{benchmark.canonical_name}' {quoted_price_krw:,}원 견적은 {location.resolved_label} 평균"
            f"({reference_price:,}원) 대비 {sign_str}{diff_pct}%({sign_str}{diff_krw:,}원) 수준입니다."
        )

    questions = [
        "견적 금액에 조영제·판독료·초음파 유도·고해상도(3.0T) 장비·치료시간 연장 등 추가 옵션이 포함되어 있는지 확인하세요.",
        "비급여 항목별 세부내역서(항목 코드·단가·횟수) 발급을 요청하면 공시 최저·최고가 기준과 정확히 대조할 수 있습니다.",
    ]
    if alternatives:
        questions.insert(
            0,
            f"동일 지역 검증 대안 1순위({alternatives[0].yadm_nm}, 공시 {alternatives[0].min_prc_krw:,}원)와 옵션 구성을 동일 조건으로 비교해 보세요.",
        )

    audit_payload = json.dumps(
        {
            "loc": location.sggu_cd or location.sido_cd,
            "npay_cd": npay_cd,
            "quoted": quoted_price_krw,
            "ref": reference_price,
            "grade": grade.value,
            "alts": [(a.ykiho, a.min_prc_krw) for a in alternatives],
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    audit_hash = hashlib.sha256(audit_payload.encode("utf-8")).hexdigest()[:12]

    return QuoteAuditResult(
        status="OK",
        fairness_grade=grade,
        fairness_label=label,
        headline=headline,
        quoted_price_krw=quoted_price_krw,
        reference_price_krw=reference_price,
        diff_vs_reference_krw=diff_krw,
        diff_vs_reference_pct=diff_pct,
        local_min_krw=local_min,
        local_max_krw=local_max,
        total_local_hospitals=total_local,
        cheaper_hospital_count=cheaper_count,
        regional_percentile_pct=percentile,
        potential_max_saving_krw=potential_max_saving,
        location=location,
        benchmark=benchmark,
        alternatives=alternatives,
        verification_questions=questions,
        partial_warnings=warnings,
        disclaimer=STANDARD_DISCLAIMER,
        audit_hash=audit_hash,
    )
