"""
외부 연동 서비스 레이어
- FN-002: Claude/Codex 기반 AI 위험도 분석 (타임아웃 5s 연결 / 12s 응답 + 1회 재시도)
- FN-003: 사기 신고 DB 조회 (타임아웃 3s + 간이 서킷 브레이커)

실제 운영에서는 httpx.AsyncClient로 외부 API를 호출하되,
여기서는 데모/테스트 목적의 모킹 함수로 대체하고 타임아웃·폴백 골격만 실제 로직으로 구현한다.
"""
from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass, field

CONNECT_TIMEOUT = 5.0
RESPONSE_TIMEOUT = 12.0
RETRY_BACKOFF_SEC = 0.3

FRAUD_DB_TIMEOUT = 3.0


@dataclass
class CircuitBreaker:
    """최근 1분간 실패율 50% 초과 시 10초간 호출을 스킵하는 간이 서킷 브레이커"""
    window_sec: int = 60
    open_sec: int = 10
    failure_threshold: float = 0.5
    _events: list = field(default_factory=list)  # (timestamp, success: bool)
    _opened_until: float = 0.0

    def is_open(self) -> bool:
        return time.time() < self._opened_until

    def record(self, success: bool) -> None:
        now = time.time()
        self._events.append((now, success))
        self._events = [e for e in self._events if now - e[0] <= self.window_sec]
        if len(self._events) >= 4:
            failures = sum(1 for _, ok in self._events if not ok)
            if failures / len(self._events) > self.failure_threshold:
                self._opened_until = now + self.open_sec


fraud_db_breaker = CircuitBreaker()


async def _call_ai_risk_api(image_text: str) -> dict:
    """실제 환경에서는 Claude/Codex API 호출로 대체. 데모용 모킹."""
    await asyncio.sleep(0.5)  # 네트워크 지연 시뮬레이션
    danger_words = ["송금", "계좌", "본인인증", "긴급", "체포", "수사"]
    hits = [w for w in danger_words if w in image_text]
    score = min(1.0, 0.15 * len(hits))
    if score >= 0.6:
        level = "위험"
    elif score >= 0.25:
        level = "주의"
    else:
        level = "안전"
    return {"risk_level": level, "risk_score": round(score, 2), "keywords": hits}


async def analyze_risk(image_text: str) -> dict:
    """타임아웃 + 1회 재시도 후 실패하면 폴백 모드로 전환"""
    for attempt in range(2):  # 최초 시도 + 재시도 1회
        try:
            return await asyncio.wait_for(
                _call_ai_risk_api(image_text), timeout=RESPONSE_TIMEOUT
            )
        except asyncio.TimeoutError:
            if attempt == 0:
                await asyncio.sleep(RETRY_BACKOFF_SEC)
                continue
            # 최종 실패 -> 폴백
            return {
                "risk_level": None,
                "risk_score": None,
                "keywords": [],
                "mode": "BASIC_ACCOUNT_ONLY",
            }
    return {"risk_level": None, "risk_score": None, "keywords": [], "mode": "BASIC_ACCOUNT_ONLY"}


async def _call_fraud_db(account_number: str) -> dict:
    """실제 환경에서는 금융결제원/피싱신고 API 호출로 대체. 데모용 모킹."""
    await asyncio.sleep(0.2)
    if account_number.endswith("000"):
        raise TimeoutError("fraud db timeout (mock)")
    report_count = 2 if account_number.endswith("999") else 0
    status = "신고" if report_count >= 2 else "정상"
    return {"account_status": status, "report_count": report_count}


async def verify_account(account_number: str) -> dict:
    """서킷 브레이커 + 타임아웃 기반 폴백 (지연 모드)"""
    if fraud_db_breaker.is_open():
        return {"account_status": "UNKNOWN", "report_count": 0, "mode": "DELAYED"}

    try:
        result = await asyncio.wait_for(
            _call_fraud_db(account_number), timeout=FRAUD_DB_TIMEOUT
        )
        fraud_db_breaker.record(success=True)
        result["mode"] = "REALTIME"
        return result
    except (asyncio.TimeoutError, TimeoutError):
        fraud_db_breaker.record(success=False)
        return {"account_status": "UNKNOWN", "report_count": 0, "mode": "DELAYED"}