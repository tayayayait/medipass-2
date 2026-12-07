"""심평원 XML/JSON 듀얼 응답 파서 및 지리 거리(Haversine) 유틸리티."""

from __future__ import annotations

import json
import math
import xml.etree.ElementTree as ET
from typing import Any


def haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> int:
    """두 WGS84 좌표 간의 직선거리(m)를 결정론적으로 반올림 계산한다."""
    radius_m = 6_371_000.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)

    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return round(radius_m * c)


def _xml_element_to_dict(elem: ET.Element) -> Any:
    children = list(elem)
    if not children:
        return (elem.text or "").strip()

    grouped: dict[str, Any] = {}
    for child in children:
        key = child.tag
        value = _xml_element_to_dict(child)
        if key in grouped:
            if not isinstance(grouped[key], list):
                grouped[key] = [grouped[key]]
            grouped[key].append(value)
        else:
            grouped[key] = value
    return grouped


def parse_public_api_payload(raw_text: str) -> dict[str, Any]:
    """공공데이터포털(심평원·보험개발원·인증원) JSON 또는 XML 응답을 표준 dict로 변환한다."""
    stripped = raw_text.strip()
    if not stripped:
        return {"result_code": "EMPTY", "result_msg": "Empty response", "total_count": 0, "items": []}

    parsed: dict[str, Any]
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            data = json.loads(stripped)
        except json.JSONDecodeError:
            return {
                "result_code": "PARSE_ERROR",
                "result_msg": "Invalid JSON payload",
                "total_count": 0,
                "items": [],
            }
        if isinstance(data, dict):
            if "OpenAPI_ServiceResponse" in data and isinstance(
                data["OpenAPI_ServiceResponse"], dict
            ):
                parsed = data["OpenAPI_ServiceResponse"]
            else:
                parsed = data.get("response", data)
        else:
            parsed = {}
    else:
        upper_head = stripped[:512].upper()
        if "<!DOCTYPE" in upper_head or "<!ENTITY" in upper_head:
            return {
                "result_code": "UNSAFE_XML",
                "result_msg": "Rejected XML with DTD/ENTITY declaration",
                "total_count": 0,
                "items": [],
            }
        try:
            root = ET.fromstring(stripped)
        except ET.ParseError:
            return {
                "result_code": "PARSE_ERROR",
                "result_msg": "Invalid XML payload",
                "total_count": 0,
                "items": [],
            }
        parsed = _xml_element_to_dict(root)
        if "response" in parsed and isinstance(parsed["response"], dict):
            parsed = parsed["response"]

    # 공공데이터포털 에러 포맷 (OpenAPI_ServiceResponse)
    if "cmmMsgHeader" in parsed and isinstance(parsed["cmmMsgHeader"], dict):
        hdr = parsed["cmmMsgHeader"]
        return {
            "result_code": str(hdr.get("returnReasonCode", "ERR")),
            "result_msg": str(hdr.get("returnAuthMsg") or hdr.get("errMsg") or "API Error"),
            "total_count": 0,
            "items": [],
        }

    header = parsed.get("header") if isinstance(parsed.get("header"), dict) else {}
    body = parsed.get("body") if isinstance(parsed.get("body"), dict) else {}
    raw_items = body.get("items")

    items: list[dict[str, Any]] = []
    if isinstance(raw_items, dict):
        if "item" in raw_items:
            item_node = raw_items.get("item")
            if isinstance(item_node, list):
                items = [x for x in item_node if isinstance(x, dict)]
            elif isinstance(item_node, dict):
                items = [item_node]
        elif raw_items:
            # 일부 JSON API(예: 실손24)는 items 자체가 단일 레코드 dict일 수 있음
            items = [raw_items]
    elif isinstance(raw_items, list):
        items = [x for x in raw_items if isinstance(x, dict)]

    total_raw = body.get("totalCount", len(items))
    try:
        total_count = int(total_raw)
    except (TypeError, ValueError):
        total_count = len(items)

    return {
        "result_code": str(header.get("resultCode", "00")),
        "result_msg": str(header.get("resultMsg", "NORMAL SERVICE.")),
        "total_count": total_count,
        "items": items,
    }
