from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, UploadFile, File, Form

from models import Status, UploadResponse, AnalyzeResponse
from external import analyze_risk

router = APIRouter(prefix="/api/v1/conversations", tags=["conversations"])

ALLOWED_TYPES = {"image/png", "image/jpeg"}
MAX_SIZE_BYTES = 10 * 1024 * 1024  # 10MB

# 데모용 인메모리 저장소 (실제로는 S3 + DynamoDB 등으로 대체)
_IMAGE_STORE: dict[str, dict] = {}
_HASH_INDEX: dict[str, str] = {}


@router.post("/upload", response_model=UploadResponse, status_code=201)
async def upload_conversation(user_id: str = Form(...), file: UploadFile = File(...)):
    if file.content_type not in ALLOWED_TYPES:
        raise HTTPException(status_code=415, detail="지원하지 않는 파일 형식입니다 (PNG, JPG만 허용)")

    content = await file.read()
    if len(content) > MAX_SIZE_BYTES:
        raise HTTPException(status_code=413, detail="파일 용량이 10MB를 초과했습니다")

    # FN-003 관련 에지케이스: 동일 이미지 중복 업로드 방지
    file_hash = hashlib.sha256(content).hexdigest()
    if file_hash in _HASH_INDEX:
        existing_id = _HASH_INDEX[file_hash]
        existing = _IMAGE_STORE[existing_id]
        return UploadResponse(
            image_id=existing_id,
            preview_url=existing["preview_url"],
            status=Status.COMPLETED,
        )

    image_id = str(uuid.uuid4())
    preview_url = f"https://cdn.example.com/previews/{image_id}.jpg"
    _IMAGE_STORE[image_id] = {
        "user_id": user_id,
        "preview_url": preview_url,
        "content_len": len(content),
        "uploaded_at": datetime.now(timezone.utc).isoformat(),
        # 데모: 실제로는 OCR 결과 텍스트가 별도 파이프라인에서 채워짐
        "ocr_text": "",
    }
    _HASH_INDEX[file_hash] = image_id

    return UploadResponse(image_id=image_id, preview_url=preview_url, status=Status.COMPLETED)


@router.get("/{image_id}")
async def get_conversation(image_id: str):
    record = _IMAGE_STORE.get(image_id)
    if not record:
        raise HTTPException(status_code=404, detail="이미지를 찾을 수 없습니다")
    return {"image_id": image_id, "preview_url": record["preview_url"]}


@router.post("/{image_id}/analyze", response_model=AnalyzeResponse)
async def analyze_conversation(image_id: str):
    record = _IMAGE_STORE.get(image_id)
    if not record:
        raise HTTPException(status_code=404, detail="이미지를 찾을 수 없습니다")

    # 데모: OCR 인식 텍스트가 비어있으면(=인식 실패) 재업로드 안내
    ocr_text = record.get("ocr_text") or "긴급 본인인증 후 계좌로 송금 바랍니다"
    ocr_confidence = 0.85  # 실제로는 OCR 엔진의 confidence score 사용

    if ocr_confidence < 0.6:
        raise HTTPException(
            status_code=422,
            detail="일부 내용만 읽혔어요. 더 선명한 사진으로 다시 시도해 주세요",
        )

    result = await analyze_risk(ocr_text)
    mode = result.get("mode", "FULL")
    status = Status.COMPLETED

    return AnalyzeResponse(
        image_id=image_id,
        risk_level=result.get("risk_level"),
        risk_score=result.get("risk_score"),
        keywords=result.get("keywords", []),
        mode=mode,
        status=status,
    )