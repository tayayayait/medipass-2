"""2단계 Knowledge 데이터팩(KB-1 ~ KB-3) 생성기 기능·정확성·보안 검증 테스트."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from medipass.core.knowledge_builder import (
    Kb2ComboBundle,
    Kb2HospitalRecord,
    generate_kb1_catalog_files,
    generate_kb2_files,
    generate_kb2_nationwide_files,
    generate_kb3_policy_files,
    render_kb2_combo_markdown,
    validate_knowledge_dir,
)
from medipass.core.models import (
    HospitalEnrichmentSummary,
    HospitalVerifiedEntry,
    KoihaAccreditationRecord,
    NonPaymentBenchmark,
    Silson24Institution,
)
from medipass.core.public_enrichment import KoihaIndex, Silson24Index


def _sample_kb2_bundle() -> Kb2ComboBundle:
    bench = NonPaymentBenchmark(
        npay_cd="HE1110000",
        canonical_name="허리 MRI (척추-요천추 일반)",
        official_name="자기공명영상진단료(MRI-기본검사)/척추-요천추/일반",
        national_avg_krw=510_000,
        sido_avg_krw=492_000,
        sido_median_krw=480_000,
    )
    civ = Kb2HospitalRecord(
        entry=HospitalVerifiedEntry(
            rank=1,
            ykiho="INTERNAL_YKIHO_1",
            yadm_nm="바른세상병원",
            cl_cd_nm="병원",
            sggu_nm="성남분당구",
            addr="경기도 성남시 분당구 야탑로 75번길 5",
            telno="031-1577-3175",
            distance_m=3200,
            min_prc_krw=450_000,
            max_prc_krw=450_000,
            saving_vs_reference_krw=42_000,
            saving_vs_reference_pct=8.5,
            total_specialists=28,
            target_dept_specialists=20,
            has_required_equipment=True,
            grade1_count=3,
            top_evaluations=["수술부위 감염예방 항생제 1등급"],
            weekday_hours="09:00~18:00",
            saturday_hours="09:00~13:00",
            is_saturday_open=True,
            transit_summary="수인분당선 야탑역 1번 출구 · 350m",
            parking_qty=120,
            value_score=86.5,
        ),
        enrichment=HospitalEnrichmentSummary(
            is_silson24_enabled=True,
            silson24_match_method="ykiho",
            specialty_hospital_fields=["관절"],
            special_treatments=["척추내시경수술"],
            nursing_grades=["일반병동 1등급"],
            koiha_accredited=True,
            koiha_grade="인증",
            koiha_cycle="4주기",
            koiha_valid_period="2024-03-01~2028-02-28",
        ),
        collected_date="2026-12-06",
    )
    military = Kb2HospitalRecord(
        entry=HospitalVerifiedEntry(
            rank=2,
            ykiho="INTERNAL_YKIHO_MIL",
            yadm_nm="국군수도병원",
            cl_cd_nm="종합병원",
            sggu_nm="성남분당구",
            addr="경기도 성남시 분당구 새마을로 177번길 81",
            min_prc_krw=317_150,
            max_prc_krw=317_150,
            saving_vs_reference_krw=174_850,
            saving_vs_reference_pct=35.5,
            total_specialists=40,
            target_dept_specialists=5,
            has_required_equipment=True,
            grade1_count=1,
            value_score=65.0,
        ),
        collected_date="2026-12-06",
    )
    return Kb2ComboBundle(
        combo_slug="bundang_lumbar_mri",
        region_label="경기 성남시 분당구",
        region_aliases=["판교역", "분당"],
        anchor_label="판교역",
        sido_nm="경기",
        sggu_nm="성남분당구",
        benchmark=bench,
        collected_date="2026-12-06",
        silson24_synced=True,
        koiha_synced=True,
        hospitals=[military, civ],
    )


def test_kb2_separates_military_hospital_and_renders_all_3_enrichment_apis() -> None:
    """군병원이 일반 추천 섹션에서 완전히 분리되고 추가 3대 API 정보가 정확히 렌더링된다."""
    md = render_kb2_combo_markdown(_sample_kb2_bundle())
    civ_part, rest_part = md.split("## 특수대상 기관", 1)

    assert "#### 추천 1순위. 바른세상병원" in civ_part
    assert "국군수도병원" not in civ_part
    assert "#### 특수기관 참고 1. 국군수도병원" in rest_part

    # 추가 3대 API 데이터 반영 확인
    assert "실손24 앱 전산청구 가능" in civ_part
    assert "보건복지부 지정 전문병원(관절)" in civ_part
    assert "일반병동 1등급" in civ_part
    assert "국가 급성기 인증 (4주기 인증, 유효기간 2024-03-01~2028-02-28)" in civ_part
    # 내부 암호화 요양기호가 사용자용 문서에 노출되지 않음
    assert "INTERNAL_YKIHO_" not in md


def test_full_knowledge_pack_generation_and_validator_pass(tmp_path: Path) -> None:
    """KB-1(943코드) + KB-2 + KB-3 생성 후 정확성·보안·플랫폼 한도 검증을 모두 통과한다."""
    kb1 = generate_kb1_catalog_files(tmp_path)
    kb2 = generate_kb2_files(tmp_path, [_sample_kb2_bundle()])
    kb3 = generate_kb3_policy_files(tmp_path, generated_date="2026-12-06")

    assert kb1["total_codes"] == 943
    assert kb2["total_hospitals"] == 2
    assert len(kb3["files"]) == 3

    report = validate_knowledge_dir(tmp_path, forbidden_secrets=["MY_TOP_SECRET_API_KEY"])
    assert report.passed is True, f"Unexpected validation errors: {report.errors}"
    assert report.kb1_code_count == 943
    assert report.file_count <= 20


def test_validator_catches_security_leaks_and_misplaced_military_hospital(tmp_path: Path) -> None:
    """보안 검증기가 시크릿·PII·로컬경로 노출 및 군병원 일반 추천 오배치를 즉시 탐지한다."""
    generate_kb1_catalog_files(tmp_path)
    generate_kb2_files(tmp_path, [_sample_kb2_bundle()])
    generate_kb3_policy_files(tmp_path, generated_date="2026-12-06")

    bad_file = tmp_path / "KB2_bad_case.md"
    bad_file.write_text(
        "# 테스트\n- 수집일: 2026-12-06\n- 출처: 심평원\n"
        "## 일반 이용 가능 추천 병원\n"
        "#### 추천 1순위. 국군수도병원 (종합병원)\n"
        "- **공시 진료비:** 500,000원~300,000원\n"
        "- 메모: C:\\Users\\tester\\secret.env / 900101-1234567 / user@naver.com / MY_LEAKED_SECRET_999\n",
        encoding="utf-8",
    )

    report = validate_knowledge_dir(tmp_path, forbidden_secrets=["MY_LEAKED_SECRET_999"])
    assert report.passed is False
    joined = "\n".join(report.errors)
    assert "비밀키/시크릿 유출" in joined
    assert "주민등록번호 패턴" in joined
    assert "개인 이메일 패턴" in joined
    assert "로컬 사용자 경로" in joined
    assert "특수기관이 일반 추천 섹션에 포함" in joined
    assert "가격 범위 이상치" in joined


def test_kb1_includes_all_provinces_including_gyeongbuk_and_nationwide_kb2_joins(
    tmp_path: Path,
) -> None:
    """KB-1이 경북·충북·세종·제주 등 전국 시도 평균을 누락 없이 포함하고, KB-2 전국 파일이 구미시·실손24·인증을 정확히 조인한다."""
    generate_kb1_catalog_files(tmp_path)
    kb00 = (tmp_path / "KB1_00_고빈도25대_시도별기준가.md").read_text(encoding="utf-8")
    for prov in ("경북", "충북", "세종", "제주", "경남", "전북", "전남·광주"):
        assert f"{prov} " in kb00, f"KB-1 시도 평균 누락: {prov}"

    snap = tmp_path / "nationwide_hira_snapshot.json"
    snap.write_text(
        json.dumps(
            {
                "collected_date": "2026-12-06",
                "entries": {
                    "370000:HE1110000": {
                        "ok": True,
                        "order_no": "15",
                        "sido_cd": "370000",
                        "sido_nm": "경북",
                        "item_cd": "HE1110000",
                        "item_nm": "허리 MRI (척추-요천추 일반)",
                        "collected_date": "2026-12-06",
                        "hospitals": [
                            {
                                "ykiho": "YK_GUMI_1",
                                "yadm_nm": "구미강동병원",
                                "cl_cd_nm": "종합병원",
                                "sido_cd": "370000",
                                "sido_nm": "경북",
                                "sggu_cd": "370200",
                                "sggu_nm": "구미시",
                                "npay_cd": "HE1110000",
                                "min_prc_krw": 600_000,
                                "max_prc_krw": 600_000,
                            },
                            {
                                "ykiho": "YK_GUMI_CHA",
                                "yadm_nm": "차의과학대학교부속구미차병원",
                                "cl_cd_nm": "종합병원",
                                "sido_cd": "370000",
                                "sido_nm": "경북",
                                "sggu_cd": "370200",
                                "sggu_nm": "구미시",
                                "npay_cd": "HE1110000",
                                "min_prc_krw": 650_000,
                                "max_prc_krw": 650_000,
                            },
                            {
                                "ykiho": "YK_MIL",
                                "yadm_nm": "국군대구병원",
                                "cl_cd_nm": "종합병원",
                                "sido_cd": "370000",
                                "sido_nm": "경북",
                                "sggu_cd": "370200",
                                "sggu_nm": "구미시",
                                "npay_cd": "HE1110000",
                                "min_prc_krw": 300_000,
                                "max_prc_krw": 300_000,
                            },
                        ],
                    }
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    s24_idx = Silson24Index(
        [
            Silson24Institution(
                ykiho="YK_GUMI_1",
                yadm_nm="구미강동병원",
                address="경상북도 구미시 인동20길 46",
                is_open=True,
            )
        ]
    )
    koiha_idx = KoihaIndex(
        [
            KoihaAccreditationRecord(
                instt_nm="차의과학대학교부속구미차병원",
                instt_adres="경상북도 구미시 신시로10길 12",
                cycle_se="4주기",
                crtfc_bgnde="2024-12-23",
                crtfc_endde="2028-12-22",
                compt_sttus="인증",
                is_currently_valid=True,
            )
        ]
    )

    meta = generate_kb2_nationwide_files(
        tmp_path,
        snap,
        silson24_index=s24_idx,
        koiha_index=koiha_idx,
        reference_date=date(2026, 12, 6),
    )
    assert meta["sido_count"] == 1
    assert meta["silson24_matched"] == 1
    assert meta["koiha_matched"] == 1

    gb_md = (tmp_path / "KB2_전국_15_경북.md").read_text(encoding="utf-8")
    assert "## [경북 구미시] 허리 MRI (척추-요천추 일반) (HE1110000)" in gb_md
    assert "**1위. 구미강동병원** (종합병원) | 600,000원" in gb_md
    assert "실손24 참여" in gb_md
    assert "위치 인동20길 46" in gb_md
    assert "국가급성기인증(2024-12-23~2028-12-22)" in gb_md
    assert "- [특수기관] 국군대구병원" in gb_md
    assert "YK_GUMI_" not in gb_md

    generate_kb3_policy_files(tmp_path, generated_date="2026-12-06")
    report = validate_knowledge_dir(tmp_path)
    assert report.passed is True, report.errors

