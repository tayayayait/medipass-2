"""네이버 지도(NCP Maps Geocoding) + 내장 한국 시군구·지하철역 좌표 정규화기."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import httpx

from medipass.config import DATA_DIR, Settings, get_settings
from medipass.core.cache import TwoTierCache
from medipass.core.models import LocationContext

REGIONS_JSON_PATH = DATA_DIR / "hira_regions_v1.json"
NAVER_GEOCODE_URL = "https://maps.apigw.ntruss.com/map-geocode/v2/geocode"

# 시도명 정규화 사전 (풀네임 → 심평원 sido_cd)
SIDO_ALIASES: dict[str, tuple[str, str]] = {
    "서울": ("110000", "서울"),
    "서울시": ("110000", "서울"),
    "서울특별시": ("110000", "서울"),
    "부산": ("210000", "부산"),
    "부산시": ("210000", "부산"),
    "부산광역시": ("210000", "부산"),
    "인천": ("220000", "인천"),
    "인천시": ("220000", "인천"),
    "인천광역시": ("220000", "인천"),
    "대구": ("230000", "대구"),
    "대구시": ("230000", "대구"),
    "대구광역시": ("230000", "대구"),
    "광주": ("240000", "광주"),
    "광주시": ("240000", "광주"),
    "광주광역시": ("240000", "광주"),
    "대전": ("250000", "대전"),
    "대전시": ("250000", "대전"),
    "대전광역시": ("250000", "대전"),
    "울산": ("260000", "울산"),
    "울산시": ("260000", "울산"),
    "울산광역시": ("260000", "울산"),
    "경기": ("310000", "경기"),
    "경기도": ("310000", "경기"),
    "강원": ("320000", "강원"),
    "강원도": ("320000", "강원"),
    "강원특별자치도": ("320000", "강원"),
    "충북": ("330000", "충북"),
    "충청북도": ("330000", "충북"),
    "충남": ("340000", "충남"),
    "충청남도": ("340000", "충남"),
    "전북": ("350000", "전북"),
    "전라북도": ("350000", "전북"),
    "전북특별자치도": ("350000", "전북"),
    "전남": ("360000", "전남"),
    "전라남도": ("360000", "전남"),
    "경북": ("370000", "경북"),
    "경상북도": ("370000", "경북"),
    "경남": ("380000", "경남"),
    "경상남도": ("380000", "경남"),
    "제주": ("390000", "제주"),
    "제주도": ("390000", "제주"),
    "제주특별자치도": ("390000", "제주"),
    "세종": ("410000", "세종시"),
    "세종시": ("410000", "세종시"),
    "세종특별자치시": ("410000", "세종시"),
}

# 네이버 Geocoding이 역명·랜드마크 키워드를 직접 못 찾을 때 0.1ms 즉시 매칭하는 주요 역/지역 테이블
# (label, sido_nm, sggu_hint, lat, lng)
LANDMARK_TABLE: dict[str, tuple[str, str, str, float, float]] = {
    "판교역": ("경기도 성남시 분당구 판교역", "경기", "성남분당구", 37.394776, 127.111160),
    "판교": ("경기도 성남시 분당구 판교", "경기", "성남분당구", 37.394776, 127.111160),
    "판교아지트": ("경기도 성남시 분당구 카카오 판교 아지트", "경기", "성남분당구", 37.395628, 127.110530),
    "정자역": ("경기도 성남시 분당구 정자역", "경기", "성남분당구", 37.367060, 127.108105),
    "서현역": ("경기도 성남시 분당구 서현역", "경기", "성남분당구", 37.385126, 127.123592),
    "야탑역": ("경기도 성남시 분당구 야탑역", "경기", "성남분당구", 37.411185, 127.128715),
    "미금역": ("경기도 성남시 분당구 미금역", "경기", "성남분당구", 37.350077, 127.108910),
    "분당": ("경기도 성남시 분당구", "경기", "성남분당구", 37.382699, 127.118906),
    "강남역": ("서울특별시 강남구 강남역", "서울", "강남구", 37.497942, 127.027621),
    "역삼역": ("서울특별시 강남구 역삼역", "서울", "강남구", 37.500622, 127.036456),
    "선릉역": ("서울특별시 강남구 선릉역", "서울", "강남구", 37.504503, 127.049008),
    "삼성역": ("서울특별시 강남구 삼성역", "서울", "강남구", 37.508844, 127.063160),
    "압구정": ("서울특별시 강남구 압구정", "서울", "강남구", 37.527072, 127.028461),
    "신논현역": ("서울특별시 서초구 신논현역", "서울", "서초구", 37.504598, 127.025060),
    "교대역": ("서울특별시 서초구 교대역", "서울", "서초구", 37.493415, 127.014080),
    "고속터미널": ("서울특별시 서초구 고속터미널", "서울", "서초구", 37.504914, 127.004915),
    "잠실역": ("서울특별시 송파구 잠실역", "서울", "송파구", 37.513261, 127.100133),
    "잠실": ("서울특별시 송파구 잠실", "서울", "송파구", 37.513261, 127.100133),
    "문정역": ("서울특별시 송파구 문정역", "서울", "송파구", 37.485855, 127.122500),
    "홍대입구역": ("서울특별시 마포구 홍대입구역", "서울", "마포구", 37.557527, 126.924467),
    "홍대": ("서울특별시 마포구 홍대", "서울", "마포구", 37.557527, 126.924467),
    "연남동": ("서울특별시 마포구 연남동", "서울", "마포구", 37.565694, 126.924906),
    "합정역": ("서울특별시 마포구 합정역", "서울", "마포구", 37.549463, 126.913739),
    "공덕역": ("서울특별시 마포구 공덕역", "서울", "마포구", 37.544018, 126.951592),
    "신촌역": ("서울특별시 서대문구 신촌역", "서울", "서대문구", 37.555134, 126.936893),
    "여의도역": ("서울특별시 영등포구 여의도역", "서울", "영등포구", 37.521624, 126.924191),
    "여의도": ("서울특별시 영등포구 여의도", "서울", "영등포구", 37.521624, 126.924191),
    "영등포역": ("서울특별시 영등포구 영등포역", "서울", "영등포구", 37.515504, 126.907628),
    "광화문": ("서울특별시 종로구 광화문", "서울", "종로구", 37.571607, 126.976565),
    "종각역": ("서울특별시 종로구 종각역", "서울", "종로구", 37.570161, 126.982923),
    "을지로입구역": ("서울특별시 중구 을지로입구역", "서울", "중구", 37.566014, 126.982618),
    "명동": ("서울특별시 중구 명동", "서울", "중구", 37.560989, 126.986325),
    "서울역": ("서울특별시 용산구/중구 서울역", "서울", "용산구", 37.554648, 126.972559),
    "용산역": ("서울특별시 용산구 용산역", "서울", "용산구", 37.529849, 126.964561),
    "성수역": ("서울특별시 성동구 성수역", "서울", "성동구", 37.544581, 127.055961),
    "왕십리역": ("서울특별시 성동구 왕십리역", "서울", "성동구", 37.561533, 127.037732),
    "건대입구역": ("서울특별시 광진구 건대입구역", "서울", "광진구", 37.540372, 127.069276),
    "사당역": ("서울특별시 동작구/관악구 사당역", "서울", "동작구", 37.476530, 126.981685),
    "신림역": ("서울특별시 관악구 신림역", "서울", "관악구", 37.484201, 126.929715),
    "신도림역": ("서울특별시 구로구 신도림역", "서울", "구로구", 37.508725, 126.891295),
    "구로디지털단지역": ("서울특별시 구로구 구로디지털단지역", "서울", "구로구", 37.485266, 126.901401),
    "가산디지털단지역": ("서울특별시 금천구 가산디지털단지역", "서울", "금천구", 37.481072, 126.882343),
    "노원역": ("서울특별시 노원구 노원역", "서울", "노원구", 37.655128, 127.061368),
    "목동": ("서울특별시 양천구 목동", "서울", "양천구", 37.526065, 126.864293),
    "마곡": ("서울특별시 강서구 마곡", "서울", "강서구", 37.560183, 126.825448),
    "수원역": ("경기도 수원시 팔달구 수원역", "경기", "수원팔달구", 37.265974, 127.000114),
    "광교": ("경기도 수원시 영통구 광교", "경기", "수원영통구", 37.288618, 127.051636),
    "수지": ("경기도 용인시 수지구", "경기", "용인수지구", 37.322098, 127.097780),
    "죽전": ("경기도 용인시 수지구 죽전", "경기", "용인수지구", 37.324778, 127.107271),
    "일산": ("경기도 고양시 일산동구", "경기", "고양일산동구", 37.658746, 126.774746),
    "동탄": ("경기도 화성시 동탄", "경기", "화성시", 37.200340, 127.095690),
    "송도": ("인천광역시 연수구 송도", "인천", "연수구", 37.386327, 126.643195),
    "부평역": ("인천광역시 부평구 부평역", "인천", "부평구", 37.489493, 126.724805),
    "서면": ("부산광역시 부산진구 서면", "부산", "부산진구", 35.157793, 129.059173),
    "해운대": ("부산광역시 해운대구 해운대", "부산", "해운대구", 35.163114, 129.163551),
    "동대구역": ("대구광역시 동구 동대구역", "대구", "동구", 35.879667, 128.628476),
    "둔산동": ("대전광역시 서구 둔산동", "대전", "서구", 36.351112, 127.385002),
}


def _compact(s: str) -> str:
    return re.sub(r"\s+", "", s).strip()


@lru_cache(maxsize=1)
def load_hira_regions(path: Path | None = None) -> dict[str, Any]:
    target = path or REGIONS_JSON_PATH
    if not target.exists():
        return {"sidos": [], "sggus": []}
    return json.loads(target.read_text(encoding="utf-8"))


def match_hira_region_codes(
    sido_text: str | None,
    sggu_text: str | None,
    raw_query: str = "",
) -> tuple[str, str, str | None, str | None]:
    """시도/시군구 텍스트를 심평원 공식 6자리 (sido_cd, sido_nm, sggu_cd, sggu_nm)으로 매핑한다."""
    regions = load_hira_regions()
    sggus: list[dict[str, str]] = regions.get("sggus", [])

    resolved_sido_cd = ""
    resolved_sido_nm = ""
    if sido_text:
        for k, (cd, nm) in SIDO_ALIASES.items():
            if k in sido_text or sido_text in k:
                resolved_sido_cd, resolved_sido_nm = cd, nm
                break

    # sggu_text 정규화: "성남시 분당구" → "성남분당구"
    sggu_candidates: list[str] = []
    if sggu_text:
        clean = _compact(sggu_text)
        sggu_candidates.append(clean)
        # "성남시분당구" -> "성남분당구"
        sggu_candidates.append(re.sub(r"([가-힣]+)시([가-힣]+구)", r"\1\2", clean))
        # "분당구"만 추출
        gu_match = re.search(r"([가-힣]+구)$", clean)
        if gu_match:
            sggu_candidates.append(gu_match.group(1))
    if raw_query:
        sggu_candidates.append(_compact(raw_query))

    # 시군구 매칭
    filtered_sggus = [g for g in sggus if not resolved_sido_cd or g["sido_cd"] == resolved_sido_cd]
    for cand in sggu_candidates:
        if not cand:
            continue
        # 정확 일치 우선
        for g in filtered_sggus:
            if _compact(g["sggu_nm"]) == cand:
                return g["sido_cd"], g["sido_nm"], g["sggu_cd"], g["sggu_nm"]
        # 포함 일치 (예: "분당구" in "성남분당구", 또는 "성남분당구" in query)
        for g in filtered_sggus:
            gn = _compact(g["sggu_nm"])
            if (len(cand) >= 2 and cand in gn) or (len(gn) >= 2 and gn in cand):
                return g["sido_cd"], g["sido_nm"], g["sggu_cd"], g["sggu_nm"]

    # 시군구 매칭 실패 시 시도만 반환
    if resolved_sido_cd:
        return resolved_sido_cd, resolved_sido_nm, None, None

    # 마지막: raw_query에서 시도 별칭 탐색
    for k, (cd, nm) in sorted(SIDO_ALIASES.items(), key=lambda kv: -len(kv[0])):
        if k in raw_query:
            return cd, nm, None, None

    return "", "", None, None


async def resolve_location(
    query: str,
    *,
    settings: Settings | None = None,
    cache: TwoTierCache | None = None,
    client: httpx.AsyncClient | None = None,
) -> LocationContext | None:
    """자연어 위치(역명·동네·도로명·지번)를 심평원 지역코드 + WGS84 좌표로 변환한다."""
    cleaned = query.strip()
    if not cleaned or len(cleaned) > 120:
        return None

    # "근처", "주변", "인근", "일대" 같은 불용어 제거
    trimmed = re.sub(r"\s*(근처|주변|인근|일대|부근|쪽|앞)\s*$", "", cleaned).strip()
    if not trimmed:
        trimmed = cleaned

    cfg = settings or get_settings()
    cache_key = TwoTierCache.make_key("location", {"q": trimmed})
    if cache is not None:
        cached, _ = cache.get(cache_key)
        if cached:
            return LocationContext.model_validate(cached)

    # 1단계: 내장 주요 역/랜드마크 즉시 매칭 (네이버 Geocoding은 역명 키워드를 못 찾는 경우가 많음)
    norm_trimmed = _compact(trimmed)
    for kw, (label, sido_nm, sggu_hint, lat, lng) in sorted(
        LANDMARK_TABLE.items(), key=lambda kv: -len(kv[0])
    ):
        if kw == norm_trimmed or (len(kw) >= 2 and kw in norm_trimmed):
            # 만약 상세 도로명/번지 주소라면 네이버 Geocoding을 우선 사용
            has_street_number = bool(re.search(r"\d+(-\d+)?(\s|$)", trimmed))
            if not has_street_number:
                sc, sn, gc, gn = match_hira_region_codes(sido_nm, sggu_hint, trimmed)
                if sc:
                    ctx = LocationContext(
                        original_query=cleaned,
                        resolved_label=label,
                        sido_cd=sc,
                        sido_nm=sn,
                        sggu_cd=gc,
                        sggu_nm=gn,
                        lat=lat,
                        lng=lng,
                        source="landmark_table",
                    )
                    if cache is not None:
                        cache.set(cache_key, "location", ctx.model_dump(mode="json"))
                    return ctx

    # 2단계: 네이버 클라우드 플랫폼 Geocoding API (실시간 주소·동네 → 좌표 + 행정구역)
    if cfg.has_naver_map_key():
        owns_client = client is None
        http_client = client or httpx.AsyncClient(timeout=cfg.http_timeout_seconds)
        try:
            resp = await http_client.get(
                NAVER_GEOCODE_URL,
                headers={
                    "x-ncp-apigw-api-key-id": cfg.ncp_map_client_id.get_secret_value(),
                    "x-ncp-apigw-api-key": cfg.ncp_map_client_secret.get_secret_value(),
                    "Accept": "application/json",
                },
                params={"query": trimmed},
            )
            if resp.status_code == 200:
                addresses = resp.json().get("addresses") or []
                if addresses:
                    top = addresses[0]
                    elems = {
                        e["types"][0]: e.get("longName", "")
                        for e in top.get("addressElements", [])
                        if e.get("types")
                    }
                    sido_raw = elems.get("SIDO", "")
                    sggu_raw = elems.get("SIGUGUN", "")
                    sc, sn, gc, gn = match_hira_region_codes(sido_raw, sggu_raw, trimmed)
                    if sc:
                        ctx = LocationContext(
                            original_query=cleaned,
                            resolved_label=top.get("roadAddress") or top.get("jibunAddress") or trimmed,
                            sido_cd=sc,
                            sido_nm=sn,
                            sggu_cd=gc,
                            sggu_nm=gn,
                            lat=float(top["y"]) if top.get("y") else None,
                            lng=float(top["x"]) if top.get("x") else None,
                            source="naver_geocode",
                        )
                        if cache is not None:
                            cache.set(cache_key, "location", ctx.model_dump(mode="json"))
                        return ctx
        except httpx.HTTPError:
            pass
        finally:
            if owns_client:
                await http_client.aclose()

    # 3단계: 내장 심평원 공식 시군구 테이블 직접 폴백 (네트워크 불필요, 0.1ms)
    sc, sn, gc, gn = match_hira_region_codes(None, trimmed, trimmed)
    if sc:
        label = f"{sn} {gn}".strip() if gn else sn
        ctx = LocationContext(
            original_query=cleaned,
            resolved_label=label,
            sido_cd=sc,
            sido_nm=sn,
            sggu_cd=gc,
            sggu_nm=gn,
            lat=None,
            lng=None,
            source="region_table",
        )
        if cache is not None:
            cache.set(cache_key, "location", ctx.model_dump(mode="json"))
        return ctx

    return None
