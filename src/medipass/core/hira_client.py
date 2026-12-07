"""건강보험심사평가원(HIRA) 4대 공식 API 비동기 클라이언트.

- 비급여진료비정보조회서비스 (nonPaymentDamtInfoService/getNonPaymentItemHospList2)
- 의료기관별상세정보서비스 v2.8 (MadmDtlInfoService2.8: 전문의·의료장비·세부정보·시설정보)
- 병원평가정보서비스 (hospAsmInfoService1/getHospAsmInfo1)
- 병원정보서비스 (hospInfoServicev2/getHospBasisList — 좌표/전화번호 보조)
- 네이버 지도 Geocoding (주소 → WGS84 좌표 90ms 초고속 보강)

특징: 24시간 2계층 캐시, 심평원 일시 오류(code=99) 지수 백오프 재시도, Graceful Degradation.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from medipass.config import Settings, get_settings
from medipass.core.cache import TwoTierCache, get_shared_cache
from medipass.core.location import NAVER_GEOCODE_URL
from medipass.core.models import (
    EquipmentCount,
    EvaluationGrade,
    HospitalExtendedDetail,
    HospitalPriceOffer,
    HospitalQualityProfile,
    SpecialistCount,
)
from medipass.core.xml_utils import haversine_meters, parse_public_api_payload

HIRA_BASE = "https://apis.data.go.kr/B551182"
TRANSIENT_HIRA_CODES = {"99", "01", "02", "05", "1", "2", "5"}

# 공식 병원평가정보서비스(getHospAsmInfo1) 응답 필드 → 한글 평가항목명 매핑
ASM_GRADE_LABELS: dict[str, str] = {
    "asmGrd01": "급성기뇌졸중",
    "asmGrd03": "혈액투석",
    "asmGrd04": "의료급여정신과",
    "asmGrd05": "수술부위 감염예방 항생제",
    "asmGrd06": "관상동맥우회술",
    "asmGrd07": "급성상기도감염 항생제 처방률",
    "asmGrd08": "주사제 처방률",
    "asmGrd09": "약품목수",
    "asmGrd10": "요양병원",
    "asmGrd12": "대장암",
    "asmGrd13": "위암",
    "asmGrd14": "유방암",
    "asmGrd15": "폐암",
    "asmGrd16": "천식",
    "asmGrd17": "만성폐쇄성폐질환(COPD)",
    "asmGrd18": "폐렴",
    "asmGrd19": "중환자실",
    "asmGrd20": "신생아중환자실",
    "asmGrd21": "마취",
    "asmGrd22": "정신건강 입원영역",
    "asmGrd23": "급성하기도감염 항생제 처방률",
    "asmGrd24": "고혈압·당뇨병",
}


def _to_int(val: Any, default: int = 0) -> int:
    try:
        return int(float(str(val).strip()))
    except (TypeError, ValueError):
        return default


def _to_float(val: Any) -> float | None:
    try:
        return float(str(val).strip())
    except (TypeError, ValueError):
        return None


def _fmt_hhmm(raw: Any) -> str:
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    if len(digits) == 3:
        digits = "0" + digits
    if len(digits) != 4:
        return ""
    hh, mm = int(digits[:2]), int(digits[2:])
    if 0 <= hh <= 24 and 0 <= mm <= 59:
        return f"{hh:02d}:{mm:02d}"
    return ""


def _parse_hhmm_int(raw: Any) -> int | None:
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    if len(digits) == 3:
        digits = "0" + digits
    if len(digits) != 4:
        return None
    val = int(digits)
    return val if 0 <= val <= 2400 else None


def _parse_operating_hours(dtl_item: dict[str, Any]) -> tuple[str, str, bool, bool, str]:
    """심평원 getDtlInfo2.8 응답에서 평일·토요일·야간 진료 여부를 결정론적으로 추출한다."""
    weekday_keys = (
        ("trmtMonStart", "trmtMonEnd"),
        ("trmtTueStart", "trmtTueEnd"),
        ("trmtWedStart", "trmtWedEnd"),
        ("trmtThuStart", "trmtThuEnd"),
        ("trmtFriStart", "trmtFriEnd"),
    )
    weekday_hours = ""
    latest_weekday_end = 0
    for s_key, e_key in weekday_keys:
        s_fmt = _fmt_hhmm(dtl_item.get(s_key))
        e_fmt = _fmt_hhmm(dtl_item.get(e_key))
        if s_fmt and e_fmt and not weekday_hours:
            weekday_hours = f"{s_fmt}~{e_fmt}"
        e_int = _parse_hhmm_int(dtl_item.get(e_key))
        if e_int is not None and e_int > latest_weekday_end:
            latest_weekday_end = e_int

    if not weekday_hours:
        rcv_week = str(dtl_item.get("rcvWeek") or "").strip()
        if rcv_week and "휴진" not in rcv_week:
            weekday_hours = rcv_week

    sat_s = _fmt_hhmm(dtl_item.get("trmtSatStart"))
    sat_e = _fmt_hhmm(dtl_item.get("trmtSatEnd"))
    if sat_s and sat_e:
        saturday_hours = f"{sat_s}~{sat_e}"
    else:
        rcv_sat = str(dtl_item.get("rcvSat") or "").strip()
        saturday_hours = "" if ("휴진" in rcv_sat or not rcv_sat) else rcv_sat
    is_saturday_open = bool(saturday_hours)

    emy_ngt = str(dtl_item.get("emyNgtYn") or "").strip().upper() == "Y"
    if latest_weekday_end >= 1900:
        is_night_open = True
        night_note = f"평일 야간 ~{_fmt_hhmm(str(latest_weekday_end))}"
    elif emy_ngt:
        is_night_open = True
        night_note = "야간 응급실 운영"
    else:
        is_night_open = False
        night_note = ""

    return weekday_hours, saturday_hours, is_saturday_open, is_night_open, night_note


def _format_transit_summary(trnsprt_items: list[dict[str, Any]], dtl_item: dict[str, Any]) -> str:
    """지하철 노선·출구·도보 거리 우선, 없으면 인근 랜드마크/버스 정류장 안내 문자열을 생성한다."""
    subways = [it for it in trnsprt_items if "지하철" in str(it.get("trafNm") or "")]
    if subways:
        sub = subways[0]
        line_no = str(sub.get("lineNo") or "").strip()
        ariv = str(sub.get("arivPlc") or "").strip()
        direction = str(sub.get("dir") or "").strip()
        dist = str(sub.get("dist") or "").strip()
        # 방향 문구에 역명이 중복 포함되면 깔끔하게 정리
        if ariv and direction.startswith(ariv):
            direction = direction[len(ariv) :].strip()
        parts = [p for p in (line_no, ariv, direction) if p]
        base = " ".join(parts)
        return f"{base} · {dist}" if (base and dist) else base

    plc_nm = str(dtl_item.get("plcNm") or "").strip()
    plc_dist = str(dtl_item.get("plcDist") or "").strip()
    if plc_nm:
        return f"{plc_nm} · {plc_dist}" if plc_dist else plc_nm

    if trnsprt_items:
        bus = trnsprt_items[0]
        traf = str(bus.get("trafNm") or "버스").strip()
        line_no = str(bus.get("lineNo") or "").strip()
        ariv = str(bus.get("arivPlc") or "").strip()
        dist = str(bus.get("dist") or "").strip()
        base = " ".join(p for p in (traf, line_no, ariv) if p)
        return f"{base} · {dist}" if (base and dist) else base

    return ""


class HiraClient:
    """심평원 4대 API + 네이버 지도 좌표 보강 비동기 클라이언트."""

    def __init__(
        self,
        settings: Settings | None = None,
        cache: TwoTierCache | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.cache = cache or get_shared_cache(ttl_seconds=self.settings.cache_ttl_seconds)
        self._external_client = http_client
        self._sem = asyncio.Semaphore(10)

    def _get_client(self) -> tuple[httpx.AsyncClient, bool]:
        if self._external_client is not None:
            return self._external_client, False
        timeout = httpx.Timeout(
            connect=2.0,
            read=max(self.settings.http_timeout_seconds, 2.8),
            write=2.0,
            pool=2.0,
        )
        return httpx.AsyncClient(timeout=timeout), True

    async def _call_hira(
        self,
        client: httpx.AsyncClient,
        namespace: str,
        path: str,
        params: dict[str, Any],
        *,
        max_attempts: int = 2,
        read_timeout: float | None = None,
    ) -> tuple[dict[str, Any] | None, str | None]:
        """캐시 우선 조회 + 일시 오류(code=99) 지수 백오프 재시도 + 스테일/네거티브 캐시 폴백."""
        cache_key = TwoTierCache.make_key(namespace, params)
        cached, _ = self.cache.get(cache_key)
        if cached is not None:
            if cached.get("__negative__"):
                return None, str(cached.get("err", f"{namespace} 미제공"))
            return cached, None

        if not self.settings.has_hira_key():
            return None, "DATA_GO_KR_API_KEY가 설정되지 않았습니다."

        url = f"{HIRA_BASE}/{path}"
        req_params = {"serviceKey": self.settings.data_go_kr_api_key.get_secret_value(), **params}
        req_kwargs: dict[str, Any] = {"params": req_params}
        if read_timeout is not None:
            req_kwargs["timeout"] = httpx.Timeout(connect=1.5, read=read_timeout, write=1.5, pool=1.5)

        last_err = ""
        for attempt in range(max_attempts):
            try:
                async with self._sem:
                    resp = await client.get(url, **req_kwargs)
                resp.raise_for_status()
                parsed = parse_public_api_payload(resp.text)
                if parsed["result_code"] in ("00", "0"):
                    self.cache.set(cache_key, namespace, parsed)
                    return parsed, None
                if parsed["result_code"] in TRANSIENT_HIRA_CODES:
                    last_err = f"HIRA 일시 오류(code={parsed['result_code']})"
                    await asyncio.sleep(0.25 * (attempt + 1))
                    continue
                err_msg = f"HIRA 응답 오류(code={parsed['result_code']}: {parsed['result_msg']})"
                self.cache.set(cache_key, namespace, {"__negative__": True, "err": err_msg}, ttl_seconds=600)
                return None, err_msg
            except httpx.HTTPError as exc:
                last_err = f"{type(exc).__name__}"
                await asyncio.sleep(0.25 * (attempt + 1))

        stale, _ = self.cache.get(cache_key, allow_stale=True)
        if stale is not None and not stale.get("__negative__"):
            return stale, f"{namespace} 최신 호출 지연으로 캐시 스냅샷 사용({last_err})"
        err_final = f"{namespace} 호출 실패({last_err})"
        self.cache.set(cache_key, namespace, {"__negative__": True, "err": err_final}, ttl_seconds=300)
        return None, err_final

    async def geocode_address(
        self,
        client: httpx.AsyncClient,
        address: str,
    ) -> tuple[float | None, float | None]:
        """네이버 지도 Geocoding API로 병원 주소를 WGS84 좌표로 변환한다 (24시간 캐시)."""
        cleaned = address.strip()
        if not cleaned or not self.settings.has_naver_map_key():
            return None, None

        cache_key = TwoTierCache.make_key("naver_addr_coord", {"addr": cleaned})
        cached, _ = self.cache.get(cache_key)
        if cached is not None:
            return cached.get("lat"), cached.get("lng")

        try:
            resp = await client.get(
                NAVER_GEOCODE_URL,
                headers={
                    "x-ncp-apigw-api-key-id": self.settings.ncp_map_client_id.get_secret_value(),
                    "x-ncp-apigw-api-key": self.settings.ncp_map_client_secret.get_secret_value(),
                    "Accept": "application/json",
                },
                params={"query": cleaned},
                timeout=3.0,
            )
            if resp.status_code == 200:
                addrs = resp.json().get("addresses") or []
                if addrs:
                    lat = _to_float(addrs[0].get("y"))
                    lng = _to_float(addrs[0].get("x"))
                    self.cache.set(cache_key, "naver_addr_coord", {"lat": lat, "lng": lng})
                    return lat, lng
        except httpx.HTTPError:
            pass
        return None, None

    async def search_nonpayment_hospitals(
        self,
        *,
        item_cd: str,
        sido_cd: str | None = None,
        sggu_cd: str | None = None,
        yadm_nm: str | None = None,
        reference_price_krw: int = 0,
        num_of_rows: int = 50,
    ) -> tuple[list[HospitalPriceOffer], list[str]]:
        """비급여 항목코드 + 지역(또는 병원명)으로 병원별 공시 최저·최고 가격 목록을 조회한다."""
        client, owns = self._get_client()
        warnings: list[str] = []
        try:
            params: dict[str, Any] = {
                "itemCd": item_cd,
                "pageNo": 1,
                "numOfRows": num_of_rows,
            }
            if sido_cd:
                params["sidoCd"] = sido_cd
            if sggu_cd:
                params["sgguCd"] = sggu_cd
            if yadm_nm:
                params["yadmNm"] = yadm_nm

            parsed, err = await self._call_hira(
                client,
                "hira_nonpay_hosp",
                "nonPaymentDamtInfoService/getNonPaymentItemHospList2",
                params,
                read_timeout=6.0,
            )
            if err:
                warnings.append(err)

            items = (parsed or {}).get("items", [])

            # 시군구 내 결과가 0건이고 sido_cd가 있으면 자동으로 시도 전체로 1회 확장
            if not items and sggu_cd and sido_cd and not yadm_nm:
                widened_params = {
                    "itemCd": item_cd,
                    "sidoCd": sido_cd,
                    "pageNo": 1,
                    "numOfRows": num_of_rows,
                }
                parsed2, err2 = await self._call_hira(
                    client,
                    "hira_nonpay_hosp",
                    "nonPaymentDamtInfoService/getNonPaymentItemHospList2",
                    widened_params,
                )
                if err2:
                    warnings.append(err2)
                items = (parsed2 or {}).get("items", [])
                if items:
                    warnings.append(
                        "요청하신 시군구 내 공시 병원이 없어 동일 시·도 전체 범위로 자동 확장 조회했습니다."
                    )

            offers: list[HospitalPriceOffer] = []
            seen_ykiho: set[str] = set()
            for row in items:
                ykiho = str(row.get("ykiho", "")).strip()
                if not ykiho or ykiho in seen_ykiho:
                    continue
                min_p = _to_int(row.get("minPrc"))
                max_p = _to_int(row.get("maxPrc")) or min_p
                if min_p <= 0:
                    continue
                seen_ykiho.add(ykiho)

                saving_krw = (reference_price_krw - min_p) if reference_price_krw > 0 else 0
                saving_pct = (
                    round((saving_krw / reference_price_krw) * 100.0, 1)
                    if reference_price_krw > 0
                    else 0.0
                )

                offers.append(
                    HospitalPriceOffer(
                        ykiho=ykiho,
                        yadm_nm=str(row.get("yadmNm", "")).strip(),
                        cl_cd=str(row.get("clCd", "")).strip(),
                        cl_cd_nm=str(row.get("clCdNm", "")).strip(),
                        sido_cd=str(row.get("sidoCd", "")).strip(),
                        sido_nm=str(row.get("sidoCdNm", "")).strip(),
                        sggu_cd=str(row.get("sgguCd", "")).strip(),
                        sggu_nm=str(row.get("sgguCdNm", "")).strip(),
                        npay_cd=str(row.get("npayCd") or item_cd).strip(),
                        npay_kor_nm=str(row.get("npayKorNm", "")).strip(),
                        min_prc_krw=min_p,
                        max_prc_krw=max_p,
                        adt_fr_dd=str(row.get("adtFrDd", "")).strip(),
                        url_addr=str(row.get("urlAddr", "")).strip(),
                        saving_vs_reference_krw=saving_krw,
                        saving_vs_reference_pct=saving_pct,
                        reference_price_krw=reference_price_krw,
                    )
                )

            # 최저가 오름차순, 동일가 시 병원명 오름차순 (결정론적 정렬)
            offers.sort(key=lambda o: (o.min_prc_krw, o.max_prc_krw, o.yadm_nm))
            return offers, warnings
        finally:
            if owns:
                await client.aclose()

    async def inspect_hospital_extended_detail(
        self,
        ykiho: str,
        *,
        client: httpx.AsyncClient | None = None,
        read_timeout: float = 3.5,
    ) -> HospitalExtendedDetail:
        """심평원 의료기관별상세정보 v2.8 추가 3종(전문병원지정분야·특수진료·간호등급)을 ykiho로 병렬 조회한다."""
        owns = client is None and self._external_client is None
        http_client = client or self._external_client or self._get_client()[0]
        ver = self.settings.hira_madm_version
        params = {"ykiho": ykiho, "pageNo": 1, "numOfRows": 30}

        try:
            res_spcl_hosp, res_spcl_diag, res_nursing = await asyncio.gather(
                self._call_hira(
                    http_client,
                    "hira_spcl_hosp",
                    f"MadmDtlInfoService{ver}/getSpclHospAsgFldList{ver}",
                    params,
                    read_timeout=read_timeout,
                ),
                self._call_hira(
                    http_client,
                    "hira_spcl_diag",
                    f"MadmDtlInfoService{ver}/getSpclDiagInfo{ver}",
                    params,
                    read_timeout=read_timeout,
                ),
                self._call_hira(
                    http_client,
                    "hira_nursing",
                    f"MadmDtlInfoService{ver}/getNursigGrdInfo{ver}",
                    params,
                    read_timeout=read_timeout,
                ),
            )

            partial_errors: list[str] = []
            for _, err in (res_spcl_hosp, res_spcl_diag, res_nursing):
                if err:
                    partial_errors.append(err)

            specialty_fields = sorted(
                {
                    str(row.get("srchCdNm") or "").strip()
                    for row in (res_spcl_hosp[0] or {}).get("items", [])
                    if str(row.get("srchCdNm") or "").strip()
                }
            )
            special_treatments = sorted(
                {
                    str(row.get("srchCdNm") or "").strip()
                    for row in (res_spcl_diag[0] or {}).get("items", [])
                    if str(row.get("srchCdNm") or "").strip()
                }
            )

            nursing_seen: set[str] = set()
            nursing_grades: list[str] = []
            for row in (res_nursing[0] or {}).get("items", []):
                ty_nm = str(row.get("tyCdNm") or "").strip()
                grd = str(row.get("careGrd") or "").strip()
                if not (ty_nm or grd):
                    continue
                grd_label = f"{grd}등급" if grd and not grd.endswith("등급") else grd
                combined = f"{ty_nm} {grd_label}".strip()
                if combined and combined not in nursing_seen:
                    nursing_seen.add(combined)
                    nursing_grades.append(combined)
            nursing_grades.sort()

            return HospitalExtendedDetail(
                ykiho=ykiho,
                specialty_hospital_fields=specialty_fields,
                special_treatments=special_treatments,
                nursing_grades=nursing_grades,
                partial_errors=partial_errors,
            )
        finally:
            if owns:
                await http_client.aclose()

    async def inspect_hospital_quality(
        self,
        ykiho: str,
        *,
        yadm_nm: str = "",
        target_departments: list[str] | None = None,
        required_equipment_keyword: str | None = None,
        ref_lat: float | None = None,
        ref_lng: float | None = None,
        include_extended_detail: bool = False,
        client: httpx.AsyncClient | None = None,
    ) -> HospitalQualityProfile:
        """ykiho 단일 키로 심평원 의료기관상세 2.8(전문의·장비·세부·시설) + 병원평가정보를 병렬 조회한다."""
        owns = client is None and self._external_client is None
        http_client = client or self._external_client or self._get_client()[0]
        ver = self.settings.hira_madm_version
        asm_svc = self.settings.hira_asm_service
        asm_op = "getHospAsmInfo1" if asm_svc.endswith("1") else "getHospAsmInfo"
        base_params = {"ykiho": ykiho, "pageNo": 1, "numOfRows": 50}

        try:
            res_spec, res_equip, res_dtl, res_eqp, res_asm, res_trnsprt = await asyncio.gather(
                self._call_hira(
                    http_client,
                    "hira_spec",
                    f"MadmDtlInfoService{ver}/getSpcSbjtSdrInfo{ver}",
                    base_params,
                    read_timeout=2.0,
                ),
                self._call_hira(
                    http_client,
                    "hira_equip",
                    f"MadmDtlInfoService{ver}/getMedOftInfo{ver}",
                    base_params,
                    read_timeout=2.0,
                ),
                self._call_hira(
                    http_client,
                    "hira_dtl",
                    f"MadmDtlInfoService{ver}/getDtlInfo{ver}",
                    {"ykiho": ykiho, "pageNo": 1, "numOfRows": 5},
                    read_timeout=2.0,
                ),
                self._call_hira(
                    http_client,
                    "hira_eqp",
                    f"MadmDtlInfoService{ver}/getEqpInfo{ver}",
                    {"ykiho": ykiho, "pageNo": 1, "numOfRows": 5},
                    read_timeout=2.0,
                ),
                self._call_hira(
                    http_client,
                    "hira_asm",
                    f"{asm_svc}/{asm_op}",
                    {"ykiho": ykiho, "pageNo": 1, "numOfRows": 5},
                    read_timeout=2.2,
                ),
                self._call_hira(
                    http_client,
                    "hira_trnsprt",
                    f"MadmDtlInfoService{ver}/getTrnsprtInfo{ver}",
                    {"ykiho": ykiho, "pageNo": 1, "numOfRows": 8},
                    read_timeout=1.8,
                ),
            )

            partial_errors: list[str] = []
            for _, err in (res_spec, res_equip, res_dtl, res_eqp, res_asm):
                if err:
                    partial_errors.append(err)

            # 1. 전문과목별 전문의 수
            specialists: list[SpecialistCount] = []
            for row in (res_spec[0] or {}).get("items", []):
                cnt = _to_int(row.get("dtlSdrCnt") or row.get("dgsbjtPrSdrCnt"))
                if cnt > 0:
                    specialists.append(
                        SpecialistCount(
                            dept_cd=str(row.get("dgsbjtCd", "")).strip(),
                            dept_nm=str(row.get("dgsbjtCdNm", "")).strip(),
                            specialist_count=cnt,
                        )
                    )
            specialists.sort(key=lambda s: (-s.specialist_count, s.dept_nm))
            total_spec = sum(s.specialist_count for s in specialists)
            target_depts = target_departments or []
            target_spec = sum(
                s.specialist_count
                for s in specialists
                if any(td in s.dept_nm for td in target_depts)
            )

            # 2. 의료장비 보유 현황 (MRI, CT, 초음파, 체외충격파 등)
            equipments: list[EquipmentCount] = []
            for row in (res_equip[0] or {}).get("items", []):
                cnt = _to_int(row.get("oftCnt"))
                nm = str(row.get("oftCdNm", "")).strip()
                if cnt > 0 and nm:
                    equipments.append(
                        EquipmentCount(
                            equip_cd=str(row.get("oftCd", "")).strip(),
                            equip_nm=nm,
                            count=cnt,
                        )
                    )
            equipments.sort(key=lambda e: (-e.count, e.equip_nm))

            has_req_equip: bool | None = None
            if required_equipment_keyword:
                kw_upper = required_equipment_keyword.upper()
                has_req_equip = any(
                    kw_upper in e.equip_nm.upper()
                    or (kw_upper == "MRI" and "자기공명" in e.equip_nm)
                    for e in equipments
                )

            # 3. 시설정보(주소·전화번호) + 세부정보(진료시간·주차)
            eqp_item = ((res_eqp[0] or {}).get("items") or [{}])[0]
            dtl_item = ((res_dtl[0] or {}).get("items") or [{}])[0]
            asm_item = ((res_asm[0] or {}).get("items") or [{}])[0]

            resolved_name = (
                str(eqp_item.get("yadmNm") or asm_item.get("yadmNm") or yadm_nm).strip()
            )
            addr = str(eqp_item.get("addr") or asm_item.get("addr") or "").strip()
            telno = str(eqp_item.get("telno") or "").strip()

            park_qty_raw = dtl_item.get("parkQty")
            park_qty = _to_int(park_qty_raw) if park_qty_raw not in (None, "") else None
            park_fee = str(dtl_item.get("parkXpnsYn") or "").strip()
            park_etc = str(dtl_item.get("parkEtc") or "").strip()
            park_note = park_etc or {"Y": "유료주차", "N": "무료주차"}.get(park_fee, "")

            # 3-B. 평일·토요일·야간 진료시간 및 대중교통 접근성 파싱
            weekday_hours, saturday_hours, is_saturday_open, is_night_open, night_hours_note = (
                _parse_operating_hours(dtl_item)
            )
            trnsprt_items = (res_trnsprt[0] or {}).get("items", [])
            transit_summary = _format_transit_summary(trnsprt_items, dtl_item)

            # 4. 병원 적정성 평가 1~5등급 파싱
            eval_grades: list[EvaluationGrade] = []
            for field_key, label in ASM_GRADE_LABELS.items():
                val = str(asm_item.get(field_key, "")).strip()
                if val and val != "등급제외":
                    eval_grades.append(
                        EvaluationGrade(field_key=field_key, item_name=label, grade=val)
                    )
            grade1_count = sum(1 for g in eval_grades if g.grade == "1")

            # 5. 좌표(네이버 지도 Geocoding 90ms) 및 거리 계산
            lat, lng = await self.geocode_address(http_client, addr)
            distance_m = (
                haversine_meters(ref_lat, ref_lng, lat, lng)
                if (ref_lat is not None and ref_lng is not None and lat is not None and lng is not None)
                else None
            )

            # 6. 핵심 신뢰 배지 생성 (결정론적)
            badges: list[str] = []
            if target_depts and target_spec > 0:
                badges.append(f"연관과 전문의 {target_spec}명")
            elif total_spec > 0:
                badges.append(f"전문의 {total_spec}명")
            if has_req_equip is True:
                badges.append(f"{required_equipment_keyword} 장비 보유")
            elif has_req_equip is False:
                badges.append(f"{required_equipment_keyword} 등록장비 미확인")
            if grade1_count > 0:
                badges.append(f"심평원 적정성 1등급 {grade1_count}개")
            elif not eval_grades:
                badges.append("적정성 평가 미대상/미공개")
            if park_qty and park_qty > 0:
                badges.append(f"주차 {park_qty}대")
            if is_saturday_open:
                badges.append(f"토요일 진료 ({saturday_hours})" if saturday_hours else "토요일 진료")
            if is_night_open and night_hours_note:
                badges.append(night_hours_note)

            specialty_fields: list[str] = []
            special_treatments: list[str] = []
            nursing_grades: list[str] = []
            if include_extended_detail:
                ext = await self.inspect_hospital_extended_detail(ykiho, client=http_client)
                specialty_fields = ext.specialty_hospital_fields
                special_treatments = ext.special_treatments
                nursing_grades = ext.nursing_grades
                partial_errors.extend(ext.partial_errors)
                if specialty_fields:
                    badges.append(f"보건복지부 지정 전문병원 ({', '.join(specialty_fields[:2])})")
                if nursing_grades:
                    badges.append(f"간호등급 {nursing_grades[0]}")

            return HospitalQualityProfile(
                ykiho=ykiho,
                yadm_nm=resolved_name,
                addr=addr,
                telno=telno,
                lat=lat,
                lng=lng,
                distance_m=distance_m,
                total_specialists=total_spec,
                target_dept_specialists=target_spec,
                specialists_by_dept=specialists[:10],
                has_required_equipment=has_req_equip,
                equipment_highlights=equipments[:8],
                evaluation_grades=eval_grades,
                grade1_count=grade1_count,
                weekday_hours=weekday_hours,
                saturday_hours=saturday_hours,
                is_saturday_open=is_saturday_open,
                is_night_open=is_night_open,
                night_hours_note=night_hours_note,
                transit_summary=transit_summary,
                sunday_closed_note=str(dtl_item.get("noTrmtSun") or "").strip(),
                holiday_closed_note=str(dtl_item.get("noTrmtHoli") or "").strip(),
                lunch_hours=str(dtl_item.get("lunchWeek") or "").strip(),
                parking_qty=park_qty,
                parking_fee_note=park_note,
                specialty_hospital_fields=specialty_fields,
                special_treatments=special_treatments,
                nursing_grades=nursing_grades,
                quality_badges=badges,
                partial_errors=partial_errors,
            )
        finally:
            if owns:
                await http_client.aclose()
