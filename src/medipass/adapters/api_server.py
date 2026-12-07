"""FastAPI + Stateless Streamable HTTP MCP 통합 서버 (Google Cloud Run 대응)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from fastapi import FastAPI, File, Form, Query, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel, Field
from starlette.routing import Route

from medipass import __version__
from medipass.adapters.mcp_server import mcp
from medipass.config import DATA_DIR, get_settings
from medipass.core.catalog import get_client_catalog_payload, search_catalog_items
from medipass.core.gemini_agent import run_gemini_agent_chat, scan_receipt_and_audit
from medipass.core.models import (
    AiChatRequest,
    AiChatResponse,
    BundleSimulationInput,
    BundleSimulationResult,
    FullPrecheckResult,
    QuoteAuditInput,
    QuoteAuditResult,
    ReceiptScanAuditResult,
    SilsonSimulationInput,
    SilsonSimulationResult,
)
from medipass.core.pipeline import audit_hospital_quote, run_full_precheck
from medipass.core.silson_engine import optimize_bundle_claim, simulate_silson_claim

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

mcp_asgi_app = mcp.http_app(path="/mcp", stateless_http=True)
# Keep both MCP URLs on the same transport and lifespan without HTTP redirects.
mcp_transport_route = next(
    route for route in mcp_asgi_app.routes if isinstance(route, Route) and route.path == "/mcp"
)
mcp_asgi_app.add_route("/mcp/", mcp_transport_route.endpoint, methods=mcp_transport_route.methods)

app = FastAPI(
    title="병원비패스 (MediPass) API & Remote MCP Server",
    description=(
        "심평원 공식 비급여 실가격 × 전문의·장비·적정성 평가등급 × 4세대 실손 할증 손익분기 "
        "원샷 방어 API 및 Stateless Streamable HTTP MCP 서버"
    ),
    version=__version__,
    lifespan=mcp_asgi_app.lifespan,
)

app.router.add_route("/mcp", mcp_asgi_app, include_in_schema=False)
app.router.add_route("/mcp/", mcp_asgi_app, include_in_schema=False)


class FullPrecheckRequest(BaseModel):
    location_query: str = Field(..., min_length=1, examples=["판교역"])
    treatment_query: str = Field(..., min_length=1, examples=["허리 MRI"])
    silson_generation: Literal[1, 2, 3, 4] | None = Field(default=4)
    monthly_nonpayment_premium_krw: int | None = Field(default=30_000, ge=0, le=2_000_000)
    ytd_nonpayment_payout_krw: int | None = Field(default=850_000, ge=0, le=100_000_000)
    is_exempt_special_case: bool = Field(default=False)
    session_count: int = Field(default=1, ge=1, le=50)
    require_saturday: bool = Field(default=False)
    require_night: bool = Field(default=False)
    top_k: int = Field(default=5, ge=1, le=8)


@app.get("/healthz")
async def healthz() -> dict:
    """Cloud Run 상시 가동 및 의존성 설정 점검 엔드포인트."""
    settings = get_settings()
    return {
        "status": "ok",
        "service": "medipass",
        "version": __version__,
        "catalog_sqlite_ready": (DATA_DIR / "hira_catalog.sqlite").exists(),
        "regions_json_ready": (DATA_DIR / "hira_regions_v1.json").exists(),
        "configured_apis": {
            "hira_data_go_kr": settings.has_hira_key(),
            "naver_maps_ncp": settings.has_naver_map_key(),
            "gemini_ai": settings.has_gemini_key(),
            "gemini_model": settings.gemini_model,
            "kakao_local_fallback": settings.has_kakao_key(),
            "vworld_fallback": settings.has_vworld_key(),
        },
    }


@app.post("/api/v1/silson/simulate", response_model=SilsonSimulationResult)
async def api_simulate_silson(payload: SilsonSimulationInput) -> SilsonSimulationResult:
    """OpenAPI REST 어댑터: 1~4세대 실손보험 청구 손익분기 결정론적 계산."""
    return simulate_silson_claim(payload)


@app.post("/api/v1/silson/optimize-bundle", response_model=BundleSimulationResult)
async def api_optimize_bundle(payload: BundleSimulationInput) -> BundleSimulationResult:
    """OpenAPI REST 어댑터: 복합 묶음 진료 패키지(MRI+도수+충격파 등) 정확 최적 분할청구 계산."""
    return optimize_bundle_claim(payload)


@app.post("/api/v1/quote/audit", response_model=QuoteAuditResult)
async def api_audit_hospital_quote(payload: QuoteAuditInput) -> QuoteAuditResult:
    """OpenAPI REST 어댑터: 병원 견적서·영수증 금액의 심평원 시세 대비 적정성 역검증 및 대안 병원 추천."""
    return await audit_hospital_quote(
        location_query=payload.location_query,
        treatment_query=payload.treatment_query,
        quoted_price_krw=payload.quoted_price_krw,
        hospital_name=payload.hospital_name,
        top_alternatives=payload.top_alternatives,
    )


@app.post("/api/v1/ai/chat", response_model=AiChatResponse)
async def api_ai_chat(payload: AiChatRequest) -> AiChatResponse:
    """Gemini 3.8 Flash Interactions API + MediPass 7종 결정론적 도구 실시간 AI 상담."""
    return await run_gemini_agent_chat(payload)


@app.post("/api/v1/ai/scan-receipt", response_model=ReceiptScanAuditResult)
async def api_ai_scan_receipt(
    file: UploadFile = File(..., description="병원 견적서·영수증 이미지(JPG/PNG/WebP) 또는 PDF"),  # noqa: B008
    location_override: str | None = Form(default=None),
    silson_generation: int = Form(default=4),
    monthly_nonpayment_premium_krw: int = Form(default=30_000),
    ytd_nonpayment_payout_krw: int = Form(default=550_000),
    is_exempt_special_case: bool = Form(default=False),
) -> ReceiptScanAuditResult:
    """Gemini 3.8 Flash 무상태(store=False) 멀티모달 영수증 스캔 → 심평원 적정가 역검증 + 4세대 묶음 DP 최적화."""
    file_bytes = await file.read()
    mime = file.content_type or "image/png"
    return await scan_receipt_and_audit(
        file_bytes=file_bytes,
        mime_type=mime,
        location_override=location_override,
        silson_generation=silson_generation,
        monthly_nonpayment_premium_krw=monthly_nonpayment_premium_krw,
        ytd_nonpayment_payout_krw=ytd_nonpayment_payout_krw,
        is_exempt_special_case=is_exempt_special_case,
    )


@app.get("/api/v1/catalog/search")
async def api_catalog_search(
    q: str = Query(default="", max_length=80, description="비급여 항목 검색어"),
    category: str | None = Query(default=None, max_length=30),
    limit: int = Query(default=20, ge=1, le=50),
) -> dict:
    """심평원 943개 공식 비급여 항목 고속 검색 API (<5ms)."""
    matches = search_catalog_items(q, category=category, limit=limit)
    return {"query": q, "count": len(matches), "items": matches}


@app.get("/api/v1/catalog/all")
async def api_catalog_all() -> dict:
    """클라이언트 한글 초성(es-hangul)·퍼지(Fuse.js) 자동완성용 전체 943개 공식 코드 카탈로그."""
    return get_client_catalog_payload()


@app.post("/api/v1/precheck", response_model=FullPrecheckResult)
async def api_full_precheck(payload: FullPrecheckRequest) -> FullPrecheckResult:
    """OpenAPI REST 어댑터: 위치·비급여 가격·병원 품질·실손 손익분기 원샷 교차검증."""
    return await run_full_precheck(
        location_query=payload.location_query,
        treatment_query=payload.treatment_query,
        silson_generation=payload.silson_generation,
        monthly_nonpayment_premium_krw=payload.monthly_nonpayment_premium_krw,
        ytd_nonpayment_payout_krw=payload.ytd_nonpayment_payout_krw,
        is_exempt_special_case=payload.is_exempt_special_case,
        session_count=payload.session_count,
        require_saturday=payload.require_saturday,
        require_night=payload.require_night,
        top_k=payload.top_k,
    )


@app.get("/demo", response_class=HTMLResponse)
async def demo_workbench() -> HTMLResponse:
    """네이버 지도(Web Dynamic Map) 연동 경량 검증·시연 대시보드."""
    html_path = STATIC_DIR / "demo.html"
    if not html_path.exists():
        return HTMLResponse("<h1>MediPass Demo UI not found</h1>", status_code=404)
    settings = get_settings()
    # 주의: 프론트엔드용 공개 Client ID만 주입하며, Client Secret은 절대 HTML에 노출하지 않음
    public_client_id = settings.ncp_map_client_id.get_secret_value()
    html = html_path.read_text(encoding="utf-8").replace("__NCP_MAP_CLIENT_ID__", public_client_id)
    return HTMLResponse(html)


@app.get("/demo.js")
async def demo_script() -> Response:
    """대시보드 인터랙션 스크립트 (XSS-safe 바닐라 ES 모듈)."""
    js_path = STATIC_DIR / "demo.js"
    if not js_path.exists():
        return Response("// demo.js not found", media_type="application/javascript", status_code=404)
    return Response(
        js_path.read_text(encoding="utf-8"),
        media_type="application/javascript; charset=utf-8",
    )


@app.get("/saved-hospitals.mjs", include_in_schema=False)
async def demo_saved_hospitals_script() -> FileResponse:
    return FileResponse(STATIC_DIR / "saved-hospitals.mjs", media_type="application/javascript")
