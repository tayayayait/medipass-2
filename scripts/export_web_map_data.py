"""전국 병원비 네이버 지도용 정적 데이터(web/public/hospitals_map.json) 생성 스크립트.

데이터 출처 (100% 공식 공공데이터 + 네이버 클라우드 플랫폼 Geocoding):
1. data/nationwide_hira_snapshot.json — 전국 17개 시도 10대 비급여 공시가 (10,226건)
2. data/silson24_index.json — 보험개발원 실손24 전산청구 참여기관 (59,329개 · 공식 주소)
3. data/koiha_acute_index.json — 의료기관평가인증원 급성기 병원 인증기관 (405개 · 공식 주소)
4. data/cache.sqlite & data/knowledge_packs/KB2_*.md — 심평원 상세 주소·전화번호·기수집 좌표
5. Naver Cloud Platform Maps Geocoding v2 — 주소 → 정확한 WGS84 건물 좌표 (SQLite 영구 캐시)

실행:
  uv run python scripts/export_web_map_data.py
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any

import httpx

from medipass.config import DATA_DIR, get_settings

ROOT_DIR = Path(__file__).resolve().parents[1]
NAVER_GEOCODE_URL = "https://maps.apigw.ntruss.com/map-geocode/v2/geocode"
GEO_CACHE_DB = DATA_DIR / "cache.sqlite"

SPECIAL_HOSP_KEYWORDS = (
    "국군",
    "경찰병원",
    "보훈병원",
    "교도소",
    "구치소",
    "국립소록도",
    "국립마산",
    "국립목포",
    "국립공주",
    "국립나주",
    "국립부곡",
    "국립춘천",
    "국립법무",
)

SHORT_ITEM_NAMES: dict[str, str] = {
    "HE1110000": "허리 MRI",
    "HE1090000": "목 MRI",
    "HE1200000": "무릎 MRI",
    "HE1010001": "뇌 MRI",
    "MX1220000": "도수치료",
    "SZ0840000": "체외충격파",
    "MY1430000": "증식치료 (프롤로)",
    "3Z5200303": "대상포진 (싱그릭스)",
    "EA0010000": "수면내시경 진정료",
    "3Z5201005": "HPV 백신 (가다실9)",
}

SIDO_CENTERS: dict[str, tuple[float, float]] = {
    "서울": (37.5665, 126.9780),
    "경기": (37.4138, 127.5183),
    "인천": (37.4563, 126.7052),
    "강원": (37.8228, 128.1555),
    "충북": (36.6357, 127.4917),
    "충남": (36.5184, 126.8000),
    "대전": (36.3504, 127.3845),
    "세종": (36.4801, 127.2890),
    "전북": (35.7175, 127.1530),
    "전남광주": (35.1595, 126.8526),
    "광주": (35.1595, 126.8526),
    "전남": (34.8161, 126.4629),
    "대구": (35.8714, 128.6014),
    "경북": (36.4919, 128.8889),
    "부산": (35.1796, 129.0756),
    "울산": (35.5384, 129.3114),
    "경남": (35.2383, 128.6922),
    "제주": (33.4996, 126.5312),
}

SIDO_PREFIX_MAP: dict[str, str] = {
    "서울": "서울",
    "경기": "경기",
    "인천": "인천",
    "강원": "강원",
    "충북": "충북",
    "충청북": "충북",
    "충남": "충남",
    "충청남": "충남",
    "대전": "대전",
    "세종": "세종",
    "전북": "전북",
    "전라북": "전북",
    "광주": "광주",
    "전남": "전남",
    "전라남": "전남",
    "대구": "대구",
    "경북": "경북",
    "경상북": "경북",
    "부산": "부산",
    "울산": "울산",
    "경남": "경남",
    "경상남": "경남",
    "제주": "제주",
}


def _to_int(val: Any, default: int = 0) -> int:
    try:
        return int(float(str(val).strip()))
    except (TypeError, ValueError):
        return default


def _norm_name(name: str) -> str:
    return "".join(ch for ch in (name or "") if ch.isalnum()).lower()


def _sido_from_addr(addr: str, fallback: str) -> str:
    a = (addr or "").strip()
    for prefix, norm in SIDO_PREFIX_MAP.items():
        if a.startswith(prefix):
            return norm
    fb = (fallback or "").strip()
    return "세종" if fb == "세종시" else fb


def _clean_addr_for_geocode(addr: str) -> str:
    """괄호 뒤 부가 병원명/층수 등을 제거해 네이버 Geocoding 적중률을 높인다."""
    cleaned = re.sub(r"\s*\([^)]*\).*$", "", addr or "").strip()
    cleaned = re.sub(r",.*$", "", cleaned).strip()
    return cleaned or (addr or "").strip()


def _extract_kb_phones_and_addrs() -> tuple[dict[str, str], dict[str, str]]:
    """KB2 마크다운 파일에서 이미 검증된 전화번호·주소를 보조 추출한다."""
    phones: dict[str, str] = {}
    addrs: dict[str, str] = {}
    phone_re = re.compile(r"\b(0\d{1,2}-\d{3,4}-\d{4})\b")
    kb_dir = DATA_DIR / "knowledge_packs"
    if not kb_dir.exists():
        return phones, addrs

    for md in kb_dir.glob("KB2_*.md"):
        for line in md.read_text(encoding="utf-8").splitlines():
            if not line.startswith("|") or line.startswith("|---") or "병원명" in line:
                continue
            cols = [c.strip() for c in line.strip("|").split("|")]
            if len(cols) < 4:
                continue
            raw_name = re.sub(r"\*+", "", cols[0]).strip()
            key = _norm_name(raw_name)
            if not key:
                continue
            for col in cols[1:]:
                m = phone_re.search(col)
                if m and key not in phones:
                    phones[key] = m.group(1)
                if (
                    any(k in col for k in ("시 ", "구 ", "군 ", "로 ", "길 "))
                    and len(col) >= 8
                    and key not in addrs
                    and not col.startswith("http")
                ):
                    addrs[key] = col
    return phones, addrs


def _load_geo_cache() -> dict[str, tuple[float, float]]:
    cached: dict[str, tuple[float, float]] = {}
    if not GEO_CACHE_DB.exists():
        return cached
    con = sqlite3.connect(GEO_CACHE_DB)
    try:
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS geocode_map_cache (
                addr_query TEXT PRIMARY KEY,
                lat REAL NOT NULL,
                lng REAL NOT NULL,
                road_addr TEXT NOT NULL DEFAULT ''
            )
            """
        )
        for q, lat, lng in con.execute("SELECT addr_query, lat, lng FROM geocode_map_cache").fetchall():
            cached[q] = (float(lat), float(lng))
    finally:
        con.close()
    return cached


def _save_geo_cache(rows: list[tuple[str, float, float, str]]) -> None:
    if not rows:
        return
    con = sqlite3.connect(GEO_CACHE_DB)
    try:
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS geocode_map_cache (
                addr_query TEXT PRIMARY KEY,
                lat REAL NOT NULL,
                lng REAL NOT NULL,
                road_addr TEXT NOT NULL DEFAULT ''
            )
            """
        )
        con.executemany(
            "INSERT OR REPLACE INTO geocode_map_cache (addr_query, lat, lng, road_addr) VALUES (?, ?, ?, ?)",
            rows,
        )
        con.commit()
    finally:
        con.close()


async def _batch_naver_geocode(
    queries: list[str],
    client_id: str,
    client_secret: str,
    cached: dict[str, tuple[float, float]],
) -> dict[str, tuple[float, float]]:
    todo = [q for q in queries if q and q not in cached]
    if not todo:
        print(f"    네이버 Geocoding 캐시 100% 히트 ({len(queries)}건)")
        return cached

    print(f"    네이버 Geocoding 신규 조회: {len(todo):,}건 (기캐시 {len(queries) - len(todo):,}건)")
    headers = {
        "X-NCP-APIGW-API-KEY-ID": client_id,
        "X-NCP-APIGW-API-KEY": client_secret,
        "Accept": "application/json",
    }
    sem = asyncio.Semaphore(18)
    new_rows: list[tuple[str, float, float, str]] = []

    async def geocode_one(client: httpx.AsyncClient, raw_q: str) -> None:
        candidates = [raw_q]
        cleaned = _clean_addr_for_geocode(raw_q)
        if cleaned != raw_q:
            candidates.append(cleaned)
        async with sem:
            for cand in candidates:
                try:
                    resp = await client.get(NAVER_GEOCODE_URL, headers=headers, params={"query": cand}, timeout=8.0)
                    if resp.status_code != 200:
                        continue
                    addrs = resp.json().get("addresses") or []
                    if not addrs:
                        continue
                    top = addrs[0]
                    lat = float(top["y"])
                    lng = float(top["x"])
                    if 32.5 <= lat <= 39.0 and 124.5 <= lng <= 132.0:
                        lat_r, lng_r = round(lat, 5), round(lng, 5)
                        cached[raw_q] = (lat_r, lng_r)
                        new_rows.append((raw_q, lat_r, lng_r, str(top.get("roadAddress") or "")))
                        return
                except Exception:
                    continue

    async with httpx.AsyncClient(follow_redirects=True) as client:
        await asyncio.gather(*(geocode_one(client, q) for q in todo))

    _save_geo_cache(new_rows)
    print(f"    네이버 Geocoding 성공: +{len(new_rows):,}건 (총 좌표 {len(cached):,}건)")
    return cached


def _quantile(sorted_vals: list[int], q: float) -> int:
    if not sorted_vals:
        return 0
    idx = max(0, min(len(sorted_vals) - 1, int(round((len(sorted_vals) - 1) * q))))
    return sorted_vals[idx]


def export_map_data() -> Path:
    settings = get_settings()
    ncp_id = (os.environ.get("NCP_MAP_CLIENT_ID") or settings.ncp_map_client_id.get_secret_value()).strip()
    ncp_secret = (os.environ.get("NCP_MAP_CLIENT_SECRET") or settings.ncp_map_client_secret.get_secret_value()).strip()
    if not ncp_id or not ncp_secret:
        raise RuntimeError("NCP_MAP_CLIENT_ID 및 NCP_MAP_CLIENT_SECRET 환경변수가 필요합니다.")

    snapshot = json.loads((DATA_DIR / "nationwide_hira_snapshot.json").read_text(encoding="utf-8"))
    silson24_raw = json.loads((DATA_DIR / "silson24_index.json").read_text(encoding="utf-8"))
    koiha_raw = json.loads((DATA_DIR / "koiha_acute_index.json").read_text(encoding="utf-8"))
    kb_phones, kb_addrs = _extract_kb_phones_and_addrs()

    # Build fast lookup maps for addresses & flags
    s24_by_ykiho: dict[str, dict[str, Any]] = {}
    s24_by_name: dict[str, dict[str, Any]] = {}
    for x in silson24_raw:
        y = str(x.get("ykiho") or "").strip()
        if y:
            s24_by_ykiho[y] = x
        nm_k = _norm_name(str(x.get("yadm_nm") or ""))
        if nm_k and nm_k not in s24_by_name and x.get("address"):
            s24_by_name[nm_k] = x

    koiha_by_name: dict[str, dict[str, Any]] = {}
    for x in koiha_raw:
        nm_k = _norm_name(str(x.get("instt_nm") or ""))
        if nm_k:
            koiha_by_name[nm_k] = x

    # Also pull any cached HIRA details (addr, tel) from cache.sqlite
    cache_addrs: dict[str, str] = {}
    if GEO_CACHE_DB.exists():
        con = sqlite3.connect(GEO_CACHE_DB)
        try:
            for (pj,) in con.execute(
                "SELECT payload_json FROM api_cache WHERE namespace IN ('hira_eqp', 'hira_asm')"
            ).fetchall():
                try:
                    obj = json.loads(pj)
                    for it in obj.get("items") or []:
                        nm = _norm_name(str(it.get("yadmNm") or ""))
                        ad = str(it.get("addr") or "").strip()
                        if nm and ad and nm not in cache_addrs:
                            cache_addrs[nm] = ad
                except Exception:
                    continue
        finally:
            con.close()

    print("1/3 전국 비급여 스냅샷 병원 주소 매칭 중...")
    raw_hospitals: dict[str, dict[str, Any]] = {}
    item_full_names: dict[str, str] = {}

    for entry in snapshot.get("entries", {}).values():
        if not isinstance(entry, dict):
            continue
        item_cd = str(entry.get("item_cd") or "").strip()
        item_nm = str(entry.get("item_nm") or "").strip()
        if item_cd and item_nm:
            item_full_names[item_cd] = item_nm
        for h in entry.get("hospitals") or []:
            ykiho = str(h.get("ykiho") or "").strip()
            if not ykiho:
                continue
            min_p = _to_int(h.get("min_prc_krw"), 0)
            max_p = _to_int(h.get("max_prc_krw"), 0)
            rep_p = min_p if min_p > 0 else max_p
            if rep_p <= 0:
                continue

            if ykiho not in raw_hospitals:
                name = str(h.get("yadm_nm") or "").strip()
                nm_k = _norm_name(name)
                s24_rec = s24_by_ykiho.get(ykiho) or s24_by_name.get(nm_k)
                koiha_rec = koiha_by_name.get(nm_k)
                addr = (
                    (str(s24_rec.get("address") or "").strip() if s24_rec else "")
                    or (str(koiha_rec.get("instt_adres") or "").strip() if koiha_rec else "")
                    or cache_addrs.get(nm_k, "")
                    or kb_addrs.get(nm_k, "")
                )
                sido_nm = _sido_from_addr(addr, str(h.get("sido_nm") or ""))
                sggu_nm = str(h.get("sggu_nm") or "").strip()
                raw_hospitals[ykiho] = {
                    "n": name,
                    "t": str(h.get("cl_cd_nm") or "").strip(),
                    "sd": sido_nm,
                    "sg": sggu_nm,
                    "a": addr,
                    "p": kb_phones.get(nm_k, ""),
                    "s24": 1 if s24_by_ykiho.get(ykiho) else 0,
                    "kh": 1 if (koiha_rec and koiha_rec.get("compt_sttus") == "인증") else 0,
                    "sp": 1 if any(kw in name for kw in SPECIAL_HOSP_KEYWORDS) else 0,
                    "pr": {},
                }
            prev = raw_hospitals[ykiho]["pr"].get(item_cd)
            if prev is None or rep_p < prev[0]:
                raw_hospitals[ykiho]["pr"][item_cd] = [min_p or rep_p, max_p or rep_p]

    # Geocode all unique non-empty addresses via Naver Maps Geocoding v2
    unique_addrs = sorted({h["a"] for h in raw_hospitals.values() if h["a"]})
    print(f"    고유 병원 {len(raw_hospitals):,}개 중 공식 주소 확보: {len(unique_addrs):,}개")

    print("2/3 네이버 클라우드 플랫폼 Geocoding v2 좌표 변환 중...")
    geo_cache = _load_geo_cache()
    geo_cache = asyncio.run(_batch_naver_geocode(unique_addrs, ncp_id, ncp_secret, geo_cache))

    item_prices: dict[str, list[int]] = defaultdict(list)
    sido_item_prices: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    sido_counts: dict[str, int] = defaultdict(int)
    sido_lat_acc: dict[str, list[float]] = defaultdict(list)
    sido_lng_acc: dict[str, list[float]] = defaultdict(list)

    hospitals_list: list[dict[str, Any]] = []
    total_offers = 0
    skipped = 0

    for rec in sorted(raw_hospitals.values(), key=lambda x: (x["sd"], x["sg"], x["n"])):
        coord = geo_cache.get(rec["a"])
        if not coord:
            skipped += 1
            continue
        lat, lng = coord
        sido_nm = rec["sd"]
        sido_counts[sido_nm] += 1
        sido_lat_acc[sido_nm].append(lat)
        sido_lng_acc[sido_nm].append(lng)

        for item_cd, (p_min, _p_max) in rec["pr"].items():
            total_offers += 1
            if not rec["sp"]:
                item_prices[item_cd].append(p_min)
                sido_item_prices[sido_nm][item_cd].append(p_min)

        hospitals_list.append(
            {
                "id": len(hospitals_list) + 1,
                "n": rec["n"],
                "t": rec["t"],
                "sd": sido_nm,
                "sg": rec["sg"],
                "a": rec["a"],
                "p": rec["p"],
                "la": lat,
                "ln": lng,
                "s24": rec["s24"],
                "kh": rec["kh"],
                "sp": rec["sp"],
                "pr": rec["pr"],
            }
        )

    ordered_item_cds = [cd for cd in SHORT_ITEM_NAMES if cd in item_prices] + [
        cd for cd in sorted(item_prices) if cd not in SHORT_ITEM_NAMES
    ]
    items_meta: list[dict[str, Any]] = []
    for cd in ordered_item_cds:
        vals = sorted(item_prices[cd])
        if not vals:
            continue
        items_meta.append(
            {
                "cd": cd,
                "nm": SHORT_ITEM_NAMES.get(cd, item_full_names.get(cd, cd)),
                "full": item_full_names.get(cd, cd),
                "cnt": len(vals),
                "avg": round(statistics.mean(vals)),
                "med": round(statistics.median(vals)),
                "p25": _quantile(vals, 0.25),
                "p75": _quantile(vals, 0.75),
                "min": vals[0],
                "max": vals[-1],
            }
        )

    sidos_meta: list[dict[str, Any]] = []
    for sd, cnt in sorted(sido_counts.items(), key=lambda x: -x[1]):
        center = SIDO_CENTERS.get(sd)
        lat = center[0] if center else round(statistics.mean(sido_lat_acc[sd]), 4)
        lng = center[1] if center else round(statistics.mean(sido_lng_acc[sd]), 4)
        sidos_meta.append(
            {
                "nm": sd,
                "la": lat,
                "ln": lng,
                "cnt": cnt,
                "avgs": {cd: round(statistics.mean(v)) for cd, v in sido_item_prices[sd].items() if v},
                "mins": {cd: min(v) for cd, v in sido_item_prices[sd].items() if v},
                "cnts": {cd: len(v) for cd, v in sido_item_prices[sd].items() if v},
            }
        )

    payload = {
        "updated_date": snapshot.get("collected_date") or "2026-12-06",
        "source": "건강보험심사평가원 비급여 · 보험개발원 실손24 · 의료기관평가인증원 · 네이버 지도 Geocoding",
        "total_hospitals": len(hospitals_list),
        "total_offers": total_offers,
        "items": items_meta,
        "sidos": sidos_meta,
        "hospitals": hospitals_list,
    }

    out_path = ROOT_DIR / "web" / "public" / "hospitals_map.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    size_kb = out_path.stat().st_size / 1024
    print(
        f"3/3 저장 완료: {out_path} ({size_kb:.1f} KB) | "
        f"좌표 확정 병원 {len(hospitals_list):,}곳 · 가격 {total_offers:,}건 · 17개 시도 중 {len(sidos_meta)}개 커버 · 미매칭 {skipped}건"
    )
    return out_path


if __name__ == "__main__":
    export_map_data()
