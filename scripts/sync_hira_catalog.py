"""Phase 1: 심평원 공식 비급여 항목코드(943건) 및 시도별/종별 가격 통계 SQLite 동기화 스크립트.

월 1회 갱신되는 심평원 비급여 마스터·통계 데이터를 경량 SQLite(data/hira_catalog.sqlite)에
사전 인덱싱하여 런타임 조회 지연을 6.7초 → 1ms 미만으로 단축합니다.
"""

from __future__ import annotations

import asyncio
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

import httpx

from medipass.config import DATA_DIR, get_settings
from medipass.core.xml_utils import parse_public_api_payload

BASE_URL = "https://apis.data.go.kr/B551182/nonPaymentDamtInfoService"
DB_PATH = DATA_DIR / "hira_catalog.sqlite"


async def _fetch_all_pages(
    client: httpx.AsyncClient,
    operation: str,
    api_key: str,
    page_size: int = 100,
) -> list[dict[str, Any]]:
    all_items: list[dict[str, Any]] = []
    page = 1
    while True:
        last_exc: Exception | None = None
        parsed: dict[str, Any] | None = None
        for attempt in range(5):
            try:
                resp = await client.get(
                    f"{BASE_URL}/{operation}",
                    params={
                        "serviceKey": api_key,
                        "pageNo": page,
                        "numOfRows": page_size,
                    },
                )
                resp.raise_for_status()
                candidate = parse_public_api_payload(resp.text)
                if candidate["result_code"] in ("00", "0"):
                    parsed = candidate
                    break
                if candidate["result_code"] in ("99", "01", "02", "05", "1", "2", "5"):
                    wait_s = 1.5 * (attempt + 1)
                    print(
                        f"  [RETRY] {operation} p.{page} transient code={candidate['result_code']} "
                        f"→ {wait_s:.1f}s 대기"
                    )
                    await asyncio.sleep(wait_s)
                    continue
                raise RuntimeError(
                    f"{operation} 실패: code={candidate['result_code']}, msg={candidate['result_msg']}"
                )
            except httpx.HTTPError as exc:
                last_exc = exc
                wait_s = 1.5 * (attempt + 1)
                print(f"  [RETRY] {operation} p.{page} {type(exc).__name__} → {wait_s:.1f}s 대기")
                await asyncio.sleep(wait_s)
        if parsed is None:
            raise RuntimeError(f"{operation} page={page} 재시도 초과 실패: {last_exc}")

        items = parsed["items"]
        if not items:
            break
        all_items.extend(items)
        print(f"  · {operation} page {page}: 누적 {len(all_items)}/{parsed['total_count']}건")
        if len(all_items) >= parsed["total_count"] or len(items) < page_size:
            break
        page += 1
        await asyncio.sleep(0.4)
    return all_items


def _int_or_zero(value: Any) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return 0


def _save_to_sqlite(
    db_path: Path,
    codes: list[dict[str, Any]],
    sido_stats: list[dict[str, Any]],
    clcd_stats: list[dict[str, Any]],
) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = db_path.with_suffix(".sqlite.tmp")
    if tmp_path.exists():
        tmp_path.unlink()

    conn = sqlite3.connect(tmp_path)
    cur = conn.cursor()

    cur.executescript(
        """
        CREATE TABLE nonpayment_codes (
            npay_cd TEXT PRIMARY KEY,
            npay_kor_nm TEXT NOT NULL,
            mdiv_cd TEXT,
            mdiv_nm TEXT,
            sdiv_cd TEXT,
            sdiv_nm TEXT,
            dtl_div_cd TEXT,
            dtl_div_nm TEXT,
            cmmt_txt TEXT,
            adt_fr_dd TEXT,
            adt_end_dd TEXT
        );

        CREATE INDEX idx_codes_kor_nm ON nonpayment_codes(npay_kor_nm);
        CREATE INDEX idx_codes_mdiv_nm ON nonpayment_codes(mdiv_nm);

        CREATE TABLE nonpayment_sido_stats (
            npay_cd TEXT PRIMARY KEY,
            npay_kor_nm TEXT,
            std_date TEXT,
            prc_min_all INTEGER,
            prc_max_all INTEGER,
            prc_avg_all INTEGER,
            midd_avg_all INTEGER,
            raw_json TEXT NOT NULL
        );

        CREATE TABLE nonpayment_clcd_stats (
            npay_cd TEXT PRIMARY KEY,
            npay_kor_nm TEXT,
            std_date TEXT,
            prc_min_all INTEGER,
            prc_max_all INTEGER,
            prc_avg_all INTEGER,
            midd_avg_all INTEGER,
            prc_avg_usgh INTEGER,
            prc_avg_gnhp INTEGER,
            prc_avg_hosp INTEGER,
            raw_json TEXT NOT NULL
        );

        CREATE TABLE sync_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        """
    )

    import json
    from datetime import UTC, datetime

    # 중복 npayCd가 응답에 포함될 수 있어 INSERT OR REPLACE 사용
    cur.executemany(
        """
        INSERT OR REPLACE INTO nonpayment_codes (
            npay_cd, npay_kor_nm, mdiv_cd, mdiv_nm, sdiv_cd, sdiv_nm,
            dtl_div_cd, dtl_div_nm, cmmt_txt, adt_fr_dd, adt_end_dd
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                str(r.get("npayCd", "")).strip(),
                str(r.get("npayKorNm", "")).strip(),
                str(r.get("npayMdivCd", "")).strip(),
                str(r.get("npayMdivCdNm", "")).strip(),
                str(r.get("npaySdivCd", "")).strip(),
                str(r.get("npaySdivCdNm", "")).strip(),
                str(r.get("npayDtlDivCd", "")).strip(),
                str(r.get("npayDtlDivCdNm", "")).strip(),
                str(r.get("cmmtTxt", "")).strip(),
                str(r.get("adtFrDd", "")).strip(),
                str(r.get("adtEndDd", "")).strip(),
            )
            for r in codes
            if r.get("npayCd")
        ],
    )

    cur.executemany(
        """
        INSERT OR REPLACE INTO nonpayment_sido_stats (
            npay_cd, npay_kor_nm, std_date,
            prc_min_all, prc_max_all, prc_avg_all, midd_avg_all, raw_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                str(r.get("npayCd", "")).strip(),
                str(r.get("npayKorNm", "")).strip(),
                str(r.get("stdDate") or r.get("stddate") or "").strip(),
                _int_or_zero(r.get("prcMinAll")),
                _int_or_zero(r.get("prcMaxAll")),
                _int_or_zero(r.get("prcAvgAll")),
                _int_or_zero(r.get("middAvgAll")),
                json.dumps(r, ensure_ascii=False),
            )
            for r in sido_stats
            if r.get("npayCd")
        ],
    )

    cur.executemany(
        """
        INSERT OR REPLACE INTO nonpayment_clcd_stats (
            npay_cd, npay_kor_nm, std_date,
            prc_min_all, prc_max_all, prc_avg_all, midd_avg_all,
            prc_avg_usgh, prc_avg_gnhp, prc_avg_hosp, raw_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                str(r.get("npayCd", "")).strip(),
                str(r.get("npayKorNm", "")).strip(),
                str(r.get("stdDate") or r.get("stddate") or "").strip(),
                _int_or_zero(r.get("prcMinAll")),
                _int_or_zero(r.get("prcMaxAll")),
                _int_or_zero(r.get("prcAvgAll")),
                _int_or_zero(r.get("middAvgAll")),
                _int_or_zero(r.get("prcAvgUsgh")),
                _int_or_zero(r.get("prcAvgGnhp")),
                _int_or_zero(r.get("prcAvgHosp")),
                json.dumps(r, ensure_ascii=False),
            )
            for r in clcd_stats
            if r.get("npayCd")
        ],
    )

    cur.executemany(
        "INSERT OR REPLACE INTO sync_meta (key, value) VALUES (?, ?)",
        [
            ("synced_at_utc", datetime.now(UTC).isoformat()),
            ("codes_count", str(len(codes))),
            ("sido_stats_count", str(len(sido_stats))),
            ("clcd_stats_count", str(len(clcd_stats))),
        ],
    )

    conn.commit()
    conn.execute("VACUUM")
    conn.close()
    tmp_path.replace(db_path)


async def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    settings = get_settings()
    if not settings.has_hira_key():
        print("[ERR] DATA_GO_KR_API_KEY가 설정되어 있지 않습니다.")
        return 1

    key = settings.data_go_kr_api_key.get_secret_value()
    t0 = time.perf_counter()
    print("=== 심평원 비급여 코드·통계 SQLite 동기화 시작 ===")

    async with httpx.AsyncClient(timeout=45.0) as client:
        codes = await _fetch_all_pages(client, "getNonPaymentItemCodeList2", key, page_size=200)
        sido_stats = await _fetch_all_pages(client, "getNonPaymentItemSidoCdList", key, page_size=150)
        clcd_stats = await _fetch_all_pages(client, "getNonPaymentItemClcdList", key, page_size=150)

    _save_to_sqlite(DB_PATH, codes, sido_stats, clcd_stats)
    elapsed = round(time.perf_counter() - t0, 2)
    size_kb = round(DB_PATH.stat().st_size / 1024, 1)
    print(
        f"[DONE] 동기화 완료 ({elapsed}s) → {DB_PATH.name} ({size_kb} KB) | "
        f"코드={len(codes)}건, 시도통계={len(sido_stats)}건, 종별통계={len(clcd_stats)}건"
    )

    # 주요 고빈도 비급여 항목 매칭 샘플 출력
    conn = sqlite3.connect(DB_PATH)
    print("\n=== 주요 비급여 항목 공식 npayCd 샘플 확인 ===")
    for kw in ("도수치료", "요추", "슬관절", "체외충격파", "증식치료", "대상포진", "인플루엔자", "치과임플란트", "인공수정체"):
        rows = conn.execute(
            """
            SELECT c.npay_cd, c.npay_kor_nm, COALESCE(s.prc_avg_all, 0), COALESCE(s.midd_avg_all, 0)
            FROM nonpayment_codes c
            LEFT JOIN nonpayment_sido_stats s ON c.npay_cd = s.npay_cd
            WHERE c.npay_kor_nm LIKE ?
            ORDER BY COALESCE(s.prc_avg_all, 0) DESC
            LIMIT 3
            """,
            (f"%{kw}%",),
        ).fetchall()
        print(f"  [{kw}] → {len(rows)}건")
        for cd, nm, avg_p, mid_p in rows:
            print(f"     - {cd}: {nm} (전국평균={avg_p:,}원, 중간={mid_p:,}원)")
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
