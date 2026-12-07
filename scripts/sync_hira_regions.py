"""Phase 1: 심평원 공식 시도코드(sidoCd)·시군구코드(sgguCd) 마스터 추출 스크립트.

getNonPaymentItemHospList2(도수치료 MX1220000, 상급병실 1인실 ABZ010001)에서
전국 의료기관의 (sidoCd, sidoCdNm, sgguCd, sgguCdNm) 조합을 수집해
data/hira_regions_v1.json으로 저장합니다.
"""

from __future__ import annotations

import asyncio
import json
import sys
from typing import Any

import httpx

from medipass.config import DATA_DIR, get_settings
from medipass.core.xml_utils import parse_public_api_payload

URL = "https://apis.data.go.kr/B551182/nonPaymentDamtInfoService/getNonPaymentItemHospList2"
OUT_PATH = DATA_DIR / "hira_regions_v1.json"

# 시도코드 → 비급여 시도별 통계 응답 필드 접미사 매핑 (getNonPaymentItemSidoCdList 기준)
SIDO_STAT_SUFFIX: dict[str, str] = {
    "110000": "Sl",      # 서울
    "210000": "Ps",      # 부산
    "220000": "Ich",     # 인천
    "230000": "Tg",      # 대구
    "240000": "Kw",      # 광주
    "250000": "Dj",      # 대전
    "260000": "Usn",     # 울산
    "310000": "Kyg",     # 경기
    "320000": "Kaw",     # 강원
    "330000": "Ccbk",    # 충북
    "340000": "Ccn",     # 충남
    "350000": "Clb",     # 전북
    "360000": "Cln",     # 전남
    "370000": "Ksb",     # 경북
    "380000": "Ksn",     # 경남
    "390000": "Chj",     # 제주
    "410000": "Sejong",  # 세종
}


async def _fetch_regions_for_item(
    client: httpx.AsyncClient,
    key: str,
    item_cd: str,
    max_pages: int = 8,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for page in range(1, max_pages + 1):
        parsed = None
        for attempt in range(4):
            try:
                r = await client.get(
                    URL,
                    params={"serviceKey": key, "itemCd": item_cd, "pageNo": page, "numOfRows": 500},
                )
                r.raise_for_status()
                cand = parse_public_api_payload(r.text)
                if cand["result_code"] in ("00", "0"):
                    parsed = cand
                    break
                if cand["result_code"] in ("99", "01", "02", "05"):
                    await asyncio.sleep(1.5 * (attempt + 1))
                    continue
                break
            except httpx.HTTPError:
                await asyncio.sleep(1.5 * (attempt + 1))
        if not parsed or not parsed["items"]:
            break
        rows.extend(parsed["items"])
        print(f"  · itemCd={item_cd} p.{page}: 누적 {len(rows)}/{parsed['total_count']}건")
        if len(rows) >= parsed["total_count"] or len(parsed["items"]) < 500:
            break
        await asyncio.sleep(0.3)
    return rows


async def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    key = get_settings().data_go_kr_api_key.get_secret_value()
    sidos: dict[str, dict[str, Any]] = {}
    sggus: dict[str, dict[str, str]] = {}

    async with httpx.AsyncClient(timeout=30.0) as client:
        for item_cd in ("MX1220000", "ABZ010001"):
            items = await _fetch_regions_for_item(client, key, item_cd, max_pages=10)
            for it in items:
                sc = str(it.get("sidoCd", "")).strip()
                sn = str(it.get("sidoCdNm", "")).strip()
                gc = str(it.get("sgguCd", "")).strip()
                gn = str(it.get("sgguCdNm", "")).strip()
                if sc and sn:
                    sidos[sc] = {
                        "sido_cd": sc,
                        "sido_nm": sn,
                        "stat_suffix": SIDO_STAT_SUFFIX.get(sc, ""),
                    }
                if gc and gn and sc:
                    sggus[gc] = {
                        "sggu_cd": gc,
                        "sggu_nm": gn,
                        "sido_cd": sc,
                        "sido_nm": sn,
                    }

    # 세종시 보강 (기관 수가 적어 누락될 수 있음)
    sidos.setdefault("410000", {"sido_cd": "410000", "sido_nm": "세종시", "stat_suffix": "Sejong"})

    payload = {
        "schema_version": "1.0.0",
        "sido_count": len(sidos),
        "sggu_count": len(sggus),
        "sidos": sorted(sidos.values(), key=lambda x: x["sido_cd"]),
        "sggus": sorted(sggus.values(), key=lambda x: x["sggu_cd"]),
    }
    OUT_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[DONE] {OUT_PATH.name} 저장 완료: 시도={len(sidos)}개, 시군구={len(sggus)}개")
    # 분당구·강남구·마포구 샘플 출력
    for kw in ("분당", "강남", "마포", "해운대", "수지"):
        matches = [g for g in sggus.values() if kw in g["sggu_nm"]]
        print(f"  샘플[{kw}]: {matches}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
