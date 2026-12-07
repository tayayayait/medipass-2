"""1단계 추가 3대 공공 API(실손24·심평원 상세 v2.8 확장·의료기관평가인증원) 기능·정확성·보안 테스트."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import httpx
import respx

from medipass.config import Settings
from medipass.core.cache import TwoTierCache
from medipass.core.hira_client import HiraClient
from medipass.core.models import KoihaAccreditationRecord, Silson24Institution
from medipass.core.public_enrichment import (
    KOIHA_ACUTE_STATUS_ENDPOINT,
    SILSON24_ENDPOINT,
    KoihaAccreditationClient,
    KoihaIndex,
    Silson24Client,
    Silson24Index,
    build_enrichment_summary,
    is_accreditation_valid,
    normalize_hospital_name,
    regions_compatible,
)
from medipass.core.xml_utils import parse_public_api_payload


def test_xml_utils_unwraps_openapi_service_error_and_blocks_unsafe_xml() -> None:
    """JSON 에러 래퍼 파싱 및 DTD/ENTITY 포함 XML 차단(보안)을 검증한다."""
    err_json = json.dumps(
        {
            "OpenAPI_ServiceResponse": {
                "cmmMsgHeader": {
                    "errMsg": "SERVICE_KEY_IS_NOT_REGISTERED_ERROR",
                    "returnAuthMsg": "등록되지 않은 서비스키",
                    "returnReasonCode": "30",
                }
            }
        }
    )
    parsed = parse_public_api_payload(err_json)
    assert parsed["result_code"] == "30"
    assert "등록되지 않은" in parsed["result_msg"]

    xxe_payload = """<?xml version="1.0"?>
    <!DOCTYPE foo [ <!ENTITY xxe SYSTEM "file:///etc/passwd"> ]>
    <response><body>&xxe;</body></response>"""
    unsafe = parse_public_api_payload(xxe_payload)
    assert unsafe["result_code"] == "UNSAFE_XML"
    assert unsafe["items"] == []

    bad_json = parse_public_api_payload("{not-valid-json")
    assert bad_json["result_code"] == "PARSE_ERROR"


def test_name_normalization_and_homonym_region_guard() -> None:
    """법인 표기 제거 및 동명이원 타지역 오매칭 차단을 검증한다."""
    assert normalize_hospital_name("의료법인 본플러스재단 분당병원") == "본플러스재단분당병원"
    assert normalize_hospital_name("(의)가산의료재단 광동병원") == "가산의료재단광동병원"

    assert regions_compatible("경기도 성남시 분당구 야탑로 341", "경기 성남시 분당구 야탑동")
    assert regions_compatible("경기 성남분당구", "경기도 성남시 분당구 구미로173번길 82")
    assert regions_compatible("서울특별시 강남구 언주로 211", "서울 강남구 도곡동")
    # 2026 전남광주통합특별시 및 광역시 1글자 방위구(동구·서구·중구) 정합 검증
    assert regions_compatible("전남광주 광주동구", "전남광주통합특별시 동구 필문대로 365")
    assert regions_compatible("광주 동구", "전남광주통합특별시 동구 필문대로 365")
    assert regions_compatible("대전 대전서구", "대전광역시 서구 관저동로 158")
    assert not regions_compatible("대전 대전동구", "대전광역시 서구 관저동로 158")
    # 동명이원 타지역 매칭 금지
    assert not regions_compatible("서울특별시 강남구 테헤란로 1", "부산광역시 해운대구 해운대로 1")
    assert not regions_compatible("경기도 성남시 분당구 판교역로 1", "경기도 수원시 영통구 광교로 1")

    # 재단 접두어('대진의료재단 분당제생병원' <-> '분당제생병원') 동일 지역 정확 매칭 검증
    idx = KoihaIndex(
        [
            KoihaAccreditationRecord(
                instt_nm="분당제생병원",
                instt_adres="경기도 성남시 분당구 서현로 180번길 20",
                cycle_se="4주기",
                crtfc_bgnde="2023-07-03",
                crtfc_endde="2027-07-02",
                compt_sttus="인증",
                is_currently_valid=True,
            )
        ]
    )
    assert (
        idx.lookup(
            yadm_nm="대진의료재단 분당제생병원",
            address="경기 성남분당구",
            reference_date=date(2026, 12, 6),
        )
        is not None
    )
    assert (
        idx.lookup(
            yadm_nm="대진의료재단 분당제생병원",
            address="부산 해운대구",
            reference_date=date(2026, 12, 6),
        )
        is None
    )


def test_accreditation_expiry_and_status_filtering() -> None:
    """만료되거나 불인증 상태인 급성기 인증 레코드를 정확히 제외한다."""
    ref = date(2026, 12, 6)
    assert is_accreditation_valid("2023-05-01", "2027-04-30", "인증", reference_date=ref)
    assert not is_accreditation_valid("2021-01-01", "2025-12-31", "인증", reference_date=ref)
    assert not is_accreditation_valid("2023-05-01", "2027-04-30", "불인증", reference_date=ref)
    assert not is_accreditation_valid("2027-01-01", "2030-12-31", "인증", reference_date=ref)


@respx.mock
async def test_silson24_client_pagination_matching_and_secret_safety(tmp_path: Path) -> None:
    """실손24 API 페이지네이션, ykiho 1:1 매칭, openYn=N 처리 및 인증키 미노출을 검증한다."""
    secret = "SUPER_SECRET_DATA_GO_KR_KEY_999"
    settings = Settings(_env_file=None, data_go_kr_api_key=secret)
    cache = TwoTierCache(db_path=tmp_path / "cache.sqlite")

    page1 = {
        "header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE."},
        "body": {
            "numOfRows": 2,
            "pageNo": 1,
            "totalCount": 3,
            "items": [
                {
                    "encryptionRecuperationInstitutionNumber": "YKIHO_BARUN",
                    "recuperationInstitutionName": "바른세상병원",
                    "recuperationInstitutionAssortmentCode": "21",
                    "recuperationInstitutionAssortmentCodeName": "병원",
                    "address": "경기도 성남시 분당구 야탑로 75번길 5",
                    "openYn": "Y",
                    "openDateTime": "20250115090000",
                    "lastModifiedDateTime": "20261101120000",
                },
                {
                    "encryptionRecuperationInstitutionNumber": "YKIHO_INACTIVE",
                    "recuperationInstitutionName": "중단테스트병원",
                    "address": "경기도 성남시 분당구 정자로 10",
                    "openYn": "N",
                    "openDateTime": "20250115090000",
                    "lastModifiedDateTime": "20261101120000",
                },
            ],
        },
    }
    page2 = {
        "header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE."},
        "body": {
            "numOfRows": 2,
            "pageNo": 2,
            "totalCount": 3,
            "items": [
                {
                    "encryptionRecuperationInstitutionNumber": "",
                    "recuperationInstitutionName": "분당척병원",
                    "address": "경기도 성남시 분당구 성남대로 165",
                    "openYn": "Y",
                    "openDateTime": "20250301090000",
                    "lastModifiedDateTime": "20261110120000",
                }
            ],
        },
    }

    respx.get(SILSON24_ENDPOINT, params__contains={"pageNo": "1"}).mock(
        return_value=httpx.Response(200, json=page1)
    )
    respx.get(SILSON24_ENDPOINT, params__contains={"pageNo": "2"}).mock(
        return_value=httpx.Response(200, json=page2)
    )

    client = Silson24Client(settings=settings, cache=cache)
    index, status = await client.fetch_all_institutions(num_of_rows=2, max_pages=5)

    assert status.status == "OK"
    assert status.fetched_count == 3
    assert secret not in status.message

    # 1) ykiho 정확 매칭
    rec1, method1 = index.lookup(ykiho="YKIHO_BARUN", yadm_nm="다른표기", address="")
    assert rec1 is not None and rec1.is_open is True and method1 == "ykiho"

    # 2) openYn=N은 미운영(False)으로 정확히 반영
    rec_inactive, _ = index.lookup(ykiho="YKIHO_INACTIVE", yadm_nm="중단테스트병원", address="성남시 분당구")
    assert rec_inactive is not None and rec_inactive.is_open is False

    # 3) ykiho 없을 때 이름+지역 폴백 매칭 및 타지역 차단
    rec2, method2 = index.lookup(ykiho="UNKNOWN", yadm_nm="분당척병원", address="경기도 성남시 분당구 정자동")
    assert rec2 is not None and method2 == "name_region"
    rec_wrong_city, method_wrong = index.lookup(
        ykiho="UNKNOWN", yadm_nm="분당척병원", address="부산광역시 해운대구"
    )
    assert rec_wrong_city is None and method_wrong == "none"

    # 4) JSON 저장/복원 왕복 검증
    snap = tmp_path / "silson24.json"
    index.save_json(snap)
    reloaded = Silson24Index.load_json(snap)
    assert len(reloaded) == 3


@respx.mock
async def test_silson24_and_koiha_403_key_not_registered_does_not_leak_secret(tmp_path: Path) -> None:
    """미승인 키(403, code=30) 응답 시 크래시 없이 KEY_NOT_REGISTERED를 반환하고 시크릿을 노출하지 않는다."""
    secret = "TOP_SECRET_KEY_XYZ_777"
    settings = Settings(_env_file=None, data_go_kr_api_key=secret)
    cache = TwoTierCache(db_path=tmp_path / "cache.sqlite")

    respx.get(SILSON24_ENDPOINT).mock(
        return_value=httpx.Response(
            403,
            json={
                "OpenAPI_ServiceResponse": {
                    "cmmMsgHeader": {
                        "errMsg": "SERVICE_KEY_IS_NOT_REGISTERED_ERROR",
                        "returnAuthMsg": "등록되지 않은 서비스키",
                        "returnReasonCode": "30",
                    }
                }
            },
        )
    )
    respx.get(KOIHA_ACUTE_STATUS_ENDPOINT).mock(
        return_value=httpx.Response(
            403,
            text=(
                "<?xml version='1.0' encoding='UTF-8'?>"
                "<OpenAPI_ServiceResponse><cmmMsgHeader>"
                "<errMsg>SERVICE_KEY_IS_NOT_REGISTERED_ERROR</errMsg>"
                "<returnAuthMsg>등록되지 않은 서비스키</returnAuthMsg>"
                "<returnReasonCode>30</returnReasonCode>"
                "</cmmMsgHeader></OpenAPI_ServiceResponse>"
            ),
        )
    )

    _, s24_status = await Silson24Client(settings=settings, cache=cache).fetch_page()
    assert s24_status.status == "KEY_NOT_REGISTERED"
    assert secret not in s24_status.model_dump_json()

    _, koiha_status = await KoihaAccreditationClient(settings=settings, cache=cache).fetch_acute_statuses()
    assert koiha_status.status == "KEY_NOT_REGISTERED"
    assert secret not in koiha_status.model_dump_json()


@respx.mock
async def test_hira_extended_detail_and_enrichment_merge(tmp_path: Path) -> None:
    """심평원 상세 v2.8 추가 3종(전문병원·특수진료·간호등급) + 실손24 + 급성기 인증 통합 병합을 검증한다."""
    settings = Settings(_env_file=None, data_go_kr_api_key="test-key")
    cache = TwoTierCache(db_path=tmp_path / "cache.sqlite")
    base = "https://apis.data.go.kr/B551182/MadmDtlInfoService2.8"

    respx.get(f"{base}/getSpclHospAsgFldList2.8").mock(
        return_value=httpx.Response(
            200,
            text="""<?xml version="1.0" encoding="UTF-8"?>
            <response><header><resultCode>00</resultCode><resultMsg>OK</resultMsg></header>
            <body><items><item><srchCd>01</srchCd><srchCdNm>관절</srchCdNm></item></items></body></response>""",
        )
    )
    respx.get(f"{base}/getSpclDiagInfo2.8").mock(
        return_value=httpx.Response(
            200,
            text="""<?xml version="1.0" encoding="UTF-8"?>
            <response><header><resultCode>00</resultCode><resultMsg>OK</resultMsg></header>
            <body><items>
              <item><srchCd>A1</srchCd><srchCdNm>인공관절치환술</srchCdNm></item>
              <item><srchCd>A2</srchCd><srchCdNm>척추내시경수술</srchCdNm></item>
            </items></body></response>""",
        )
    )
    respx.get(f"{base}/getNursigGrdInfo2.8").mock(
        return_value=httpx.Response(
            200,
            text="""<?xml version="1.0" encoding="UTF-8"?>
            <response><header><resultCode>00</resultCode><resultMsg>OK</resultMsg></header>
            <body><items><item><tyCd>01</tyCd><tyCdNm>일반병동</tyCdNm><careGrd>1</careGrd></item></items></body></response>""",
        )
    )

    hira = HiraClient(settings=settings, cache=cache)
    ext = await hira.inspect_hospital_extended_detail("YKIHO_BARUN")
    assert ext.specialty_hospital_fields == ["관절"]
    assert ext.special_treatments == ["인공관절치환술", "척추내시경수술"]
    assert ext.nursing_grades == ["일반병동 1등급"]

    silson24_idx = Silson24Index(
        [
            Silson24Institution(
                ykiho="YKIHO_BARUN",
                yadm_nm="바른세상병원",
                address="경기도 성남시 분당구 야탑로 75번길 5",
                is_open=True,
                open_date="2025-01-15",
            )
        ]
    )
    koiha_idx = KoihaIndex(
        [
            KoihaAccreditationRecord(
                instt_nm="바른세상병원",
                instt_adres="경기도 성남시 분당구 야탑로 75번길 5",
                cycle_se="4주기",
                crtfc_bgnde="2024-03-01",
                crtfc_endde="2028-02-28",
                compt_sttus="인증",
                is_currently_valid=True,
            ),
            KoihaAccreditationRecord(
                instt_nm="바른세상병원",
                instt_adres="경기도 성남시 분당구 야탑로 75번길 5",
                cycle_se="3주기",
                crtfc_bgnde="2020-03-01",
                crtfc_endde="2024-02-28",
                compt_sttus="인증",
                is_currently_valid=False,
            ),
        ]
    )

    summary = build_enrichment_summary(
        ykiho="YKIHO_BARUN",
        yadm_nm="바른세상병원",
        address="경기도 성남시 분당구 야탑로 75번길 5",
        extended_detail=ext,
        silson24_index=silson24_idx,
        koiha_index=koiha_idx,
        reference_date=date(2026, 12, 6),
    )

    assert summary.is_silson24_enabled is True
    assert summary.silson24_match_method == "ykiho"
    assert summary.koiha_accredited is True
    assert summary.koiha_cycle == "4주기"
    assert summary.koiha_valid_period == "2024-03-01~2028-02-28"
    assert "실손24 서류없이 앱 청구 가능" in summary.enrichment_badges
    assert "보건복지부 지정 전문병원 (관절)" in summary.enrichment_badges
    assert "간호등급 일반병동 1등급" in summary.enrichment_badges
    assert any("보건복지부 의료기관 인증" in b for b in summary.enrichment_badges)
