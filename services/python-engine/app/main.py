from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import hmac
import hashlib
import logging
import os
from pathlib import Path
import time
from typing import Literal, Optional

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.ai.chatbot import answer_finance_question
from app.ai.privacy_gateway import PrivacyGateway
from app.engine.financial_engine import run_deterministic_analysis
from app.engine.reports import (
    generate_analysis_pdf,
    generate_analysis_xlsx,
    generate_bank_details_pdf,
)
from app.models import (
    AnalyzeRequest,
    BankProfileMetadata,
    ChatbotRequest,
    ChatbotResponse,
    ExtractedTransaction,
    ExtractionResponse,
    FinancialAnalysisResponse,
)
from app.ocr.extractor import extract_statement
from app.local_gateway import (
    RAW_RETENTION_DAYS,
    initialize_local_gateway,
    purge_expired_raw_data,
    router as local_router,
)
from app.security.crypto import is_using_dev_fallback_key
from app.security.waf_middleware import BankIntelWAFMiddleware, inspect_pdf_upload

logger = logging.getLogger("bankintel")

if os.getenv("APP_ENV", "development").lower() == "production":
    if os.getenv("LOCAL_SESSION_SECRET", "").startswith("local-only") or not os.getenv("LOCAL_SESSION_SECRET"):
        logger.warning("SECURITY WARNING: Set a strong LOCAL_SESSION_SECRET in production.")
    if not os.getenv("SERVICE_HMAC_SECRET"):
        logger.warning("SECURITY WARNING: Set SERVICE_HMAC_SECRET in production.")
    if is_using_dev_fallback_key():
        logger.warning("SECURITY WARNING: Set a strong FIELD_ENCRYPTION_KEY in production.")

@asynccontextmanager
async def _lifespan(_app: FastAPI):
    """Run daily 7-day permanent deletion sweep in the background while server is running."""
    stop_event = asyncio.Event()

    async def _daily_purge_loop() -> None:
        interval = max(300, int(os.getenv("PURGE_INTERVAL_SECONDS", "86400")))
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval)
                break
            except asyncio.TimeoutError:
                try:
                    purge_expired_raw_data(days=RAW_RETENTION_DAYS)
                except Exception as exc:
                    logger.warning("Scheduled 7-day purge failed: %s", exc)

    task = None
    if os.getenv("LOCAL_WORKSPACE_ENABLED", "").lower() in {"1", "true", "yes"}:
        task = asyncio.create_task(_daily_purge_loop())
    try:
        yield
    finally:
        stop_event.set()
        if task is not None:
            task.cancel()


app = FastAPI(
    title="BankIntel Processing, Admin & AI Privacy Gateway",
    version="1.0.0",
    lifespan=_lifespan,
    docs_url=None if os.getenv("APP_ENV") == "production" else "/docs",
    redoc_url=None if os.getenv("APP_ENV") == "production" else "/redoc",
)
allowed_origins = [
    origin.strip()
    for origin in os.getenv(
        "WEB_ALLOWED_ORIGINS",
        "http://127.0.0.1:5173,http://localhost:5173,tauri://localhost",
    ).split(",")
    if origin.strip()
]
allowed_origin_regex = os.getenv("WEB_ALLOWED_ORIGIN_REGEX", "").strip() or None
app.add_middleware(BankIntelWAFMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_origin_regex=allowed_origin_regex,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Client-Type", "X-MFA-Code"],
)


if os.getenv("LOCAL_WORKSPACE_ENABLED", "").lower() in {"1", "true", "yes"}:
    initialize_local_gateway()
    app.include_router(local_router)

_WEB_DIST = Path(__file__).resolve().parents[3] / "apps" / "web" / "dist"
_SERVE_WEB = os.getenv("SERVE_WEB_DIST", "").lower() in {"1", "true", "yes"} and _WEB_DIST.exists()
if _SERVE_WEB and (_WEB_DIST / "assets").exists():
    app.mount("/assets", StaticFiles(directory=str(_WEB_DIST / "assets")), name="web-assets")


@app.get("/")
def root():
    if _SERVE_WEB:
        return FileResponse(str(_WEB_DIST / "index.html"))
    return {
        "service": "BankIntel Python Engine",
        "status": "ok",
        "docs": "/docs" if os.getenv("APP_ENV") != "production" else "disabled",
        "health": "/health",
    }


def verify_service_token(
    x_service_token: Optional[str] = Header(default=None),
    x_service_timestamp: Optional[str] = Header(default=None),
) -> None:
    secret = os.getenv("SERVICE_HMAC_SECRET", "dev_internal_service_hmac_secret_change_in_prod")
    if not x_service_token or not x_service_timestamp:
        raise HTTPException(status_code=401, detail="Missing internal service authentication headers")
    expected = hmac.new(secret.encode("utf-8"), x_service_timestamp.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, x_service_token):
        raise HTTPException(status_code=403, detail="Invalid internal service signature")
    enforce_replay = (
        os.getenv("APP_ENV", "development").lower() == "production"
        or os.getenv("ENFORCE_SERVICE_HMAC_REPLAY", "").lower() in {"1", "true", "yes"}
    )
    if enforce_replay:
        try:
            ts_val = int(x_service_timestamp)
        except ValueError as exc:
            raise HTTPException(status_code=401, detail="Invalid internal service timestamp") from exc
        window = int(os.getenv("SERVICE_HMAC_REPLAY_WINDOW_SEC", "60"))
        if abs(int(time.time()) - ts_val) > window:
            raise HTTPException(status_code=401, detail="Expired or replayed internal service timestamp")


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "python-engine", "engine_version": "1.0.0"}


@app.post("/extract", response_model=ExtractionResponse, dependencies=[Depends(verify_service_token)])
async def extract_endpoint(
    file: UploadFile = File(...),
    pdf_password: Optional[str] = Form(default=None),
) -> ExtractionResponse:
    content = await file.read()
    if len(content) > 25 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="File exceeds 25 MB sandbox limit")
    pdf_warnings = (
        inspect_pdf_upload(content, file.filename)
        if (file.filename or "").lower().endswith(".pdf") or content[:5] == b"%PDF-"
        else []
    )
    try:
        # Password is used transiently in memory only and never logged or persisted
        extracted = extract_statement(content, file.filename or "statement.pdf", pdf_password=pdf_password)
        if pdf_warnings:
            extracted.tamper_signals = list(dict.fromkeys(list(extracted.tamper_signals) + pdf_warnings))
        return extracted
    except PermissionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class AnalyzeWithInsightsResponse(BaseModel):
    analysis: FinancialAnalysisResponse
    transactions: list[ExtractedTransaction]
    ai_insight: Optional[str] = None
    ai_provider: Optional[str] = None
    tokens_used: int = 0
    estimated_cost_inr: float = 0.0


@app.post("/analyze", response_model=AnalyzeWithInsightsResponse, dependencies=[Depends(verify_service_token)])
def analyze_endpoint(req: AnalyzeRequest) -> AnalyzeWithInsightsResponse:
    txns = [t.model_copy() for t in req.transactions]
    analysis = run_deterministic_analysis(
        txns,
        opening_balance_paise=req.opening_balance_paise,
        closing_balance_paise=req.closing_balance_paise,
    )
    ai_insight = None
    ai_provider = None
    tokens_used = 0
    est_cost = 0.0
    if req.include_ai_insights:
        gw = PrivacyGateway()
        res = gw.summarize_analysis(
            analysis.model_dump(),
            [t.description_masked for t in txns],
        )
        ai_insight = res.text
        ai_provider = res.provider
        tokens_used = res.tokens_used
        est_cost = res.estimated_cost_inr

    return AnalyzeWithInsightsResponse(
        analysis=analysis,
        transactions=txns,
        ai_insight=ai_insight,
        ai_provider=ai_provider,
        tokens_used=tokens_used,
        estimated_cost_inr=est_cost,
    )


class ReportRequest(BaseModel):
    company_name: str
    document_names: list[str]
    analysis: FinancialAnalysisResponse
    transactions: list[ExtractedTransaction]
    ai_insight: Optional[str] = None
    bank_metadata: Optional[BankProfileMetadata] = None
    format: Literal["pdf", "xlsx"] = "pdf"


@app.post("/report", dependencies=[Depends(verify_service_token)])
def report_endpoint(req: ReportRequest) -> Response:
    if req.format.lower() == "xlsx":
        data = generate_analysis_xlsx(req.company_name, req.analysis, req.transactions)
        return Response(
            content=data,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": 'attachment; filename="bankintel-report.xlsx"'},
        )
    data = generate_analysis_pdf(
        req.company_name, req.document_names, req.analysis, req.transactions, req.ai_insight, req.bank_metadata
    )
    return Response(
        content=data,
        media_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="bankintel-report.pdf"'},
    )


class BankDetailsPdfRequest(BaseModel):
    company_name: str
    source_document: str
    metadata: BankProfileMetadata
    unmasked_account_number: Optional[str] = None


@app.post("/bank-profile-pdf", dependencies=[Depends(verify_service_token)])
def bank_profile_pdf_endpoint(req: BankDetailsPdfRequest) -> Response:
    data = generate_bank_details_pdf(
        req.company_name, req.source_document, req.metadata, req.unmasked_account_number
    )
    return Response(
        content=data,
        media_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="bank-profile-details.pdf"'},
    )


@app.post("/chatbot", response_model=ChatbotResponse, dependencies=[Depends(verify_service_token)])
def chatbot_endpoint(req: ChatbotRequest) -> ChatbotResponse:
    return answer_finance_question(req)
