"""Phase 0 외부 API 일괄 실통신 검증 스크립트.

.env에 등록된 심평원 4대 API + 네이버 지도(NCP Geocoding) 키로 실제 1건씩 호출하여
HTTP 상태, 응답 지연(ms), 유효 엔드포인트/오퍼레이션, 샘플 응답 필드를 검증합니다.
주의: API 키 원문은 절대 출력하지 않습니다.
"""

from __future__ import annotations

import asyncio
import sys
import time
from typing import Any

import httpx

from medipass.config import get_settings
from medipass.core.xml_utils import parse_public_api_payload


async def _probe_hira(
    client: httpx.AsyncClient,
    name: str,
    url: str,
    params: dict[str, Any],
) -> tuple[bool, dict[str, Any]]:
    started = time.perf_counter()
    try:
        resp = await client.get(url, params=params)
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        parsed = parse_public_api_payload(resp.text)
        ok = resp.status_code == 200 and parsed["result_code"] in ("00", "0")
        sample_keys = list(parsed["items"][0].keys())[:12] if parsed["items"] else []
        return ok, {
            "name": name,
            "url": url,
            "http": resp.status_code,
            "elapsed_ms": elapsed_ms,
            "result_code": parsed["result_code"],
            "result_msg": parsed["result_msg"],
            "total_count": parsed["total_count"],
            "sample_keys": sample_keys,
            "first_item": parsed["items"][0] if parsed["items"] else None,
        }
    except Exception as exc:  # noqa: BLE001
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        return False, {
            "name": name,
            "url": url,
            "http": "ERR",
            "elapsed_ms": elapsed_ms,
            "error": f"{type(exc).__name__}: {exc}",
        }


async def _probe_naver_geocode(
    client: httpx.AsyncClient,
    client_id: str,
    client_secret: str,
) -> bool:
    headers = {
        "X-NCP-APIGW-API-KEY-ID": client_id,
        "X-NCP-APIGW-API-KEY": client_secret,
        "Accept": "application/json",
    }
    endpoints = [
        ("NCP Maps 신규", "https://maps.apigw.ntruss.com/map-geocode/v2/geocode"),
        ("NCP Maps 구버전", "https://naveropenapi.apigw.ntruss.com/map-geocode/v2/geocode"),
    ]
    for label, url in endpoints:
        started = time.perf_counter()
        try:
            resp = await client.get(
                url,
                headers=headers,
                params={"query": "경기도 성남시 분당구 판교역로 166"},
            )
            elapsed_ms = round((time.perf_counter() - started) * 1000)
            if resp.status_code == 200:
                body = resp.json()
                addrs = body.get("addresses") or []
                if addrs:
                    top = addrs[0]
                    print(
                        f"[PASS] 네이버 지도 Geocoding ({label}) | {elapsed_ms}ms | "
                        f"road={top.get('roadAddress')} | ({top.get('y')}, {top.get('x')})"
                    )
                    # 추가로 역명/동명 키워드 동작 여부도 확인
                    r_kw = await client.get(url, headers=headers, params={"query": "분당구 삼평동"})
                    kw_cnt = len(r_kw.json().get("addresses") or []) if r_kw.status_code == 200 else 0
                    print(f"       ↳ 동명('분당구 삼평동') 조회 결과: {kw_cnt}건")
                    return True
            print(f"[WARN] 네이버 지도 Geocoding ({label}) | HTTP {resp.status_code} | {resp.text[:160]}")
        except Exception as exc:  # noqa: BLE001
            print(f"[WARN] 네이버 지도 Geocoding ({label}) 오류 | {type(exc).__name__}: {exc}")
    return False


async def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    settings = get_settings()

    print("=== 병원비패스 (MediPass) Phase 0 API 실통신 검증 ===")
    print(
        f"설정 현황 | data.go.kr={settings.has_hira_key()} "
        f"| naver_maps={settings.has_naver_map_key()} "
        f"| vworld={settings.has_vworld_key()} "
        f"| kakao={settings.has_kakao_key()}\n"
    )

    all_ok = True
    async with httpx.AsyncClient(timeout=20.0) as client:
        # 1. 네이버 지도 (NCP Maps Geocoding)
        if settings.has_naver_map_key():
            nv_ok = await _probe_naver_geocode(
                client,
                settings.ncp_map_client_id.get_secret_value(),
                settings.ncp_map_client_secret.get_secret_value(),
            )
            if not nv_ok:
                all_ok = False
        else:
            print("[SKIP] 네이버 지도 — .env에 NCP_MAP_CLIENT_ID/SECRET를 입력해 주세요.")

        # 2. 심평원 4대 API 검증
        if not settings.has_hira_key():
            print("[SKIP] 심평원 4대 API — .env에 DATA_GO_KR_API_KEY를 입력해 주세요.")
            return 0

        key = settings.data_go_kr_api_key.get_secret_value()
        sample_ykiho: str | None = None
        sample_hosp_name: str | None = None

        # 2-1. 병원정보서비스 (sidoCd + clCd로 빠르게 조회)
        ok_h, info_h = await _probe_hira(
            client,
            "심평원 병원정보 (hospInfoServicev2/getHospBasisList)",
            "https://apis.data.go.kr/B551182/hospInfoServicev2/getHospBasisList",
            {"serviceKey": key, "pageNo": 1, "numOfRows": 2, "sidoCd": "110000", "clCd": "01"},
        )
        print(
            f"[{'PASS' if ok_h else 'FAIL'}] {info_h['name']} | {info_h.get('elapsed_ms')}ms | "
            f"http={info_h.get('http')} code={info_h.get('result_code')} "
            f"total={info_h.get('total_count')} msg={info_h.get('result_msg') or info_h.get('error')}"
        )
        if ok_h and info_h.get("first_item"):
            first = info_h["first_item"]
            sample_ykiho = first.get("ykiho")
            sample_hosp_name = first.get("yadmNm")
            print(
                f"       ↳ 샘플={sample_hosp_name} (전문의={first.get('mdeptSdrCnt')}, "
                f"좌표={first.get('YPos')},{first.get('XPos')})"
            )
        else:
            all_ok = False

        # 2-2. 비급여진료비정보조회서비스 (코드2 + 병원목록요약2 + 시도통계)
        ok_code, info_code = await _probe_hira(
            client,
            "심평원 비급여항목코드 (getNonPaymentItemCodeList2)",
            "https://apis.data.go.kr/B551182/nonPaymentDamtInfoService/getNonPaymentItemCodeList2",
            {"serviceKey": key, "pageNo": 1, "numOfRows": 5},
        )
        print(
            f"[{'PASS' if ok_code else 'FAIL'}] {info_code['name']} | {info_code.get('elapsed_ms')}ms | "
            f"code={info_code.get('result_code')} | total={info_code.get('total_count')}"
        )
        if not ok_code:
            all_ok = False

        ok_hl, info_hl = await _probe_hira(
            client,
            "심평원 비급여병원목록요약 (getNonPaymentItemHospList2)",
            "https://apis.data.go.kr/B551182/nonPaymentDamtInfoService/getNonPaymentItemHospList2",
            {
                "serviceKey": key,
                "pageNo": 1,
                "numOfRows": 3,
                "itemCd": "ABZ010001",
                "sidoCd": "110000",
            },
        )
        print(
            f"[{'PASS' if ok_hl else 'FAIL'}] {info_hl['name']} | {info_hl.get('elapsed_ms')}ms | "
            f"code={info_hl.get('result_code')} | total={info_hl.get('total_count')} | "
            f"keys={info_hl.get('sample_keys')}"
        )
        if ok_hl and not sample_ykiho and info_hl.get("first_item"):
            sample_ykiho = info_hl["first_item"].get("ykiho")
            sample_hosp_name = info_hl["first_item"].get("yadmNm")
            print(f"       ↳ 비급여목록에서 샘플 확보: {sample_hosp_name}")
        if not ok_hl:
            all_ok = False

        ok_sido, info_sido = await _probe_hira(
            client,
            "심평원 비급여시도별통계 (getNonPaymentItemSidoCdList)",
            "https://apis.data.go.kr/B551182/nonPaymentDamtInfoService/getNonPaymentItemSidoCdList",
            {"serviceKey": key, "pageNo": 1, "numOfRows": 2},
        )
        print(
            f"[{'PASS' if ok_sido else 'FAIL'}] {info_sido['name']} | {info_sido.get('elapsed_ms')}ms | "
            f"code={info_sido.get('result_code')} | total={info_sido.get('total_count')} "
            f"msg={info_sido.get('result_msg') or info_sido.get('error')}"
        )
        if not ok_sido:
            all_ok = False

        # 2-3. 의료기관별상세정보서비스 v2.8 (전문의 수 + 의료장비 + 세부정보)
        if sample_ykiho:
            for label, op in (
                ("전문과목별 전문의수", "getSpcSbjtSdrInfo2.8"),
                ("의료장비정보", "getMedOftInfo2.8"),
                ("세부정보(진료시간·주차)", "getDtlInfo2.8"),
            ):
                ok_m, info_m = await _probe_hira(
                    client,
                    f"심평원 의료기관상세2.8 {label} ({op})",
                    f"https://apis.data.go.kr/B551182/MadmDtlInfoService2.8/{op}",
                    {"serviceKey": key, "ykiho": sample_ykiho, "pageNo": 1, "numOfRows": 5},
                )
                print(
                    f"[{'PASS' if ok_m else 'FAIL'}] {info_m['name']} | {info_m.get('elapsed_ms')}ms | "
                    f"code={info_m.get('result_code')} | total={info_m.get('total_count')} | "
                    f"keys={info_m.get('sample_keys')}"
                )
                if not ok_m:
                    all_ok = False

            # 2-4. 병원평가정보서비스 (hospAsmInfoService1/getHospAsmInfo1)
            ok_a, info_a = await _probe_hira(
                client,
                "심평원 병원평가정보 (hospAsmInfoService1/getHospAsmInfo1)",
                "https://apis.data.go.kr/B551182/hospAsmInfoService1/getHospAsmInfo1",
                {"serviceKey": key, "ykiho": sample_ykiho, "pageNo": 1, "numOfRows": 5},
            )
            print(
                f"[{'PASS' if ok_a else 'FAIL'}] {info_a['name']} | {info_a.get('elapsed_ms')}ms | "
                f"code={info_a.get('result_code')} | total={info_a.get('total_count')} | "
                f"keys={info_a.get('sample_keys')}"
            )
            if not ok_a:
                all_ok = False

            # 2-5. 비급여 병원상세조회 (sample_ykiho)
            ok_d, info_d = await _probe_hira(
                client,
                "심평원 비급여병원상세 (getNonPaymentItemHospDtlList)",
                "https://apis.data.go.kr/B551182/nonPaymentDamtInfoService/getNonPaymentItemHospDtlList",
                {"serviceKey": key, "ykiho": sample_ykiho, "pageNo": 1, "numOfRows": 3},
            )
            print(
                f"[{'PASS' if ok_d else 'FAIL'}] {info_d['name']} | {info_d.get('elapsed_ms')}ms | "
                f"code={info_d.get('result_code')} | total={info_d.get('total_count')} | "
                f"keys={info_d.get('sample_keys')}"
            )
            if not ok_d:
                all_ok = False

    print("\n=== 검증 종료 ===")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
