"""1단계 추가 3대 공공 API 실통신·승인 상태 검증 CLI (인증키 미노출).

사용법:
    uv run python scripts/verify_enrichment_apis.py
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path

from medipass.config import DATA_DIR, get_settings
from medipass.core.hira_client import HiraClient
from medipass.core.public_enrichment import KoihaAccreditationClient, Silson24Client

APPLY_URLS = {
    "silson24_15140821": "https://www.data.go.kr/data/15140821/openapi.do",
    "hira_madm_15001699": "https://www.data.go.kr/data/15001699/openapi.do",
    "koiha_acute_15134308": "https://www.data.go.kr/data/15134308/openapi.do",
}


def _pick_sample_ykiho(cache_path: Path) -> tuple[str, str] | None:
    if not cache_path.exists():
        return None
    with sqlite3.connect(cache_path) as conn:
        rows = conn.execute(
            "SELECT payload_json FROM api_cache WHERE namespace = 'hira_nonpay_hosp' LIMIT 5"
        ).fetchall()
    for (raw,) in rows:
        data = json.loads(raw)
        for item in data.get("items") or []:
            nm = str(item.get("yadmNm") or "").strip()
            yk = str(item.get("ykiho") or "").strip()
            if nm and yk:
                return nm, yk
    return None


async def main() -> None:
    settings = get_settings()
    if not settings.has_hira_key():
        print("[FAIL] .env에 DATA_GO_KR_API_KEY가 설정되어 있지 않습니다.")
        return

    print("=== MediPass Stage 1: 추가 3대 공공 API 실통신 검증 ===")

    # 1. 보험개발원 실손24 (15140821)
    s24 = Silson24Client(settings=settings)
    s24_recs, s24_status = await s24.fetch_page(page_no=1, num_of_rows=3, timeout_seconds=10.0)
    print(
        f"[1] 보험개발원 실손24 (15140821): status={s24_status.status} "
        f"code={s24_status.result_code} total={s24_status.total_count} fetched={len(s24_recs)}"
    )
    if s24_status.status == "KEY_NOT_REGISTERED":
        print(f"    -> 공공데이터포털 자동승인 활용신청 필요: {APPLY_URLS['silson24_15140821']}")
    elif s24_recs:
        sample = s24_recs[0]
        print(
            f"    -> 샘플: {sample.yadm_nm} ({sample.cl_cd_nm}) | open={sample.is_open} | "
            f"ykiho_present={bool(sample.ykiho)}"
        )

    # 2. 심평원 의료기관별상세 v2.8 추가 오퍼레이션 (15001699)
    sample_hosp = _pick_sample_ykiho(DATA_DIR / "cache.sqlite")
    if sample_hosp:
        nm, yk = sample_hosp
        hira = HiraClient(settings=settings)
        ext = await hira.inspect_hospital_extended_detail(yk, read_timeout=10.0)
        hira_state = "OK" if not ext.partial_errors else f"PARTIAL({len(ext.partial_errors)} errors)"
        print(
            f"[2] 심평원 의료기관상세 v2.8 확장 (15001699) [{nm}]: status={hira_state} "
            f"전문병원={ext.specialty_hospital_fields} 특수진료={len(ext.special_treatments)}건 "
            f"간호등급={ext.nursing_grades[:3]}"
        )
        if ext.partial_errors:
            print(f"    -> 참고: {ext.partial_errors}")
    else:
        print("[2] 심평원 의료기관상세 v2.8 확장: 로컬 캐시에 샘플 ykiho 없음")

    # 3. 의료기관평가인증원 급성기 인증 (15134308)
    koiha = KoihaAccreditationClient(settings=settings)
    koiha_idx, koiha_status = await koiha.fetch_acute_statuses(timeout_seconds=12.0)
    print(
        f"[3] 의료기관평가인증원 급성기 인증 (15134308): status={koiha_status.status} "
        f"code={koiha_status.result_code} total={koiha_status.total_count} fetched={len(koiha_idx)}"
    )
    if koiha_status.status == "KEY_NOT_REGISTERED":
        print(f"    -> 공공데이터포털 자동승인 활용신청 필요: {APPLY_URLS['koiha_acute_15134308']}")
    elif len(koiha_idx) > 0:
        sample_acc = koiha_idx.records[0]
        print(
            f"    -> 샘플: {sample_acc.instt_nm} | 등급={sample_acc.compt_sttus} | "
            f"기간={sample_acc.crtfc_bgnde}~{sample_acc.crtfc_endde} | 유효={sample_acc.is_currently_valid}"
        )


if __name__ == "__main__":
    asyncio.run(main())
