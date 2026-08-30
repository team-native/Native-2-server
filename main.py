from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from mangum import Mangum

import conversations, accounts, transfers

app = FastAPI(
    title="보이스피싱 예방 · 시니어 송금 서비스 API",
    description="FN-001~FN-006 명세 기반 API (Serverless / FastAPI)",
    version="1.0.0",
)

app.include_router(conversations.router)
app.include_router(accounts.router)
app.include_router(transfers.router)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@app.middleware("http")
async def envelope_middleware(request: Request, call_next):
    """모든 응답에 request_id / timestamp 헤더를 부여 (공통 래핑 규칙)"""
    request_id = str(uuid.uuid4())
    response = await call_next(request)
    response.headers["X-Request-Id"] = request_id
    response.headers["X-Timestamp"] = _now()
    return response


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    return JSONResponse(
        status_code=500,
        content={"data": None, "error": "internal_server_error", "detail": str(exc)},
    )


@app.get("/health")
async def health():
    return {"status": "ok", "timestamp": _now()}


# AWS Lambda 등 서버리스 환경 진입점
handler = Mangum(app)