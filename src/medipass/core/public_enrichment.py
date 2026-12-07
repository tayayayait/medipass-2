"""추가 공공데이터 어댑터: 보험개발원 실손24(15140821) + 의료기관평가인증원 급성기 인증(15134308).

보안·설계 원칙:
- 공식 HTTPS 공공데이터포털 엔드포인트(`apis.data.go.kr`)만 하드코딩 허용 (SSRF 차단).
- `serviceKey`는 `Settings.data_go_kr_api_key(SecretStr)`에서만 읽으며 로그·에러·캐시키에 절대 노출 금지.
- Be My Agent 런타임 외부 호출 대신 로컬 배치 수집 → `Knowledge` 내부 적재(Zero-Egress) 파이프라인의
  정확한 정규화·조인 계층으로 사용한다.
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import date
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel

from medipass.config import Settings, get_settings
from medipass.core.cache import TwoTierCache, get_shared_cache
from medipass.core.models import (
    HospitalEnrichmentSummary,
    HospitalExtendedDetail,
    KoihaAccreditationRecord,
    Silson24Institution,
)
from medipass.core.xml_utils import parse_public_api_payload

SILSON24_ENDPOINT = "https://apis.data.go.kr/B552772/silson24/recuperation-institutions"
KOIHA_ACUTE_STATUS_ENDPOINT = (
    "https://apis.data.go.kr/B554584/hptlCrtfcSttusList/"
    "Medicalinstitutioncertificationstatus_Acutephase"
)
KOIHA_ACUTE_DETAIL_ENDPOINT = (
    "https://apis.data.go.kr/B554584/hptlCrtfcSttusList/"
    "Medicalinstitutioncertificationdetails_Acutestage"
)

_LEGAL_PREFIX_RE = re.compile(
    r"(?:\((?:의|재|사|학|유|주)\)|(?:의료|학교|사회복지|재단|사단|국립)법인)",
)
_FOUNDATION_PREFIX_RE = re.compile(r"^[가-힣A-Za-z0-9]{1,12}(?:의료재단|의료원|재단)\s*")
_NON_WORD_RE = re.compile(r"[\s\-_·.,()\[\]/]+")
_SIDO_ALIASES: dict[str, str] = {
    "서울특별시": "서울",
    "서울시": "서울",
    "서울": "서울",
    "경기도": "경기",
    "경기": "경기",
    "인천광역시": "인천",
    "인천시": "인천",
    "인천": "인천",
    "부산광역시": "부산",
    "부산시": "부산",
    "부산": "부산",
    "대구광역시": "대구",
    "대구시": "대구",
    "대구": "대구",
    "대전광역시": "대전",
    "대전시": "대전",
    "대전": "대전",
    "광주광역시": "광주",
    "광주시": "광주",
    "광주": "광주",
    "울산광역시": "울산",
    "울산시": "울산",
    "울산": "울산",
    "세종특별자치시": "세종",
    "세종시": "세종",
    "세종": "세종",
    "강원특별자치도": "강원",
    "강원도": "강원",
    "강원": "강원",
    "충청북도": "충북",
    "충북": "충북",
    "충청남도": "충남",
    "충남": "충남",
    "전북특별자치도": "전북",
    "전라북도": "전북",
    "전북": "전북",
    "전라남도": "전남",
    "전남": "전남",
    "전남광주통합특별시": "전남광주",
    "전남광주": "전남광주",
    "경상북도": "경북",
    "경북": "경북",
    "경상남도": "경남",
    "경남": "경남",
    "제주특별자치도": "제주",
    "제주도": "제주",
    "제주": "제주",
}
_SUBREGION_RE = re.compile(r"([가-힣]{1,6}(?:시|군|구))")
_INVALID_ACCREDITATION_KEYWORDS = ("불인증", "취소", "만료", "반납")


class ApiFetchStatus(BaseModel):
    """공공 API 수집 결과 상태(인증키 미노출)."""

    api_name: str
    status: Literal[
        "OK",
        "NO_API_KEY",
        "KEY_NOT_REGISTERED",
        "API_ERROR",
        "HTTP_ERROR",
        "TIMEOUT",
        "PARSE_ERROR",
    ]
    result_code: str = ""
    message: str = ""
    total_count: int = 0
    fetched_count: int = 0


def normalize_hospital_name(name: str) -> str:
    """법인 표기·기호·공백을 제거해 결정론적 병원명 매칭 키를 생성한다."""
    cleaned = _LEGAL_PREFIX_RE.sub("", name or "")
    return _NON_WORD_RE.sub("", cleaned).lower()


def normalize_hospital_brand(name: str) -> str:
    """법인 표기 외에 선행 'OO의료재단/재단' 접두까지 제거한 보조 브랜드 매칭 키를 생성한다."""
    cleaned = _LEGAL_PREFIX_RE.sub("", name or "").strip()
    cleaned = _FOUNDATION_PREFIX_RE.sub("", cleaned)
    return _NON_WORD_RE.sub("", cleaned).lower()


def extract_region_tokens(address: str) -> tuple[str | None, set[str]]:
    """주소 문자열에서 정규화된 (시도, 시/군/구 집합)을 추출한다."""
    text = (address or "").strip()
    if not text:
        return None, set()

    sido: str | None = None
    first_token = text.split()[0]
    if first_token in _SIDO_ALIASES:
        sido = _SIDO_ALIASES[first_token]
    else:
        for alias, canonical in _SIDO_ALIASES.items():
            if text.startswith(alias):
                sido = canonical
                break

    subregions: set[str] = set()
    for token in _SUBREGION_RE.findall(text):
        # 광역시/특별시 자체는 시군구 토큰에서 제외
        if token in _SIDO_ALIASES:
            continue
        subregions.add(token[:-1])  # 예: "분당구" -> "분당", "성남시" -> "성남"
    return sido, subregions


def _sidos_compatible(sido_a: str, sido_b: str) -> bool:
    if sido_a == sido_b:
        return True
    merged = {"전남", "광주", "전남광주"}
    return sido_a in merged and sido_b in merged and ("전남광주" in (sido_a, sido_b))


_CARDINAL_GU = frozenset({"동", "서", "남", "북", "중"})


def regions_compatible(addr_a: str, addr_b: str) -> bool:
    """동명이원 오매칭 방지를 위해 두 주소의 시·도 및 시·군·구 정합성을 검증한다."""
    sido_a, sub_a = extract_region_tokens(addr_a)
    sido_b, sub_b = extract_region_tokens(addr_b)

    if sido_a and sido_b and not _sidos_compatible(sido_a, sido_b):
        return False
    if sub_a and sub_b:
        if sub_a & sub_b:
            return True
        # 심평원 복합 시군구 표기('성남분당', '용인수지', '부산해운대')와 도로명('성남', '분당') 정합 처리
        for a in sub_a:
            for b in sub_b:
                if (len(b) >= 2 and (a.endswith(b) or a.startswith(b))) or (
                    len(a) >= 2 and (b.endswith(a) or b.startswith(a))
                ):
                    return True
                # 광역시 1글자 방위구('광주동'<->'동', '대전서'<->'서', '대구중'<->'중') 정합 처리
                if (
                    sido_a
                    and sido_b
                    and _sidos_compatible(sido_a, sido_b)
                    and (
                        (b in _CARDINAL_GU and a.endswith(b) and len(a) >= 3)
                        or (a in _CARDINAL_GU and b.endswith(a) and len(b) >= 3)
                    )
                ):
                    return True
        return False
    # 최소한 시·도라도 양쪽에서 확인되어 일치해야 주소 검증 통과
    return bool(sido_a and sido_b and _sidos_compatible(sido_a, sido_b))


def parse_ymd_date(raw: str) -> date | None:
    """YYYYMMDD, YYYY-MM-DD, YYYY.MM.DD, YYYYMMDDHHmmss 형식에서 날짜를 파싱한다."""
    digits = "".join(ch for ch in (raw or "") if ch.isdigit())
    if len(digits) < 8:
        return None
    try:
        return date(int(digits[:4]), int(digits[4:6]), int(digits[6:8]))
    except ValueError:
        return None


def format_ymd(raw: str) -> str:
    parsed = parse_ymd_date(raw)
    return parsed.isoformat() if parsed else ""


def is_accreditation_valid(
    bgnde: str,
    endde: str,
    compt_sttus: str = "",
    *,
    reference_date: date | None = None,
) -> bool:
    """급성기 의료기관 인증이 기준일 시점에 유효한지 결정론적으로 판별한다."""
    if any(bad in (compt_sttus or "") for bad in _INVALID_ACCREDITATION_KEYWORDS):
        return False
    end_dt = parse_ymd_date(endde)
    if end_dt is None:
        return False
    ref = reference_date or date.today()
    if end_dt < ref:
        return False
    start_dt = parse_ymd_date(bgnde)
    return not (start_dt is not None and start_dt > ref)


def _classify_gateway_error(result_code: str, result_msg: str) -> tuple[
    Literal["KEY_NOT_REGISTERED", "API_ERROR", "PARSE_ERROR"],
    str,
]:
    code = (result_code or "").strip()
    msg = (result_msg or "").strip()
    if code == "30" or "NOT_REGISTERED" in msg.upper() or "등록되지 않은" in msg:
        return (
            "KEY_NOT_REGISTERED",
            "공공데이터포털에서 해당 API 활용신청(자동승인)이 필요합니다.",
        )
    if code in ("PARSE_ERROR", "UNSAFE_XML", "EMPTY"):
        return "PARSE_ERROR", msg or "응답 파싱 실패"
    return "API_ERROR", f"공공 API 오류(code={code}: {msg})"


class Silson24Index:
    """보험개발원 실손24 참여 요양기관 결정론적 매칭 인덱스 (ykiho 1순위 + 기관명·지역 2순위)."""

    def __init__(self, records: list[Silson24Institution] | None = None) -> None:
        self._records: list[Silson24Institution] = list(records or [])
        self._by_ykiho: dict[str, Silson24Institution] = {}
        self._by_name: dict[str, list[Silson24Institution]] = {}
        for rec in self._records:
            if rec.ykiho:
                # 동일 ykiho 중복 시 운영중(is_open=True) 및 최신 변경일 우선
                prev = self._by_ykiho.get(rec.ykiho)
                if prev is None or (rec.is_open, rec.last_modified_date) >= (
                    prev.is_open,
                    prev.last_modified_date,
                ):
                    self._by_ykiho[rec.ykiho] = rec
            norm = normalize_hospital_name(rec.yadm_nm)
            if norm:
                self._by_name.setdefault(norm, []).append(rec)

    def __len__(self) -> int:
        return len(self._records)

    @property
    def records(self) -> list[Silson24Institution]:
        return list(self._records)

    def lookup(
        self,
        *,
        ykiho: str = "",
        yadm_nm: str = "",
        address: str = "",
    ) -> tuple[Silson24Institution | None, Literal["ykiho", "name_region", "none"]]:
        """암호화 요양기호(ykiho) 정확 매칭 후 실패 시 정규화 병원명+지역 정합성으로 매칭한다."""
        cleaned_ykiho = ykiho.strip()
        if cleaned_ykiho and cleaned_ykiho in self._by_ykiho:
            return self._by_ykiho[cleaned_ykiho], "ykiho"

        norm = normalize_hospital_name(yadm_nm)
        if not norm:
            return None, "none"
        candidates = self._by_name.get(norm, [])
        matched = [c for c in candidates if regions_compatible(address, c.address)]
        if not matched:
            return None, "none"
        matched.sort(key=lambda c: (1 if c.is_open else 0, c.last_modified_date), reverse=True)
        return matched[0], "name_region"

    def save_json(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = [r.model_dump(mode="json") for r in self._records]
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    @classmethod
    def load_json(cls, path: Path) -> Silson24Index:
        if not path.exists():
            return cls([])
        raw = json.loads(path.read_text(encoding="utf-8"))
        return cls([Silson24Institution.model_validate(item) for item in raw])


class KoihaIndex:
    """의료기관평가인증원 급성기 의료기관 인증현황 매칭 인덱스 (병원명 + 지역 + 유효기간 검증)."""

    def __init__(self, records: list[KoihaAccreditationRecord] | None = None) -> None:
        self._records: list[KoihaAccreditationRecord] = list(records or [])
        self._by_name: dict[str, list[KoihaAccreditationRecord]] = {}
        self._by_brand: dict[str, list[KoihaAccreditationRecord]] = {}
        for rec in self._records:
            norm = normalize_hospital_name(rec.instt_nm)
            if norm:
                self._by_name.setdefault(norm, []).append(rec)
            brand = normalize_hospital_brand(rec.instt_nm)
            if brand and brand != norm:
                self._by_brand.setdefault(brand, []).append(rec)

    def __len__(self) -> int:
        return len(self._records)

    @property
    def records(self) -> list[KoihaAccreditationRecord]:
        return list(self._records)

    def lookup(
        self,
        *,
        yadm_nm: str,
        address: str,
        reference_date: date | None = None,
    ) -> KoihaAccreditationRecord | None:
        """정규화 병원명(또는 재단접두 제거 브랜드명) + 지역 일치 + 유효기간을 모두 충족하는 인증 반환."""
        norm = normalize_hospital_name(yadm_nm)
        brand = normalize_hospital_brand(yadm_nm)
        candidates: list[KoihaAccreditationRecord] = []
        if norm:
            candidates.extend(self._by_name.get(norm, []))
            candidates.extend(self._by_brand.get(norm, []))
        if brand and brand != norm:
            candidates.extend(self._by_name.get(brand, []))
            candidates.extend(self._by_brand.get(brand, []))

        valid_matches: list[KoihaAccreditationRecord] = []
        seen_keys: set[tuple[str, str, str]] = set()
        for rec in candidates:
            dedup_key = (rec.instt_nm, rec.crtfc_bgnde, rec.crtfc_endde)
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)
            if not regions_compatible(address, rec.instt_adres):
                continue
            if is_accreditation_valid(
                rec.crtfc_bgnde,
                rec.crtfc_endde,
                rec.compt_sttus,
                reference_date=reference_date,
            ):
                valid_matches.append(rec)
        if not valid_matches:
            return None
        valid_matches.sort(key=lambda r: (r.crtfc_endde, r.cycle_se), reverse=True)
        return valid_matches[0]

    def save_json(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = [r.model_dump(mode="json") for r in self._records]
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    @classmethod
    def load_json(cls, path: Path) -> KoihaIndex:
        if not path.exists():
            return cls([])
        raw = json.loads(path.read_text(encoding="utf-8"))
        return cls([KoihaAccreditationRecord.model_validate(item) for item in raw])


class Silson24Client:
    """보험개발원 실손24 참여 요양기관 안내 서비스(15140821) 비동기 클라이언트."""

    def __init__(
        self,
        settings: Settings | None = None,
        cache: TwoTierCache | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.cache = cache or get_shared_cache(ttl_seconds=self.settings.cache_ttl_seconds)
        self._external_client = http_client

    def _parse_item(self, row: dict[str, Any]) -> Silson24Institution | None:
        name = str(row.get("recuperationInstitutionName") or "").strip()
        if not name:
            return None
        open_raw = str(row.get("openYn") or "Y").strip().upper()
        return Silson24Institution(
            ykiho=str(row.get("encryptionRecuperationInstitutionNumber") or "").strip(),
            yadm_nm=name,
            cl_cd=str(row.get("recuperationInstitutionAssortmentCode") or "").strip(),
            cl_cd_nm=str(row.get("recuperationInstitutionAssortmentCodeName") or "").strip(),
            zip_code=str(row.get("zipCode") or "").strip(),
            address=str(row.get("address") or "").strip(),
            is_open=open_raw == "Y",
            open_date=format_ymd(str(row.get("openDateTime") or "")),
            last_modified_date=format_ymd(str(row.get("lastModifiedDateTime") or "")),
        )

    async def fetch_page(
        self,
        *,
        page_no: int = 1,
        num_of_rows: int = 100,
        start_datetime: str | None = None,
        end_datetime: str | None = None,
        timeout_seconds: float = 10.0,
    ) -> tuple[list[Silson24Institution], ApiFetchStatus]:
        """실손24 참여 요양기관 1페이지를 조회한다."""
        if not self.settings.has_hira_key():
            return [], ApiFetchStatus(
                api_name="silson24_15140821",
                status="NO_API_KEY",
                message="DATA_GO_KR_API_KEY가 설정되지 않았습니다.",
            )

        params_for_cache: dict[str, Any] = {
            "pageNo": max(1, page_no),
            "numOfRows": max(1, min(1000, num_of_rows)),
        }
        if start_datetime:
            params_for_cache["startDateTime"] = start_datetime
        if end_datetime:
            params_for_cache["endDateTime"] = end_datetime

        cache_key = TwoTierCache.make_key("silson24_page", params_for_cache)
        cached, _ = self.cache.get(cache_key)
        if cached is not None and not cached.get("__negative__"):
            records = [
                r
                for row in cached.get("items", [])
                if (r := self._parse_item(row)) is not None
            ]
            return records, ApiFetchStatus(
                api_name="silson24_15140821",
                status="OK",
                result_code=str(cached.get("result_code", "00")),
                message="OK (cache)",
                total_count=int(cached.get("total_count", len(records))),
                fetched_count=len(records),
            )

        req_params = {
            "serviceKey": self.settings.data_go_kr_api_key.get_secret_value(),
            **params_for_cache,
        }
        owns = self._external_client is None
        client = self._external_client or httpx.AsyncClient(
            timeout=httpx.Timeout(connect=3.0, read=timeout_seconds, write=3.0, pool=3.0)
        )
        try:
            resp = await client.get(SILSON24_ENDPOINT, params=req_params)
            parsed = parse_public_api_payload(resp.text)
            if resp.status_code >= 400:
                err_status, err_msg = _classify_gateway_error(
                    parsed.get("result_code", str(resp.status_code)),
                    parsed.get("result_msg", f"HTTP {resp.status_code}"),
                )
                return [], ApiFetchStatus(
                    api_name="silson24_15140821",
                    status=err_status if err_status == "KEY_NOT_REGISTERED" else "HTTP_ERROR",
                    result_code=str(parsed.get("result_code") or resp.status_code),
                    message=err_msg,
                )

            if parsed["result_code"] not in ("00", "0", "0000", "200"):
                err_status, err_msg = _classify_gateway_error(
                    parsed["result_code"], parsed["result_msg"]
                )
                return [], ApiFetchStatus(
                    api_name="silson24_15140821",
                    status=err_status,
                    result_code=parsed["result_code"],
                    message=err_msg,
                )

            self.cache.set(cache_key, "silson24_page", parsed)
            records = [
                r for row in parsed["items"] if (r := self._parse_item(row)) is not None
            ]
            return records, ApiFetchStatus(
                api_name="silson24_15140821",
                status="OK",
                result_code=parsed["result_code"],
                message=parsed["result_msg"],
                total_count=parsed["total_count"],
                fetched_count=len(records),
            )
        except httpx.TimeoutException:
            return [], ApiFetchStatus(
                api_name="silson24_15140821",
                status="TIMEOUT",
                message="실손24 API 응답 시간 초과",
            )
        except httpx.HTTPError as exc:
            return [], ApiFetchStatus(
                api_name="silson24_15140821",
                status="HTTP_ERROR",
                message=f"실손24 API 통신 오류({type(exc).__name__})",
            )
        finally:
            if owns:
                await client.aclose()

    async def fetch_all_institutions(
        self,
        *,
        num_of_rows: int = 1000,
        max_pages: int = 80,
        start_datetime: str | None = None,
        end_datetime: str | None = None,
        timeout_seconds: float = 12.0,
        concurrency: int = 8,
    ) -> tuple[Silson24Index, ApiFetchStatus]:
        """페이지네이션을 병렬 안전 상한(max_pages) 내에서 순회해 실손24 전체 참여 기관 인덱스를 생성한다."""
        all_records: list[Silson24Institution] = []
        first_records, first_status = await self.fetch_page(
            page_no=1,
            num_of_rows=num_of_rows,
            start_datetime=start_datetime,
            end_datetime=end_datetime,
            timeout_seconds=timeout_seconds,
        )
        if first_status.status != "OK":
            return Silson24Index([]), first_status

        all_records.extend(first_records)
        total = first_status.total_count
        effective_rows = max(len(first_records), 1)
        if total > len(all_records) and first_records:
            total_pages = min(max_pages, (total + effective_rows - 1) // effective_rows)
            sem = asyncio.Semaphore(max(1, concurrency))

            async def _fetch_one(p: int) -> list[Silson24Institution]:
                async with sem:
                    recs, st = await self.fetch_page(
                        page_no=p,
                        num_of_rows=effective_rows,
                        start_datetime=start_datetime,
                        end_datetime=end_datetime,
                        timeout_seconds=timeout_seconds,
                    )
                    return recs if st.status == "OK" else []

            page_batches = await asyncio.gather(*[_fetch_one(p) for p in range(2, total_pages + 1)])
            for batch in page_batches:
                all_records.extend(batch)

        return Silson24Index(all_records), ApiFetchStatus(
            api_name="silson24_15140821",
            status="OK",
            result_code=first_status.result_code,
            message=first_status.message,
            total_count=total,
            fetched_count=len(all_records),
        )


class KoihaAccreditationClient:
    """의료기관평가인증원 급성기 의료기관 인증현황(15134308) 비동기 클라이언트."""

    def __init__(
        self,
        settings: Settings | None = None,
        cache: TwoTierCache | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.cache = cache or get_shared_cache(ttl_seconds=self.settings.cache_ttl_seconds)
        self._external_client = http_client

    def _parse_item(
        self,
        row: dict[str, Any],
        *,
        reference_date: date | None = None,
    ) -> KoihaAccreditationRecord | None:
        name = str(row.get("insttNm") or "").strip()
        if not name:
            return None
        bgnde = format_ymd(str(row.get("crtfcBgnde") or ""))
        endde = format_ymd(str(row.get("crtfcEndde") or ""))
        grade = str(row.get("comptSttus") or "").strip()
        return KoihaAccreditationRecord(
            instt_nm=name,
            instt_asort=str(row.get("insttAsort") or "").strip(),
            instt_adres=str(row.get("insttAdres") or "").strip(),
            cycle_se=str(row.get("cycleSe") or "").strip(),
            crtfc_no=str(row.get("crtfcNo") or "").strip(),
            crtfc_issno_number=str(row.get("crtfcIssnoNumber") or "").strip(),
            crtfc_bgnde=bgnde,
            crtfc_endde=endde,
            compt_sttus=grade,
            is_currently_valid=is_accreditation_valid(
                bgnde, endde, grade, reference_date=reference_date
            ),
        )

    async def fetch_acute_statuses(
        self,
        *,
        reference_date: date | None = None,
        timeout_seconds: float = 15.0,
    ) -> tuple[KoihaIndex, ApiFetchStatus]:
        """급성기 의료기관 인증현황 목록을 조회해 정규화 인덱스를 반환한다."""
        if not self.settings.has_hira_key():
            return KoihaIndex([]), ApiFetchStatus(
                api_name="koiha_acute_15134308",
                status="NO_API_KEY",
                message="DATA_GO_KR_API_KEY가 설정되지 않았습니다.",
            )

        cache_key = TwoTierCache.make_key("koiha_acute_status", {"scope": "all"})
        cached, _ = self.cache.get(cache_key)
        if cached is not None and not cached.get("__negative__"):
            records = [
                r
                for row in cached.get("items", [])
                if (r := self._parse_item(row, reference_date=reference_date)) is not None
            ]
            return KoihaIndex(records), ApiFetchStatus(
                api_name="koiha_acute_15134308",
                status="OK",
                result_code=str(cached.get("result_code", "00")),
                message="OK (cache)",
                total_count=int(cached.get("total_count", len(records))),
                fetched_count=len(records),
            )

        owns = self._external_client is None
        client = self._external_client or httpx.AsyncClient(
            timeout=httpx.Timeout(connect=3.0, read=timeout_seconds, write=3.0, pool=3.0)
        )
        try:
            resp = await client.get(
                KOIHA_ACUTE_STATUS_ENDPOINT,
                params={"serviceKey": self.settings.data_go_kr_api_key.get_secret_value()},
            )
            parsed = parse_public_api_payload(resp.text)
            if resp.status_code >= 400:
                err_status, err_msg = _classify_gateway_error(
                    parsed.get("result_code", str(resp.status_code)),
                    parsed.get("result_msg", f"HTTP {resp.status_code}"),
                )
                return KoihaIndex([]), ApiFetchStatus(
                    api_name="koiha_acute_15134308",
                    status=err_status if err_status == "KEY_NOT_REGISTERED" else "HTTP_ERROR",
                    result_code=str(parsed.get("result_code") or resp.status_code),
                    message=err_msg,
                )

            if parsed["result_code"] not in ("00", "0", "0000", "200"):
                err_status, err_msg = _classify_gateway_error(
                    parsed["result_code"], parsed["result_msg"]
                )
                return KoihaIndex([]), ApiFetchStatus(
                    api_name="koiha_acute_15134308",
                    status=err_status,
                    result_code=parsed["result_code"],
                    message=err_msg,
                )

            self.cache.set(cache_key, "koiha_acute_status", parsed)
            records = [
                r
                for row in parsed["items"]
                if (r := self._parse_item(row, reference_date=reference_date)) is not None
            ]
            return KoihaIndex(records), ApiFetchStatus(
                api_name="koiha_acute_15134308",
                status="OK",
                result_code=parsed["result_code"],
                message=parsed["result_msg"],
                total_count=parsed["total_count"],
                fetched_count=len(records),
            )
        except httpx.TimeoutException:
            return KoihaIndex([]), ApiFetchStatus(
                api_name="koiha_acute_15134308",
                status="TIMEOUT",
                message="의료기관평가인증원 API 응답 시간 초과",
            )
        except httpx.HTTPError as exc:
            return KoihaIndex([]), ApiFetchStatus(
                api_name="koiha_acute_15134308",
                status="HTTP_ERROR",
                message=f"의료기관평가인증원 API 통신 오류({type(exc).__name__})",
            )
        finally:
            if owns:
                await client.aclose()


def build_enrichment_summary(
    *,
    ykiho: str,
    yadm_nm: str,
    address: str,
    extended_detail: HospitalExtendedDetail | None = None,
    silson24_index: Silson24Index | None = None,
    koiha_index: KoihaIndex | None = None,
    reference_date: date | None = None,
) -> HospitalEnrichmentSummary:
    """추가 3대 공공 API 데이터를 단일 병원의 결정론적 메타데이터·배지로 병합한다."""
    badges: list[str] = []

    is_silson24: bool | None = None
    silson24_method: Literal["ykiho", "name_region", "none"] = "none"
    silson24_open_date = ""
    if silson24_index is not None and len(silson24_index) > 0:
        rec, silson24_method = silson24_index.lookup(
            ykiho=ykiho, yadm_nm=yadm_nm, address=address
        )
        if rec is not None:
            is_silson24 = rec.is_open
            silson24_open_date = rec.open_date
            if rec.is_open:
                badges.append("실손24 서류없이 앱 청구 가능")
        else:
            is_silson24 = False

    specialty_fields: list[str] = []
    special_treatments: list[str] = []
    nursing_grades: list[str] = []
    if extended_detail is not None:
        specialty_fields = list(extended_detail.specialty_hospital_fields)
        special_treatments = list(extended_detail.special_treatments)
        nursing_grades = list(extended_detail.nursing_grades)
        if specialty_fields:
            badges.append(f"보건복지부 지정 전문병원 ({', '.join(specialty_fields[:2])})")
        if nursing_grades:
            badges.append(f"간호등급 {nursing_grades[0]}")

    koiha_accredited: bool | None = None
    koiha_grade = ""
    koiha_cycle = ""
    koiha_valid_period = ""
    if koiha_index is not None and len(koiha_index) > 0:
        acc = koiha_index.lookup(
            yadm_nm=yadm_nm, address=address, reference_date=reference_date
        )
        if acc is not None:
            koiha_accredited = True
            koiha_grade = acc.compt_sttus or "인증"
            koiha_cycle = acc.cycle_se
            if acc.crtfc_bgnde and acc.crtfc_endde:
                koiha_valid_period = f"{acc.crtfc_bgnde}~{acc.crtfc_endde}"
            elif acc.crtfc_endde:
                koiha_valid_period = f"~{acc.crtfc_endde}"
            period_suffix = f" ({koiha_valid_period})" if koiha_valid_period else ""
            badges.append(f"보건복지부 의료기관 인증{period_suffix}")
        else:
            koiha_accredited = False

    return HospitalEnrichmentSummary(
        is_silson24_enabled=is_silson24,
        silson24_match_method=silson24_method,
        silson24_open_date=silson24_open_date,
        specialty_hospital_fields=specialty_fields,
        special_treatments=special_treatments,
        nursing_grades=nursing_grades,
        koiha_accredited=koiha_accredited,
        koiha_grade=koiha_grade,
        koiha_cycle=koiha_cycle,
        koiha_valid_period=koiha_valid_period,
        enrichment_badges=badges,
    )
