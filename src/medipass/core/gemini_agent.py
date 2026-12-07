"""Google Gemini 3.8 Flash (Interactions API) 기반 멀티모달 영수증 스캐너 & 실시간 AI 에이전트.

핵심 아키텍처 원칙:
- 최신 공식 SDK (`google-genai >= 3.5.0`) 및 Interactions API (`client.interactions.create`) 사용.
- LLM(Gemini 3.8 Flash)은 자연어 의도 해석, 영수증/견적서 이미지 구조화 추출, 친절한 설명만 담당.
- 병원 공시 가격·전문의·평가등급·4세대 실손 할증·DP 묶음 최적화·견적 적정성 판정은
  100% 결정론적 Python 도메인 코어(`medipass.core`)가 실행 (수치 환각 0%).
- 환자 영수증/견적서 이미지는 `store=False` 무상태(Stateless) 모드로 호출해 서버 미저장 원칙 준수.
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
from collections.abc import Callable
from typing import Any

import structlog
from google import genai

from medipass.config import Settings, get_settings
from medipass.core.cache import TwoTierCache, get_shared_cache
from medipass.core.catalog import get_benchmark_stats, resolve_nonpayment_item
from medipass.core.hira_client import HiraClient
from medipass.core.location import resolve_location
from medipass.core.models import (
    AiChatRequest,
    AiChatResponse,
    AiChatToolTrace,
    BundleSimulationInput,
    BundleSimulationResult,
    BundleTreatmentItem,
    FullPrecheckResult,
    NonPaymentBenchmark,
    QuoteAuditResult,
    ReceiptExtractedItem,
    ReceiptExtractionSummary,
    ReceiptScanAuditResult,
    SilsonSimulationInput,
    VisitType,
)
from medipass.core.pipeline import STANDARD_DISCLAIMER, audit_hospital_quote, run_full_precheck
from medipass.core.silson_engine import optimize_bundle_claim, simulate_silson_claim

logger = structlog.get_logger(__name__)

ALLOWED_RECEIPT_MIMES = frozenset(
    {
        "image/jpeg",
        "image/jpg",
        "image/png",
        "image/webp",
        "application/pdf",
    }
)
MAX_RECEIPT_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_TOOL_HOPS = 4

AGENT_SYSTEM_INSTRUCTION = """당신은 대한민국 예비 환자·보호자·실손보험 가입자의 합리적 의료비 의사결정을 돕는 '병원비패스(MediPass)' AI 에이전트입니다.

[핵심 행동 원칙]
1. 필수 입력 확인 (추측 금지):
   - 병원 비교 요청에서 '방문 지역(동네·역명·시군구)' 또는 '비급여 진료 항목' 중 하나라도 빠졌으면 임의로 추측하지 말고 누락된 항목만 한 번 간결하게 되물으세요.
   - 실손보험 정보는 선택 사항입니다. 언급되지 않았으면 병원 비교 결과를 먼저 안내한 뒤, 원하면 4세대 실손 할증 손익분기도 계산해 드릴 수 있다고 1줄로 제안하세요.

2. 도구 호출 규칙 (결정론적 도구 최우선 · 최소 홉 원칙):
   - 사용자가 명시적으로 요청한 핵심 도구 1개만 우선 호출하여 응답 지연을 최소화하세요. 사용자가 질문에 실손보험을 언급하지 않았다면 `medipass_simulate_silson_claim`을 임의로 추가 호출하지 말고, 결과 말미에 1줄로 추가 시뮬레이션 가능 여부만 제안하세요.
   - 지역 + 비급여 항목 검증에는 원샷 도구 `medipass_run_full_check`를 우선 호출하세요. 사용자가 "토요일", "주말", "야간진료"를 언급하면 `require_saturday=true` 또는 `require_night=true`를 함께 전달하세요.
   - 병원에서 받은 견적 금액·영수증의 적정성을 물어보면 `medipass_audit_hospital_quote`를 호출해 지역 평균 대비 백분위·적정성 등급·대안 병원 3곳을 함께 제시하세요.
   - 2개 이상 비급여 묶음 패키지(예: MRI + 도수치료 + 충격파)의 최적 청구 조합을 물어보면 `medipass_optimize_bundle_claim`을 호출하세요.
   - 단일 진료비 금액의 실손 손익분기만 물어보면 `medipass_simulate_silson_claim`을 직접 호출하세요.

3. 결정론적 수치·판정 절대 변조 금지 (환각 차단):
   - 도구가 반환한 병원명, 가격(min_prc_krw/max_prc_krw), 전문의 수, MRI/장비 보유 여부, 심평원 평가등급, 토요일/평일 진료시간, 지하철 접근성, 실손 판정 코드(CLAIM_RECOMMENDED / SKIP_CLAIM / EXEMPT_CLAIM / NO_PAYOUT_BELOW_DEDUCTIBLE), 예상 실수령액, 추가 보험료, 순손익, audit_hash를 절대 임의로 계산하거나 수정하지 마세요.
   - 도구 응답에 없는 병원 가격이나 평가등급을 절대 지어내지 마세요.

4. 의학적 안전 경계 (필수):
   - 질병 진단, 약물 처방, 특정 시술·치료의 의학적 필요성 판단은 절대 수행하지 않습니다.
   - 답변은 핵심 결론 요약 → 근거 수치(병원/견적/실손 비교) → 진료 전 확인 체크리스트 & 면책 고지 순으로 간결하고 읽기 쉽게 작성하세요."""


RECEIPT_EXTRACTION_PROMPT = """첨부된 한국 병원 견적서, 비급여 진료비 안내문, 또는 진료비 계산서·영수증(세부내역서)에서 비급여 진료 항목과 금액 정보를 정확히 추출하세요.

규칙:
1. 문서에 실제로 보이는 비급여 항목만 추출하고, 보이지 않는 숫자나 항목은 절대 지어내지 마세요.
2. 각 항목의 `treatment_query`는 건강보험심사평가원(HIRA) 비급여 검색에 잘 매칭되는 표준 한국어 명칭으로 정규화하세요.
   - 예: "척추 MRI (요천추 일반)" / "요추부 자기공명영상" -> "허리 MRI"
   - 예: "슬관절 MRI" / "무릎 자기공명영상" -> "무릎 MRI"
   - 예: "뇌 MRI" -> "뇌 MRI"
   - 예: "근골격계 도수치료" / "도수치료(40분)" -> "도수치료"
   - 예: "체외충격파(ESWT)" / "체외충격파치료" -> "체외충격파"
   - 예: "대상포진 예방접종(싱그릭스)" -> "대상포진"
   - 예: "수면 위내시경 진정관리료" -> "수면내시경"
   - 예: "임플란트(지르코니아)" -> "임플란트"
   - 예: "상복부 초음파" -> "복부 초음파"
   - 예: "프롤로 주사" / "증식치료" -> "프롤로 치료"
3. `unit_price_krw`는 1회 단가(원 단위 정수), `session_count`는 횟수(명시되지 않으면 1), `total_price_krw`는 항목 총액입니다. 총액만 있고 횟수가 있으면 `unit_price_krw = total_price_krw // session_count`로 계산하세요.
4. `hospital_name`(병원명)과 `location_hint`(주소에서 추출한 시·군·구 또는 동·역명, 예: "성남시 분당구", "서울 강남구")가 문서에 있으면 반드시 추출하세요.
5. 조영제, 판독료, 3.0T 장비, 초음파 유도, 치료시간 연장(60분 등), 수면진정료 등 가격 차이를 유발할 수 있는 옵션 표기가 있으면 `detected_option_warnings`에 정리하세요.
6. 반드시 지정된 JSON 스키마로만 응답하세요."""


RECEIPT_EXTRACTION_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "document_type": {
            "type": "string",
            "description": "문서 유형 (예: 병원 비급여 견적서, 진료비 세부내역서, 진료비 영수증)",
        },
        "hospital_name": {
            "type": "string",
            "description": "문서에 표기된 병원명 (없으면 빈 문자열)",
        },
        "location_hint": {
            "type": "string",
            "description": "병원 주소에서 추출한 시·군·구 또는 역·동명 (없으면 빈 문자열)",
        },
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "raw_name": {"type": "string"},
                    "treatment_query": {"type": "string"},
                    "unit_price_krw": {"type": "integer"},
                    "session_count": {"type": "integer"},
                    "total_price_krw": {"type": "integer"},
                    "options_note": {"type": "string"},
                },
                "required": [
                    "raw_name",
                    "treatment_query",
                    "unit_price_krw",
                    "session_count",
                    "total_price_krw",
                ],
            },
        },
        "total_nonpayment_krw": {"type": "integer"},
        "detected_option_warnings": {
            "type": "array",
            "items": {"type": "string"},
        },
        "summary_note": {"type": "string"},
    },
    "required": [
        "document_type",
        "hospital_name",
        "location_hint",
        "items",
        "total_nonpayment_krw",
        "detected_option_warnings",
        "summary_note",
    ],
}


MEDIPASS_TOOL_DECLARATIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "name": "medipass_run_full_check",
        "description": (
            "[원샷 통합 검증] 방문 위치 정규화 → 심평원 비급여 병원 가격 비교 → 전문의·장비·적정성 1등급·"
            "토요일/야간 진료시간·지하철 출구 교차검증 → 4세대 실손 할증 손익분기까지 한 번에 실행합니다."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "location_query": {
                    "type": "string",
                    "description": "방문 희망 지역·동네·역명 (예: '판교역', '강남역', '성남시 분당구')",
                },
                "treatment_query": {
                    "type": "string",
                    "description": "비급여 진료 항목 (예: '허리 MRI', '도수치료', '체외충격파', '대상포진', '수면내시경')",
                },
                "silson_generation": {
                    "type": "integer",
                    "enum": [1, 2, 3, 4],
                    "description": "실손보험 세대 (1~4, 언급 시 전달)",
                },
                "monthly_nonpayment_premium_krw": {
                    "type": "integer",
                    "description": "월 비급여 특약 보험료(원, 예: 25000)",
                },
                "ytd_nonpayment_payout_krw": {
                    "type": "integer",
                    "description": "올해 누적 비급여 실손 기수령액(원, 예: 850000)",
                },
                "is_exempt_special_case": {
                    "type": "boolean",
                    "description": "산정특례 또는 노인장기요양 1·2등급(할증 제외) 여부",
                },
                "session_count": {
                    "type": "integer",
                    "description": "예정 진료 횟수 (기본 1, 예: 도수치료 5회 -> 5)",
                },
                "require_saturday": {
                    "type": "boolean",
                    "description": "토요일/주말 진료 병원 우선 필터 여부",
                },
                "require_night": {
                    "type": "boolean",
                    "description": "평일 야간(19시 이후) 또는 야간응급 운영 병원 우선 필터 여부",
                },
                "top_k": {
                    "type": "integer",
                    "description": "추천 병원 수 (기본 5, 최대 8)",
                },
            },
            "required": ["location_query", "treatment_query"],
        },
    },
    {
        "type": "function",
        "name": "medipass_audit_hospital_quote",
        "description": (
            "병원에서 안내받은 비급여 견적 금액(또는 영수증 금액)이 동일 지역 심평원 공시 시세 대비 "
            "적정한지 역검증하고, 지역 내 가격 백분위와 더 합리적인 대안 병원 3곳을 제시합니다."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "location_query": {
                    "type": "string",
                    "description": "견적 받은 지역·동네·역명 (예: '성남시 분당구', '강남역')",
                },
                "treatment_query": {
                    "type": "string",
                    "description": "비급여 진료 항목명 (예: '허리 MRI', '도수치료', '대상포진')",
                },
                "quoted_price_krw": {
                    "type": "integer",
                    "description": "병원 견적 금액(1회 기준, 원 단위 정수, 예: 650000)",
                },
                "hospital_name": {
                    "type": "string",
                    "description": "견적 받은 병원명 (선택)",
                },
                "top_alternatives": {
                    "type": "integer",
                    "description": "대안 병원 수 (기본 3, 최대 5)",
                },
            },
            "required": ["location_query", "treatment_query", "quoted_price_krw"],
        },
    },
    {
        "type": "function",
        "name": "medipass_optimize_bundle_claim",
        "description": (
            "2개 이상의 복합 비급여 묶음 진료(예: 허리 MRI 45만 + 도수치료 10만 3회 + 체외충격파 8만 2회)에서 "
            "4세대 실손 할증 절벽(100만/150만/300만)을 피해 순이익을 극대화하는 정확 청구·자비 조합을 DP로 계산합니다."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "unit_cost_krw": {"type": "integer"},
                            "session_count": {"type": "integer"},
                            "visit_type": {
                                "type": "string",
                                "enum": ["outpatient", "inpatient"],
                            },
                        },
                        "required": ["name", "unit_cost_krw"],
                    },
                    "description": "묶음 진료 항목 목록(1~12개)",
                },
                "generation": {
                    "type": "integer",
                    "enum": [1, 2, 3, 4],
                    "description": "실손보험 세대 (기본 4)",
                },
                "monthly_nonpayment_premium_krw": {
                    "type": "integer",
                    "description": "월 비급여 특약 보험료(원)",
                },
                "ytd_nonpayment_payout_krw": {
                    "type": "integer",
                    "description": "올해 누적 비급여 실손 기수령액(원)",
                },
                "is_exempt_special_case": {
                    "type": "boolean",
                    "description": "산정특례 또는 노인장기요양 1·2등급 여부",
                },
            },
            "required": ["items"],
        },
    },
    {
        "type": "function",
        "name": "medipass_simulate_silson_claim",
        "description": (
            "1~4세대 실손보험 단일 비급여 진료비 청구 시 본인부담금, 예상 수령액, 4세대 할증 손익분기 및 "
            "다회차 최적 분할청구 전략을 결정론적으로 계산합니다."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "treatment_cost_krw": {
                    "type": "integer",
                    "description": "1회 기준 비급여 진료비(원)",
                },
                "generation": {"type": "integer", "enum": [1, 2, 3, 4]},
                "visit_type": {"type": "string", "enum": ["outpatient", "inpatient"]},
                "monthly_nonpayment_premium_krw": {"type": "integer"},
                "ytd_nonpayment_payout_krw": {"type": "integer"},
                "is_exempt_special_case": {"type": "boolean"},
                "session_count": {"type": "integer"},
            },
            "required": ["treatment_cost_krw"],
        },
    },
    {
        "type": "function",
        "name": "medipass_resolve_location",
        "description": "동네명·역명·주소를 심평원 공식 6자리 지역코드(sido_cd, sggu_cd)와 좌표로 변환합니다.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "위치 입력 (예: '판교역', '서울 마포구')"},
            },
            "required": ["query"],
        },
    },
    {
        "type": "function",
        "name": "medipass_search_nonpayment_prices",
        "description": "비급여 항목명과 심평원 지역코드(sido_cd, sggu_cd)로 병원별 공시 최저·최고가를 조회합니다.",
        "parameters": {
            "type": "object",
            "properties": {
                "treatment_query": {"type": "string"},
                "sido_cd": {"type": "string"},
                "sggu_cd": {"type": "string"},
                "hospital_name": {"type": "string"},
                "max_results": {"type": "integer"},
            },
            "required": ["treatment_query", "sido_cd"],
        },
    },
    {
        "type": "function",
        "name": "medipass_inspect_hospital_quality",
        "description": "암호화 요양기호(ykiho) 목록으로 과목별 전문의 수, MRI/CT 장비, 진료시간·교통, 적정성 평가등급을 조회합니다.",
        "parameters": {
            "type": "object",
            "properties": {
                "ykiho_list": {"type": "array", "items": {"type": "string"}},
                "target_departments": {"type": "array", "items": {"type": "string"}},
                "required_equipment_keyword": {"type": "string"},
            },
            "required": ["ykiho_list"],
        },
    },
]


def _default_interaction_creator(settings: Settings) -> Callable[..., Any]:
    """공식 google-genai SDK Interactions API 호출 함수 생성 (클라이언트 수명 안전 관리)."""
    api_key = settings.get_effective_gemini_api_key()

    def _create(**kwargs: Any) -> Any:
        with genai.Client(api_key=api_key) as client:
            return client.interactions.create(**kwargs)

    return _create


def _compact_tool_payload(tool_name: str, data: dict[str, Any]) -> dict[str, Any]:
    """LLM 컨텍스트 효율을 높이기 위해 핵심 수치·근거만 간결히 정리."""
    if tool_name == "medipass_run_full_check":
        compact_hosps = []
        for h in (data.get("hospitals") or [])[:6]:
            compact_hosps.append(
                {
                    "rank": h.get("rank"),
                    "yadm_nm": h.get("yadm_nm"),
                    "cl_cd_nm": h.get("cl_cd_nm"),
                    "sggu_nm": h.get("sggu_nm"),
                    "min_prc_krw": h.get("min_prc_krw"),
                    "max_prc_krw": h.get("max_prc_krw"),
                    "saving_vs_reference_krw": h.get("saving_vs_reference_krw"),
                    "saving_vs_reference_pct": h.get("saving_vs_reference_pct"),
                    "target_dept_specialists": h.get("target_dept_specialists"),
                    "total_specialists": h.get("total_specialists"),
                    "has_required_equipment": h.get("has_required_equipment"),
                    "grade1_count": h.get("grade1_count"),
                    "weekday_hours": h.get("weekday_hours"),
                    "saturday_hours": h.get("saturday_hours"),
                    "is_saturday_open": h.get("is_saturday_open"),
                    "is_night_open": h.get("is_night_open"),
                    "night_hours_note": h.get("night_hours_note"),
                    "transit_summary": h.get("transit_summary"),
                    "parking_qty": h.get("parking_qty"),
                    "distance_m": h.get("distance_m"),
                    "value_score": h.get("value_score"),
                    "quality_badges": h.get("quality_badges"),
                }
            )
        return {
            "status": data.get("status"),
            "location": data.get("location"),
            "benchmark": data.get("benchmark"),
            "hospitals": compact_hosps,
            "silson_simulation": data.get("silson_simulation"),
            "pre_visit_checklist": data.get("pre_visit_checklist"),
            "partial_warnings": data.get("partial_warnings"),
            "audit_hash": data.get("audit_hash"),
        }
    if tool_name == "medipass_audit_hospital_quote":
        compact_alts = [
            {
                "rank": a.get("rank"),
                "yadm_nm": a.get("yadm_nm"),
                "cl_cd_nm": a.get("cl_cd_nm"),
                "min_prc_krw": a.get("min_prc_krw"),
                "max_prc_krw": a.get("max_prc_krw"),
                "target_dept_specialists": a.get("target_dept_specialists"),
                "grade1_count": a.get("grade1_count"),
                "saturday_hours": a.get("saturday_hours"),
                "transit_summary": a.get("transit_summary"),
            }
            for a in (data.get("alternatives") or [])[:5]
        ]
        return {
            "status": data.get("status"),
            "fairness_grade": data.get("fairness_grade"),
            "fairness_label": data.get("fairness_label"),
            "headline": data.get("headline"),
            "quoted_price_krw": data.get("quoted_price_krw"),
            "reference_price_krw": data.get("reference_price_krw"),
            "diff_vs_reference_krw": data.get("diff_vs_reference_krw"),
            "diff_vs_reference_pct": data.get("diff_vs_reference_pct"),
            "local_min_krw": data.get("local_min_krw"),
            "local_max_krw": data.get("local_max_krw"),
            "total_local_hospitals": data.get("total_local_hospitals"),
            "cheaper_hospital_count": data.get("cheaper_hospital_count"),
            "regional_percentile_pct": data.get("regional_percentile_pct"),
            "potential_max_saving_krw": data.get("potential_max_saving_krw"),
            "alternatives": compact_alts,
            "verification_questions": data.get("verification_questions"),
            "audit_hash": data.get("audit_hash"),
        }
    return data


async def _execute_medipass_tool(
    tool_name: str,
    arguments: dict[str, Any],
    *,
    settings: Settings,
    cache: TwoTierCache,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Gemini가 요청한 MediPass 결정론적 도구를 실행하고 (결과 dict, UI 동기화 payload) 반환."""
    args = arguments or {}
    sync: dict[str, Any] = {}

    if tool_name == "medipass_run_full_check":
        res = await run_full_precheck(
            location_query=str(args.get("location_query", "")),
            treatment_query=str(args.get("treatment_query", "")),
            silson_generation=args.get("silson_generation"),
            monthly_nonpayment_premium_krw=args.get("monthly_nonpayment_premium_krw"),
            ytd_nonpayment_payout_krw=args.get("ytd_nonpayment_payout_krw"),
            is_exempt_special_case=bool(args.get("is_exempt_special_case", False)),
            session_count=max(1, min(50, int(args.get("session_count") or 1))),
            require_saturday=bool(args.get("require_saturday", False)),
            require_night=bool(args.get("require_night", False)),
            top_k=max(1, min(8, int(args.get("top_k") or 5))),
            settings=settings,
            cache=cache,
        )
        sync["precheck"] = res
        return res.model_dump(mode="json"), sync

    if tool_name == "medipass_audit_hospital_quote":
        res = await audit_hospital_quote(
            location_query=str(args.get("location_query", "")),
            treatment_query=str(args.get("treatment_query", "")),
            quoted_price_krw=max(1, int(args.get("quoted_price_krw") or 1)),
            hospital_name=args.get("hospital_name"),
            top_alternatives=max(1, min(5, int(args.get("top_alternatives") or 3))),
            settings=settings,
            cache=cache,
        )
        sync["quote_audit"] = res
        return res.model_dump(mode="json"), sync

    if tool_name == "medipass_optimize_bundle_claim":
        raw_items = args.get("items") or []
        parsed_items = [
            BundleTreatmentItem(
                name=str(it.get("name", "비급여 항목")),
                unit_cost_krw=max(1, int(it.get("unit_cost_krw") or 1)),
                session_count=max(1, min(30, int(it.get("session_count") or 1))),
                visit_type=VisitType(it.get("visit_type") or "outpatient"),
            )
            for it in raw_items[:12]
        ]
        if not parsed_items:
            return {"error": "items가 비어 있습니다."}, sync
        payload = BundleSimulationInput(
            items=parsed_items,
            generation=int(args.get("generation") or 4),
            monthly_nonpayment_premium_krw=max(
                0, int(args.get("monthly_nonpayment_premium_krw") or 30_000)
            ),
            ytd_nonpayment_payout_krw=max(0, int(args.get("ytd_nonpayment_payout_krw") or 0)),
            is_exempt_special_case=bool(args.get("is_exempt_special_case", False)),
        )
        res = optimize_bundle_claim(payload)
        sync["bundle"] = res
        return res.model_dump(mode="json"), sync

    if tool_name == "medipass_simulate_silson_claim":
        payload = SilsonSimulationInput(
            treatment_cost_krw=max(1, int(args.get("treatment_cost_krw") or 1)),
            generation=int(args.get("generation") or 4),
            visit_type=VisitType(args.get("visit_type") or "outpatient"),
            monthly_nonpayment_premium_krw=max(
                0, int(args.get("monthly_nonpayment_premium_krw") or 20_000)
            ),
            ytd_nonpayment_payout_krw=max(0, int(args.get("ytd_nonpayment_payout_krw") or 0)),
            is_exempt_special_case=bool(args.get("is_exempt_special_case", False)),
            session_count=max(1, min(50, int(args.get("session_count") or 1))),
        )
        res = simulate_silson_claim(payload)
        return res.model_dump(mode="json"), sync

    if tool_name == "medipass_resolve_location":
        ctx = await resolve_location(
            str(args.get("query", "")), settings=settings, cache=cache
        )
        if ctx is None:
            return {"found": False, "message": "위치를 찾지 못했습니다."}, sync
        return {"found": True, **ctx.model_dump(mode="json")}, sync

    if tool_name == "medipass_search_nonpayment_prices":
        item_match = resolve_nonpayment_item(str(args.get("treatment_query", "")))
        if item_match is None:
            return {"found": False, "message": "일치하는 비급여 코드를 찾지 못했습니다."}, sync
        npay_cd = item_match["npay_cd"]
        sido_cd = str(args.get("sido_cd", ""))
        stats = get_benchmark_stats(npay_cd, sido_cd=sido_cd)
        benchmark = NonPaymentBenchmark(
            npay_cd=npay_cd,
            canonical_name=item_match["canonical_name"],
            official_name=item_match["official_name"],
            **stats,
        )
        ref_price = benchmark.sido_avg_krw or benchmark.national_avg_krw or 0
        hira = HiraClient(settings=settings, cache=cache)
        offers, warnings = await hira.search_nonpayment_hospitals(
            item_cd=npay_cd,
            sido_cd=sido_cd,
            sggu_cd=args.get("sggu_cd"),
            yadm_nm=args.get("hospital_name"),
            reference_price_krw=ref_price,
            num_of_rows=60,
        )
        clamped = max(1, min(20, int(args.get("max_results") or 10)))
        return {
            "found": bool(offers),
            "total_hospitals": len(offers),
            "benchmark": benchmark.model_dump(mode="json"),
            "hospitals": [o.model_dump(mode="json") for o in offers[:clamped]],
            "warnings": warnings,
        }, sync

    if tool_name == "medipass_inspect_hospital_quality":
        ykihos = [str(y).strip() for y in (args.get("ykiho_list") or []) if str(y).strip()][:6]
        if not ykihos:
            return {"count": 0, "profiles": []}, sync
        hira = HiraClient(settings=settings, cache=cache)
        profiles = await asyncio.gather(
            *[
                hira.inspect_hospital_quality(
                    y,
                    target_departments=args.get("target_departments"),
                    required_equipment_keyword=args.get("required_equipment_keyword"),
                )
                for y in ykihos
            ]
        )
        return {
            "count": len(profiles),
            "profiles": [p.model_dump(mode="json") for p in profiles],
        }, sync

    return {"error": f"지원하지 않는 도구명: {tool_name}"}, sync


def _summarize_tool_result(tool_name: str, data: dict[str, Any]) -> str:
    if tool_name == "medipass_run_full_check":
        hosps = data.get("hospitals") or []
        top = hosps[0]["yadm_nm"] if hosps else "결과 없음"
        silson = data.get("silson_simulation") or {}
        dec = silson.get("decision")
        return f"추천 {len(hosps)}곳 (1위 {top})" + (f" · 실손 {dec}" if dec else "")
    if tool_name == "medipass_audit_hospital_quote":
        label = data.get("fairness_label") or data.get("status")
        save = data.get("potential_max_saving_krw") or 0
        return f"{label}" + (f" · 최대 {save:,}원 절약" if save > 0 else "")
    if tool_name == "medipass_optimize_bundle_claim":
        code = data.get("strategy_code", "")
        gain = data.get("gain_vs_full_claim_krw") or 0
        return f"{code} · 전액 청구 대비 +{gain:,}원"
    if tool_name == "medipass_simulate_silson_claim":
        return f"{data.get('decision', '')} · 순손익 {data.get('net_benefit_krw', 0):+,}원"
    if tool_name == "medipass_resolve_location":
        return str(data.get("resolved_label") or data.get("message") or "")
    return f"완료 ({tool_name})"


async def scan_receipt_and_audit(
    file_bytes: bytes,
    mime_type: str,
    *,
    location_override: str | None = None,
    silson_generation: int = 4,
    monthly_nonpayment_premium_krw: int = 30_000,
    ytd_nonpayment_payout_krw: int = 550_000,
    is_exempt_special_case: bool = False,
    settings: Settings | None = None,
    cache: TwoTierCache | None = None,
    interaction_creator: Callable[..., Any] | None = None,
) -> ReceiptScanAuditResult:
    """Gemini 3.8 Flash 멀티모달로 병원 견적서·영수증(이미지/PDF)을 파싱하고
    심평원 적정가 역검증 + 4세대 실손 묶음 DP 최적화를 원샷 실행한다."""
    t0 = time.perf_counter()
    cfg = settings or get_settings()
    ttl_cache = cache or get_shared_cache(ttl_seconds=cfg.cache_ttl_seconds)

    normalized_mime = (mime_type or "").split(";")[0].strip().lower()
    if normalized_mime == "image/jpg":
        normalized_mime = "image/jpeg"

    if normalized_mime not in ALLOWED_RECEIPT_MIMES:
        return ReceiptScanAuditResult(
            status="ERROR",
            model_used=cfg.gemini_model,
            headline=f"지원하지 않는 파일 형식({normalized_mime or 'unknown'})입니다. JPG, PNG, WebP 또는 PDF 파일을 업로드해 주세요.",
            disclaimer=STANDARD_DISCLAIMER,
        )

    if not file_bytes or len(file_bytes) > MAX_RECEIPT_BYTES:
        return ReceiptScanAuditResult(
            status="ERROR",
            model_used=cfg.gemini_model,
            headline="파일이 비어 있거나 최대 용량(10MB)을 초과했습니다.",
            disclaimer=STANDARD_DISCLAIMER,
        )

    if interaction_creator is None and not cfg.has_gemini_key():
        return ReceiptScanAuditResult(
            status="UNAVAILABLE",
            model_used=cfg.gemini_model,
            headline="Gemini API 키가 설정되지 않아 영수증 AI 스캔 기능을 사용할 수 없습니다. 아래 수동 입력 폼을 이용해 주세요.",
            disclaimer=STANDARD_DISCLAIMER,
        )

    b64_data = base64.b64encode(file_bytes).decode("ascii")
    media_block_type = "document" if normalized_mime == "application/pdf" else "image"
    creator = interaction_creator or _default_interaction_creator(cfg)

    try:
        interaction = await asyncio.to_thread(
            creator,
            model=cfg.gemini_model,
            input=[
                {"type": "text", "text": RECEIPT_EXTRACTION_PROMPT},
                {
                    "type": media_block_type,
                    "data": b64_data,
                    "mime_type": normalized_mime,
                },
            ],
            response_format={
                "type": "text",
                "mime_type": "application/json",
                "schema": RECEIPT_EXTRACTION_JSON_SCHEMA,
            },
            store=False,
            generation_config={"thinking_level": "low"},
        )
    except Exception as exc:
        logger.warning("gemini_receipt_scan_failed", error=type(exc).__name__, detail=str(exc)[:200])
        return ReceiptScanAuditResult(
            status="ERROR",
            model_used=cfg.gemini_model,
            latency_ms=int((time.perf_counter() - t0) * 1000),
            headline="Gemini 3.8 Flash 문서 분석 중 일시적인 오류가 발생했습니다. 잠시 후 다시 시도하거나 수동 입력을 이용해 주세요.",
            warnings=[f"AI 분석 오류: {type(exc).__name__}"],
            disclaimer=STANDARD_DISCLAIMER,
        )

    raw_text = (getattr(interaction, "output_text", None) or "").strip()
    try:
        parsed_json = json.loads(raw_text)
    except json.JSONDecodeError:
        # JSON 코드펜스 방어 파싱
        cleaned = raw_text.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        try:
            parsed_json = json.loads(cleaned)
        except json.JSONDecodeError:
            return ReceiptScanAuditResult(
                status="ERROR",
                model_used=cfg.gemini_model,
                latency_ms=int((time.perf_counter() - t0) * 1000),
                headline="문서에서 구조화된 비급여 항목을 안정적으로 읽지 못했습니다. 글자가 선명한 정면 사진으로 다시 시도해 주세요.",
                disclaimer=STANDARD_DISCLAIMER,
            )

    sanitized_items: list[ReceiptExtractedItem] = []
    for raw_item in parsed_json.get("items") or []:
        if not isinstance(raw_item, dict):
            continue
        raw_name = str(raw_item.get("raw_name") or "").strip()
        query = str(raw_item.get("treatment_query") or raw_name).strip()
        sessions = max(1, min(50, int(raw_item.get("session_count") or 1)))
        unit_p = max(0, int(raw_item.get("unit_price_krw") or 0))
        total_p = max(0, int(raw_item.get("total_price_krw") or 0))
        if unit_p <= 0 and total_p > 0:
            unit_p = total_p // sessions
        if total_p <= 0 and unit_p > 0:
            total_p = unit_p * sessions
        if not query or unit_p <= 0:
            continue
        sanitized_items.append(
            ReceiptExtractedItem(
                raw_name=raw_name or query,
                treatment_query=query,
                unit_price_krw=unit_p,
                session_count=sessions,
                total_price_krw=total_p,
                options_note=str(raw_item.get("options_note") or "").strip(),
            )
        )

    computed_total = sum(it.total_price_krw for it in sanitized_items)
    extraction = ReceiptExtractionSummary(
        document_type=str(parsed_json.get("document_type") or "병원 견적서/영수증").strip(),
        hospital_name=(str(parsed_json.get("hospital_name") or "").strip() or None),
        location_hint=(str(parsed_json.get("location_hint") or "").strip() or None),
        items=sanitized_items,
        total_nonpayment_krw=max(computed_total, int(parsed_json.get("total_nonpayment_krw") or 0)),
        detected_option_warnings=[
            str(w).strip()
            for w in (parsed_json.get("detected_option_warnings") or [])
            if str(w).strip()
        ],
        summary_note=str(parsed_json.get("summary_note") or "").strip(),
    )

    if not sanitized_items:
        return ReceiptScanAuditResult(
            status="EXTRACTION_EMPTY",
            model_used=cfg.gemini_model,
            latency_ms=int((time.perf_counter() - t0) * 1000),
            headline="문서에서 비급여 항목과 금액을 찾지 못했습니다. 비급여 항목명과 금액이 보이는 영역을 선명하게 촬영해 주세요.",
            extraction=extraction,
            disclaimer=STANDARD_DISCLAIMER,
        )

    warnings: list[str] = []

    # 1) 심평원 공시 매칭 가능한 대표(최고가) 항목 1건 자동 적정가 역검증
    effective_location = (location_override or "").strip() or (extraction.location_hint or "").strip()
    primary_quote_audit: QuoteAuditResult | None = None

    ranked_for_audit = sorted(
        sanitized_items,
        key=lambda it: (1 if resolve_nonpayment_item(it.treatment_query) else 0, it.unit_price_krw),
        reverse=True,
    )
    primary_item = ranked_for_audit[0]

    if effective_location:
        primary_quote_audit = await audit_hospital_quote(
            location_query=effective_location,
            treatment_query=primary_item.treatment_query,
            quoted_price_krw=primary_item.unit_price_krw,
            hospital_name=extraction.hospital_name,
            top_alternatives=3,
            settings=cfg,
            cache=ttl_cache,
        )
        if primary_quote_audit.status != "OK":
            warnings.append(
                f"대표 항목 '{primary_item.treatment_query}'의 심평원 시세 자동 매칭이 제한되었습니다 ({primary_quote_audit.status})."
            )
    else:
        warnings.append(
            "문서에 지역(시·군·구) 표기가 없어 지역 시세 역검증을 생략했습니다. 지역을 입력한 뒤 다시 스캔하면 인근 대안 병원까지 즉시 비교합니다."
        )

    # 2) 추출된 전체 비급여 항목에 대해 4세대 실손 묶음 DP 최적화 자동 실행
    bundle_items = [
        BundleTreatmentItem(
            name=it.raw_name,
            unit_cost_krw=max(1, it.unit_price_krw),
            session_count=min(30, it.session_count),
            visit_type=VisitType.OUTPATIENT,
        )
        for it in sanitized_items[:12]
    ]
    gen: Any = silson_generation if silson_generation in (1, 2, 3, 4) else 4
    bundle_opt = optimize_bundle_claim(
        BundleSimulationInput(
            items=bundle_items,
            generation=gen,
            monthly_nonpayment_premium_krw=max(0, monthly_nonpayment_premium_krw),
            ytd_nonpayment_payout_krw=max(0, ytd_nonpayment_payout_krw),
            is_exempt_special_case=is_exempt_special_case,
        )
    )

    # 3) 종합 헤드라인 조립
    parts = [
        f"비급여 {len(sanitized_items)}개 항목(총 {extraction.total_nonpayment_krw:,}원) 추출 완료"
    ]
    if primary_quote_audit and primary_quote_audit.status == "OK":
        parts.append(
            f"대표 항목 '{primary_item.treatment_query}' {primary_quote_audit.fairness_label}"
        )
        if primary_quote_audit.potential_max_saving_krw > 0:
            parts.append(f"대안 병원 최대 {primary_quote_audit.potential_max_saving_krw:,}원 절약")
    if bundle_opt.gain_vs_full_claim_krw > 0:
        parts.append(f"4세대 최적 분할청구 시 +{bundle_opt.gain_vs_full_claim_krw:,}원 추가 절감")

    return ReceiptScanAuditResult(
        status="OK",
        model_used=cfg.gemini_model,
        privacy_mode="stateless_no_store",
        latency_ms=int((time.perf_counter() - t0) * 1000),
        headline=" · ".join(parts),
        extraction=extraction,
        primary_quote_audit=primary_quote_audit,
        bundle_optimization=bundle_opt,
        warnings=warnings,
        disclaimer=STANDARD_DISCLAIMER,
    )


async def run_gemini_agent_chat(
    request: AiChatRequest,
    *,
    settings: Settings | None = None,
    cache: TwoTierCache | None = None,
    interaction_creator: Callable[..., Any] | None = None,
) -> AiChatResponse:
    """Gemini 3.8 Flash Interactions API + 7개 MediPass 결정론적 도구 Function Calling 루프."""
    t0 = time.perf_counter()
    cfg = settings or get_settings()
    ttl_cache = cache or get_shared_cache(ttl_seconds=cfg.cache_ttl_seconds)

    if interaction_creator is None and not cfg.has_gemini_key():
        return AiChatResponse(
            status="UNAVAILABLE",
            model_used=cfg.gemini_model,
            reply="Gemini API 키가 설정되지 않아 AI 에이전트 상담을 실행할 수 없습니다. 환경변수 `MEDIPASS_GEMINI_API_KEY`를 확인해 주세요.",
            disclaimer=STANDARD_DISCLAIMER,
        )

    creator = interaction_creator or _default_interaction_creator(cfg)

    # 사용자가 대시보드에 설정해 둔 실손 조건이 있으면 보조 컨텍스트로만 전달
    user_input_text = request.message.strip()
    if request.silson_generation is not None and not request.previous_interaction_id:
        ctx_bits = [f"세대={request.silson_generation}세대"]
        if request.monthly_nonpayment_premium_krw is not None:
            ctx_bits.append(f"월 비급여 보험료={request.monthly_nonpayment_premium_krw:,}원")
        if request.ytd_nonpayment_payout_krw is not None:
            ctx_bits.append(f"올해 누적 수령액={request.ytd_nonpayment_payout_krw:,}원")
        if request.is_exempt_special_case:
            ctx_bits.append("산정특례/장기요양 1·2등급=예")
        user_input_text = (
            f"[참고: 사용자 대시보드 기본 실손 프로필 — {', '.join(ctx_bits)}. "
            f"질문에 별도 조건이 명시되면 질문의 수치를 우선하세요.]\n\n{user_input_text}"
        )

    tool_traces: list[AiChatToolTrace] = []
    sync_precheck: FullPrecheckResult | None = None
    sync_quote_audit: QuoteAuditResult | None = None
    sync_bundle: BundleSimulationResult | None = None

    try:
        create_kwargs: dict[str, Any] = {
            "model": cfg.gemini_model,
            "input": user_input_text,
            "system_instruction": AGENT_SYSTEM_INSTRUCTION,
            "tools": MEDIPASS_TOOL_DECLARATIONS,
            "generation_config": {"thinking_level": "low"},
        }
        if request.previous_interaction_id:
            create_kwargs["previous_interaction_id"] = request.previous_interaction_id

        interaction = await asyncio.to_thread(creator, **create_kwargs)

        for _hop in range(MAX_TOOL_HOPS):
            steps = getattr(interaction, "steps", None) or []
            executed_ids = {
                getattr(s, "call_id", None)
                for s in steps
                if getattr(s, "type", None) == "function_result"
            }
            pending_calls = [
                s
                for s in steps
                if getattr(s, "type", None) == "function_call"
                and getattr(s, "id", None) not in executed_ids
            ]
            if not pending_calls:
                break

            async def _run_one(fc_step: Any) -> tuple[dict[str, Any], AiChatToolTrace, dict[str, Any]]:
                fc_t0 = time.perf_counter()
                fc_name = str(getattr(fc_step, "name", ""))
                raw_args = getattr(fc_step, "arguments", None) or {}
                fc_args = raw_args if isinstance(raw_args, dict) else {}
                result_dict, sync_obj = await _execute_medipass_tool(
                    fc_name, fc_args, settings=cfg, cache=ttl_cache
                )
                fc_ms = int((time.perf_counter() - fc_t0) * 1000)
                compact = _compact_tool_payload(fc_name, result_dict)
                trace = AiChatToolTrace(
                    tool_name=fc_name,
                    arguments=fc_args,
                    summary=_summarize_tool_result(fc_name, result_dict),
                    audit_hash=result_dict.get("audit_hash"),
                    latency_ms=fc_ms,
                )
                result_block = {
                    "type": "function_result",
                    "name": fc_name,
                    "call_id": getattr(fc_step, "id", ""),
                    "result": [
                        {"type": "text", "text": json.dumps(compact, ensure_ascii=False)}
                    ],
                }
                return result_block, trace, sync_obj

            hop_outputs = await asyncio.gather(*[_run_one(fc) for fc in pending_calls])
            result_inputs: list[dict[str, Any]] = []
            for res_block, trace, sync_obj in hop_outputs:
                result_inputs.append(res_block)
                tool_traces.append(trace)
                if "precheck" in sync_obj:
                    sync_precheck = sync_obj["precheck"]
                if "quote_audit" in sync_obj:
                    sync_quote_audit = sync_obj["quote_audit"]
                if "bundle" in sync_obj:
                    sync_bundle = sync_obj["bundle"]

            interaction = await asyncio.to_thread(
                creator,
                model=cfg.gemini_model,
                input=result_inputs,
                system_instruction=AGENT_SYSTEM_INSTRUCTION,
                tools=MEDIPASS_TOOL_DECLARATIONS,
                previous_interaction_id=getattr(interaction, "id", None),
                generation_config={"thinking_level": "low"},
            )

        reply_text = (getattr(interaction, "output_text", None) or "").strip()
        if not reply_text:
            reply_text = "도구 검증 결과를 정리하는 데 일시적인 지연이 발생했습니다. 질문을 조금 더 구체적으로 입력해 주세요."

        return AiChatResponse(
            status="OK",
            model_used=cfg.gemini_model,
            interaction_id=getattr(interaction, "id", None),
            reply=reply_text,
            tool_traces=tool_traces,
            sync_precheck=sync_precheck,
            sync_quote_audit=sync_quote_audit,
            sync_bundle=sync_bundle,
            latency_ms=int((time.perf_counter() - t0) * 1000),
            disclaimer=STANDARD_DISCLAIMER,
        )
    except Exception as exc:
        logger.warning("gemini_chat_failed", error=type(exc).__name__, detail=str(exc)[:200])
        return AiChatResponse(
            status="ERROR",
            model_used=cfg.gemini_model,
            reply="Gemini 3.8 Flash 응답 생성 중 일시적인 오류가 발생했습니다. 잠시 후 다시 시도하거나 좌측·하단 검증 도구를 직접 이용해 주세요.",
            tool_traces=tool_traces,
            latency_ms=int((time.perf_counter() - t0) * 1000),
            disclaimer=STANDARD_DISCLAIMER,
        )
