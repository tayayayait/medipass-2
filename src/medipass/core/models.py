"""병원비패스 전 계층 Pydantic v2 데이터 계약 모델."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field


class VisitType(StrEnum):
    OUTPATIENT = "outpatient"  # 통원
    INPATIENT = "inpatient"  # 입원


class ClaimDecision(StrEnum):
    CLAIM_RECOMMENDED = "CLAIM_RECOMMENDED"
    SKIP_CLAIM = "SKIP_CLAIM"
    EXEMPT_CLAIM = "EXEMPT_CLAIM"
    NO_PAYOUT_BELOW_DEDUCTIBLE = "NO_PAYOUT_BELOW_DEDUCTIBLE"


class LocationContext(BaseModel):
    """정규화된 사용자 위치 및 심평원 공식 지역코드 컨텍스트."""

    original_query: str
    resolved_label: str
    sido_cd: str = Field(..., description="심평원 6자리 시도코드 (예: 310000)")
    sido_nm: str = Field(..., description="시도명 (예: 경기)")
    sggu_cd: str | None = Field(default=None, description="심평원 6자리 시군구코드 (예: 310203)")
    sggu_nm: str | None = Field(default=None, description="시군구명 (예: 성남분당구)")
    lat: float | None = Field(default=None, description="WGS84 위도")
    lng: float | None = Field(default=None, description="WGS84 경도")
    source: Literal["naver_geocode", "landmark_table", "region_table"] = "naver_geocode"


class NonPaymentBenchmark(BaseModel):
    """심평원 공식 비급여 전국·시도·종별 기준 가격 통계."""

    npay_cd: str
    canonical_name: str
    official_name: str
    std_date: str | None = None
    national_min_krw: int = 0
    national_max_krw: int = 0
    national_avg_krw: int = 0
    national_median_krw: int = 0
    sido_min_krw: int | None = None
    sido_max_krw: int | None = None
    sido_avg_krw: int | None = None
    sido_median_krw: int | None = None
    by_class_avg_krw: dict[str, int] = Field(default_factory=dict)


class HospitalPriceOffer(BaseModel):
    """심평원 비급여 병원별 공시 가격 정보."""

    ykiho: str
    yadm_nm: str
    cl_cd: str = ""
    cl_cd_nm: str = ""
    sido_cd: str = ""
    sido_nm: str = ""
    sggu_cd: str = ""
    sggu_nm: str = ""
    npay_cd: str
    npay_kor_nm: str
    min_prc_krw: int
    max_prc_krw: int
    adt_fr_dd: str = ""
    url_addr: str = ""
    saving_vs_reference_krw: int = 0
    saving_vs_reference_pct: float = 0.0
    reference_price_krw: int = 0


class SpecialistCount(BaseModel):
    dept_cd: str
    dept_nm: str
    specialist_count: int


class EquipmentCount(BaseModel):
    equip_cd: str
    equip_nm: str
    count: int


class EvaluationGrade(BaseModel):
    field_key: str
    item_name: str
    grade: str


class HospitalExtendedDetail(BaseModel):
    """심평원 의료기관별상세 2.8 추가 오퍼레이션(전문병원·특수진료·간호등급) 결과."""

    ykiho: str
    specialty_hospital_fields: list[str] = Field(default_factory=list)
    special_treatments: list[str] = Field(default_factory=list)
    nursing_grades: list[str] = Field(default_factory=list)
    partial_errors: list[str] = Field(default_factory=list)


class Silson24Institution(BaseModel):
    """보험개발원 실손24 참여 요양기관(15140821) 정규화 레코드."""

    ykiho: str = ""
    yadm_nm: str
    cl_cd: str = ""
    cl_cd_nm: str = ""
    zip_code: str = ""
    address: str = ""
    is_open: bool = True
    open_date: str = ""
    last_modified_date: str = ""


class KoihaAccreditationRecord(BaseModel):
    """의료기관평가인증원 급성기 의료기관 인증현황(15134308) 정규화 레코드."""

    instt_nm: str
    instt_asort: str = ""
    instt_adres: str = ""
    cycle_se: str = ""
    crtfc_no: str = ""
    crtfc_issno_number: str = ""
    crtfc_bgnde: str = ""
    crtfc_endde: str = ""
    compt_sttus: str = ""
    is_currently_valid: bool = False


class HospitalEnrichmentSummary(BaseModel):
    """추가 3대 공공 API(실손24 · 심평원 상세2.8 확장 · 의료기관평가인증원) 병합 메타데이터."""

    is_silson24_enabled: bool | None = None
    silson24_match_method: Literal["ykiho", "name_region", "none"] = "none"
    silson24_open_date: str = ""
    specialty_hospital_fields: list[str] = Field(default_factory=list)
    special_treatments: list[str] = Field(default_factory=list)
    nursing_grades: list[str] = Field(default_factory=list)
    koiha_accredited: bool | None = None
    koiha_grade: str = ""
    koiha_cycle: str = ""
    koiha_valid_period: str = ""
    enrichment_badges: list[str] = Field(default_factory=list)


class HospitalQualityProfile(BaseModel):
    """심평원 의료기관별상세 2.8 + 병원평가정보 교차검증 결과."""

    ykiho: str
    yadm_nm: str = ""
    addr: str = ""
    telno: str = ""
    lat: float | None = None
    lng: float | None = None
    distance_m: int | None = None
    total_specialists: int = 0
    target_dept_specialists: int = 0
    specialists_by_dept: list[SpecialistCount] = Field(default_factory=list)
    has_required_equipment: bool | None = None
    equipment_highlights: list[EquipmentCount] = Field(default_factory=list)
    evaluation_grades: list[EvaluationGrade] = Field(default_factory=list)
    grade1_count: int = 0
    weekday_hours: str = ""
    saturday_hours: str = ""
    is_saturday_open: bool = False
    is_night_open: bool = False
    night_hours_note: str = ""
    transit_summary: str = ""
    sunday_closed_note: str = ""
    holiday_closed_note: str = ""
    lunch_hours: str = ""
    parking_qty: int | None = None
    parking_fee_note: str = ""
    specialty_hospital_fields: list[str] = Field(default_factory=list)
    special_treatments: list[str] = Field(default_factory=list)
    nursing_grades: list[str] = Field(default_factory=list)
    is_silson24_enabled: bool | None = None
    koiha_accredited: bool | None = None
    koiha_valid_period: str = ""
    quality_badges: list[str] = Field(default_factory=list)
    partial_errors: list[str] = Field(default_factory=list)


class HospitalVerifiedEntry(BaseModel):
    """가격 + 품질(전문의·장비·평가등급) + 진료시간·교통 + 위치가 ykiho로 통합된 최종 병원 후보."""

    rank: int
    ykiho: str
    yadm_nm: str
    cl_cd_nm: str
    sggu_nm: str
    addr: str = ""
    telno: str = ""
    lat: float | None = None
    lng: float | None = None
    distance_m: int | None = None
    min_prc_krw: int
    max_prc_krw: int
    saving_vs_reference_krw: int
    saving_vs_reference_pct: float
    total_specialists: int
    target_dept_specialists: int
    has_required_equipment: bool | None = None
    grade1_count: int
    top_evaluations: list[str] = Field(default_factory=list)
    quality_badges: list[str] = Field(default_factory=list)
    weekday_hours: str = ""
    saturday_hours: str = ""
    lunch_hours: str = ""
    is_saturday_open: bool = False
    is_night_open: bool = False
    night_hours_note: str = ""
    transit_summary: str = ""
    parking_qty: int | None = None
    parking_fee_note: str = ""
    sunday_closed_note: str = ""
    url_addr: str = ""
    specialty_hospital_fields: list[str] = Field(default_factory=list)
    special_treatments: list[str] = Field(default_factory=list)
    nursing_grades: list[str] = Field(default_factory=list)
    is_silson24_enabled: bool | None = None
    koiha_accredited: bool | None = None
    koiha_valid_period: str = ""
    value_score: float = Field(..., description="가격 경쟁력 + 전문의·장비·평가등급 결정론적 종합 점수 (0~100)")


class SilsonSimulationInput(BaseModel):
    """실손보험 청구 손익분기 시뮬레이션 입력."""

    treatment_cost_krw: int = Field(
        ...,
        gt=0,
        le=100_000_000,
        description="이번 비급여 진료비(원). 예: 280000",
    )
    generation: Literal[1, 2, 3, 4] = Field(
        default=4,
        description="실손의료보험 세대 (1, 2, 3, 4)",
    )
    visit_type: VisitType = Field(
        default=VisitType.OUTPATIENT,
        description="진료 유형 (outpatient: 통원, inpatient: 입원)",
    )
    monthly_nonpayment_premium_krw: int = Field(
        default=20_000,
        ge=0,
        le=2_000_000,
        description="현재 월 비급여 특약 보험료(원). 4세대 할증 금액 산출에 사용",
    )
    ytd_nonpayment_payout_krw: int = Field(
        default=0,
        ge=0,
        le=100_000_000,
        description="직전 1년(올해 누적) 비급여 실손보험금 기수령액(원)",
    )
    is_exempt_special_case: bool = Field(
        default=False,
        description="4세대 할증 제외 특례 여부 (산정특례 질환 또는 노인장기요양 1·2등급)",
    )
    session_count: int = Field(
        default=1,
        ge=1,
        le=50,
        description="동일 비급여 진료 예정 횟수 (예: 도수치료 10회 패키지 → 10). 기본 1회",
    )


class SplitClaimStrategy(BaseModel):
    """다회차 비급여 치료 시 4세대 실손 할증 절벽을 회피하는 최적 분할청구 전략."""

    session_count: int = Field(..., ge=2)
    per_session_cost_krw: int
    per_session_payout_krw: int
    recommended_claim_sessions: int = Field(..., ge=0)
    self_pay_sessions: int = Field(..., ge=0)
    optimal_payout_krw: int
    optimal_extra_premium_krw: int
    optimal_net_benefit_krw: int
    gain_vs_full_claim_krw: int
    advice: str


class SilsonTierSnapshot(BaseModel):
    """4세대 실손 비급여 차등 등급 스냅샷."""

    tier: int = Field(..., ge=1, le=5)
    tier_name: str
    rate_delta_percent: int = Field(..., description="기준 대비 할인/할증률(%), 예: -5, 0, 100, 200, 300")
    annual_nonpayment_premium_krw: int = Field(..., ge=0)


class SilsonSimulationResult(BaseModel):
    """결정론적 실손보험 손익분기 판정 결과."""

    decision: ClaimDecision
    headline: str
    generation: int
    generation_label: str
    visit_type: VisitType
    session_count: int = 1
    per_session_cost_krw: int | None = None
    treatment_cost_krw: int
    copay_krw: int
    expected_payout_krw: int
    ytd_before_krw: int
    ytd_after_krw: int
    tier_before: SilsonTierSnapshot | None = None
    tier_after: SilsonTierSnapshot | None = None
    next_year_extra_premium_krw: int
    net_benefit_krw: int
    remaining_headroom_before_surcharge_krw: int | None = None
    split_claim_strategy: SplitClaimStrategy | None = None
    reason_codes: list[str]
    required_documents: list[str]
    pre_visit_checklist: list[str]
    disclaimer: str
    audit_hash: str


class FullPrecheckResult(BaseModel):
    """원샷 통합 검증(위치 + 비급여 가격 + 품질 교차검증 + 실손 손익분기) 결과."""

    status: Literal["OK", "NEEDS_CLARIFICATION", "NO_MATCHING_ITEM", "NO_HOSPITALS_FOUND"]
    message: str
    location: LocationContext | None = None
    benchmark: NonPaymentBenchmark | None = None
    total_hospitals_found: int = 0
    price_spread_krw: int = 0
    hospitals: list[HospitalVerifiedEntry] = Field(default_factory=list)
    silson_simulation: SilsonSimulationResult | None = None
    pre_visit_checklist: list[str] = Field(default_factory=list)
    partial_warnings: list[str] = Field(default_factory=list)
    data_sources: list[str] = Field(default_factory=list)
    disclaimer: str = ""
    audit_hash: str = ""


class BundleTreatmentItem(BaseModel):
    """복합 묶음 진료 패키지 내 개별 비급여 항목."""

    name: str = Field(..., min_length=1, max_length=80, description="비급여 항목명 (예: 허리 MRI, 도수치료)")
    unit_cost_krw: int = Field(..., gt=0, le=50_000_000, description="1회 비급여 진료비(원)")
    session_count: int = Field(default=1, ge=1, le=30, description="예정 횟수(1~30회)")
    visit_type: VisitType = Field(default=VisitType.OUTPATIENT, description="통원(outpatient) 또는 입원(inpatient)")


class BundleSimulationInput(BaseModel):
    """복합 묶음 진료(예: MRI + 도수치료 + 체외충격파) 4세대 실손 최적 청구 조합 입력."""

    items: list[BundleTreatmentItem] = Field(..., min_length=1, max_length=12)
    generation: Literal[1, 2, 3, 4] = Field(default=4)
    monthly_nonpayment_premium_krw: int = Field(default=30_000, ge=0, le=2_000_000)
    ytd_nonpayment_payout_krw: int = Field(default=550_000, ge=0, le=100_000_000)
    is_exempt_special_case: bool = Field(default=False)


class BundleItemAllocation(BaseModel):
    """묶음 패키지 내 개별 항목별 최적 청구·자비 배분 결과."""

    name: str
    unit_cost_krw: int
    total_sessions: int
    per_session_copay_krw: int
    per_session_payout_krw: int
    claim_sessions: int
    self_pay_sessions: int
    claimed_payout_krw: int
    self_pay_cost_krw: int


class BundleSimulationResult(BaseModel):
    """복합 묶음 진료 전액 청구 vs 정확 최적 분할청구 비교 결과."""

    strategy_code: Literal[
        "OPTIMAL_PARTIAL_CLAIM",
        "FULL_CLAIM_OPTIMAL",
        "SKIP_ALL_CLAIM",
        "EXEMPT_FULL_CLAIM",
        "NO_PAYOUT",
    ]
    headline: str
    generation: int
    generation_label: str
    total_package_cost_krw: int
    ytd_before_krw: int
    full_claim_payout_krw: int
    full_claim_extra_premium_krw: int
    full_claim_net_benefit_krw: int
    full_claim_tier_after: SilsonTierSnapshot | None = None
    optimal_payout_krw: int
    optimal_extra_premium_krw: int
    optimal_net_benefit_krw: int
    optimal_ytd_after_krw: int
    optimal_tier_after: SilsonTierSnapshot | None = None
    tier_before: SilsonTierSnapshot | None = None
    gain_vs_full_claim_krw: int
    remaining_headroom_after_optimal_krw: int | None = None
    allocations: list[BundleItemAllocation]
    advice: str
    required_documents: list[str]
    disclaimer: str
    audit_hash: str


class QuoteFairnessGrade(StrEnum):
    VERY_CHEAP = "VERY_CHEAP"
    REASONABLE = "REASONABLE"
    SLIGHTLY_HIGH = "SLIGHTLY_HIGH"
    OVERPRICED_WARNING = "OVERPRICED_WARNING"
    EXTREME_OVERPRICE_ALERT = "EXTREME_OVERPRICE_ALERT"


class QuoteAuditInput(BaseModel):
    """병원 견적서·영수증 적정가 역검증 입력."""

    location_query: str = Field(..., min_length=1, examples=["분당구"])
    treatment_query: str = Field(..., min_length=1, examples=["허리 MRI"])
    quoted_price_krw: int = Field(..., gt=0, le=100_000_000, examples=[650_000])
    hospital_name: str | None = Field(default=None, max_length=80)
    top_alternatives: int = Field(default=3, ge=1, le=5)


class QuoteAuditResult(BaseModel):
    """심평원 지역 실가격 분포 대비 견적 적정성 판정 및 저렴한 대안 병원 추천 결과."""

    status: Literal["OK", "NEEDS_CLARIFICATION", "NO_MATCHING_ITEM"]
    fairness_grade: QuoteFairnessGrade | None = None
    fairness_label: str = ""
    headline: str
    quoted_price_krw: int
    reference_price_krw: int = 0
    diff_vs_reference_krw: int = 0
    diff_vs_reference_pct: float = 0.0
    local_min_krw: int = 0
    local_max_krw: int = 0
    total_local_hospitals: int = 0
    cheaper_hospital_count: int = 0
    regional_percentile_pct: float = 0.0
    potential_max_saving_krw: int = 0
    location: LocationContext | None = None
    benchmark: NonPaymentBenchmark | None = None
    alternatives: list[HospitalVerifiedEntry] = Field(default_factory=list)
    verification_questions: list[str] = Field(default_factory=list)
    partial_warnings: list[str] = Field(default_factory=list)
    disclaimer: str = ""
    audit_hash: str = ""


class ReceiptExtractedItem(BaseModel):
    """Gemini 3.8 Flash가 병원 견적서·영수증 이미지/PDF에서 추출한 개별 비급여 항목."""

    raw_name: str = Field(..., description="문서에 인쇄된 원래 항목명")
    treatment_query: str = Field(..., description="심평원 비급여 검색에 사용할 표준 항목명 (예: 허리 MRI, 도수치료)")
    unit_price_krw: int = Field(..., ge=0, description="1회 단가(원)")
    session_count: int = Field(default=1, ge=1, le=50, description="횟수/수량")
    total_price_krw: int = Field(default=0, ge=0, description="항목 합계(원)")
    options_note: str = Field(default="", description="조영제·3.0T·치료시간 등 옵션 메모")


class ReceiptExtractionSummary(BaseModel):
    """Gemini 3.8 Flash 멀티모달 구조화 추출 결과."""

    document_type: str = Field(default="병원 견적서/영수증")
    hospital_name: str | None = Field(default=None)
    location_hint: str | None = Field(default=None)
    items: list[ReceiptExtractedItem] = Field(default_factory=list)
    total_nonpayment_krw: int = Field(default=0, ge=0)
    detected_option_warnings: list[str] = Field(default_factory=list)
    summary_note: str = Field(default="")


class ReceiptScanAuditResult(BaseModel):
    """Gemini 3.8 Flash 영수증·견적서 스캔 + 심평원 역검증 + 4세대 실손 묶음 최적화 통합 결과."""

    status: Literal["OK", "UNAVAILABLE", "EXTRACTION_EMPTY", "ERROR"]
    model_used: str = ""
    privacy_mode: str = "stateless_no_store"
    latency_ms: int = 0
    headline: str = ""
    extraction: ReceiptExtractionSummary | None = None
    primary_quote_audit: QuoteAuditResult | None = None
    bundle_optimization: BundleSimulationResult | None = None
    warnings: list[str] = Field(default_factory=list)
    disclaimer: str = ""


class AiChatRequest(BaseModel):
    """Gemini 3.8 Flash 실시간 AI 에이전트 상담 요청."""

    message: str = Field(..., min_length=1, max_length=2000)
    previous_interaction_id: str | None = Field(default=None, max_length=256)
    silson_generation: Literal[1, 2, 3, 4] | None = Field(default=None)
    monthly_nonpayment_premium_krw: int | None = Field(default=None, ge=0, le=2_000_000)
    ytd_nonpayment_payout_krw: int | None = Field(default=None, ge=0, le=100_000_000)
    is_exempt_special_case: bool = Field(default=False)


class AiChatToolTrace(BaseModel):
    """Gemini 3.8 Flash가 호출한 결정론적 MediPass 도구 추적 로그."""

    tool_name: str
    arguments: dict = Field(default_factory=dict)
    summary: str = ""
    audit_hash: str | None = None
    latency_ms: int = 0


class AiChatResponse(BaseModel):
    """Gemini 3.8 Flash 실시간 AI 에이전트 상담 응답."""

    status: Literal["OK", "UNAVAILABLE", "ERROR"]
    model_used: str = ""
    interaction_id: str | None = None
    reply: str
    tool_traces: list[AiChatToolTrace] = Field(default_factory=list)
    sync_precheck: FullPrecheckResult | None = None
    sync_quote_audit: QuoteAuditResult | None = None
    sync_bundle: BundleSimulationResult | None = None
    latency_ms: int = 0
    disclaimer: str = ""
