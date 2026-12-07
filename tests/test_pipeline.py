"""위치 정규화, 비급여 카탈로그, respx 모킹 통합 파이프라인 및 MCP 도구 등록 검증 테스트."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from medipass.adapters.api_server import app
from medipass.adapters.mcp_server import mcp
from medipass.config import Settings
from medipass.core.cache import TwoTierCache
from medipass.core.catalog import get_benchmark_stats, resolve_nonpayment_item
from medipass.core.location import resolve_location
from medipass.core.models import ClaimDecision, FullPrecheckResult, QuoteFairnessGrade
from medipass.core.pipeline import audit_hospital_quote, run_full_precheck


def test_catalog_resolves_korean_synonyms_and_benchmarks() -> None:
    """허리 MRI·도수치료·싱그릭스 등 자연어 동의어가 공식 npayCd로 100% 매칭된다."""
    mri = resolve_nonpayment_item("허리 MRI")
    assert mri is not None
    assert mri["npay_cd"] == "HE1110000"
    assert mri["required_equipment_keyword"] == "MRI"

    dosu = resolve_nonpayment_item("도수치료")
    assert dosu is not None
    assert dosu["npay_cd"] == "MX1220000"

    shingles = resolve_nonpayment_item("싱그릭스")
    assert shingles is not None
    assert shingles["npay_cd"] == "3Z5200303"

    stats = get_benchmark_stats("HE1110000", sido_cd="310000")
    if stats:  # hira_catalog.sqlite 존재 시
        assert stats["national_avg_krw"] > 100_000
        assert stats["sido_avg_krw"] is None or stats["sido_avg_krw"] > 0


async def test_location_resolver_handles_landmark_and_fallback(tmp_path: Path) -> None:
    """판교역·강남역·성남시 분당구가 외부 네트워크 없이도 심평원 공식 지역코드로 변환된다."""
    cache = TwoTierCache(db_path=tmp_path / "cache.sqlite")
    settings = Settings(_env_file=None, data_go_kr_api_key="", ncp_map_client_id="", ncp_map_client_secret="")

    pangyo = await resolve_location("판교역 근처", settings=settings, cache=cache)
    assert pangyo is not None
    assert pangyo.sido_cd == "310000"
    assert pangyo.sggu_cd == "310403"
    assert pangyo.lat is not None

    gangnam = await resolve_location("강남역", settings=settings, cache=cache)
    assert gangnam is not None
    assert gangnam.sido_cd == "110000"
    assert gangnam.sggu_cd == "110001"


@pytest.mark.parametrize("generation", [None, 4], ids=["price-only", "with-insurance"])
@respx.mock
async def test_full_precheck_api_retries_and_only_calculates_requested_insurance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, generation: int | None
) -> None:
    """가격만 검색하거나 실손을 함께 계산해도 동일한 병원 정보가 반환된다."""
    cache = TwoTierCache(db_path=tmp_path / "cache.sqlite")
    settings = Settings(
        _env_file=None,
        data_go_kr_api_key="test-key",
        ncp_map_client_id="test-id",
        ncp_map_client_secret="test-secret",
    )

    hosp_list_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <response>
      <header><resultCode>00</resultCode><resultMsg>NORMAL SERVICE.</resultMsg></header>
      <body><items>
        <item>
          <ykiho>YKIHO_A</ykiho><yadmNm>분당A정형외과병원</yadmNm>
          <clCd>21</clCd><clCdNm>병원</clCdNm>
          <sidoCd>310000</sidoCd><sidoCdNm>경기</sidoCdNm>
          <sgguCd>310403</sgguCd><sgguCdNm>성남분당구</sgguCdNm>
          <npayCd>HE1110000</npayCd><npayKorNm>척추-요천추/일반</npayKorNm>
          <minPrc>280000</minPrc><maxPrc>320000</maxPrc>
        </item>
        <item>
          <ykiho>YKIHO_B</ykiho><yadmNm>분당B의원</yadmNm>
          <clCd>31</clCd><clCdNm>의원</clCdNm>
          <sidoCd>310000</sidoCd><sidoCdNm>경기</sidoCdNm>
          <sgguCd>310403</sgguCd><sgguCdNm>성남분당구</sgguCdNm>
          <npayCd>HE1110000</npayCd><npayKorNm>척추-요천추/일반</npayKorNm>
          <minPrc>560000</minPrc><maxPrc>600000</maxPrc>
        </item>
      </items><totalCount>2</totalCount></body>
    </response>"""

    transient_99_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <response><header><resultCode>99</resultCode><resultMsg>ResourceLimitException</resultMsg></header><body/></response>"""

    spec_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <response><header><resultCode>00</resultCode><resultMsg>OK</resultMsg></header>
    <body><items><item><dgsbjtCd>05</dgsbjtCd><dgsbjtCdNm>정형외과</dgsbjtCdNm><dtlSdrCnt>4</dtlSdrCnt></item></items></body></response>"""

    equip_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <response><header><resultCode>00</resultCode><resultMsg>OK</resultMsg></header>
    <body><items><item><oftCd>C201</oftCd><oftCdNm>자기공명영상촬영기(MRI)</oftCdNm><oftCnt>2</oftCnt></item></items></body></response>"""

    dtl_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <response><header><resultCode>00</resultCode><resultMsg>OK</resultMsg></header>
    <body><items><item>
      <parkQty>45</parkQty><parkXpnsYn>N</parkXpnsYn><parkEtc>진료환자 2시간 무료주차</parkEtc>
      <noTrmtSun>일요일 휴진</noTrmtSun><lunchWeek>13:00~14:00</lunchWeek>
      <trmtMonStart>0900</trmtMonStart><trmtMonEnd>2000</trmtMonEnd>
      <trmtSatStart>0900</trmtSatStart><trmtSatEnd>1300</trmtSatEnd>
    </item></items></body></response>"""

    trnsprt_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <response><header><resultCode>00</resultCode><resultMsg>OK</resultMsg></header>
    <body><items><item>
      <trafNm>지하철</trafNm><lineNo>신분당선</lineNo><arivPlc>판교역</arivPlc>
      <dir>1번출구 도보방면</dir><dist>180m</dist>
    </item></items></body></response>"""

    eqp_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <response><header><resultCode>00</resultCode><resultMsg>OK</resultMsg></header>
    <body><items><item><yadmNm>분당A정형외과병원</yadmNm><addr>경기도 성남시 분당구 판교역로 166</addr><telno>031-000-0000</telno></item></items></body></response>"""

    asm_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <response><header><resultCode>00</resultCode><resultMsg>OK</resultMsg></header>
    <body><items><item><asmGrd07>1</asmGrd07><asmGrd08>1</asmGrd08></item></items></body></response>"""

    # 첫 번째 호출은 code=99 일시 오류, 두 번째 호출에서 정상 응답
    respx.get(
        "https://apis.data.go.kr/B551182/nonPaymentDamtInfoService/getNonPaymentItemHospList2"
    ).mock(
        side_effect=[
            httpx.Response(200, text=transient_99_xml),
            httpx.Response(200, text=hosp_list_xml),
        ]
    )
    respx.get("https://apis.data.go.kr/B551182/MadmDtlInfoService2.8/getSpcSbjtSdrInfo2.8").mock(
        return_value=httpx.Response(200, text=spec_xml)
    )
    respx.get("https://apis.data.go.kr/B551182/MadmDtlInfoService2.8/getMedOftInfo2.8").mock(
        return_value=httpx.Response(200, text=equip_xml)
    )
    respx.get("https://apis.data.go.kr/B551182/MadmDtlInfoService2.8/getDtlInfo2.8").mock(
        return_value=httpx.Response(200, text=dtl_xml)
    )
    respx.get("https://apis.data.go.kr/B551182/MadmDtlInfoService2.8/getEqpInfo2.8").mock(
        return_value=httpx.Response(200, text=eqp_xml)
    )
    respx.get("https://apis.data.go.kr/B551182/MadmDtlInfoService2.8/getTrnsprtInfo2.8").mock(
        return_value=httpx.Response(200, text=trnsprt_xml)
    )
    respx.get("https://apis.data.go.kr/B551182/hospAsmInfoService1/getHospAsmInfo1").mock(
        return_value=httpx.Response(200, text=asm_xml)
    )
    respx.get("https://maps.apigw.ntruss.com/map-geocode/v2/geocode").mock(
        return_value=httpx.Response(
            200,
            json={"addresses": [{"x": "127.11053", "y": "37.395628", "roadAddress": "경기도 성남시 분당구 판교역로 166"}]},
        )
    )

    monkeypatch.setattr("medipass.core.pipeline.get_settings", lambda: settings)
    monkeypatch.setattr("medipass.core.pipeline.get_shared_cache", lambda **_: cache)
    payload = {
        "location_query": "판교역",
        "treatment_query": "허리 MRI",
        "silson_generation": generation,
    }
    if generation is not None:
        payload.update(monthly_nonpayment_premium_krw=25_000, ytd_nonpayment_payout_krw=850_000)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post("/api/v1/precheck", json=payload)

    assert response.status_code == 200
    res = FullPrecheckResult.model_validate(response.json())

    assert res.status == "OK"
    assert res.total_hospitals_found == 2
    assert res.price_spread_krw == 280_000
    assert res.hospitals[0].yadm_nm == "분당A정형외과병원"
    assert res.hospitals[0].target_dept_specialists == 4
    assert res.hospitals[0].has_required_equipment is True
    assert res.hospitals[0].grade1_count == 2
    assert res.hospitals[0].is_saturday_open is True
    assert res.hospitals[0].saturday_hours == "09:00~13:00"
    assert res.hospitals[0].is_night_open is True
    assert "20:00" in res.hospitals[0].night_hours_note
    assert "신분당선" in res.hospitals[0].transit_summary and "180m" in res.hospitals[0].transit_summary
    assert res.hospitals[0].distance_m is not None and res.hospitals[0].distance_m < 200
    if generation is None:
        assert res.silson_simulation is None
    else:
        assert res.silson_simulation is not None
        assert res.silson_simulation.decision == ClaimDecision.SKIP_CLAIM
        assert res.silson_simulation.net_benefit_krw == -104_000


def test_saved_hospital_module_is_served_as_javascript() -> None:
    with TestClient(app) as client:
        response = client.get("/saved-hospitals.mjs")

    assert response.status_code == 200
    assert "javascript" in response.headers["content-type"]
    assert "loadSavedHospitals" in response.text


async def test_invalid_inputs_return_safe_clarification(tmp_path: Path) -> None:
    """빈 입력·알 수 없는 위치·미지원 항목에서도 크래시 없이 명확한 안내를 반환한다."""
    cache = TwoTierCache(db_path=tmp_path / "cache.sqlite")
    settings = Settings(_env_file=None)

    r1 = await run_full_precheck("", "허리 MRI", settings=settings, cache=cache)
    assert r1.status == "NEEDS_CLARIFICATION"

    r2 = await run_full_precheck("화성외계기지999", "허리 MRI", settings=settings, cache=cache)
    assert r2.status == "NEEDS_CLARIFICATION"

    r3 = await run_full_precheck("판교역", "우주선교정술999", settings=settings, cache=cache)
    assert r3.status == "NO_MATCHING_ITEM"


@pytest.mark.asyncio
async def test_mcp_primitives_registered_and_demo_route_ok() -> None:
    """MCP 5 Tools + 3 Resources + 2 Prompts 등록 및 FastAPI /demo·/healthz 정상 응답 확인."""
    tools = await mcp.list_tools()
    tool_names = {t.name for t in tools}
    assert {
        "medipass_resolve_location",
        "medipass_search_nonpayment_prices",
        "medipass_inspect_hospital_quality",
        "medipass_simulate_silson_claim",
        "medipass_run_full_check",
    }.issubset(tool_names)

    resources = await mcp.list_resources()
    assert len(resources) >= 3

    prompts = await mcp.list_prompts()
    assert len(prompts) >= 2

    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200
        demo = client.get("/demo")
        assert demo.status_code == 200
        assert "oapi.map.naver.com/openapi/v3/maps.js?ncpKeyId=" in demo.text
        # 보안: Client Secret이 HTML에 절대 노출되지 않아야 함
        assert "CLIENT_SECRET" not in demo.text


@respx.mock
async def test_restricted_military_hospital_ranks_below_civilian_hospitals(tmp_path: Path) -> None:
    """군병원 등 특수대상 기관은 더 저렴하더라도 일반 민간 병원보다 하단에 배치되고 배지가 부착된다."""
    cache = TwoTierCache(db_path=tmp_path / "cache.sqlite")
    settings = Settings(
        _env_file=None,
        data_go_kr_api_key="test-key",
        ncp_map_client_id="",
        ncp_map_client_secret="",
    )

    hosp_list_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <response>
      <header><resultCode>00</resultCode><resultMsg>NORMAL SERVICE.</resultMsg></header>
      <body><items>
        <item>
          <ykiho>YKIHO_MIL</ykiho><yadmNm>국군수도병원</yadmNm>
          <clCd>11</clCd><clCdNm>종합병원</clCdNm>
          <sidoCd>310000</sidoCd><sidoCdNm>경기</sidoCdNm>
          <sgguCd>310403</sgguCd><sgguCdNm>성남분당구</sgguCdNm>
          <npayCd>HE1060000</npayCd><npayKorNm>관절-슬관절/일반</npayKorNm>
          <minPrc>200000</minPrc><maxPrc>200000</maxPrc>
        </item>
        <item>
          <ykiho>YKIHO_CIV</ykiho><yadmNm>분당민간정형외과병원</yadmNm>
          <clCd>21</clCd><clCdNm>병원</clCdNm>
          <sidoCd>310000</sidoCd><sidoCdNm>경기</sidoCdNm>
          <sgguCd>310403</sgguCd><sgguCdNm>성남분당구</sgguCdNm>
          <npayCd>HE1060000</npayCd><npayKorNm>관절-슬관절/일반</npayKorNm>
          <minPrc>450000</minPrc><maxPrc>450000</maxPrc>
        </item>
      </items><totalCount>2</totalCount></body>
    </response>"""
    empty_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <response><header><resultCode>00</resultCode><resultMsg>OK</resultMsg></header><body><items/></body></response>"""

    respx.get(
        "https://apis.data.go.kr/B551182/nonPaymentDamtInfoService/getNonPaymentItemHospList2"
    ).mock(return_value=httpx.Response(200, text=hosp_list_xml))
    respx.get("https://apis.data.go.kr/B551182/MadmDtlInfoService2.8/getSpcSbjtSdrInfo2.8").mock(
        return_value=httpx.Response(200, text=empty_xml)
    )
    respx.get("https://apis.data.go.kr/B551182/MadmDtlInfoService2.8/getMedOftInfo2.8").mock(
        return_value=httpx.Response(200, text=empty_xml)
    )
    respx.get("https://apis.data.go.kr/B551182/MadmDtlInfoService2.8/getDtlInfo2.8").mock(
        return_value=httpx.Response(200, text=empty_xml)
    )
    respx.get("https://apis.data.go.kr/B551182/MadmDtlInfoService2.8/getEqpInfo2.8").mock(
        return_value=httpx.Response(200, text=empty_xml)
    )
    respx.get("https://apis.data.go.kr/B551182/MadmDtlInfoService2.8/getTrnsprtInfo2.8").mock(
        return_value=httpx.Response(200, text=empty_xml)
    )
    respx.get("https://apis.data.go.kr/B551182/hospAsmInfoService1/getHospAsmInfo1").mock(
        return_value=httpx.Response(200, text=empty_xml)
    )

    async with httpx.AsyncClient() as client:
        res = await run_full_precheck(
            location_query="판교역",
            treatment_query="무릎 MRI",
            settings=settings,
            cache=cache,
            http_client=client,
        )

    assert res.status == "OK"
    assert len(res.hospitals) == 2
    assert res.hospitals[0].yadm_nm == "분당민간정형외과병원"
    assert res.hospitals[1].yadm_nm == "국군수도병원"
    assert any("특수기관" in badge for badge in res.hospitals[1].quality_badges)


def test_catalog_search_and_demo_js_and_split_silson_api() -> None:
    """943개 카탈로그 검색·전체 번들·/demo.js 정적 서빙·다회차 실손 REST API 계약을 검증한다."""
    with TestClient(app) as client:
        search_resp = client.get("/api/v1/catalog/search", params={"q": "허리", "limit": 10})
        assert search_resp.status_code == 200
        search_body = search_resp.json()
        assert search_body["count"] >= 1
        assert any(it["npay_cd"] == "HE1110000" for it in search_body["items"])

        all_resp = client.get("/api/v1/catalog/all")
        assert all_resp.status_code == 200
        all_body = all_resp.json()
        assert all_body["curated_count"] >= 20
        assert all_body["total_count"] >= 20
        assert "MRI·영상" in all_body["categories"]

        js_resp = client.get("/demo.js")
        assert js_resp.status_code == 200
        assert "javascript" in js_resp.headers["content-type"]
        assert "escapeHtml" in js_resp.text
        assert "CLIENT_SECRET" not in js_resp.text

        sim_resp = client.post(
            "/api/v1/silson/simulate",
            json={
                "treatment_cost_krw": 100_000,
                "generation": 4,
                "visit_type": "outpatient",
                "monthly_nonpayment_premium_krw": 30_000,
                "ytd_nonpayment_payout_krw": 700_000,
                "session_count": 5,
            },
        )
        assert sim_resp.status_code == 200
        sim_body = sim_resp.json()
        assert sim_body["split_claim_strategy"]["recommended_claim_sessions"] == 4
        assert sim_body["split_claim_strategy"]["gain_vs_full_claim_krw"] == 290_000

        bundle_resp = client.post(
            "/api/v1/silson/optimize-bundle",
            json={
                "items": [
                    {"name": "허리 MRI", "unit_cost_krw": 450_000, "session_count": 1},
                    {"name": "도수치료", "unit_cost_krw": 100_000, "session_count": 3},
                    {"name": "체외충격파", "unit_cost_krw": 80_000, "session_count": 2},
                ],
                "generation": 4,
                "monthly_nonpayment_premium_krw": 30_000,
                "ytd_nonpayment_payout_krw": 550_000,
            },
        )
        assert bundle_resp.status_code == 200
        bundle_body = bundle_resp.json()
        assert bundle_body["strategy_code"] == "OPTIMAL_PARTIAL_CLAIM"
        assert bundle_body["gain_vs_full_claim_krw"] == 170_000


def test_operating_hours_and_transit_helpers_edge_cases() -> None:
    """진료시간(평일 야간·토요일·응급실) 및 대중교통(지하철 우선·plcNm 폴백) 파서 경계 검증."""
    from medipass.core.hira_client import _format_transit_summary, _parse_operating_hours

    wk, sat, is_sat, is_ngt, ngt_note = _parse_operating_hours(
        {
            "trmtMonStart": "0900",
            "trmtMonEnd": "1800",
            "trmtWedEnd": "2030",
            "trmtSatStart": "0900",
            "trmtSatEnd": "1400",
        }
    )
    assert wk == "09:00~18:00"
    assert sat == "09:00~14:00"
    assert is_sat is True
    assert is_ngt is True
    assert ngt_note == "평일 야간 ~20:30"

    _, sat2, is_sat2, is_ngt2, ngt_note2 = _parse_operating_hours(
        {"rcvSat": "휴진", "emyNgtYn": "Y"}
    )
    assert sat2 == ""
    assert is_sat2 is False
    assert is_ngt2 is True
    assert ngt_note2 == "야간 응급실 운영"

    t_sub = _format_transit_summary(
        [{"trafNm": "지하철", "lineNo": "분당선", "arivPlc": "야탑역", "dir": "야탑역 3번출구", "dist": "200m"}],
        {},
    )
    assert t_sub == "분당선 야탑역 3번출구 · 200m"

    t_fallback = _format_transit_summary([], {"plcNm": "강남역 11번출구", "plcDist": "150m"})
    assert t_fallback == "강남역 11번출구 · 150m"


@respx.mock
async def test_audit_hospital_quote_detects_overprice_and_finds_alternatives(tmp_path: Path) -> None:
    """병원 견적 65만 원 역검증 시 고가 주의 판정과 저렴한 대안 병원·절약 가능액을 정확히 산출한다."""
    cache = TwoTierCache(db_path=tmp_path / "cache.sqlite")
    settings = Settings(
        _env_file=None,
        data_go_kr_api_key="test-key",
        ncp_map_client_id="",
        ncp_map_client_secret="",
    )

    hosp_list_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <response>
      <header><resultCode>00</resultCode><resultMsg>NORMAL SERVICE.</resultMsg></header>
      <body><items>
        <item>
          <ykiho>YKIHO_ALT1</ykiho><yadmNm>분당합리병원</yadmNm>
          <clCd>21</clCd><clCdNm>병원</clCdNm>
          <sidoCd>310000</sidoCd><sidoCdNm>경기</sidoCdNm>
          <sgguCd>310403</sgguCd><sgguCdNm>성남분당구</sgguCdNm>
          <npayCd>HE1110000</npayCd><npayKorNm>척추-요천추/일반</npayKorNm>
          <minPrc>450000</minPrc><maxPrc>450000</maxPrc>
        </item>
        <item>
          <ykiho>YKIHO_HIGH</ykiho><yadmNm>분당고가병원</yadmNm>
          <clCd>21</clCd><clCdNm>병원</clCdNm>
          <sidoCd>310000</sidoCd><sidoCdNm>경기</sidoCdNm>
          <sgguCd>310403</sgguCd><sgguCdNm>성남분당구</sgguCdNm>
          <npayCd>HE1110000</npayCd><npayKorNm>척추-요천추/일반</npayKorNm>
          <minPrc>700000</minPrc><maxPrc>750000</maxPrc>
        </item>
      </items><totalCount>2</totalCount></body>
    </response>"""
    empty_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <response><header><resultCode>00</resultCode><resultMsg>OK</resultMsg></header><body><items/></body></response>"""

    respx.get(
        "https://apis.data.go.kr/B551182/nonPaymentDamtInfoService/getNonPaymentItemHospList2"
    ).mock(return_value=httpx.Response(200, text=hosp_list_xml))
    for ep in (
        "MadmDtlInfoService2.8/getSpcSbjtSdrInfo2.8",
        "MadmDtlInfoService2.8/getMedOftInfo2.8",
        "MadmDtlInfoService2.8/getDtlInfo2.8",
        "MadmDtlInfoService2.8/getEqpInfo2.8",
        "MadmDtlInfoService2.8/getTrnsprtInfo2.8",
        "hospAsmInfoService1/getHospAsmInfo1",
    ):
        respx.get(f"https://apis.data.go.kr/B551182/{ep}").mock(
            return_value=httpx.Response(200, text=empty_xml)
        )

    async with httpx.AsyncClient() as client:
        res = await audit_hospital_quote(
            location_query="판교역",
            treatment_query="허리 MRI",
            quoted_price_krw=650_000,
            hospital_name="분당고가병원",
            settings=settings,
            cache=cache,
            http_client=client,
        )

    assert res.status == "OK"
    assert res.fairness_grade in (
        QuoteFairnessGrade.OVERPRICED_WARNING,
        QuoteFairnessGrade.EXTREME_OVERPRICE_ALERT,
    )
    assert res.cheaper_hospital_count == 1
    assert res.total_local_hospitals == 2
    assert res.potential_max_saving_krw == 200_000
    assert len(res.alternatives) == 1
    assert res.alternatives[0].yadm_nm == "분당합리병원"
    assert res.audit_hash != ""


def test_quote_fairness_classifier_thresholds() -> None:
    """5단계 견적 적정성 등급 경계값을 검증한다."""
    from medipass.core.pipeline import _classify_quote_fairness

    assert _classify_quote_fairness(-20.0)[0] == QuoteFairnessGrade.VERY_CHEAP
    assert _classify_quote_fairness(0.0)[0] == QuoteFairnessGrade.REASONABLE
    assert _classify_quote_fairness(12.5)[0] == QuoteFairnessGrade.SLIGHTLY_HIGH
    assert _classify_quote_fairness(32.1)[0] == QuoteFairnessGrade.OVERPRICED_WARNING
    assert _classify_quote_fairness(55.0)[0] == QuoteFairnessGrade.EXTREME_OVERPRICE_ALERT
