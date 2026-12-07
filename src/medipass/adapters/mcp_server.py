"""병원비패스 (MediPass) Stateless Streamable HTTP Remote MCP 서버.

7 Tools + 3 Resources + 2 Prompts를 제공합니다.
- Tool 1: medipass_resolve_location (위치·역명 → 심평원 지역코드 + 좌표)
- Tool 2: medipass_search_nonpayment_prices (비급여 항목별 병원 최저·최고가 + 시도/전국 통계)
- Tool 3: medipass_inspect_hospital_quality (ykiho 단일 키 기반 전문의·장비·평가등급·진료시간·교통 교차검증)
- Tool 4: medipass_simulate_silson_claim (1~4세대 실손 자기부담금 + 4세대 할증 손익분기 + 다회차 분할청구)
- Tool 5: medipass_run_full_check (원샷 통합 검증 — 토요일/야간 필터 포함)
- Tool 6: medipass_optimize_bundle_claim (복합 묶음 진료 패키지 4세대 실손 정확 최적 청구 조합)
- Tool 7: medipass_audit_hospital_quote (병원 견적서·영수증 적정가 역검증 및 저렴한 대안 병원 추천)
"""

from __future__ import annotations

import asyncio
import json
from typing import Literal

from fastmcp import FastMCP

from medipass.config import DATA_DIR, get_settings
from medipass.core.cache import get_shared_cache
from medipass.core.catalog import get_benchmark_stats, resolve_nonpayment_item
from medipass.core.hira_client import HiraClient
from medipass.core.location import resolve_location
from medipass.core.models import (
    BundleSimulationInput,
    BundleTreatmentItem,
    NonPaymentBenchmark,
    SilsonSimulationInput,
    VisitType,
)
from medipass.core.pipeline import audit_hospital_quote, run_full_precheck
from medipass.core.silson_engine import optimize_bundle_claim, simulate_silson_claim

mcp = FastMCP(
    name="medipass-mcp",
    instructions=(
        "병원비패스(MediPass)는 건강보험심사평가원(HIRA) 공식 비급여 진료비·전문의·의료장비·"
        "적정성 평가등급 데이터와 금융위원회 1~4세대 실손의료보험 차등제 수학을 결합한 "
        "결정론적 검증 MCP 서버입니다. 의학적 진단이나 처방을 제공하지 않으며, "
        "도구가 반환한 가격·전문의 수·평가등급·실손 판정 코드(CLAIM_RECOMMENDED/SKIP_CLAIM/EXEMPT_CLAIM)를 "
        "절대 임의로 변경하거나 과장하지 마세요."
    ),
)

_READONLY_ANNOTATIONS = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": True,
}


@mcp.tool(name="medipass_resolve_location", annotations=_READONLY_ANNOTATIONS)
async def medipass_resolve_location(query: str) -> dict:
    """동네명, 역명, 도로명·지번 주소를 심평원 공식 6자리 지역코드(sido_cd, sggu_cd)와 WGS84 좌표로 변환합니다.

    Args:
        query: 위치 입력. 예: '판교역', '서울 강남구 역삼동', '경기도 성남시 분당구 판교역로 166'
    """
    settings = get_settings()
    cache = get_shared_cache(ttl_seconds=settings.cache_ttl_seconds)
    ctx = await resolve_location(query, settings=settings, cache=cache)
    if ctx is None:
        return {
            "found": False,
            "message": f"'{query}' 위치를 찾지 못했습니다. 시·군·구 또는 주요 역명으로 다시 입력해 주세요.",
        }
    return {"found": True, **ctx.model_dump(mode="json")}


@mcp.tool(name="medipass_search_nonpayment_prices", annotations=_READONLY_ANNOTATIONS)
async def medipass_search_nonpayment_prices(
    treatment_query: str,
    sido_cd: str,
    sggu_cd: str | None = None,
    hospital_name: str | None = None,
    max_results: int = 10,
) -> dict:
    """비급여 진료 항목명과 지역코드로 심평원 공식 병원별 최저·최고가 및 시도/전국 기준 통계를 조회합니다.

    Args:
        treatment_query: 비급여 항목명 또는 코드. 예: '허리 MRI', '도수치료', '체외충격파', '싱그릭스', 'MX1220000'
        sido_cd: 심평원 6자리 시도코드 (예: '110000' 서울, '310000' 경기)
        sggu_cd: 심평원 6자리 시군구코드 (선택, 예: '310403' 성남분당구)
        hospital_name: 특정 병원명 필터 (선택)
        max_results: 반환할 최대 병원 수 (기본 10, 최대 30)
    """
    item_match = resolve_nonpayment_item(treatment_query)
    if item_match is None:
        return {
            "found": False,
            "message": f"'{treatment_query}'에 해당하는 심평원 공식 비급여 코드를 찾지 못했습니다.",
        }

    npay_cd = item_match["npay_cd"]
    stats = get_benchmark_stats(npay_cd, sido_cd=sido_cd)
    benchmark = NonPaymentBenchmark(
        npay_cd=npay_cd,
        canonical_name=item_match["canonical_name"],
        official_name=item_match["official_name"],
        **stats,
    )
    ref_price = benchmark.sido_avg_krw or benchmark.national_avg_krw or 0

    hira = HiraClient()
    offers, warnings = await hira.search_nonpayment_hospitals(
        item_cd=npay_cd,
        sido_cd=sido_cd,
        sggu_cd=sggu_cd,
        yadm_nm=hospital_name,
        reference_price_krw=ref_price,
        num_of_rows=60,
    )
    clamped = max(1, min(30, max_results))
    return {
        "found": bool(offers),
        "total_hospitals": len(offers),
        "benchmark": benchmark.model_dump(mode="json"),
        "target_departments": item_match.get("target_departments", []),
        "required_equipment_keyword": item_match.get("required_equipment_keyword"),
        "hospitals": [o.model_dump(mode="json") for o in offers[:clamped]],
        "warnings": warnings,
    }


@mcp.tool(name="medipass_inspect_hospital_quality", annotations=_READONLY_ANNOTATIONS)
async def medipass_inspect_hospital_quality(
    ykiho_list: list[str],
    target_departments: list[str] | None = None,
    required_equipment_keyword: str | None = None,
    ref_lat: float | None = None,
    ref_lng: float | None = None,
) -> dict:
    """암호화 요양기호(ykiho) 목록에 대해 전문과목별 전문의 수, MRI/CT 장비, 진료시간·주차, 심평원 평가등급을 병렬 조회합니다.

    Args:
        ykiho_list: 암호화 요양기호 목록 (최대 6개 권장)
        target_departments: 연관 진료과목 목록 (예: ['정형외과', '신경외과'])
        required_equipment_keyword: 필수 확인 장비 키워드 (예: 'MRI', '초음파')
        ref_lat: 기준 위치 위도 (선택, 입력 시 직선거리 m 계산)
        ref_lng: 기준 위치 경도 (선택, 입력 시 직선거리 m 계산)
    """
    limited = [y.strip() for y in ykiho_list if y.strip()][:8]
    if not limited:
        return {"count": 0, "profiles": []}

    hira = HiraClient()
    profiles = await asyncio.gather(
        *[
            hira.inspect_hospital_quality(
                y,
                target_departments=target_departments,
                required_equipment_keyword=required_equipment_keyword,
                ref_lat=ref_lat,
                ref_lng=ref_lng,
            )
            for y in limited
        ]
    )
    return {
        "count": len(profiles),
        "profiles": [p.model_dump(mode="json") for p in profiles],
    }


@mcp.tool(
    name="medipass_simulate_silson_claim",
    annotations={
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
def medipass_simulate_silson_claim(
    treatment_cost_krw: int,
    generation: Literal[1, 2, 3, 4] = 4,
    visit_type: Literal["outpatient", "inpatient"] = "outpatient",
    monthly_nonpayment_premium_krw: int = 20_000,
    ytd_nonpayment_payout_krw: int = 0,
    is_exempt_special_case: bool = False,
    session_count: int = 1,
) -> dict:
    """1~4세대 실손의료보험 비급여 청구 시 예상 수령액, 4세대 할증 손익분기 및 다회차 최적 분할청구 전략을 결정론적으로 계산합니다.

    Args:
        treatment_cost_krw: 1회 기준 비급여 진료비(원). 예: 280000
        generation: 실손보험 세대 (1, 2, 3, 4)
        visit_type: 진료 유형 ('outpatient': 통원, 'inpatient': 입원)
        monthly_nonpayment_premium_krw: 월 비급여 특약 보험료(원). 4세대 할증 계산 기준
        ytd_nonpayment_payout_krw: 직전 1년(올해 누적) 비급여 실손 기수령액(원)
        is_exempt_special_case: 산정특례 질환 또는 노인장기요양 1·2등급(할증 제외 대상) 여부
        session_count: 동일 비급여 진료 예정 횟수 (기본 1회, 2회 이상 입력 시 할증 회피 최적 분할청구 횟수 자동 산출)
    """
    payload = SilsonSimulationInput(
        treatment_cost_krw=treatment_cost_krw,
        generation=generation,
        visit_type=VisitType(visit_type),
        monthly_nonpayment_premium_krw=monthly_nonpayment_premium_krw,
        ytd_nonpayment_payout_krw=ytd_nonpayment_payout_krw,
        is_exempt_special_case=is_exempt_special_case,
        session_count=max(1, min(50, session_count)),
    )
    return simulate_silson_claim(payload).model_dump(mode="json")


@mcp.tool(name="medipass_run_full_check", annotations=_READONLY_ANNOTATIONS)
async def medipass_run_full_check(
    location_query: str,
    treatment_query: str,
    silson_generation: Literal[1, 2, 3, 4] | None = None,
    monthly_nonpayment_premium_krw: int | None = None,
    ytd_nonpayment_payout_krw: int | None = None,
    is_exempt_special_case: bool = False,
    session_count: int = 1,
    require_saturday: bool = False,
    require_night: bool = False,
    top_k: int = 5,
) -> dict:
    """[원샷 통합 검증] 위치 정규화 → 비급여 가격 비교 → 전문의·장비·적정성·진료시간·교통 교차검증 → 4세대 실손 할증 손익분기를 1회 호출로 완결합니다.

    Args:
        location_query: 방문 희망 위치 (예: '판교역', '강남역', '성남시 분당구', '서울 마포구')
        treatment_query: 비급여 진료 항목 (예: '허리 MRI', '도수치료', '체외충격파', '수면내시경', '대상포진')
        silson_generation: 실손보험 세대 (1~4, 선택). 입력 시 추천 1순위 병원 가격 기준 손익분기 자동 계산
        monthly_nonpayment_premium_krw: 월 비급여 특약 보험료(원, 선택, 기본 20,000원)
        ytd_nonpayment_payout_krw: 직전 1년 비급여 실손 기수령액(원, 선택, 기본 0원)
        is_exempt_special_case: 산정특례 또는 노인장기요양 1·2등급 여부 (선택)
        session_count: 동일 비급여 진료 예정 횟수 (선택, 기본 1회; 도수치료 10회 패키지 등)
        require_saturday: 토요일 진료 가능 병원 우선 필터 여부 (선택, 예: "토요일에 문 여는 병원")
        require_night: 평일 야간진료(19시 이후) 또는 야간 응급실 운영 병원 우선 필터 여부 (선택)
        top_k: 반환할 추천 병원 수 (기본 5, 최대 8)
    """
    result = await run_full_precheck(
        location_query=location_query,
        treatment_query=treatment_query,
        silson_generation=silson_generation,
        monthly_nonpayment_premium_krw=monthly_nonpayment_premium_krw,
        ytd_nonpayment_payout_krw=ytd_nonpayment_payout_krw,
        is_exempt_special_case=is_exempt_special_case,
        session_count=max(1, min(50, session_count)),
        require_saturday=require_saturday,
        require_night=require_night,
        top_k=max(1, min(8, top_k)),
    )
    return result.model_dump(mode="json")


@mcp.tool(
    name="medipass_optimize_bundle_claim",
    annotations={
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
def medipass_optimize_bundle_claim(
    items: list[dict],
    generation: Literal[1, 2, 3, 4] = 4,
    monthly_nonpayment_premium_krw: int = 30_000,
    ytd_nonpayment_payout_krw: int = 0,
    is_exempt_special_case: bool = False,
) -> dict:
    """복합 묶음 비급여 진료(예: 허리 MRI + 도수치료 3회 + 체외충격파 2회)에서 4세대 실손 할증 절벽을 피해 순이익을 극대화하는 정확 청구·자비 조합을 계산합니다.

    Args:
        items: 항목 목록(1~12개). 각 원소는 {"name": str, "unit_cost_krw": int, "session_count": int, "visit_type": "outpatient"|"inpatient"} 형식
        generation: 실손의료보험 세대 (1, 2, 3, 4)
        monthly_nonpayment_premium_krw: 월 비급여 특약 보험료(원)
        ytd_nonpayment_payout_krw: 직전 1년(올해 누적) 비급여 실손 기수령액(원)
        is_exempt_special_case: 산정특례 또는 노인장기요양 1·2등급(할증 제외) 여부
    """
    parsed_items = [BundleTreatmentItem.model_validate(raw) for raw in items]
    payload = BundleSimulationInput(
        items=parsed_items,
        generation=generation,
        monthly_nonpayment_premium_krw=monthly_nonpayment_premium_krw,
        ytd_nonpayment_payout_krw=ytd_nonpayment_payout_krw,
        is_exempt_special_case=is_exempt_special_case,
    )
    return optimize_bundle_claim(payload).model_dump(mode="json")


@mcp.tool(name="medipass_audit_hospital_quote", annotations=_READONLY_ANNOTATIONS)
async def medipass_audit_hospital_quote(
    location_query: str,
    treatment_query: str,
    quoted_price_krw: int,
    hospital_name: str | None = None,
    top_alternatives: int = 3,
) -> dict:
    """병원에서 받은 비급여 견적 금액(또는 영수증 금액)이 동일 지역 심평원 공시 시세 대비 적정한지 역검증하고 저렴한 대안 병원을 추천합니다.

    Args:
        location_query: 견적 받은 지역·동네·역명 (예: '분당구', '강남역', '서울 마포구')
        treatment_query: 비급여 항목명 (예: '허리 MRI', '도수치료', '대상포진', '체외충격파')
        quoted_price_krw: 병원에서 안내받은 1회 견적 금액(원). 예: 650000
        hospital_name: 견적 받은 병원명 (선택, 대안 목록에서 제외)
        top_alternatives: 추천할 저렴한 대안 병원 수 (기본 3, 최대 5)
    """
    result = await audit_hospital_quote(
        location_query=location_query,
        treatment_query=treatment_query,
        quoted_price_krw=quoted_price_krw,
        hospital_name=hospital_name,
        top_alternatives=max(1, min(5, top_alternatives)),
    )
    return result.model_dump(mode="json")


@mcp.resource("policy://silson-tier-rules")
def get_silson_tier_rules() -> str:
    """1~4세대 실손 자기부담금 및 4세대 1~5등급 비급여 차등 할증 규칙 JSON."""
    return (DATA_DIR / "silson_rules_v1.json").read_text(encoding="utf-8")


@mcp.resource("catalog://nonpayment-items")
def get_nonpayment_catalog() -> str:
    """고빈도 25대 비급여 진료 항목 공식 npayCd·동의어·연관 진료과목 카탈로그 JSON."""
    return (DATA_DIR / "nonpayment_catalog_v1.json").read_text(encoding="utf-8")


@mcp.resource("checklist://hospital-claim-guide")
def get_hospital_claim_guide() -> str:
    """판정 분기별 진료 전 확인 질문 및 실손보험 필수 제출 서류 템플릿 JSON."""
    return (DATA_DIR / "checklist_templates_v1.json").read_text(encoding="utf-8")


@mcp.prompt()
def medipass_precheck_workflow(
    location: str,
    treatment: str,
    silson_info: str = "미입력",
) -> str:
    """병원비패스 표준 교차검증 및 면책 고지 강제 워크플로우 프롬프트."""
    return json.dumps(
        {
            "workflow": [
                "1. 위치(동네/역명)와 비급여 항목을 추출한다. 위치나 항목 중 필수값이 없으면 추측하지 말고 1회만 되묻는다.",
                "2. medipass_run_full_check 도구로 비급여 가격·전문의·장비·평가등급·실손 손익분기를 한 번에 조회한다.",
                "3. 도구 출력의 가격·전문의 수·평가등급·실손 판정 코드(CLAIM_RECOMMENDED/SKIP_CLAIM/EXEMPT_CLAIM)를 절대 변경하지 않는다.",
                "4. 최종 답변에 [병원 비교표], [실손 청구 손익분기 판정], [진료 전 확인·필수 서류 체크리스트], [공식 공시 기준 및 진단 비제공 면책 고지]를 구조화해 제시한다.",
            ],
            "inputs": {
                "location": location,
                "treatment": treatment,
                "silson_info": silson_info,
            },
        },
        ensure_ascii=False,
    )


@mcp.prompt()
def medipass_compare_hospitals(
    hospital_a: str,
    hospital_b: str,
    treatment: str,
    region_hint: str = "서울",
) -> str:
    """특정 2개 병원의 비급여 가격·전문의·장비·평가등급을 병렬 비교하는 프롬프트."""
    return json.dumps(
        {
            "workflow": [
                "1. medipass_resolve_location으로 region_hint의 시도코드를 확보한다.",
                "2. medipass_search_nonpayment_prices를 hospital_a, hospital_b에 대해 각각 호출해 ykiho와 가격을 확인한다.",
                "3. 확보된 두 ykiho를 medipass_inspect_hospital_quality에 전달해 전문의·장비·적정성 평가등급을 비교표로 정리한다.",
            ],
            "inputs": {
                "hospital_a": hospital_a,
                "hospital_b": hospital_b,
                "treatment": treatment,
                "region_hint": region_hint,
            },
        },
        ensure_ascii=False,
    )
