"""심평원 943개 공식 비급여 항목코드 및 시도별/종별 통계 로컬 고속 조회기."""

from __future__ import annotations

import json
import re
import sqlite3
from functools import lru_cache
from pathlib import Path
from typing import Any

from medipass.config import DATA_DIR

CATALOG_JSON_PATH = DATA_DIR / "nonpayment_catalog_v1.json"
HIRA_SQLITE_PATH = DATA_DIR / "hira_catalog.sqlite"

SIDO_STAT_SUFFIX: dict[str, str] = {
    "110000": "Sl",
    "210000": "Ps",
    "220000": "Ich",
    "230000": "Tg",
    "240000": "Cln",  # 심평원 2026 통계 기준 전남·광주 통합(Cln)
    "250000": "Dj",
    "260000": "Usn",
    "310000": "Kyg",
    "320000": "Kaw",
    "330000": "Ccb",
    "340000": "Ccn",
    "350000": "Clb",
    "360000": "Cln",
    "370000": "Ksb",
    "380000": "Ksn",
    "390000": "Chj",
    "410000": "Sj",
}


def _normalize(text: str) -> str:
    return re.sub(r"[\s\-_/()·\[\]]+", "", text).lower()


@lru_cache(maxsize=1)
def load_curated_catalog() -> list[dict[str, Any]]:
    data = json.loads(CATALOG_JSON_PATH.read_text(encoding="utf-8"))
    return list(data.get("items", []))


def resolve_nonpayment_item(
    query: str,
    db_path: Path | None = None,
) -> dict[str, Any] | None:
    """자연어 진료명(예: '허리 MRI', '도수치료', '싱그릭스')을 공식 npayCd 및 메타정보로 변환한다."""
    cleaned = query.strip()
    if not cleaned:
        return None
    norm_q = _normalize(cleaned)

    # 1단계: 정확/동의어 우선 매칭 (큐레이션 25대 고빈도 항목)
    curated = load_curated_catalog()
    best_curated: tuple[int, dict[str, Any]] | None = None
    for item in curated:
        if item.get("npay_cd") and _normalize(item["npay_cd"]) == norm_q:
            best_curated = (1000, item)
            break
        for syn in [item["canonical_name"], *item.get("synonyms", [])]:
            norm_syn = _normalize(syn)
            if not norm_syn:
                continue
            score = 0
            if norm_q == norm_syn:
                score = 500 + len(norm_syn)
            elif norm_syn in norm_q or norm_q in norm_syn:
                score = 200 + min(len(norm_q), len(norm_syn))
            if score > 0 and (best_curated is None or score > best_curated[0]):
                best_curated = (score, item)

    sqlite_file = db_path or HIRA_SQLITE_PATH
    if best_curated is not None:
        item = best_curated[1]
        official_name = item["canonical_name"]
        if sqlite_file.exists():
            with sqlite3.connect(sqlite_file) as conn:
                row = conn.execute(
                    "SELECT npay_kor_nm FROM nonpayment_codes WHERE npay_cd = ?",
                    (item["npay_cd"],),
                ).fetchone()
                if row and row[0]:
                    official_name = str(row[0])
        return {
            "npay_cd": item["npay_cd"],
            "canonical_name": item["canonical_name"],
            "official_name": official_name,
            "alt_npay_cds": list(item.get("alt_npay_cds", [])),
            "target_departments": list(item.get("target_departments", [])),
            "required_equipment_keyword": item.get("required_equipment_keyword"),
            "match_source": "curated_synonym",
        }

    # 2단계: 943개 심평원 전체 공식 코드 SQLite 풀텍스트 부분 매칭
    if not sqlite_file.exists():
        return None

    tokens = [t for t in re.split(r"\s+", cleaned) if len(t) >= 2] or [cleaned]
    with sqlite3.connect(sqlite_file) as conn:
        where_clauses = " AND ".join("c.npay_kor_nm LIKE ?" for _ in tokens)
        params = [f"%{t}%" for t in tokens]
        rows = conn.execute(
            f"""
            SELECT c.npay_cd, c.npay_kor_nm, COALESCE(s.prc_avg_all, 0)
            FROM nonpayment_codes c
            LEFT JOIN nonpayment_sido_stats s ON c.npay_cd = s.npay_cd
            WHERE {where_clauses}
            ORDER BY (COALESCE(s.prc_avg_all, 0) > 0) DESC, LENGTH(c.npay_kor_nm) ASC
            LIMIT 5
            """,
            params,
        ).fetchall()

    if not rows:
        return None

    top_cd, top_nm, _ = rows[0]
    alt_cds = [r[0] for r in rows[1:3]]
    return {
        "npay_cd": str(top_cd),
        "canonical_name": str(top_nm),
        "official_name": str(top_nm),
        "alt_npay_cds": alt_cds,
        "target_departments": [],
        "required_equipment_keyword": "MRI" if "MRI" in str(top_nm).upper() else None,
        "match_source": "sqlite_full_catalog",
    }


def get_benchmark_stats(
    npay_cd: str,
    sido_cd: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """로컬 SQLite에서 특정 비급여 코드의 전국·시도·종별 기준 가격 통계를 <1ms 만에 조회한다."""
    sqlite_file = db_path or HIRA_SQLITE_PATH
    if not sqlite_file.exists():
        return {}

    with sqlite3.connect(sqlite_file) as conn:
        sido_row = conn.execute(
            """
            SELECT std_date, prc_min_all, prc_max_all, prc_avg_all, midd_avg_all, raw_json
            FROM nonpayment_sido_stats WHERE npay_cd = ?
            """,
            (npay_cd,),
        ).fetchone()
        clcd_row = conn.execute(
            """
            SELECT prc_avg_usgh, prc_avg_gnhp, prc_avg_hosp
            FROM nonpayment_clcd_stats WHERE npay_cd = ?
            """,
            (npay_cd,),
        ).fetchone()

    if not sido_row:
        return {}

    std_date, min_all, max_all, avg_all, mid_all, raw_json = sido_row
    result: dict[str, Any] = {
        "std_date": std_date,
        "national_min_krw": int(min_all or 0),
        "national_max_krw": int(max_all or 0),
        "national_avg_krw": int(avg_all or 0),
        "national_median_krw": int(mid_all or 0),
        "sido_min_krw": None,
        "sido_max_krw": None,
        "sido_avg_krw": None,
        "sido_median_krw": None,
        "by_class_avg_krw": {},
    }

    if sido_cd and sido_cd in SIDO_STAT_SUFFIX:
        suffix = SIDO_STAT_SUFFIX[sido_cd]
        raw = json.loads(raw_json)
        for dst, prefix in (
            ("sido_min_krw", "prcMin"),
            ("sido_max_krw", "prcMax"),
            ("sido_avg_krw", "prcAvg"),
            ("sido_median_krw", "middAvg"),
        ):
            val = raw.get(f"{prefix}{suffix}")
            try:
                ival = int(str(val).strip())
                if ival > 0:
                    result[dst] = ival
            except (TypeError, ValueError):
                pass

    if clcd_row:
        usgh, gnhp, hosp = clcd_row
        result["by_class_avg_krw"] = {
            k: int(v)
            for k, v in (
                ("상급종합", usgh),
                ("종합병원", gnhp),
                ("병원", hosp),
            )
            if v and int(v) > 0
        }

    return result


def _infer_category(name: str) -> str:
    upper = name.upper()
    if any(k in upper for k in ("MRI", "CT", "자기공명", "초음파")):
        return "MRI·영상"
    if any(k in name for k in ("도수", "충격파", "증식", "프롤로", "재활", "물리")):
        return "도수·근골격"
    if any(k in name for k in ("내시경", "수면", "진정", "검사", "유전자")):
        return "내시경·검사"
    if any(k in name for k in ("접종", "백신", "대상포진", "싱그릭스", "가다실", "독감", "폐렴")):
        return "예방접종"
    if any(k in name for k in ("임플란트", "크라운", "치과", "보철", "라식", "라섹", "백내장", "다초점")):
        return "치과·안과"
    return "기타 비급여"


@lru_cache(maxsize=2)
def get_client_catalog_payload(db_path_str: str | None = None) -> dict[str, Any]:
    """943개 공식 비급여 항목과 25대 큐레이션 항목을 클라이언트 초성·퍼지 검색용으로 결합한다."""
    sqlite_file = Path(db_path_str) if db_path_str else HIRA_SQLITE_PATH
    curated_list = load_curated_catalog()

    avg_map: dict[str, tuple[int, int]] = {}
    all_rows: list[tuple[str, str]] = []
    if sqlite_file.exists():
        with sqlite3.connect(sqlite_file) as conn:
            for cd, avg_v, mid_v in conn.execute(
                "SELECT npay_cd, COALESCE(prc_avg_all, 0), COALESCE(midd_avg_all, 0) FROM nonpayment_sido_stats"
            ):
                avg_map[str(cd)] = (int(avg_v or 0), int(mid_v or 0))
            all_rows = [
                (str(cd), str(nm))
                for cd, nm in conn.execute(
                    "SELECT npay_cd, npay_kor_nm FROM nonpayment_codes ORDER BY npay_kor_nm ASC"
                )
            ]

    curated_items: list[dict[str, Any]] = []
    seen_cds: set[str] = set()
    for item in curated_list:
        cd = str(item["npay_cd"])
        seen_cds.add(cd)
        avg_krw, mid_krw = avg_map.get(cd, (0, 0))
        cat = _infer_category(item["canonical_name"])
        curated_items.append(
            {
                "npay_cd": cd,
                "display_name": item["canonical_name"],
                "query_value": item["synonyms"][0] if item.get("synonyms") else item["canonical_name"],
                "synonyms": list(item.get("synonyms", [])),
                "category": cat,
                "national_avg_krw": avg_krw,
                "national_median_krw": mid_krw,
                "is_curated": True,
            }
        )

    merged_items: list[dict[str, Any]] = list(curated_items)
    for cd, nm in all_rows:
        if cd in seen_cds:
            continue
        avg_krw, mid_krw = avg_map.get(cd, (0, 0))
        merged_items.append(
            {
                "npay_cd": cd,
                "display_name": nm,
                "query_value": nm,
                "synonyms": [],
                "category": _infer_category(nm),
                "national_avg_krw": avg_krw,
                "national_median_krw": mid_krw,
                "is_curated": False,
            }
        )

    categories = ["전체", "MRI·영상", "도수·근골격", "내시경·검사", "예방접종", "치과·안과", "기타 비급여"]
    return {
        "total_count": len(merged_items),
        "curated_count": len(curated_items),
        "categories": categories,
        "curated": curated_items,
        "items": merged_items,
    }


def search_catalog_items(
    query: str = "",
    *,
    category: str | None = None,
    limit: int = 20,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """서버 측 고속 비급여 항목 검색 (큐레이션 우선 + 943개 전체 공식 코드)."""
    payload = get_client_catalog_payload(str(db_path) if db_path else None)
    items: list[dict[str, Any]] = payload["items"]
    cleaned = query.strip()
    norm_q = _normalize(cleaned)
    clamped = max(1, min(50, limit))

    filtered = [
        it
        for it in items
        if not category or category == "전체" or it["category"] == category
    ]
    if not norm_q:
        return filtered[:clamped]

    scored: list[tuple[int, dict[str, Any]]] = []
    for it in filtered:
        haystacks = [it["display_name"], it["npay_cd"], *it.get("synonyms", [])]
        best = 0
        for h in haystacks:
            nh = _normalize(h)
            if not nh:
                continue
            if nh == norm_q:
                best = max(best, 1000)
            elif nh.startswith(norm_q):
                best = max(best, 600)
            elif norm_q in nh:
                best = max(best, 300)
        if best > 0:
            if it["is_curated"]:
                best += 120
            if it["national_avg_krw"] > 0:
                best += 20
            scored.append((best, it))

    scored.sort(key=lambda pair: (-pair[0], len(pair[1]["display_name"]), pair[1]["npay_cd"]))
    return [it for _, it in scored[:clamped]]
