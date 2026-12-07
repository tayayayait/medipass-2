"""Be My Agent 빌더 `Knowledge` 업로드용 Zero-Egress 데이터팩(KB-1 ~ KB-3) 생성 및 자동 검증기.

특징:
- 심평원 943개 공식 비급여 코드 및 714개 시도/종별 기준 통계(`hira_catalog.sqlite`)를 RAG 청킹 친화 Markdown으로 변환(KB-1).
- 주요 권역 × 고빈도 비급여 병원별 상세 DB에 추가 3대 공공 API(보험개발원 실손24, 심평원 상세 v2.8 확장,
  의료기관평가인증원 급성기 인증)와 특수기관(군병원) 분리 정렬, 견적 적정가 분위수 기준을 통합(KB-2).
- 1~4세대 실손 차등제 약관, 다회차/묶음 분할청구 규칙, 실손24 맞춤형 서류 체크리스트, 15초 전화 대본 생성(KB-3).
- 생성 직후 정확성·완전성·보안(시크릿·PII·로컬경로 미노출)·플랫폼 용량 한도를 자동 검증한다.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import date
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from medipass.config import DATA_DIR
from medipass.core.catalog import (
    CATALOG_JSON_PATH,
    HIRA_SQLITE_PATH,
    get_benchmark_stats,
    load_curated_catalog,
)
from medipass.core.models import (
    HospitalEnrichmentSummary,
    HospitalVerifiedEntry,
    NonPaymentBenchmark,
)
from medipass.core.pipeline import is_restricted_hospital
from medipass.core.public_enrichment import KoihaIndex, Silson24Index
from medipass.core.silson_engine import load_checklist_templates, load_silson_rules

# Be My Agent Knowledge 플랫폼 실제 제한 (라이브 UI 실측: 단일 Knowledge당 최대 20파일 / 500MB / 4,000만 자)
MAX_KNOWLEDGE_FILES = 20
MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_FILE_CHARS = 20_000_000
MAX_TOTAL_CHARS = 40_000_000

SIDO_DISPLAY_FIELDS: tuple[tuple[str, str], ...] = (
    ("Sl", "서울"),
    ("Kyg", "경기"),
    ("Ich", "인천"),
    ("Ps", "부산"),
    ("Tg", "대구"),
    ("Dj", "대전"),
    ("Usn", "울산"),
    ("Sj", "세종"),
    ("Kaw", "강원"),
    ("Ccb", "충북"),
    ("Ccn", "충남"),
    ("Clb", "전북"),
    ("Cln", "전남·광주"),
    ("Ksb", "경북"),
    ("Ksn", "경남"),
    ("Chj", "제주"),
)

_RRN_RE = re.compile(r"\b\d{6}-[1-4]\d{6}\b")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@(?:naver|gmail|daum|kakao|hanmail)\.[A-Za-z]{2,}", re.I)
_LOCAL_PATH_RE = re.compile(r"(?:[A-Za-z]:\\Users\\|/Users/[A-Za-z0-9_.-]+/)")
_SECRET_TOKEN_RE = re.compile(r"(?:serviceKey=|AIza[0-9A-Za-z\-_]{20,}|sk-[A-Za-z0-9]{16,})")


class Kb2HospitalRecord(BaseModel):
    """KB-2 병원별 통합 비교 행(심평원 4-API + 추가 3대 공공 API 병합 결과)."""

    entry: HospitalVerifiedEntry
    enrichment: HospitalEnrichmentSummary = Field(default_factory=HospitalEnrichmentSummary)
    collected_date: str


class Kb2ComboBundle(BaseModel):
    """특정 시군구(기준역) × 비급여 항목의 병원별 비교 번들."""

    combo_slug: str
    region_label: str
    region_aliases: list[str] = Field(default_factory=list)
    anchor_label: str = ""
    sido_nm: str
    sggu_nm: str
    benchmark: NonPaymentBenchmark
    collected_date: str
    silson24_synced: bool = False
    koiha_synced: bool = False
    hospitals: list[Kb2HospitalRecord] = Field(default_factory=list)


class KnowledgeValidationReport(BaseModel):
    """Knowledge 데이터팩 정확성·보안·한도 자동 검증 결과."""

    passed: bool
    file_count: int
    total_chars: int
    total_bytes: int
    kb1_code_count: int
    kb2_file_count: int
    kb2_hospital_count: int
    kb3_file_count: int
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def _fmt_krw(val: int | None) -> str:
    if val is None or val <= 0:
        return "-"
    return f"{val:,}원"


def _fmt_price_range(min_p: int, max_p: int) -> str:
    if max_p > min_p:
        return f"{min_p:,}원~{max_p:,}원"
    return f"{min_p:,}원"


def _classify_kb1_category(mdiv_nm: str, npay_kor_nm: str) -> tuple[str, str]:
    text = f"{mdiv_nm} {npay_kor_nm}".upper()
    if (
        "MRI" in text
        or "자기공명" in text
        or "CT" in text
        or "초음파" in text
        or "영상" in text
        or any(
            k in text
            for k in (
                "도수",
                "충격파",
                "증식",
                "이학요법",
                "재활",
                "근골",
                "척추",
                "관절",
                "내시경",
                "진정",
                "검사료",
                "기능검사",
                "생검",
                "유전자",
                "병리",
            )
        )
    ):
        return (
            "KB1_01_영상_근골격_내시경_검사_기준가.md",
            "MRI·초음파·도수·충격파·증식치료·내시경·검사 비급여 기준가",
        )
    return (
        "KB1_02_예방접종_치과_안과_입원기타_기준가.md",
        "예방접종·백신·주사·치과·안과·상급병실·수술·제증명 및 기타 비급여 기준가",
    )


def _extract_sido_avgs(raw_json: str | None) -> str:
    if not raw_json:
        return ""
    try:
        raw = json.loads(raw_json)
    except json.JSONDecodeError:
        return ""
    parts: list[str] = []
    for suffix, label in SIDO_DISPLAY_FIELDS:
        val_raw = raw.get(f"prcAvg{suffix}") or raw.get(f"middAvg{suffix}")
        try:
            val = int(float(str(val_raw or 0)))
        except (TypeError, ValueError):
            val = 0
        if val > 0:
            parts.append(f"{label} {val:,}원")
    return ", ".join(parts)


def generate_kb1_catalog_files(
    out_dir: Path,
    *,
    sqlite_path: Path | None = None,
    curated_path: Path | None = None,
) -> dict[str, Any]:
    """`hira_catalog.sqlite`의 전국 943개 공식 비급여 코드와 시도·종별 통계를 KB-1 Markdown으로 생성한다."""
    out_dir.mkdir(parents=True, exist_ok=True)
    db_file = sqlite_path or HIRA_SQLITE_PATH
    if not db_file.exists():
        raise FileNotFoundError(f"심평원 카탈로그 SQLite 파일이 없습니다: {db_file}")

    curated_items = (
        json.loads(curated_path.read_text(encoding="utf-8")).get("items", [])
        if curated_path is not None
        else load_curated_catalog()
    )
    synonym_by_code: dict[str, list[str]] = {}
    canonical_by_code: dict[str, str] = {}
    for item in curated_items:
        cd = str(item.get("npay_cd") or "").strip()
        if cd:
            canonical_by_code[cd] = str(item.get("canonical_name") or "").strip()
            synonym_by_code[cd] = list(item.get("synonyms") or [])

    with sqlite3.connect(db_file) as conn:
        meta_rows = dict(conn.execute("SELECT key, value FROM sync_meta").fetchall())
        rows = conn.execute(
            """
            SELECT
                c.npay_cd, c.npay_kor_nm, c.mdiv_nm,
                s.std_date, s.prc_min_all, s.prc_max_all, s.prc_avg_all, s.midd_avg_all, s.raw_json,
                cl.prc_avg_usgh, cl.prc_avg_gnhp, cl.prc_avg_hosp
            FROM nonpayment_codes c
            LEFT JOIN nonpayment_sido_stats s ON c.npay_cd = s.npay_cd
            LEFT JOIN nonpayment_clcd_stats cl ON c.npay_cd = cl.npay_cd
            ORDER BY c.npay_cd ASC
            """
        ).fetchall()

    synced_date = str(meta_rows.get("synced_at_utc") or "")[:10] or date.today().isoformat()
    by_file: dict[str, tuple[str, list[str]]] = {}
    curated_blocks: list[str] = []

    for row in rows:
        (
            npay_cd,
            npay_kor_nm,
            mdiv_nm,
            std_date,
            p_min,
            p_max,
            p_avg,
            p_mid,
            raw_json,
            usgh,
            gnhp,
            hosp,
        ) = row
        cd = str(npay_cd).strip()
        kor_nm = str(npay_kor_nm or "").strip()
        mdiv = str(mdiv_nm or "").strip()
        syns = synonym_by_code.get(cd, [])
        canon = canonical_by_code.get(cd, "")
        std_fmt = (
            f"{std_date[:4]}-{std_date[4:6]}-{std_date[6:8]}"
            if std_date and len(str(std_date)) >= 8
            else synced_date
        )

        title_parts = [f"[{cd}] {canon} ({kor_nm})" if canon and canon != kor_nm else f"[{cd}] {kor_nm}"]
        if syns:
            title_parts.append(f"동의어: {', '.join(syns)}")
        sido_str = _extract_sido_avgs(raw_json)

        if p_avg and int(p_avg) > 0:
            price_line = (
                f"전국 최저 {_fmt_krw(int(p_min or 0))} · 중간 {_fmt_krw(int(p_mid or 0))} · "
                f"평균 {_fmt_krw(int(p_avg))} · 최고 {_fmt_krw(int(p_max or 0))}"
            )
        else:
            price_line = "전국 통계 미집계(개별 의료기관 직접 확인 필요)"

        cl_parts = []
        if usgh and int(usgh) > 0:
            cl_parts.append(f"상급종합 {int(usgh):,}원")
        if gnhp and int(gnhp) > 0:
            cl_parts.append(f"종합병원 {int(gnhp):,}원")
        if hosp and int(hosp) > 0:
            cl_parts.append(f"병원 {int(hosp):,}원")

        block_lines = [f"- **{' | '.join(title_parts)}**", f"  - 기준가({std_fmt}): {price_line}"]
        if cl_parts:
            block_lines.append(f"  - 종별 평균: {', '.join(cl_parts)}")
        if sido_str:
            block_lines.append(f"  - 시도별 평균: {sido_str}")
        block = "\n".join(block_lines)

        fname, ftitle = _classify_kb1_category(mdiv, kor_nm)
        if fname not in by_file:
            by_file[fname] = (ftitle, [])
        by_file[fname][1].append(block)

        if cd in canonical_by_code:
            curated_blocks.append(block)

    written_files: list[str] = []

    # KB1_00: 고빈도 25대 비급여 집중 요약 파일 (RAG 최우선 적중용)
    kb00_name = "KB1_00_고빈도25대_시도별기준가.md"
    kb00_header = "\n".join(
        [
            "# 전국 고빈도 25대 비급여 진료 항목 공식 코드·시도별·종별 기준가 통계",
            "",
            f"- 기준일/수집일: {synced_date}",
            "- 출처: 건강보험심사평가원 비급여진료비정보조회서비스 (공공데이터포털 https://www.data.go.kr/data/15001700/openapi.do, 공공누리 제1유형)",
            "- 활용 안내: 병원별 상세 비교 DB(KB-2)에 없는 지역이나 항목이라도 이 기준가로 전국·시도·종별 적정 시세와 견적 적정성을 안내할 수 있습니다.",
            "",
        ]
    )
    (out_dir / kb00_name).write_text(kb00_header + "\n".join(curated_blocks) + "\n", encoding="utf-8")
    written_files.append(kb00_name)

    for fname, (ftitle, blocks) in sorted(by_file.items()):
        header = "\n".join(
            [
                f"# {ftitle}",
                "",
                f"- 수록 코드 수: {len(blocks)}건",
                f"- 기준일/수집일: {synced_date}",
                "- 출처: 건강보험심사평가원 비급여진료비정보조회서비스 (공공데이터포털 https://www.data.go.kr/data/15001700/openapi.do, 공공누리 제1유형)",
                "",
            ]
        )
        (out_dir / fname).write_text(header + "\n".join(blocks) + "\n", encoding="utf-8")
        written_files.append(fname)

    return {
        "files": written_files,
        "total_codes": len(rows),
        "curated_codes": len(curated_blocks),
        "synced_date": synced_date,
    }


def _percentile(sorted_vals: list[int], pct: float) -> int:
    if not sorted_vals:
        return 0
    idx = round((len(sorted_vals) - 1) * pct)
    return sorted_vals[max(0, min(len(sorted_vals) - 1, idx))]


def _format_hospital_block(rank_label: str, rec: Kb2HospitalRecord, anchor_label: str) -> str:
    e = rec.entry
    en = rec.enrichment
    price_text = _fmt_price_range(e.min_prc_krw, e.max_prc_krw)
    if e.saving_vs_reference_krw > 0:
        saving_text = f"시도평균 대비 {e.saving_vs_reference_krw:,}원 저렴 (-{abs(e.saving_vs_reference_pct):.1f}%)"
    elif e.saving_vs_reference_krw < 0:
        saving_text = f"시도평균 대비 {abs(e.saving_vs_reference_krw):,}원 높음 (+{abs(e.saving_vs_reference_pct):.1f}%)"
    else:
        saving_text = "시도평균 수준 (0.0%)"

    # 전문의 · 장비 · 심평원 1등급
    spec_text = (
        f"연관과 전문의 {e.target_dept_specialists}명 (전체 {e.total_specialists}명)"
        if e.target_dept_specialists > 0
        else (f"전체 전문의 {e.total_specialists}명" if e.total_specialists > 0 else "전문의 미확인")
    )
    equip_text = (
        "필수장비 보유"
        if e.has_required_equipment is True
        else ("필수장비 미확인" if e.has_required_equipment is False else "장비 해당없음")
    )
    grade1_only = [ev for ev in e.top_evaluations if "1등급" in ev]
    eval_text = (
        f"심평원 1등급 {e.grade1_count}개 ({', '.join(grade1_only[:3])})"
        if e.grade1_count > 0 and grade1_only
        else (f"심평원 1등급 {e.grade1_count}개" if e.grade1_count > 0 else "적정성 평가 미대상/미공개")
    )

    # 추가 3대 공공 API 항목
    if en.is_silson24_enabled is True:
        s24_text = "참여 (종이서류 없이 실손24 앱 전산청구 가능)"
    elif en.is_silson24_enabled is False:
        s24_text = "미참여 (원무과에서 진료비 영수증·세부내역서 직접 발급 필요)"
    else:
        s24_text = "미수집 (실손24 API 활용신청 반영 대기 — 방문 전 실손24 앱 확인 권장)"

    spcl_parts: list[str] = []
    if en.specialty_hospital_fields:
        spcl_parts.append(f"보건복지부 지정 전문병원({', '.join(en.specialty_hospital_fields[:3])})")
    if en.special_treatments:
        spcl_parts.append(f"특수진료({', '.join(en.special_treatments[:4])})")
    if en.nursing_grades:
        spcl_parts.append(f"간호등급({', '.join(en.nursing_grades[:2])})")
    ext_text = " · ".join(spcl_parts) if spcl_parts else "일반 진료기관(전문병원·특수지정 미등록/미조회)"

    if en.koiha_accredited is True:
        koiha_text = (
            f"국가 급성기 인증 ({en.koiha_cycle} {en.koiha_grade}, 유효기간 {en.koiha_valid_period})".strip()
        )
    elif en.koiha_accredited is False:
        koiha_text = "급성기 인증 미보유/비대상"
    else:
        koiha_text = "미수집 (인증원 API 활용신청 반영 대기)"

    # 진료시간 · 교통 · 거리 · 주차
    hours_parts: list[str] = []
    if e.weekday_hours:
        hours_parts.append(f"평일 {e.weekday_hours}")
    if e.is_saturday_open:
        hours_parts.append(f"토요일 {e.saturday_hours}" if e.saturday_hours else "토요일 진료")
    if e.is_night_open and e.night_hours_note:
        hours_parts.append(e.night_hours_note)
    hours_text = " / ".join(hours_parts) if hours_parts else "진료시간 미등록(병원 확인)"

    access_parts: list[str] = []
    if e.distance_m is not None and anchor_label:
        dist_km = f"{e.distance_m / 1000:.1f}km" if e.distance_m >= 1000 else f"{e.distance_m}m"
        access_parts.append(f"{anchor_label} 직선 {dist_km}")
    if e.transit_summary:
        access_parts.append(e.transit_summary)
    if e.parking_qty is not None and e.parking_qty > 0:
        park_str = f"주차 {e.parking_qty}대"
        if e.parking_fee_note:
            park_str += f"({e.parking_fee_note})"
        access_parts.append(park_str)
    access_text = " | ".join(access_parts) if access_parts else "교통·주차 정보 미등록"

    lines = [
        f"#### {rank_label}. {e.yadm_nm} ({e.cl_cd_nm})",
        f"- **공시 진료비:** {price_text} | {saving_text} | 종합 가치점수 {e.value_score}점",
        f"- **의료 품질(심평원):** {spec_text} | {equip_text} | {eval_text}",
        f"- **전문병원·특수진료·간호등급(심평원 v2.8):** {ext_text}",
        f"- **실손24 전산청구(보험개발원):** {s24_text}",
        f"- **국가 의료기관 인증(인증원):** {koiha_text}",
        f"- **진료시간:** {hours_text}",
        f"- **접근성·주차:** {access_text}",
        f"- **주소·전화:** {e.addr or e.sggu_nm} | 전화 {e.telno or '병원 확인'} | 수집일 {rec.collected_date}",
    ]
    return "\n".join(lines)


def render_kb2_combo_markdown(bundle: Kb2ComboBundle) -> str:
    """단일 지역·항목 번들을 일반 추천/특수기관 분리 + 견적 분포 기준이 포함된 Markdown으로 렌더링한다."""
    civilian = [h for h in bundle.hospitals if not is_restricted_hospital(h.entry.yadm_nm)]
    restricted = [h for h in bundle.hospitals if is_restricted_hospital(h.entry.yadm_nm)]

    civilian.sort(
        key=lambda h: (
            -h.entry.value_score,
            h.entry.min_prc_krw,
            h.entry.distance_m if h.entry.distance_m is not None else 999_999,
            h.entry.yadm_nm,
        )
    )
    restricted.sort(key=lambda h: (h.entry.min_prc_krw, h.entry.yadm_nm))

    all_prices = sorted(h.entry.min_prc_krw for h in bundle.hospitals if h.entry.min_prc_krw > 0)
    civ_prices = sorted(h.entry.min_prc_krw for h in civilian if h.entry.min_prc_krw > 0)
    min_all = all_prices[0] if all_prices else 0
    max_all = max((h.entry.max_prc_krw for h in bundle.hospitals), default=0)
    spread = (all_prices[-1] - all_prices[0]) if len(all_prices) >= 2 else 0

    ref_avg = bundle.benchmark.sido_avg_krw or bundle.benchmark.national_avg_krw or 0
    ref_mid = bundle.benchmark.sido_median_krw or bundle.benchmark.national_median_krw or 0
    aliases_str = ", ".join(bundle.region_aliases) if bundle.region_aliases else bundle.region_label

    lines: list[str] = [
        f"# [{bundle.region_label}] {bundle.benchmark.canonical_name} ({bundle.benchmark.npay_cd}) 병원별 비교 DB",
        "",
        "## 지역·항목 요약 및 견적 적정가 기준",
        f"- **적용 지역·별칭:** {bundle.region_label} ({aliases_str}) | 시·도: {bundle.sido_nm} / 시군구: {bundle.sggu_nm}",
        f"- **비급여 항목:** {bundle.benchmark.canonical_name} | 공식명: {bundle.benchmark.official_name} | 공식코드: `{bundle.benchmark.npay_cd}`",
        f"- **수록 병원 수:** 총 {len(bundle.hospitals)}곳 (일반 이용 가능 {len(civilian)}곳 / 특수대상 기관 {len(restricted)}곳)",
        f"- **지역 공시 가격 범위:** 최저 {_fmt_krw(min_all)} ~ 최고 {_fmt_krw(max_all)} (최저가 기준 병원 간 격차 {spread:,}원)",
        f"- **공식 기준가 통계:** 시도 평균 {_fmt_krw(ref_avg)} · 시도 중간가 {_fmt_krw(ref_mid)} · 전국 평균 {_fmt_krw(bundle.benchmark.national_avg_krw)}",
    ]
    if civ_prices:
        lines.append(
            f"- **일반 병원 최저가 분포(견적 감사 기준):** 최저 {civ_prices[0]:,}원 / 25% {_percentile(civ_prices, 0.25):,}원 / "
            f"중앙값 {_percentile(civ_prices, 0.50):,}원 / 75% {_percentile(civ_prices, 0.75):,}원 / 최고 {civ_prices[-1]:,}원"
        )
    if ref_avg > 0:
        lines.append(
            f"- **견적 적정성 5등급 경계(시도 평균 {ref_avg:,}원 기준):** "
            f"매우 합리적(≤{round(ref_avg * 0.85):,}원) | 적정 시세({round(ref_avg * 0.85) + 1:,}~{round(ref_avg * 1.05):,}원) | "
            f"다소 높음({round(ref_avg * 1.05) + 1:,}~{round(ref_avg * 1.20):,}원) | "
            f"고가 주의({round(ref_avg * 1.20) + 1:,}~{round(ref_avg * 1.40):,}원) | 고액 경고(>{round(ref_avg * 1.40):,}원)"
        )

    lines.extend(
        [
            f"- **자료 수집일:** {bundle.collected_date}",
            "- **공식 출처:** 건강보험심사평가원 비급여진료비(15001700)·의료기관상세 v2.8(15001699)·병원평가(15094093), "
            "보험개발원 실손24 참여 요양기관(15140821), 의료기관평가인증원 급성기 인증현황(15134308) — 공공데이터포털 공공누리 제1유형",
            "",
            "## 일반 이용 가능 추천 병원 (가치점수·가격·품질 종합 순위)",
            "※ 일반 환자가 예약·진료 가능한 민간·공공 일반 의료기관만 우선 정렬했습니다. 동가인 경우 전문의 수, 필수장비, 심평원 1등급, 전문병원·국가인증, 실손24, 진료시간·교통을 근거로 비교하세요.",
            "",
        ]
    )

    for idx, rec in enumerate(civilian, start=1):
        lines.append(_format_hospital_block(f"추천 {idx}순위", rec, bundle.anchor_label))
        lines.append("")

    if restricted:
        lines.extend(
            [
                "## 특수대상 기관 (일반 추천 제외 · 별도 참고)",
                "※ 아래 기관은 군병원·경찰병원·교정시설 부속 등 일반인 진료가 제한될 수 있어 일반 추천 순위에서 분리했습니다. 참고 안내 시 반드시 진료 대상·이용 가능 여부 확인 필요를 표시하세요.",
                "",
            ]
        )
        for idx, rec in enumerate(restricted, start=1):
            lines.append(_format_hospital_block(f"특수기관 참고 {idx}", rec, bundle.anchor_label))
            lines.append("")

    return "\n".join(lines).strip() + "\n"


def _deep_bundle_group_filename(slug: str) -> str:
    if slug.startswith(("bundang_", "suji_")):
        return "KB2_심층_01_경기성남분당_용인수지.md"
    if slug.startswith(("gangnam_", "songpa_")):
        return "KB2_심층_02_서울강남_송파.md"
    if slug.startswith(("mapo_", "yeongdeungpo_", "jongno_")):
        return "KB2_심층_03_서울마포_영등포_종로.md"
    if slug.startswith(("busan_", "daegu_", "daejeon_")):
        return "KB2_심층_04_부산해운대_광역시.md"
    return f"KB2_{slug}.md"


def generate_kb2_files(
    out_dir: Path,
    bundles: list[Kb2ComboBundle],
    *,
    consolidate: bool = False,
) -> dict[str, Any]:
    """KB-2 병원별 상세 비교 Markdown 파일들을 출력한다 (consolidate=True 시 권역별 4파일 통합)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    total_hospitals = 0
    non_empty = [b for b in bundles if b.hospitals]

    if not consolidate:
        for bundle in non_empty:
            fname = f"KB2_{bundle.combo_slug}.md"
            content = render_kb2_combo_markdown(bundle)
            (out_dir / fname).write_text(content, encoding="utf-8")
            written.append(fname)
            total_hospitals += len(bundle.hospitals)
        return {"files": written, "combo_count": len(non_empty), "total_hospitals": total_hospitals}

    grouped: dict[str, list[str]] = {}
    for bundle in non_empty:
        fname = _deep_bundle_group_filename(bundle.combo_slug)
        grouped.setdefault(fname, []).append(render_kb2_combo_markdown(bundle).strip())
        total_hospitals += len(bundle.hospitals)

    for fname, sections in sorted(grouped.items()):
        (out_dir / fname).write_text("\n\n---\n\n".join(sections) + "\n", encoding="utf-8")
        written.append(fname)

    return {"files": written, "combo_count": len(non_empty), "total_hospitals": total_hospitals}


def _shorten_address(full_addr: str) -> str:
    """전국 DB 병원 행에 표시할 간결한 도로명·동 위치 힌트(최대 34자)를 추출한다."""
    cleaned = re.sub(r"\s+", " ", (full_addr or "").strip())
    if not cleaned:
        return ""
    tokens = cleaned.split(" ")
    # 앞쪽 시·도 및 시·군·구(최대 2토큰)는 섹션 헤더에 이미 있으므로 생략
    start_idx = 0
    for idx in range(min(3, len(tokens))):
        t = tokens[idx]
        if t.endswith(("특별시", "광역시", "특별자치시", "특별자치도", "도", "시", "군", "구")):
            start_idx = idx + 1
        else:
            break
    short = " ".join(tokens[start_idx:]).strip() or cleaned
    # 끝부분 건물/병원명 중복 제거: 괄호 동명까지 유지
    paren_m = re.match(r"^([^(]{2,28}\([^)]{1,14}\))", short)
    if paren_m:
        short = paren_m.group(1).strip()
    elif len(short) > 34:
        short = short[:34].rstrip()
    return short


_NATIONWIDE_REGION_PACKS: dict[str, tuple[str, str]] = {
    "110000": ("KB2_전국_01_서울.md", "서울"),
    "310000": ("KB2_전국_02_경기.md", "경기"),
    "220000": ("KB2_전국_03_인천_강원.md", "인천·강원"),
    "320000": ("KB2_전국_03_인천_강원.md", "인천·강원"),
    "210000": ("KB2_전국_04_부산_울산.md", "부산·울산"),
    "260000": ("KB2_전국_04_부산_울산.md", "부산·울산"),
    "230000": ("KB2_전국_05_대구_경북.md", "대구·경북"),
    "370000": ("KB2_전국_05_대구_경북.md", "대구·경북"),
    "380000": ("KB2_전국_06_경남.md", "경남"),
    "250000": ("KB2_전국_07_대전_세종.md", "대전·세종"),
    "410000": ("KB2_전국_07_대전_세종.md", "대전·세종"),
    "330000": ("KB2_전국_08_충북_충남.md", "충북·충남"),
    "340000": ("KB2_전국_08_충북_충남.md", "충북·충남"),
    "350000": ("KB2_전국_09_전북.md", "전북"),
    "360000": ("KB2_전국_10_전남광주_제주.md", "전남·광주·제주"),
    "390000": ("KB2_전국_10_전남광주_제주.md", "전남·광주·제주"),
}


def generate_kb2_nationwide_files(
    out_dir: Path,
    snapshot_path: Path,
    *,
    silson24_index: Silson24Index | None = None,
    koiha_index: KoihaIndex | None = None,
    reference_date: date | None = None,
    max_per_district_item: int = 8,
    consolidate: bool = False,
) -> dict[str, Any]:
    """전국 17개 시도 × 10대 비급여 스냅샷을 RAG 청킹(1,000자 이내) 친화 Markdown으로 생성한다."""
    out_dir.mkdir(parents=True, exist_ok=True)
    if not snapshot_path.exists():
        return {"files": [], "sido_count": 0, "district_count": 0, "total_hospitals": 0}

    data = json.loads(snapshot_path.read_text(encoding="utf-8"))
    entries: dict[str, Any] = data.get("entries") or {}
    ref_today = reference_date or date.today()
    s24_ready = silson24_index is not None and len(silson24_index) > 0
    koiha_ready = koiha_index is not None and len(koiha_index) > 0

    # 시도별로 그룹화: (order_no, sido_cd, display_sido) -> sggu_nm -> [(item_cd, item_nm, cdate, hospitals)]
    by_sido: dict[tuple[str, str, str], dict[str, list[tuple[str, str, str, list[dict[str, Any]]]]]] = {}
    for entry in entries.values():
        if not entry.get("ok"):
            continue
        order_no = str(entry.get("order_no") or "99")
        sido_cd = str(entry.get("sido_cd") or "")
        sido_nm = str(entry.get("sido_nm") or "")
        canon_sido = "전남·광주" if sido_cd == "360000" else sido_nm
        item_cd = str(entry.get("item_cd") or "")
        item_nm = str(entry.get("item_nm") or item_cd)
        cdate = str(entry.get("collected_date") or data.get("collected_date") or ref_today.isoformat())
        hospitals = entry.get("hospitals") or []
        if not hospitals:
            continue

        by_sggu: dict[str, list[dict[str, Any]]] = {}
        for h in hospitals:
            sggu = str(h.get("sggu_nm") or canon_sido).strip() or canon_sido
            by_sggu.setdefault(sggu, []).append(h)

        sido_bucket = by_sido.setdefault((order_no, sido_cd, canon_sido), {})
        for sggu, h_list in by_sggu.items():
            sido_bucket.setdefault(sggu, []).append((item_cd, item_nm, cdate, h_list))

    written: list[str] = []
    all_districts: set[tuple[str, str]] = set()
    total_hospitals = 0
    silson24_matched = 0
    koiha_matched = 0
    sido_rendered = 0
    grouped_files: dict[str, list[str]] = {}

    for (order_no, sido_cd, sido_nm), sggu_map in sorted(by_sido.items()):
        display_sido = "전남·광주" if sido_cd == "360000" else sido_nm
        file_sido = "전남광주" if sido_cd == "360000" else sido_nm
        fname = (
            _NATIONWIDE_REGION_PACKS.get(sido_cd, (f"KB2_전국_{order_no}_{file_sido}.md", display_sido))[0]
            if consolidate
            else f"KB2_전국_{order_no}_{file_sido}.md"
        )
        cdate_default = str(data.get("collected_date") or ref_today.isoformat())
        sggu_names = sorted(sggu_map.keys())
        lines: list[str] = [
            f"# [{display_sido} 전국 전 시·군·구] 10대 비급여 병원별 공시가격 · 실손24 · 국가인증 DB",
            "",
            f"- **수록 시·군·구 ({len(sggu_names)}개):** {', '.join(sggu_names)}",
            f"- **자료 수집일:** {cdate_default}",
            "- **공식 출처:** 건강보험심사평가원 비급여진료비(15001700), 보험개발원 실손24 참여 요양기관(15140821), 의료기관평가인증원 급성기 인증현황(15134308) — 공공데이터포털 공공누리 제1유형",
            "- **안내:** 시군구별 일반 이용 가능 병원을 최저 공시가 오름차순으로 정렬했으며, 군병원·경찰병원 등 특수대상 기관은 일반 순위에서 분리했습니다. 전문의 수·진료시간 등 상세 정보는 10개 핵심 생활권 심층 DB에 미수록 시 병원 직접 확인이 필요합니다.",
            "",
        ]

        for sggu in sggu_names:
            all_districts.add((display_sido, sggu))
            item_groups = sorted(sggu_map[sggu], key=lambda x: x[0])
            for item_cd, item_nm, cdate, h_list in item_groups:
                stats = get_benchmark_stats(item_cd, sido_cd=sido_cd)
                ref_avg = int(stats.get("sido_avg_krw") or stats.get("national_avg_krw") or 0)
                ref_label = "시도평균" if stats.get("sido_avg_krw") else "전국평균"

                civ = [h for h in h_list if not is_restricted_hospital(str(h.get("yadm_nm") or ""))]
                rest = [h for h in h_list if is_restricted_hospital(str(h.get("yadm_nm") or ""))]
                civ.sort(
                    key=lambda h: (
                        1 if "요양" in str(h.get("cl_cd_nm") or "") else 0,
                        int(h["min_prc_krw"]),
                        int(h["max_prc_krw"]),
                        str(h["yadm_nm"]),
                    )
                )
                rest.sort(key=lambda h: (int(h["min_prc_krw"]), str(h["yadm_nm"])))

                selected_civ = civ[:max_per_district_item]
                selected_rest = rest[:2]
                all_min = [int(h["min_prc_krw"]) for h in h_list if int(h["min_prc_krw"]) > 0]
                lo_p = min(all_min) if all_min else 0
                hi_p = max((int(h["max_prc_krw"]) for h in h_list), default=0)

                lines.append(f"## [{display_sido} {sggu}] {item_nm} ({item_cd})")
                avg_txt = f"{ref_label} {ref_avg:,}원" if ref_avg > 0 else "평균 통계 미집계"
                lines.append(
                    f"- 요약: 일반 {len(civ)}곳(상위 {len(selected_civ)}곳 표시)"
                    + (f" · 특수기관 {len(rest)}곳 분리" if rest else "")
                    + f" | 공시범위 {_fmt_price_range(lo_p, hi_p)} | {avg_txt} | 수집일 {cdate}"
                )

                for idx, h in enumerate(selected_civ, start=1):
                    yk = str(h.get("ykiho") or "")
                    nm = str(h.get("yadm_nm") or "")
                    cl = str(h.get("cl_cd_nm") or "")
                    min_p = int(h["min_prc_krw"])
                    max_p = int(h["max_prc_krw"])
                    addr_hint = f"{display_sido.replace('·', '')} {sggu}"

                    if ref_avg > 0:
                        diff_pct = ((min_p - ref_avg) / ref_avg) * 100.0
                        if diff_pct < 0:
                            cmp_txt = f"{ref_label} 대비 -{abs(diff_pct):.1f}%"
                        elif diff_pct > 0:
                            cmp_txt = f"{ref_label} 대비 +{diff_pct:.1f}%"
                        else:
                            cmp_txt = f"{ref_label} 수준"
                    else:
                        cmp_txt = ""

                    badges: list[str] = []
                    loc_hint = ""
                    if s24_ready and silson24_index is not None:
                        s24_rec, _ = silson24_index.lookup(ykiho=yk, yadm_nm=nm, address=addr_hint)
                        if s24_rec is not None:
                            loc_hint = _shorten_address(s24_rec.address)
                        if s24_rec is not None and s24_rec.is_open:
                            badges.append("실손24 참여")
                            silson24_matched += 1
                        else:
                            badges.append("실손24 미참여")
                    if koiha_ready and koiha_index is not None:
                        acc = koiha_index.lookup(yadm_nm=nm, address=addr_hint, reference_date=ref_today)
                        if acc is not None:
                            if not loc_hint:
                                loc_hint = _shorten_address(acc.instt_adres)
                            badges.append(f"국가급성기인증({acc.crtfc_bgnde}~{acc.crtfc_endde})")
                            koiha_matched += 1

                    parts = [_fmt_price_range(min_p, max_p)]
                    if cmp_txt:
                        parts.append(cmp_txt)
                    parts.extend(badges)
                    if loc_hint:
                        parts.append(f"위치 {loc_hint}")
                    lines.append(f"- **{idx}위. {nm}** ({cl}) | {' | '.join(parts)}")
                    total_hospitals += 1

                for h in selected_rest:
                    nm = str(h.get("yadm_nm") or "")
                    cl = str(h.get("cl_cd_nm") or "")
                    min_p = int(h["min_prc_krw"])
                    max_p = int(h["max_prc_krw"])
                    lines.append(
                        f"- [특수기관] {nm} ({cl}) | {_fmt_price_range(min_p, max_p)} | 진료대상·이용가능여부 별도 확인 필요"
                    )
                    total_hospitals += 1

                lines.append("")

        sido_rendered += 1
        grouped_files.setdefault(fname, []).append("\n".join(lines).strip())

    for fname, chunks in sorted(grouped_files.items()):
        (out_dir / fname).write_text("\n\n---\n\n".join(chunks) + "\n", encoding="utf-8")
        written.append(fname)

    return {
        "files": written,
        "file_count": len(written),
        "sido_count": sido_rendered,
        "district_count": len(all_districts),
        "total_hospitals": total_hospitals,
        "silson24_matched": silson24_matched,
        "koiha_matched": koiha_matched,
    }


def generate_kb3_policy_files(out_dir: Path, *, generated_date: str | None = None) -> dict[str, Any]:
    """실손 1~4세대 규칙·다회차/묶음 분할청구·견적 감사·실손24 서류·전화 대본 KB-3 파일 3종을 생성한다."""
    out_dir.mkdir(parents=True, exist_ok=True)
    rules = load_silson_rules()
    checklists = load_checklist_templates()
    today_str = generated_date or date.today().isoformat()

    # KB3_01: 1~4세대 실손 차등제 & 다회차/묶음 분할청구
    gen_rows: list[str] = []
    for g_key in ("1", "2", "3", "4"):
        g = rules["generations"][g_key]
        out_pct = int(float(g["outpatient_copay_rate"]) * 100)
        in_pct = int(float(g["inpatient_copay_rate"]) * 100)
        min_ded = int(g["outpatient_min_deductible_krw"])
        surcharge = "적용 (1~5등급 비급여 차등제)" if g["has_nonpayment_surcharge"] else "미적용 (비급여 할증 없음)"
        gen_rows.append(
            f"| {g_key}세대 ({g['label']}) | {out_pct}% (최소 {min_ded:,}원) | {in_pct}% | {surcharge} | {g['notes']} |"
        )

    tier_rows: list[str] = []
    for t in rules["gen4_nonpayment_tiers"]:
        lo = int(t["min_payout_krw"])
        hi = t["max_payout_krw"]
        hi_txt = f"{int(hi):,}원 이하" if hi is not None else "상한 없음"
        range_txt = "0원 (무청구)" if lo == 0 and hi == 0 else f"{lo:,}원 이상 ~ {hi_txt}"
        pct = int(round(float(t["rate_delta"]) * 100))
        pct_txt = f"{pct:+d}%" if pct != 0 else "0% (유지)"
        tier_rows.append(f"| {t['tier']}등급 | {range_txt} | {pct_txt} | {t['description']} |")

    kb3_01 = "\n".join(
        [
            "# 1~4세대 실손의료보험 자기부담금 · 4세대 비급여 할증 차등제 · 분할청구 최적화 기준",
            "",
            f"- 기준일/수집일: {today_str}",
            f"- 적용 기준: {rules['effective_reference']}",
            "- 출처: 금융위원회 4세대 실손의료보험 비급여 보험료 차등제 안내 (https://www.fsc.go.kr/po010101/82406)",
            "",
            "## 1. 1~4세대별 가입 시기 · 비급여 자기부담금 및 할증 적용 여부",
            "- **가입 시기별 세대 구분 참고:** 1세대(구 실손: ~2009년 9월) | 2세대(표준화 실손: 2009년 10월~2017년 3월) | 3세대(착한 실손: 2017년 4월~2021년 6월) | 4세대(비급여 차등제 실손: 2021년 7월~현재)",
            "| 세대 | 통원 자기부담금 | 입원 자기부담금 | 비급여 할증 차등제 | 비고 |",
            "| :--- | :--- | :---: | :--- | :--- |",
            *gen_rows,
            "",
            "## 2. 4세대 실손 비급여 1~5등급 할인·할증 경계표 (정확한 원 단위 기준)",
            "| 등급 | 직전 1년 비급여 보험금 수령 누적액 | 차기 연도 비급여 특약료 변동률 | 설명 |",
            "| :---: | :--- | :---: | :--- |",
            *tier_rows,
            "",
            "### 핵심 경계값 검증 규칙",
            "- `999,999원`은 **2등급(0%)**, `1,000,000원` 도달 즉시 **3등급(+100%)** 적용.",
            "- `1,499,999원`은 **3등급(+100%)**, `1,500,000원` 도달 즉시 **4등급(+200%)** 적용.",
            "- `2,999,999원`은 **4등급(+200%)**, `3,000,000원` 도달 즉시 **5등급(+300%)** 적용.",
            "- **1등급(-5% 할인) 상실 함정:** 직전 1년 수령액 `0원`(1등급, -5%) 가입자가 소액 비급여를 청구해 `1원 이상` 수령하면 2등급(0%)으로 이동해 연간 할인액(`월 비급여 특약료 × 12 × 0.05`)을 상실한다. 예: 월 특약료 25,000원, 누적 0원 상태에서 40,000원 통원 진료 시 실수령 `10,000원` < 할인 상실 `15,000원` → 순손익 `-5,000원`(자비 부담 유리).",
            "- **추가 연간 특약료 공식:** `월 비급여 특약 보험료 × 12 × (청구 후 등급 변동률 - 청구 전 등급 변동률)` (1등급은 `-0.05`).",
            "- **순손익 공식:** `예상 실수령액 - 추가 연간 특약료`.",
            "",
            "## 3. 4세대 할증 제외 특례 (EXEMPT_CLAIM)",
            *[f"- {cond}" for cond in rules["gen4_exempt_conditions"]],
            "- 위 할증 제외 특례 대상자(가정 명시 시)는 누적 수령액과 무관하게 **차기 연도 추가 특약료 = 0원**, **순손익 = +예상 실수령액**으로 판정한다.",
            "",
            "## 4. 다회차 분할청구 및 복합 묶음 패키지 최적화 규칙",
            "- 도수치료 5~10회·체외충격파·MRI+도수 묶음 진료가 3등급(`1,000,000원`) 이상에 진입할 때, **전액 청구와 부분 선별 청구의 순손익을 반드시 비교**한다.",
            "- **2등급 상한 여유한도:** `여유한도 = max(0, 999,999 - 직전 1년 누적 수령액)`.",
            "- **동일 항목 N회 시술 최적 청구 횟수:** `최대 무할증 횟수 k = min(N, floor(여유한도 / 1회 예상 실수령액))`를 구해 `0회(전액 자비)`, `k회(무할증 최대)`, `N회(전액 청구)` 3가지 후보의 순손익을 계산기로 비교해 최대 순이익 전략을 제시한다.",
            "- **복합 묶음(2개 이상 항목):** `여유한도` 이내에서 수령액 합계를 최대화하는 항목 조합(고액 항목 우선 채움 후 소액 항목 보완)과 전액 청구·전액 자비의 순손익을 비교해 항목별 `[청구 횟수 / 자비 횟수]` 표와 전액 청구 대비 절약액을 제시한다.",
            "",
            "## 5. 4세대 실손 3대 비급여 특약 연간 보장 한도 참고 (금융위 표준약관)",
            "- **도수치료 · 체외충격파 · 증식치료:** 연간 **50회 / 350만 원** 한도 (10회마다 병적 완화·치료 효과 소견 확인 필요)",
            "- **비급여 주사료(영양제·비타민 등 치료 목적):** 연간 **50회 / 250만 원** 한도",
            "- **비급여 자기공명영상진단(MRI/MRA):** 연간 **300만 원** 한도",
            "- **실손 비보장 대표 항목:** 예방접종(대상포진 싱그릭스·가다실9·독감), 단순 건강검진, 미용·성형 목적 시술은 실손보험 보장 대상이 아닙니다.",
            "- **면책 고지:** " + rules["disclaimer"],
            "",
        ]
    )

    # KB3_02: 견적 적정가 판정 기준 & 15초 전화 확인 대본
    kb3_02 = "\n".join(
        [
            "# 병원 비급여 견적서 적정가 역검증 5등급 기준 및 15초 병원 전화 확인 대본",
            "",
            f"- 기준일/수집일: {today_str}",
            "- 출처: 건강보험심사평가원 비급여진료비 공시 통계 기준 (https://www.data.go.kr/data/15001700/openapi.do, 공공누리 제1유형)",
            "",
            "## 1. 견적 적정가 역검증 5등급 분류 기준 (지역 시도 평균 대비 초과율)",
            "| 초과율 (`(견적가 - 기준가) / 기준가 × 100`) | 적정성 등급 | 안내 기준 |",
            "| :---: | :--- | :--- |",
            "| `-15.0% 이하` | **매우 합리적 (지역 저가 구간)** | 동일 지역 시세 대비 매우 경쟁력 있는 가격. 필수 옵션 포함 여부만 확인 권장 |",
            "| `-14.9% ~ +5.0%` | **적정 시세 구간** | 지역 평균과 유사한 합리적 시세. 전문의·장비·실손24·진료시간 등 품질 비교 권장 |",
            "| `+5.1% ~ +20.0%` | **평균보다 다소 높음 (옵션 확인 권장)** | 조영제·3.0T 장비·치료시간 연장 등 추가 옵션 포함 여부를 반드시 확인 |",
            "| `+20.1% ~ +40.0%` | **고가 주의 (지역 평균 +20% 초과)** | 동일 지역 검증 대안 병원 3곳과 조건 비교 및 세부내역서 확인 적극 권장 |",
            "| `+40.0% 초과` | **고액 경고 (지역 평균 +40% 초과)** | 평균 대비 크게 높은 수준. 특수 옵션 유무 확인 및 인근 합리적 대안 병원 비교 필수 |",
            "",
            "## 2. MRI 주요 촬영 부위별 공식 코드 안내 (부위 미지정 질문 대응)",
            "| 촬영 부위 | 공식 코드 | 대표 명칭 | 비고 |",
            "| :--- | :---: | :--- | :--- |",
            "| **허리 (요추·요천추)** | `HE1110000` | 척추-요천추 일반 | 가장 문의가 많은 디스크·요통 MRI (조영제 `HE2110000`) |",
            "| **목 (경추)** | `HE1090000` | 척추-경추 일반 | 목디스크·거북목 MRI (조영제 `HE2090000`) |",
            "| **무릎 (슬관절)** | `HE1200000` | 근골격계-슬관절 일반 | 반월상연골·십자인대 MRI (조영제 `HE2200000`) |",
            "| **어깨 (견관절)** | `HE1150000` | 근골격계-견관절 일반 | 회전근개·오십견 MRI (조영제 `HE2150000`) |",
            "| **뇌 (머리)** | `HE1010001` | 뇌-일반 | 두통·어지럼증 뇌 MRI (조영제 `HE2010001`) |",
            "",
            "## 3. 항목별 15초 병원 전화 확인 대본 템플릿",
            "- **허리·무릎·목·뇌 MRI:** \"안녕하세요, 심평원 공시 기준 [항목명] [공시가]원 확인하고 연락드렸습니다. ① 조영제·판독료·CD/영상 복사비 포함 총액이 얼마인지, ② 1.5T/3.0T 중 어떤 장비인지, ③ 당일(또는 토요일) 촬영 가능한지 알 수 있을까요?\"",
            "- **도수치료:** \"안녕하세요, 심평원 공시 기준 도수치료 비용 확인하고 문의드립니다. ① 1회 치료 시간(예: 30분/50분)별 정확한 금액, ② 물리치료사/도수치료사 진행 방식, ③ 실손 청구용 진료비 세부내역서·의사 소견서 발급 가능 여부 확인 부탁드립니다.\"",
            "- **체외충격파 · 프롤로(증식치료):** \"안녕하세요, [항목명] 1회 비용과 타수(또는 부위 수)·초음파 유도 비용 포함 여부를 문의드립니다. 패키지 결제 시 회당 단가와 환불 규정도 알 수 있을까요?\"",
            "- **수면내시경:** \"안녕하세요, 수면 위·대장내시경 진정관리료 공시가 확인하고 연락드렸습니다. ① 국가건강검진과 병행 시 추가되는 수면진정료 총액, ② 용종 절제·조직검사 발생 시 추가 비용 기준을 알 수 있을까요?\"",
            "- **대상포진(싱그릭스) · HPV(가다실9) 예방접종:** \"안녕하세요, [백신명] 1회 접종 비용과 현재 재고 보유 여부, 총 접종 횟수(예: 2회/3회) 전체 비용과 예약 필요 여부를 확인 부탁드립니다.\"",
            "- **치과 임플란트 · 크라운:** \"안녕하세요, [항목명] 공시 가격에 뼈이식·상부 보철(지르코니아/PFM)·맞춤 지대주 비용이 포함되는지, 별도 추가 항목이 있는지 문의드립니다.\"",
            "",
        ]
    )

    # KB3_03: 판정별 & 실손24 참여여부별 필수 서류 + 세테크 가이드
    doc_sections: list[str] = [
        "# 실손 판정 분기 및 실손24 참여 여부에 따른 필수 제출 서류 · 세테크 체크리스트",
        "",
        f"- 기준일/수집일: {today_str}",
        "- 출처: 금융위원회 4세대 실손 안내 (https://www.fsc.go.kr/po010101/82406) · 보험개발원 실손24 참여 요양기관 안내 (https://www.data.go.kr/data/15140821/openapi.do, 공공누리 제1유형)",
        "",
        "## 1. 진료 전 공통 확인 체크리스트",
        *[f"- {item}" for item in checklists["pre_visit_checklist"]],
        "",
        "## 2. 실손24 참여 병원 vs 미참여 병원 청구 절차 분기",
        "- **실손24 제도 개요:** 2024년 10월 25일 병원급(30병상 이상)·보건소 우선 시행 후 2025년 10월 25일 의원·약국까지 2단계 확대 시행되었으며, MediPass는 보험개발원 공식 API 기준 전국 **59,329개 참여 기관**을 병원별로 직접 매칭해 표시합니다.",
        "- **실손24 참여 병원인 경우 (`청구 유리` / `할증 제외` 판정 시):** 원무과에서 종이 영수증·세부내역서를 별도 발급받아 사진 찍을 필요 없이, **'실손24' 공식 앱에서 병원·진료일 선택만으로 계산서·영수증·진료비 세부내역서·처방전을 보험사에 전산 전송 청구**할 수 있습니다. (단, 진단서·의사 소견서·입퇴원확인서 등 비정형 서류는 보험사 요청 시 별도 촬영 첨부 필요)",
        "- **실손24 미참여(또는 미확인) 병원인 경우:** 결제 직후 원무과에서 **① 진료비 계산서·영수증(비급여 구분 표기), ② 진료비 세부내역서(비급여 코드·단가·횟수 필수), ③ 질병분류코드(KCD) 기재 처방전 또는 진료확인서**를 반드시 수령하세요.",
        "- **자비 부담 선택 시 절세·보관 가이드 (세테크):** 상법 제662조에 따라 실손보험금 청구 소멸시효는 **진료일로부터 3년**입니다. 또한 근로소득자는 **총급여액의 3%를 초과**하는 본인 부담 의료비에 대해 **15% 연말정산 의료비 세액공제**(난임시술 30%, 미숙아·선천성이상아 20%)를 받을 수 있으며, 실손보험금으로 보전받은 금액은 공제 대상에서 제외되므로 자비 부담 선택 시 세액공제 혜택으로 실질 부담을 일부 상쇄할 수 있습니다.",
        "",
        "## 3. 판정 분기별 필수 서류 및 절세 가이드",
    ]
    labels = {
        "CLAIM_RECOMMENDED": "청구 유리 (CLAIM_RECOMMENDED)",
        "SKIP_CLAIM": "자비 부담 유리 · 할증 회피 (SKIP_CLAIM)",
        "EXEMPT_CLAIM": "할증 제외 특례 청구 유리 (EXEMPT_CLAIM)",
        "NO_PAYOUT_BELOW_DEDUCTIBLE": "최소 자기부담금 이하 (NO_PAYOUT_BELOW_DEDUCTIBLE)",
    }
    for key, label in labels.items():
        bundle = checklists["by_decision"][key]
        doc_sections.append(f"### {label}")
        doc_sections.append(f"- **핵심 결론:** {bundle['headline']}")
        for d in bundle["required_documents"]:
            doc_sections.append(f"- {d}")
        doc_sections.append("")

    kb3_03 = "\n".join(doc_sections)

    files = {
        "KB3_01_실손_1to4세대_할증규칙_및_분할청구.md": kb3_01,
        "KB3_02_견적적정가_판정기준_및_전화대본.md": kb3_02,
        "KB3_03_판정별_실손24_필수서류_세테크가이드.md": kb3_03,
    }
    for fname, content in files.items():
        (out_dir / fname).write_text(content, encoding="utf-8")

    return {"files": sorted(files.keys()), "generated_date": today_str}


def validate_knowledge_dir(
    out_dir: Path,
    *,
    forbidden_secrets: list[str] | None = None,
    min_kb1_codes: int = 900,
) -> KnowledgeValidationReport:
    """생성된 Knowledge Markdown 파일들의 플랫폼 한도·정확성·보안 무결성을 전수 검증한다."""
    errors: list[str] = []
    warnings: list[str] = []

    md_files = sorted(p for p in out_dir.glob("*.md") if p.is_file())
    file_count = len(md_files)
    if file_count == 0:
        return KnowledgeValidationReport(
            passed=False,
            file_count=0,
            total_chars=0,
            total_bytes=0,
            kb1_code_count=0,
            kb2_file_count=0,
            kb2_hospital_count=0,
            kb3_file_count=0,
            errors=["생성된 Knowledge .md 파일이 없습니다."],
        )

    if file_count > MAX_KNOWLEDGE_FILES:
        errors.append(f"파일 수 초과: {file_count} > {MAX_KNOWLEDGE_FILES}")

    total_chars = 0
    total_bytes = 0
    kb1_codes: set[str] = set()
    kb2_file_count = 0
    kb2_hospital_count = 0
    kb3_file_count = 0
    kb3_all_text = ""

    secrets_to_check = [s.strip() for s in (forbidden_secrets or []) if s and len(s.strip()) >= 8]

    for path in md_files:
        raw_bytes = path.read_bytes()
        text = raw_bytes.decode("utf-8")
        f_bytes = len(raw_bytes)
        f_chars = len(text)
        total_bytes += f_bytes
        total_chars += f_chars

        if f_bytes > MAX_FILE_BYTES:
            errors.append(f"파일 크기 초과({path.name}): {f_bytes} bytes")
        if f_chars > MAX_FILE_CHARS:
            errors.append(f"파일 글자 수 초과({path.name}): {f_chars} chars")

        # 공통 출처·수집일 표기 검증
        if "출처" not in text:
            errors.append(f"공식 출처 누락: {path.name}")
        if "수집일" not in text and "기준일" not in text:
            errors.append(f"수집일/기준일 누락: {path.name}")

        # 보안·PII·내부 경로 스캔
        for sec in secrets_to_check:
            if sec in text:
                errors.append(f"비밀키/시크릿 유출 감지: {path.name}")
        if _SECRET_TOKEN_RE.search(text):
            errors.append(f"인증키 패턴 유출 감지: {path.name}")
        if _RRN_RE.search(text):
            errors.append(f"주민등록번호 패턴 감지: {path.name}")
        if _EMAIL_RE.search(text):
            errors.append(f"개인 이메일 패턴 감지: {path.name}")
        if _LOCAL_PATH_RE.search(text):
            errors.append(f"로컬 사용자 경로 노출 감지: {path.name}")

        if path.name.startswith("KB1_"):
            kb1_codes.update(re.findall(r"\*\*\[([A-Z0-9]+)\]", text))
        elif path.name.startswith("KB2_"):
            kb2_file_count += 1
            kb2_hospital_count += len(re.findall(r"^#### (?:추천 \d+순위|특수기관 참고 \d+)\.", text, re.M))
            kb2_hospital_count += len(re.findall(r"^- \*\*\d+위\. ", text, re.M))
            kb2_hospital_count += len(re.findall(r"^- \[특수기관\] ", text, re.M))

            # 특수기관이 일반 이용 가능 추천 병원 섹션(다중 번들 통합 파일 포함)에 혼입되지 않았는지 검증
            for civ_match in re.finditer(
                r"## 일반 이용 가능 추천 병원.*?(?=\n## |\n# |\Z)", text, re.S
            ):
                civ_body = civ_match.group(0)
                for heading in re.findall(r"^#### 추천 \d+순위\. (.+)$", civ_body, re.M):
                    if is_restricted_hospital(heading):
                        errors.append(f"특수기관이 일반 추천 섹션에 포함됨({path.name}): {heading}")
            for ranked_line in re.findall(r"^- \*\*\d+위\. ([^*]+)\*\*", text, re.M):
                if is_restricted_hospital(ranked_line):
                    errors.append(f"특수기관이 전국 일반 순위에 포함됨({path.name}): {ranked_line}")

            # 가격 역전(min > max) 검사
            for m in re.finditer(r"공시 진료비:\*\*\s*([\d,]+)원~([\d,]+)원", text):
                lo = int(m.group(1).replace(",", ""))
                hi = int(m.group(2).replace(",", ""))
                if lo <= 0 or hi < lo:
                    errors.append(f"가격 범위 이상치({path.name}): {lo}~{hi}")
        elif path.name.startswith("KB3_"):
            kb3_file_count += 1
            kb3_all_text += "\n" + text

    if total_chars > MAX_TOTAL_CHARS:
        errors.append(f"전체 글자 수 초과: {total_chars} > {MAX_TOTAL_CHARS}")

    if len(kb1_codes) < min_kb1_codes:
        errors.append(f"KB-1 공식 코드 수 부족: {len(kb1_codes)} < {min_kb1_codes}")

    if kb2_file_count == 0 or kb2_hospital_count == 0:
        errors.append("KB-2 병원별 비교 파일 또는 수록 병원이 0건입니다.")

    if kb3_file_count < 3:
        errors.append(f"KB-3 정책/체크리스트 파일 누락: {kb3_file_count} < 3")
    else:
        for required_token in ("999,999", "1,000,000", "실손24", "15초"):
            if required_token not in kb3_all_text:
                errors.append(f"KB-3 필수 기준 누락: '{required_token}'")

    return KnowledgeValidationReport(
        passed=not errors,
        file_count=file_count,
        total_chars=total_chars,
        total_bytes=total_bytes,
        kb1_code_count=len(kb1_codes),
        kb2_file_count=kb2_file_count,
        kb2_hospital_count=kb2_hospital_count,
        kb3_file_count=kb3_file_count,
        errors=errors,
        warnings=warnings,
    )


def default_catalog_paths() -> tuple[Path, Path]:
    return HIRA_SQLITE_PATH, CATALOG_JSON_PATH


def default_knowledge_output_dir() -> Path:
    return DATA_DIR / "knowledge_packs"
