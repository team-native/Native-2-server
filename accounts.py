from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException

from models import AccountVerifyRequest, AccountVerifyResponse, AccountStatus, Status
from external import verify_account

router = APIRouter(prefix="/api/v1/accounts", tags=["accounts"])

ACCOUNT_NUMBER_PATTERN = re.compile(r"^\d{6,14}$")


@router.post("/verify", response_model=AccountVerifyResponse)
async def verify(req: AccountVerifyRequest):
    if not ACCOUNT_NUMBER_PATTERN.match(req.account_number):
        # 명세 [FN-003]: 유효하지 않은 계좌번호 형식 -> 진행 불가, NULL 반환
        raise HTTPException(
            status_code=422,
            detail={"message": "계좌번호를 다시 확인해 주세요", "status": Status.NULL},
        )

    result = await verify_account(req.account_number)
    account_status = result["account_status"]
    report_count = result.get("report_count", 0)

    # 에지케이스: 복수 사기 이력(신고 2건 이상) -> 강제로 '신고' 상태 및 2차 확인 유도
    if report_count >= 2:
        account_status = "신고"

    mapped_status = {
        "정상": AccountStatus.NORMAL,
        "의심": AccountStatus.SUSPICIOUS,
        "신고": AccountStatus.REPORTED,
        "UNKNOWN": AccountStatus.UNKNOWN,
    }[account_status]

    return AccountVerifyResponse(
        account_status=mapped_status,
        report_count=report_count,
        mode=result.get("mode", "REALTIME"),
        status=Status.COMPLETED,
    )