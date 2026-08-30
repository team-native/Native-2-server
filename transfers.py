from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException, Query

from models import (
    AmountRequest,
    AmountResponse,
    AmountTier,
    Status,
    TemplateResponse,
    GuidanceResponse,
)

router = APIRouter(prefix="/api/v1/transfers", tags=["transfers"])

# 내부 기준치 (원)
SMALL_MAX = 300_000
MEDIUM_MAX = 3_000_000

_TRANSFER_STORE: dict[str, dict] = {}

_TEMPLATES = {
    AmountTier.SMALL: TemplateResponse(
        template_type=AmountTier.SMALL,
        ui_components=["대형_송금버튼", "간편_확인창"],
        confirm_steps=1,
    ),
    AmountTier.MEDIUM: TemplateResponse(
        template_type=AmountTier.MEDIUM,
        ui_components=["경고_배너", "재확인_체크박스"],
        confirm_steps=2,
    ),
    AmountTier.LARGE: TemplateResponse(
        template_type=AmountTier.LARGE,
        ui_components=["자녀확인_유도", "2차_인증", "경고_배너"],
        confirm_steps=3,
    ),
}


def _classify(amount: float) -> AmountTier:
    if amount <= SMALL_MAX:
        return AmountTier.SMALL
    if amount <= MEDIUM_MAX:
        return AmountTier.MEDIUM
    return AmountTier.LARGE


@router.post("/{transfer_id}/amount", response_model=AmountResponse)
async def classify_amount(transfer_id: str, req: AmountRequest):
    if req.amount is None or req.amount <= 0:
        raise HTTPException(
            status_code=422,
            detail={"message": "숫자만, 0보다 큰 금액을 입력해 주세요", "status": Status.NULL},
        )

    tier = _classify(req.amount)
    _TRANSFER_STORE[transfer_id] = {"amount": req.amount, "amount_tier": tier}

    return AmountResponse(
        transfer_id=transfer_id, amount=req.amount, amount_tier=tier, status=Status.COMPLETED
    )


@router.get("/{transfer_id}/template", response_model=TemplateResponse)
async def get_template(transfer_id: str, amount_tier: AmountTier | None = Query(default=None)):
    tier = amount_tier
    if tier is None:
        record = _TRANSFER_STORE.get(transfer_id)
        tier = record["amount_tier"] if record else None

    # 명세 [FN-005] 예외: 액수 구간 전달값 누락/NULL -> 기본값(소액) 템플릿
    if tier is None:
        tier = AmountTier.SMALL

    return _TEMPLATES[tier]


@router.post("/{transfer_id}/guidance", response_model=GuidanceResponse)
async def create_guidance(transfer_id: str):
    record = _TRANSFER_STORE.get(transfer_id, {})
    tier = record.get("amount_tier", AmountTier.SMALL)

    summary = (
        f"송금액 구간: {tier.value} / "
        "AI 위험도·계좌 검증 결과를 종합한 요약입니다. "
        "일부 항목은 지연되었을 경우 '확인 불가'로 표기됩니다."
    )
    share_id = str(uuid.uuid4())[:8]
    share_link = f"https://app.example.com/guidance/{transfer_id}?ref={share_id}"

    return GuidanceResponse(
        transfer_id=transfer_id, summary=summary, share_link=share_link, status=Status.COMPLETED
    )