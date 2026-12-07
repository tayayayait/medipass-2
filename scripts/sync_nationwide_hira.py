"""전국 17개 시도 × 고빈도 10대 비급여 병원 공시가격 일괄 수집기 (Stage 2 전국 확장).

특징:
- 전국 17개 시도(`110000` 서울 ~ `410000` 세종) × 10대 고빈도 비급여 항목을 시도 단위로 수집해
  구미·포항·창원·청주·천안·광주·대구·대전·울산·인천·수원·제주 등 전국 전 시·군·구 병원을 확보한다.
- 심평원 간헐적 `code=99` 및 타임아웃에 자동 지수 백오프 재시도 + 체크포인트 저장(`data/nationwide_hira_snapshot.json`)을 적용한다.
- 수집 결과에는 API 키/시크릿을 절대 기록하지 않는다.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import UTC, date, datetime
from typing import Any

import httpx

from medipass.config import DATA_DIR, get_settings
from medipass.core.xml_utils import parse_public_api_payload

HIRA_NONPAY_HOSP_URL = (
    "https://apis.data.go.kr/B551182/nonPaymentDamtInfoService/getNonPaymentItemHospList2"
)
TRANSIENT_CODES = {"99", "01", "02", "05", "1", "2", "5"}

ALL_17_SIDOS: tuple[tuple[str, str, str], ...] = (
    ("01", "110000", "서울"),
    ("02", "310000", "경기"),
    ("03", "220000", "인천"),
    ("04", "210000", "부산"),
    ("05", "230000", "대구"),
    # 2026 심평원 API 기준 광주광역시(구 240000)는 전남광주통합특별시(360000)에 통합 수록됨
    ("07", "250000", "대전"),
    ("08", "260000", "울산"),
    ("09", "410000", "세종"),
    ("10", "320000", "강원"),
    ("11", "330000", "충북"),
    ("12", "340000", "충남"),
    ("13", "350000", "전북"),
    ("14", "360000", "전남광주"),
    ("15", "370000", "경북"),
    ("16", "380000", "경남"),
    ("17", "390000", "제주"),
)

NATIONWIDE_ITEMS: tuple[tuple[str, str], ...] = (
    ("HE1110000", "허리 MRI (척추-요천추 일반)"),
    ("HE1090000", "목 MRI (척추-경추 일반)"),
    ("HE1200000", "무릎 MRI (슬관절 일반)"),
    ("HE1010001", "뇌 MRI (일반)"),
    ("MX1220000", "도수치료"),
    ("SZ0840000", "체외충격파치료 (근골격계)"),
    ("MY1430000", "증식치료 (척추·프롤로)"),
    ("EA0010000", "수면내시경 진정관리료 (Ⅰ)"),
    ("3Z5200303", "대상포진 예방접종 (싱그릭스주)"),
    ("3Z5201005", "자궁경부암 HPV 백신 (가다실9주)"),
)

SNAPSHOT_PATH = DATA_DIR / "nationwide_hira_snapshot.json"


def _to_int(val: Any) -> int:
    try:
        return int(float(str(val).strip()))
    except (TypeError, ValueError):
        return 0


async def _fetch_sido_item(
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    service_key: str,
    sido_cd: str,
    item_cd: str,
    *,
    num_of_rows: int = 500,
    max_pages: int = 2,
    max_attempts: int = 3,
) -> tuple[list[dict[str, Any]], bool]:
    """특정 시도 × 비급여 항목의 전체 병원 목록을 재시도·페이지네이션으로 수집한다."""
    collected: list[dict[str, Any]] = []
    seen_ykiho: set[str] = set()

    async def _call_page(page_no: int) -> dict[str, Any] | None:
        for attempt in range(max_attempts):
            try:
                async with sem:
                    resp = await client.get(
                        HIRA_NONPAY_HOSP_URL,
                        params={
                            "serviceKey": service_key,
                            "itemCd": item_cd,
                            "sidoCd": sido_cd,
                            "pageNo": page_no,
                            "numOfRows": num_of_rows,
                        },
                    )
                if resp.status_code == 200:
                    parsed = parse_public_api_payload(resp.text)
                    if parsed["result_code"] in ("00", "0"):
                        return parsed
                    if parsed["result_code"] in TRANSIENT_CODES:
                        await asyncio.sleep(0.5 * (attempt + 1))
                        continue
                    return None
                await asyncio.sleep(0.5 * (attempt + 1))
            except httpx.HTTPError:
                await asyncio.sleep(0.5 * (attempt + 1))
        return None

    first = await _call_page(1)
    if first is None:
        return [], False

    def _append_rows(rows: list[dict[str, Any]]) -> None:
        for r in rows:
            yk = str(r.get("ykiho") or "").strip()
            min_p = _to_int(r.get("minPrc"))
            max_p = _to_int(r.get("maxPrc")) or min_p
            if not yk or yk in seen_ykiho or min_p <= 0:
                continue
            seen_ykiho.add(yk)
            collected.append(
                {
                    "ykiho": yk,
                    "yadm_nm": str(r.get("yadmNm") or "").strip(),
                    "cl_cd_nm": str(r.get("clCdNm") or "").strip(),
                    "sido_cd": str(r.get("sidoCd") or sido_cd).strip(),
                    "sido_nm": str(r.get("sidoCdNm") or "").strip(),
                    "sggu_cd": str(r.get("sgguCd") or "").strip(),
                    "sggu_nm": str(r.get("sgguCdNm") or "").strip(),
                    "npay_cd": item_cd,
                    "min_prc_krw": min_p,
                    "max_prc_krw": max_p,
                }
            )

    _append_rows(first["items"])
    total = int(first.get("total_count") or len(collected))
    if total > len(collected) and first["items"]:
        total_pages = min(max_pages, (total + num_of_rows - 1) // num_of_rows)
        for p in range(2, total_pages + 1):
            nxt = await _call_page(p)
            if nxt is None or not nxt["items"]:
                break
            _append_rows(nxt["items"])

    return collected, True


async def sync_nationwide(
    *,
    concurrency: int = 4,
    resume: bool = True,
    sido_filter: set[str] | None = None,
    num_of_rows: int = 300,
    max_pages: int = 3,
    read_timeout: float = 30.0,
) -> int:
    settings = get_settings()
    if not settings.has_hira_key():
        print("[FAIL] .env에 DATA_GO_KR_API_KEY가 없습니다.")
        return 1
    key = settings.data_go_kr_api_key.get_secret_value().strip()

    store: dict[str, Any] = {
        "updated_at_utc": datetime.now(tz=UTC).isoformat(),
        "collected_date": date.today().isoformat(),
        "entries": {},
    }
    if resume and SNAPSHOT_PATH.exists():
        try:
            existing = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
            if isinstance(existing.get("entries"), dict):
                store["entries"] = existing["entries"]
        except json.JSONDecodeError:
            pass

    entries: dict[str, Any] = store["entries"]
    sem = asyncio.Semaphore(max(1, concurrency))
    today_str = date.today().isoformat()

    tasks_meta: list[tuple[str, str, str, str, str]] = []
    for order_no, sido_cd, sido_nm in ALL_17_SIDOS:
        if sido_filter and sido_nm not in sido_filter and sido_cd not in sido_filter:
            continue
        for item_cd, item_nm in NATIONWIDE_ITEMS:
            ekey = f"{sido_cd}:{item_cd}"
            if resume and ekey in entries and entries[ekey].get("ok"):
                continue
            tasks_meta.append((order_no, sido_cd, sido_nm, item_cd, item_nm))

    print(
        f"=== 전국 17개 시도 × 10대 비급여 일괄 수집 시작 (신규 대상 {len(tasks_meta)}건, "
        f"기완료 {len(entries)}건) ===",
        flush=True,
    )

    ok_cnt = 0
    fail_cnt = 0
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(connect=5.0, read=read_timeout, write=5.0, pool=10.0)
    ) as client:
        # 17개 시도(심평원 16개 권역코드) 전체 병렬 큐 실행 + 5건 완료마다 체크포인트 저장
        async def _run_one(
            order_no: str, sido_cd: str, sido_nm: str, item_cd: str, item_nm: str
        ) -> tuple[str, str, str, str, str, list[dict[str, Any]], bool]:
            rows, ok = await _fetch_sido_item(
                client,
                sem,
                key,
                sido_cd,
                item_cd,
                num_of_rows=num_of_rows,
                max_pages=max_pages,
            )
            return order_no, sido_cd, sido_nm, item_cd, item_nm, rows, ok

        coros = [_run_one(*t) for t in tasks_meta]
        for completed_batch, fut in enumerate(asyncio.as_completed(coros), start=1):
            order_no, sido_cd, sido_nm, item_cd, item_nm, rows, ok = await fut
            ekey = f"{sido_cd}:{item_cd}"
            if ok:
                ok_cnt += 1
                entries[ekey] = {
                    "ok": True,
                    "order_no": order_no,
                    "sido_cd": sido_cd,
                    "sido_nm": sido_nm,
                    "item_cd": item_cd,
                    "item_nm": item_nm,
                    "collected_date": today_str,
                    "hospitals": rows,
                }
            else:
                fail_cnt += 1
            if completed_batch % 5 == 0 or completed_batch == len(tasks_meta):
                store["updated_at_utc"] = datetime.now(tz=UTC).isoformat()
                store["collected_date"] = today_str
                SNAPSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
                SNAPSHOT_PATH.write_text(json.dumps(store, ensure_ascii=False), encoding="utf-8")
                print(
                    f"  진행 {completed_batch}/{len(tasks_meta)} (성공 {ok_cnt}, 실패 {fail_cnt}) "
                    f"— 최근: {sido_nm} {item_cd} ({len(rows)}건)",
                    flush=True,
                )

    total_entries_ok = sum(
        1 for k, v in entries.items() if v.get("ok") and not k.startswith("240000:")
    )
    total_hosp = sum(len(v.get("hospitals") or []) for v in entries.values() if v.get("ok"))
    print(
        f"\n=== 전국 수집 완료: 이번 성공 {ok_cnt}건 / 실패 {fail_cnt}건 | "
        f"누적 완료 조합 {total_entries_ok}/160 | 누적 병원 레코드 {total_hosp:,}건 ===",
        flush=True,
    )
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="전국 17개 시도 × 10대 비급여 병원 공시가격 수집기")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--num-of-rows", type=int, default=300)
    parser.add_argument("--max-pages", type=int, default=3)
    parser.add_argument("--read-timeout", type=float, default=30.0)
    parser.add_argument("--no-resume", action="store_true")
    parser.add_argument("--sidos", type=str, default="", help="특정 시도만 콤마 구분 (예: 경북,대구)")
    args = parser.parse_args()
    sido_filter = {x.strip() for x in args.sidos.split(",") if x.strip()} or None
    sys.exit(
        asyncio.run(
            sync_nationwide(
                concurrency=args.concurrency,
                resume=not args.no_resume,
                sido_filter=sido_filter,
                num_of_rows=args.num_of_rows,
                max_pages=args.max_pages,
                read_timeout=args.read_timeout,
            )
        )
    )


if __name__ == "__main__":
    main()
