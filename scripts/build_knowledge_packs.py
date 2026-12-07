"""Stage 2 배치 생성 CLI: Be My Agent `Knowledge` 업로드용 KB-1 ~ KB-3 데이터팩 생성 및 자동 검증.

사용법:
    uv run python scripts/build_knowledge_packs.py
    uv run python scripts/build_knowledge_packs.py --mode cache-only
    uv run python scripts/build_knowledge_packs.py --mode live --refresh-enrichment
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import sys
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx

from medipass.config import DATA_DIR, get_settings
from medipass.core.cache import TwoTierCache
from medipass.core.catalog import get_benchmark_stats, resolve_nonpayment_item
from medipass.core.hira_client import (
    ASM_GRADE_LABELS,
    HiraClient,
    _format_transit_summary,
    _parse_operating_hours,
    _to_int,
)
from medipass.core.knowledge_builder import (
    Kb2ComboBundle,
    Kb2HospitalRecord,
    default_knowledge_output_dir,
    generate_kb1_catalog_files,
    generate_kb2_files,
    generate_kb2_nationwide_files,
    generate_kb3_policy_files,
    validate_knowledge_dir,
)
from medipass.core.models import (
    EvaluationGrade,
    HospitalExtendedDetail,
    HospitalPriceOffer,
    HospitalQualityProfile,
    HospitalVerifiedEntry,
    NonPaymentBenchmark,
)
from medipass.core.pipeline import compute_value_score, is_restricted_hospital
from medipass.core.public_enrichment import (
    KoihaAccreditationClient,
    KoihaIndex,
    Silson24Client,
    Silson24Index,
    build_enrichment_summary,
)
from medipass.core.xml_utils import haversine_meters


@dataclass(frozen=True)
class TargetCombo:
    slug: str
    region_label: str
    region_aliases: tuple[str, ...]
    anchor_label: str
    anchor_lat: float
    anchor_lng: float
    sido_cd: str
    sido_nm: str
    sggu_cd: str
    sggu_nm: str
    treatment_query: str


# 전국 주요 생활권(수도권 핵심 구 + 5대 광역시 대표) × 고빈도 비급여 매트릭스
TARGET_COMBOS: tuple[TargetCombo, ...] = (
    # 1. 성남시 분당구 (판교역)
    TargetCombo("bundang_lumbar_mri", "경기 성남시 분당구", ("판교역", "분당", "서현역", "정자역", "야탑역"), "판교역", 37.3947, 127.1112, "310000", "경기", "310403", "성남분당구", "허리 MRI"),
    TargetCombo("bundang_knee_mri", "경기 성남시 분당구", ("판교역", "분당", "서현역", "정자역"), "판교역", 37.3947, 127.1112, "310000", "경기", "310403", "성남분당구", "무릎 MRI"),
    TargetCombo("bundang_dosu", "경기 성남시 분당구", ("판교역", "분당", "서현역", "정자역"), "판교역", 37.3947, 127.1112, "310000", "경기", "310403", "성남분당구", "도수치료"),
    TargetCombo("bundang_eswt", "경기 성남시 분당구", ("판교역", "분당", "서현역"), "판교역", 37.3947, 127.1112, "310000", "경기", "310403", "성남분당구", "체외충격파"),
    # 2. 서울 강남구 (강남역)
    TargetCombo("gangnam_dosu", "서울 강남구", ("강남역", "역삼동", "선릉역", "삼성역", "신논현역"), "강남역", 37.4979, 127.0276, "110000", "서울", "110001", "강남구", "도수치료"),
    TargetCombo("gangnam_prolo", "서울 강남구", ("강남역", "역삼동", "선릉역", "강남"), "강남역", 37.4979, 127.0276, "110000", "서울", "110001", "강남구", "증식치료"),
    TargetCombo("gangnam_lumbar_mri", "서울 강남구", ("강남역", "역삼동", "삼성역", "강남"), "강남역", 37.4979, 127.0276, "110000", "서울", "110001", "강남구", "허리 MRI"),
    TargetCombo("gangnam_eswt", "서울 강남구", ("강남역", "역삼동", "선릉역", "강남"), "강남역", 37.4979, 127.0276, "110000", "서울", "110001", "강남구", "체외충격파"),
    # 3. 서울 송파구 (잠실역)
    TargetCombo("songpa_eswt", "서울 송파구", ("잠실역", "잠실", "송파", "석촌역"), "잠실역", 37.5133, 127.1001, "110000", "서울", "110018", "송파구", "체외충격파"),
    TargetCombo("songpa_dosu", "서울 송파구", ("잠실역", "잠실", "송파"), "잠실역", 37.5133, 127.1001, "110000", "서울", "110018", "송파구", "도수치료"),
    TargetCombo("songpa_lumbar_mri", "서울 송파구", ("잠실역", "잠실", "송파"), "잠실역", 37.5133, 127.1001, "110000", "서울", "110018", "송파구", "허리 MRI"),
    # 4. 서울 마포구 (홍대입구·공덕역)
    TargetCombo("mapo_shingrix", "서울 마포구", ("마포구", "홍대입구역", "공덕역", "합정역", "신촌"), "공덕역", 37.5432, 126.9516, "110000", "서울", "110009", "마포구", "대상포진"),
    TargetCombo("mapo_dosu", "서울 마포구", ("마포구", "홍대입구역", "공덕역", "합정역"), "공덕역", 37.5432, 126.9516, "110000", "서울", "110009", "마포구", "도수치료"),
    # 5. 서울 영등포구 (여의도역) & 종로구 (광화문·종각역)
    TargetCombo("yeongdeungpo_endoscopy", "서울 영등포구", ("여의도역", "영등포", "당산역", "문래역"), "여의도역", 37.5216, 126.9242, "110000", "서울", "110013", "영등포구", "수면내시경"),
    TargetCombo("jongno_endoscopy", "서울 종로구", ("종로구", "광화문역", "종각역", "혜화역"), "광화문역", 37.5710, 126.9769, "110000", "서울", "110016", "종로구", "수면내시경"),
    # 6. 경기 용인시 수지구 (수지구청역)
    TargetCombo("suji_dosu", "경기 용인시 수지구", ("용인 수지", "수지구청역", "죽전역", "성복역"), "수지구청역", 37.3227, 127.0954, "310000", "경기", "312002", "용인수지구", "도수치료"),
    # 7. 광역시 대표: 부산 해운대구 · 대구 수성구 · 대전 서구 · 인천 연수구
    TargetCombo("busan_haeundae_dosu", "부산 해운대구", ("부산 해운대", "해운대역", "센텀시티역", "장산역"), "해운대역", 35.1631, 129.1586, "210000", "부산", "210009", "부산해운대구", "도수치료"),
    TargetCombo("busan_haeundae_mri", "부산 해운대구", ("부산 해운대", "해운대역", "센텀시티역"), "해운대역", 35.1631, 129.1586, "210000", "부산", "210009", "부산해운대구", "허리 MRI"),
    TargetCombo("daegu_suseong_mri", "대구 수성구", ("대구 수성구", "범어역", "수성구청역"), "범어역", 35.8590, 128.6258, "230000", "대구", "230006", "대구수성구", "허리 MRI"),
    TargetCombo("daejeon_seo_mri", "대전 서구", ("대전 서구", "둔산동", "시청역", "정부청사역"), "대전 시청역", 36.3512, 127.3865, "250000", "대전", "250003", "대전서구", "허리 MRI"),
)


def _read_cached_combo_index(cache_db: Path) -> dict[tuple[str, str, str], tuple[list[dict[str, Any]], str]]:
    """로컬 `cache.sqlite`에서 이미 수집된 비급여 병원 목록과 원 수집일을 읽는다."""
    out: dict[tuple[str, str, str], tuple[list[dict[str, Any]], str]] = {}
    if not cache_db.exists():
        return out
    with sqlite3.connect(cache_db) as conn:
        rows = conn.execute(
            "SELECT payload_json, created_at FROM api_cache WHERE namespace = 'hira_nonpay_hosp' ORDER BY created_at DESC"
        ).fetchall()
    for payload_json, created_at in rows:
        data = json.loads(payload_json)
        items = data.get("items") or []
        if not items:
            continue
        first = items[0]
        key = (
            str(first.get("sidoCd") or "").strip(),
            str(first.get("sgguCd") or "").strip(),
            str(first.get("npayCd") or "").strip(),
        )
        if key not in out:
            cdate = datetime.fromtimestamp(float(created_at), tz=UTC).strftime("%Y-%m-%d")
            out[key] = (items, cdate)
    return out


def _build_quality_from_cache(
    cache: TwoTierCache,
    *,
    ykiho: str,
    yadm_nm: str,
    target_depts: list[str],
    req_equip: str | None,
    ref_lat: float,
    ref_lng: float,
) -> tuple[HospitalQualityProfile, HospitalExtendedDetail | None]:
    """외부 API 장애·캐시 전용 모드 시 `cache.sqlite`의 저장 스냅샷으로 품질 프로필을 복원한다."""
    base_p = {"ykiho": ykiho, "pageNo": 1, "numOfRows": 50}
    spec_data, _ = cache.get(TwoTierCache.make_key("hira_spec", base_p), allow_stale=True)
    equip_data, _ = cache.get(TwoTierCache.make_key("hira_equip", base_p), allow_stale=True)
    dtl_data, _ = cache.get(
        TwoTierCache.make_key("hira_dtl", {"ykiho": ykiho, "pageNo": 1, "numOfRows": 5}),
        allow_stale=True,
    )
    eqp_data, _ = cache.get(
        TwoTierCache.make_key("hira_eqp", {"ykiho": ykiho, "pageNo": 1, "numOfRows": 5}),
        allow_stale=True,
    )
    asm_data, _ = cache.get(
        TwoTierCache.make_key("hira_asm", {"ykiho": ykiho, "pageNo": 1, "numOfRows": 5}),
        allow_stale=True,
    )
    tr_data, _ = cache.get(
        TwoTierCache.make_key("hira_trnsprt", {"ykiho": ykiho, "pageNo": 1, "numOfRows": 8}),
        allow_stale=True,
    )

    total_spec = 0
    target_spec = 0
    for row in (spec_data or {}).get("items", []):
        cnt = _to_int(row.get("dtlSdrCnt") or row.get("dgsbjtPrSdrCnt"))
        if cnt > 0:
            total_spec += cnt
            dept_nm = str(row.get("dgsbjtCdNm") or "")
            if any(td in dept_nm for td in target_depts):
                target_spec += cnt

    has_req_equip: bool | None = None
    if req_equip and equip_data is not None:
        kw = req_equip.upper()
        has_req_equip = any(
            kw in str(r.get("oftCdNm") or "").upper()
            or (kw == "MRI" and "자기공명" in str(r.get("oftCdNm") or ""))
            for r in equip_data.get("items", [])
            if _to_int(r.get("oftCnt")) > 0
        )

    eqp_item = ((eqp_data or {}).get("items") or [{}])[0]
    dtl_item = ((dtl_data or {}).get("items") or [{}])[0]
    asm_item = ((asm_data or {}).get("items") or [{}])[0]
    addr = str(eqp_item.get("addr") or asm_item.get("addr") or "").strip()
    telno = str(eqp_item.get("telno") or "").strip()

    weekday_h, sat_h, is_sat, is_night, night_note = _parse_operating_hours(dtl_item)
    transit = _format_transit_summary((tr_data or {}).get("items", []), dtl_item)

    park_qty_raw = dtl_item.get("parkQty")
    park_qty = _to_int(park_qty_raw) if park_qty_raw not in (None, "") else None
    park_note = str(dtl_item.get("parkEtc") or "").strip() or {
        "Y": "유료주차",
        "N": "무료주차",
    }.get(str(dtl_item.get("parkXpnsYn") or "").strip(), "")

    eval_grades: list[EvaluationGrade] = []
    for fk, lbl in ASM_GRADE_LABELS.items():
        val = str(asm_item.get(fk, "")).strip()
        if val and val != "등급제외":
            eval_grades.append(EvaluationGrade(field_key=fk, item_name=lbl, grade=val))
    grade1_cnt = sum(1 for g in eval_grades if g.grade == "1")

    lat: float | None = None
    lng: float | None = None
    if addr:
        coord, _ = cache.get(TwoTierCache.make_key("naver_addr_coord", {"addr": addr}), allow_stale=True)
        if coord:
            lat = coord.get("lat")
            lng = coord.get("lng")
    dist_m = (
        haversine_meters(ref_lat, ref_lng, lat, lng)
        if (lat is not None and lng is not None)
        else None
    )

    # 확장 3종 캐시 복원
    ext_p = {"ykiho": ykiho, "pageNo": 1, "numOfRows": 30}
    sh_data, _ = cache.get(TwoTierCache.make_key("hira_spcl_hosp", ext_p), allow_stale=True)
    sd_data, _ = cache.get(TwoTierCache.make_key("hira_spcl_diag", ext_p), allow_stale=True)
    nu_data, _ = cache.get(TwoTierCache.make_key("hira_nursing", ext_p), allow_stale=True)
    ext_detail: HospitalExtendedDetail | None = None
    if any(x is not None for x in (sh_data, sd_data, nu_data)):
        sp_fields = sorted(
            {
                str(r.get("srchCdNm") or "").strip()
                for r in (sh_data or {}).get("items", [])
                if str(r.get("srchCdNm") or "").strip()
            }
        )
        sp_diags = sorted(
            {
                str(r.get("srchCdNm") or "").strip()
                for r in (sd_data or {}).get("items", [])
                if str(r.get("srchCdNm") or "").strip()
            }
        )
        nu_grades: list[str] = []
        for r in (nu_data or {}).get("items", []):
            ty = str(r.get("tyCdNm") or "").strip()
            grd = str(r.get("careGrd") or "").strip()
            if ty or grd:
                grd_l = f"{grd}등급" if grd and not grd.endswith("등급") else grd
                comb = f"{ty} {grd_l}".strip()
                if comb and comb not in nu_grades:
                    nu_grades.append(comb)
        ext_detail = HospitalExtendedDetail(
            ykiho=ykiho,
            specialty_hospital_fields=sp_fields,
            special_treatments=sp_diags,
            nursing_grades=sorted(nu_grades),
        )

    profile = HospitalQualityProfile(
        ykiho=ykiho,
        yadm_nm=str(eqp_item.get("yadmNm") or asm_item.get("yadmNm") or yadm_nm).strip(),
        addr=addr,
        telno=telno,
        lat=lat,
        lng=lng,
        distance_m=dist_m,
        total_specialists=total_spec,
        target_dept_specialists=target_spec,
        has_required_equipment=has_req_equip,
        evaluation_grades=eval_grades,
        grade1_count=grade1_cnt,
        weekday_hours=weekday_h,
        saturday_hours=sat_h,
        is_saturday_open=is_sat,
        is_night_open=is_night,
        night_hours_note=night_note,
        transit_summary=transit,
        parking_qty=park_qty,
        parking_fee_note=park_note,
    )
    return profile, ext_detail


async def _load_or_sync_enrichment_indexes(
    *,
    mode: str,
    refresh_enrichment: bool,
) -> tuple[Silson24Index, KoihaIndex, dict[str, Any]]:
    """실손24(15140821) 및 의료기관평가인증원(15134308) 인덱스를 로드하거나 실시간 동기화한다."""
    settings = get_settings()
    s24_path = DATA_DIR / "silson24_index.json"
    koiha_path = DATA_DIR / "koiha_acute_index.json"
    meta: dict[str, Any] = {}

    if s24_path.exists() and not refresh_enrichment:
        s24_index = Silson24Index.load_json(s24_path)
        meta["silson24"] = {"status": "LOADED_SNAPSHOT", "count": len(s24_index)}
    elif mode == "cache-only" and not refresh_enrichment:
        s24_index = Silson24Index([])
        meta["silson24"] = {"status": "SKIPPED_CACHE_ONLY", "count": 0}
    else:
        s24_index, s24_status = await Silson24Client(settings=settings).fetch_all_institutions(
            num_of_rows=1000, max_pages=80, timeout_seconds=12.0
        )
        meta["silson24"] = s24_status.model_dump(mode="json")
        if s24_status.status == "OK" and len(s24_index) > 0:
            s24_index.save_json(s24_path)

    if koiha_path.exists() and not refresh_enrichment:
        koiha_index = KoihaIndex.load_json(koiha_path)
        meta["koiha"] = {"status": "LOADED_SNAPSHOT", "count": len(koiha_index)}
    elif mode == "cache-only" and not refresh_enrichment:
        koiha_index = KoihaIndex([])
        meta["koiha"] = {"status": "SKIPPED_CACHE_ONLY", "count": 0}
    else:
        koiha_index, koiha_status = await KoihaAccreditationClient(
            settings=settings
        ).fetch_acute_statuses(timeout_seconds=15.0)
        meta["koiha"] = koiha_status.model_dump(mode="json")
        if koiha_status.status == "OK" and len(koiha_index) > 0:
            koiha_index.save_json(koiha_path)

    return s24_index, koiha_index, meta


async def _collect_kb2_bundles(
    *,
    mode: str,
    s24_index: Silson24Index,
    koiha_index: KoihaIndex,
    max_hospitals_per_combo: int = 12,
) -> list[Kb2ComboBundle]:
    settings = get_settings()
    cache = TwoTierCache(db_path=DATA_DIR / "cache.sqlite", ttl_seconds=settings.cache_ttl_seconds)
    cached_combos = _read_cached_combo_index(DATA_DIR / "cache.sqlite")
    hira = HiraClient(settings=settings, cache=cache)
    today_str = date.today().isoformat()
    ref_today = date.today()

    bundles: list[Kb2ComboBundle] = []
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(connect=3.0, read=6.0, write=3.0, pool=3.0)
    ) as client:
        for combo in TARGET_COMBOS:
            item_match = resolve_nonpayment_item(combo.treatment_query)
            if not item_match:
                continue
            npay_cd = item_match["npay_cd"]
            stats = get_benchmark_stats(npay_cd, sido_cd=combo.sido_cd)
            benchmark = NonPaymentBenchmark(
                npay_cd=npay_cd,
                canonical_name=item_match["canonical_name"],
                official_name=item_match["official_name"],
                **stats,
            )
            ref_price = benchmark.sido_avg_krw or benchmark.national_avg_krw or 0
            target_depts = item_match.get("target_departments") or []
            req_equip = item_match.get("required_equipment_keyword")

            offers: list[HospitalPriceOffer] = []
            collected_date = today_str
            cached_hit = cached_combos.get((combo.sido_cd, combo.sggu_cd, npay_cd))

            if mode == "live" or (mode == "auto" and cached_hit is None):
                live_offers, _ = await hira.search_nonpayment_hospitals(
                    item_cd=npay_cd,
                    sido_cd=combo.sido_cd,
                    sggu_cd=combo.sggu_cd,
                    reference_price_krw=ref_price,
                    num_of_rows=60,
                )
                if live_offers:
                    offers = live_offers
                    collected_date = today_str

            if not offers and cached_hit is not None:
                raw_items, cdate = cached_hit
                collected_date = cdate
                seen: set[str] = set()
                for row in raw_items:
                    yk = str(row.get("ykiho") or "").strip()
                    min_p = _to_int(row.get("minPrc"))
                    max_p = _to_int(row.get("maxPrc")) or min_p
                    if not yk or yk in seen or min_p <= 0:
                        continue
                    seen.add(yk)
                    saving = (ref_price - min_p) if ref_price > 0 else 0
                    saving_pct = round((saving / ref_price) * 100.0, 1) if ref_price > 0 else 0.0
                    offers.append(
                        HospitalPriceOffer(
                            ykiho=yk,
                            yadm_nm=str(row.get("yadmNm") or "").strip(),
                            cl_cd=str(row.get("clCd") or "").strip(),
                            cl_cd_nm=str(row.get("clCdNm") or "").strip(),
                            sido_cd=str(row.get("sidoCd") or combo.sido_cd).strip(),
                            sido_nm=str(row.get("sidoCdNm") or combo.sido_nm).strip(),
                            sggu_cd=str(row.get("sgguCd") or combo.sggu_cd).strip(),
                            sggu_nm=str(row.get("sgguCdNm") or combo.sggu_nm).strip(),
                            npay_cd=npay_cd,
                            npay_kor_nm=str(row.get("npayKorNm") or benchmark.official_name).strip(),
                            min_prc_krw=min_p,
                            max_prc_krw=max_p,
                            adt_fr_dd=str(row.get("adtFrDd") or "").strip(),
                            url_addr=str(row.get("urlAddr") or "").strip(),
                            saving_vs_reference_krw=saving,
                            saving_vs_reference_pct=saving_pct,
                            reference_price_krw=ref_price,
                        )
                    )
                offers.sort(key=lambda o: (o.min_prc_krw, o.max_prc_krw, o.yadm_nm))

            if not offers:
                continue

            # 일반 병원 우선 저가 상위 N곳 + 특수기관 최대 2곳 포함
            civ_offers = [o for o in offers if not is_restricted_hospital(o.yadm_nm)]
            rest_offers = [o for o in offers if is_restricted_hospital(o.yadm_nm)]
            selected_offers = civ_offers[:max_hospitals_per_combo] + rest_offers[:2]

            sem = asyncio.Semaphore(6)

            async def _enrich_one(
                idx: int,
                offer: HospitalPriceOffer,
                *,
                _combo: TargetCombo = combo,
                _target_depts: list[str] = target_depts,
                _req_equip: str | None = req_equip,
                _collected_date: str = collected_date,
                _sem: asyncio.Semaphore = sem,
            ) -> Kb2HospitalRecord:
                profile, cached_ext = _build_quality_from_cache(
                    cache,
                    ykiho=offer.ykiho,
                    yadm_nm=offer.yadm_nm,
                    target_depts=_target_depts,
                    req_equip=_req_equip,
                    ref_lat=_combo.anchor_lat,
                    ref_lng=_combo.anchor_lng,
                )
                ext_detail = cached_ext
                has_cached_quality = bool(
                    profile.addr or profile.total_specialists > 0 or profile.weekday_hours
                )
                async with _sem:
                    if mode == "live" or (mode == "auto" and not has_cached_quality):
                        live_q = await hira.inspect_hospital_quality(
                            offer.ykiho,
                            yadm_nm=offer.yadm_nm,
                            target_departments=_target_depts,
                            required_equipment_keyword=_req_equip,
                            ref_lat=_combo.anchor_lat,
                            ref_lng=_combo.anchor_lng,
                            include_extended_detail=idx < 6,
                            client=client,
                        )
                        if live_q.addr or live_q.total_specialists > 0 or live_q.weekday_hours:
                            profile = live_q
                            ext_detail = HospitalExtendedDetail(
                                ykiho=offer.ykiho,
                                specialty_hospital_fields=live_q.specialty_hospital_fields,
                                special_treatments=live_q.special_treatments,
                                nursing_grades=live_q.nursing_grades,
                            )
                    elif mode == "auto" and ext_detail is None and idx < 6:
                        live_ext = await hira.inspect_hospital_extended_detail(
                            offer.ykiho, client=client, read_timeout=3.0
                        )
                        if not live_ext.partial_errors or any(
                            (
                                live_ext.specialty_hospital_fields,
                                live_ext.special_treatments,
                                live_ext.nursing_grades,
                            )
                        ):
                            ext_detail = live_ext

                enrichment = build_enrichment_summary(
                    ykiho=offer.ykiho,
                    yadm_nm=offer.yadm_nm,
                    address=profile.addr or f"{_combo.sido_nm} {_combo.sggu_nm}",
                    extended_detail=ext_detail,
                    silson24_index=s24_index if len(s24_index) > 0 else None,
                    koiha_index=koiha_index if len(koiha_index) > 0 else None,
                    reference_date=ref_today,
                )

                score = compute_value_score(offer, profile, has_target_depts=bool(_target_depts))
                top_evals = [
                    f"{g.item_name} {g.grade}등급"
                    for g in profile.evaluation_grades
                    if g.grade == "1"
                ][:4]
                entry = HospitalVerifiedEntry(
                    rank=0,
                    ykiho=offer.ykiho,
                    yadm_nm=offer.yadm_nm,
                    cl_cd_nm=offer.cl_cd_nm,
                    sggu_nm=offer.sggu_nm or _combo.sggu_nm,
                    addr=profile.addr,
                    telno=profile.telno,
                    lat=profile.lat,
                    lng=profile.lng,
                    distance_m=profile.distance_m,
                    min_prc_krw=offer.min_prc_krw,
                    max_prc_krw=offer.max_prc_krw,
                    saving_vs_reference_krw=offer.saving_vs_reference_krw,
                    saving_vs_reference_pct=offer.saving_vs_reference_pct,
                    total_specialists=profile.total_specialists,
                    target_dept_specialists=profile.target_dept_specialists,
                    has_required_equipment=profile.has_required_equipment,
                    grade1_count=profile.grade1_count,
                    top_evaluations=top_evals,
                    quality_badges=list(profile.quality_badges) + list(enrichment.enrichment_badges),
                    weekday_hours=profile.weekday_hours,
                    saturday_hours=profile.saturday_hours,
                    lunch_hours=profile.lunch_hours,
                    is_saturday_open=profile.is_saturday_open,
                    is_night_open=profile.is_night_open,
                    night_hours_note=profile.night_hours_note,
                    transit_summary=profile.transit_summary,
                    parking_qty=profile.parking_qty,
                    parking_fee_note=profile.parking_fee_note,
                    sunday_closed_note=profile.sunday_closed_note,
                    url_addr=offer.url_addr,
                    specialty_hospital_fields=enrichment.specialty_hospital_fields,
                    special_treatments=enrichment.special_treatments,
                    nursing_grades=enrichment.nursing_grades,
                    is_silson24_enabled=enrichment.is_silson24_enabled,
                    koiha_accredited=enrichment.koiha_accredited,
                    koiha_valid_period=enrichment.koiha_valid_period,
                    value_score=score,
                )
                return Kb2HospitalRecord(
                    entry=entry,
                    enrichment=enrichment,
                    collected_date=_collected_date,
                )

            records = list(
                await asyncio.gather(
                    *[_enrich_one(i, off) for i, off in enumerate(selected_offers)]
                )
            )

            bundles.append(
                Kb2ComboBundle(
                    combo_slug=combo.slug,
                    region_label=combo.region_label,
                    region_aliases=list(combo.region_aliases),
                    anchor_label=combo.anchor_label,
                    sido_nm=combo.sido_nm,
                    sggu_nm=combo.sggu_nm,
                    benchmark=benchmark,
                    collected_date=collected_date,
                    silson24_synced=len(s24_index) > 0,
                    koiha_synced=len(koiha_index) > 0,
                    hospitals=records,
                )
            )
            print(
                f"  [KB-2] {combo.slug}: {len(records)}개 병원 수집 완료 (수집일 {collected_date})",
                flush=True,
            )
    return bundles


async def run_build(args: argparse.Namespace) -> int:
    out_dir = Path(args.output_dir) if args.output_dir else default_knowledge_output_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    # 이전 KB 파일 정리 후 깨끗하게 재생성
    for old_md in out_dir.glob("KB*.md"):
        old_md.unlink()

    print(f"=== MediPass Stage 2: Knowledge 데이터팩 생성 시작 (mode={args.mode}) ===")
    kb1_meta = generate_kb1_catalog_files(out_dir)
    print(f"[KB-1] 완료: {len(kb1_meta['files'])}개 파일, 공식 비급여 코드 {kb1_meta['total_codes']}건")

    s24_index, koiha_index, enrich_meta = await _load_or_sync_enrichment_indexes(
        mode=args.mode,
        refresh_enrichment=args.refresh_enrichment,
    )
    print(
        f"[Enrichment] 실손24={enrich_meta['silson24']} | "
        f"의료기관평가인증원={enrich_meta['koiha']}"
    )

    bundles = await _collect_kb2_bundles(
        mode=args.mode,
        s24_index=s24_index,
        koiha_index=koiha_index,
        max_hospitals_per_combo=args.max_hospitals,
    )
    kb2_meta = generate_kb2_files(out_dir, bundles, consolidate=True)
    print(
        f"[KB-2 심층] 완료: {kb2_meta['combo_count']}개 권역·항목 ({len(kb2_meta['files'])}개 통합 파일), "
        f"총 {kb2_meta['total_hospitals']}개 병원 수록"
    )

    nationwide_snap = DATA_DIR / "nationwide_hira_snapshot.json"
    kb2_nat_meta = generate_kb2_nationwide_files(
        out_dir,
        nationwide_snap,
        silson24_index=s24_index if len(s24_index) > 0 else None,
        koiha_index=koiha_index if len(koiha_index) > 0 else None,
        max_per_district_item=8,
        consolidate=True,
    )
    print(
        f"[KB-2 전국] 완료: {kb2_nat_meta['sido_count']}개 시도권역 ({kb2_nat_meta.get('file_count', len(kb2_nat_meta['files']))}개 통합 파일), "
        f"{kb2_nat_meta['district_count']}개 시군구, {kb2_nat_meta['total_hospitals']:,}개 병원 레코드 "
        f"(실손24={kb2_nat_meta.get('silson24_matched', 0):,}, 급성기인증={kb2_nat_meta.get('koiha_matched', 0):,})"
    )

    kb3_meta = generate_kb3_policy_files(out_dir)
    print(f"[KB-3] 완료: {len(kb3_meta['files'])}개 약관·대본·체크리스트 파일")

    settings = get_settings()
    forbidden = [
        settings.data_go_kr_api_key.get_secret_value(),
        settings.ncp_map_client_secret.get_secret_value(),
        settings.get_effective_gemini_api_key(),
    ]
    report = validate_knowledge_dir(out_dir, forbidden_secrets=forbidden)

    manifest = {
        "generated_at_utc": datetime.now(tz=UTC).isoformat(),
        "mode": args.mode,
        "kb1": kb1_meta,
        "kb2": kb2_meta,
        "kb2_nationwide": kb2_nat_meta,
        "kb3": kb3_meta,
        "enrichment_sources": enrich_meta,
        "validation": report.model_dump(mode="json"),
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print("\n=== 자동 정확성 · 보안 · 한도 검증 결과 ===")
    print(
        f"passed={report.passed} | files={report.file_count}/20 | "
        f"chars={report.total_chars:,}/40,000,000 | bytes={report.total_bytes:,} | "
        f"kb1_codes={report.kb1_code_count} | kb2_hospitals={report.kb2_hospital_count}"
    )
    if report.errors:
        print("ERRORS:")
        for err in report.errors:
            print(f"  - {err}")
        return 1
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="MediPass Be My Agent Knowledge 데이터팩 생성기")
    parser.add_argument(
        "--mode",
        choices=("auto", "cache-only", "live"),
        default="auto",
        help="auto: 캐시 우선 + 미수집 조합 실시간 보강, cache-only: 완전 오프라인, live: 전체 실시간 갱신",
    )
    parser.add_argument(
        "--refresh-enrichment",
        action="store_true",
        help="실손24(15140821) 및 의료기관평가인증원(15134308) 스냅샷 강제 재수집",
    )
    parser.add_argument(
        "--max-hospitals",
        type=int,
        default=12,
        help="권역·항목 조합당 일반 병원 최대 수록 수 (기본 12)",
    )
    parser.add_argument("--output-dir", type=str, default="", help="출력 디렉터리 (기본 data/knowledge_packs)")
    args = parser.parse_args()
    sys.exit(asyncio.run(run_build(args)))


if __name__ == "__main__":
    main()
