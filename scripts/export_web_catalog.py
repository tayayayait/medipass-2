"""심평원 943개 공식 비급여 기준가 SQLite → Vercel 정적 웹용 경량 JSON 내보내기 스크립트."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from medipass.core.catalog import HIRA_SQLITE_PATH, get_client_catalog_payload  # noqa: E402


def export_catalog(out_path: Path) -> dict[str, object]:
    payload = get_client_catalog_payload()
    minmax_map: dict[str, tuple[int, int, str]] = {}
    std_date = "2026-11-28"

    if HIRA_SQLITE_PATH.exists():
        with sqlite3.connect(HIRA_SQLITE_PATH) as conn:
            for cd, pmin, pmax, sdate in conn.execute(
                "SELECT npay_cd, prc_min_all, prc_max_all, std_date FROM nonpayment_sido_stats"
            ):
                minmax_map[str(cd)] = (int(pmin or 0), int(pmax or 0), str(sdate or ""))
                if sdate and len(str(sdate)) == 8:
                    raw = str(sdate)
                    std_date = f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}"

    compact_items: list[dict[str, object]] = []
    for it in payload["items"]:
        cd = str(it["npay_cd"])
        pmin, pmax, _ = minmax_map.get(cd, (0, 0, ""))
        compact_items.append(
            {
                "cd": cd,
                "nm": str(it["display_name"]),
                "q": str(it["query_value"]),
                "syn": list(it.get("synonyms", [])),
                "cat": str(it["category"]),
                "min": pmin,
                "mid": int(it.get("national_median_krw", 0) or 0),
                "avg": int(it.get("national_avg_krw", 0) or 0),
                "max": pmax,
                "cur": bool(it.get("is_curated", False)),
            }
        )

    out_obj: dict[str, object] = {
        "std_date": std_date,
        "total_count": len(compact_items),
        "categories": payload["categories"],
        "items": compact_items,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(out_obj, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    return out_obj


def main() -> int:
    out_path = ROOT / "web" / "public" / "catalog_943.json"
    exported = export_catalog(out_path)
    size_kb = out_path.stat().st_size / 1024
    print(
        f"[OK] Exported {exported['total_count']} codes (std_date={exported['std_date']}, {size_kb:.1f} KB) -> {out_path}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
