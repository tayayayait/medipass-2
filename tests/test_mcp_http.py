"""Stateless Streamable HTTP MCP 프로토콜 계약 및 Tool·Resource·Prompt End-to-End 검증."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from fastmcp import Client

from medipass.adapters.api_server import app
from medipass.adapters.mcp_server import mcp


@pytest.mark.parametrize("path", ["/mcp", "/mcp/"])
def test_http_mcp_initializes_without_redirect(path: str) -> None:
    """빌더의 /mcp와 기존 /mcp/ 주소가 MCP 요청을 직접 받는다."""
    with TestClient(app, follow_redirects=False) as client:
        response = client.post(
            path,
            headers={"Accept": "application/json, text/event-stream"},
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "medipass-http-test", "version": "1.0"},
                },
            },
        )

    assert response.status_code == 200
    assert '"serverInfo"' in response.text


@pytest.mark.asyncio
async def test_mcp_client_lists_all_primitives_and_reads_resources() -> None:
    """FastMCP 공식 Client로 7 Tools, 3 Resources, 2 Prompts 프로토콜 계약을 검증한다."""
    async with Client(mcp) as client:
        tools = await client.list_tools()
        names = {t.name for t in tools}
        assert names == {
            "medipass_resolve_location",
            "medipass_search_nonpayment_prices",
            "medipass_inspect_hospital_quality",
            "medipass_simulate_silson_claim",
            "medipass_run_full_check",
            "medipass_optimize_bundle_claim",
            "medipass_audit_hospital_quote",
        }
        # 모든 도구는 읽기 전용(readOnlyHint=True) 및 비파괴(destructiveHint=False)여야 함
        for tool in tools:
            assert tool.annotations is not None
            assert tool.annotations.read_only_hint is True
            assert tool.annotations.destructive_hint is False

        resources = await client.list_resources()
        uris = {str(r.uri) for r in resources}
        assert {
            "policy://silson-tier-rules",
            "catalog://nonpayment-items",
            "checklist://hospital-claim-guide",
        }.issubset(uris)

        for uri in ("policy://silson-tier-rules", "catalog://nonpayment-items", "checklist://hospital-claim-guide"):
            contents = await client.read_resource(uri)
            assert contents
            parsed = json.loads(contents[0].text)
            assert "schema_version" in parsed

        prompts = await client.list_prompts()
        prompt_names = {p.name for p in prompts}
        assert {"medipass_precheck_workflow", "medipass_compare_hospitals"}.issubset(prompt_names)


@pytest.mark.asyncio
async def test_mcp_call_tool_silson_and_location_contract() -> None:
    """MCP call_tool을 통한 결정론적 실손 판정 및 위치 정규화 계약을 검증한다."""
    async with Client(mcp) as client:
        res_silson = await client.call_tool(
            "medipass_simulate_silson_claim",
            {
                "treatment_cost_krw": 450_000,
                "generation": 4,
                "visit_type": "outpatient",
                "monthly_nonpayment_premium_krw": 30_000,
                "ytd_nonpayment_payout_krw": 850_000,
            },
        )
        data = res_silson.data if hasattr(res_silson, "data") and isinstance(res_silson.data, dict) else json.loads(res_silson.content[0].text)
        assert data["decision"] == "SKIP_CLAIM"
        assert data["expected_payout_krw"] == 315_000
        assert data["next_year_extra_premium_krw"] == 360_000
        assert data["net_benefit_krw"] == -45_000

        res_loc = await client.call_tool("medipass_resolve_location", {"query": "판교역"})
        loc_data = res_loc.data if hasattr(res_loc, "data") and isinstance(res_loc.data, dict) else json.loads(res_loc.content[0].text)
        assert loc_data["found"] is True
        assert loc_data["sido_cd"] == "310000"
        assert loc_data["sggu_cd"] == "310403"

        res_bundle = await client.call_tool(
            "medipass_optimize_bundle_claim",
            {
                "items": [
                    {"name": "허리 MRI", "unit_cost_krw": 450_000, "session_count": 1},
                    {"name": "도수치료", "unit_cost_krw": 100_000, "session_count": 3},
                    {"name": "체외충격파", "unit_cost_krw": 80_000, "session_count": 2},
                ],
                "generation": 4,
                "monthly_nonpayment_premium_krw": 30_000,
                "ytd_nonpayment_payout_krw": 550_000,
            },
        )
        bdata = res_bundle.data if hasattr(res_bundle, "data") and isinstance(res_bundle.data, dict) else json.loads(res_bundle.content[0].text)
        assert bdata["strategy_code"] == "OPTIMAL_PARTIAL_CLAIM"
        assert bdata["optimal_net_benefit_krw"] == 435_000
        assert bdata["gain_vs_full_claim_krw"] == 170_000
