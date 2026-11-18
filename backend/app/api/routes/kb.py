# -*- coding: utf-8 -*-
"""知识库检索接口。"""
from __future__ import annotations

from fastapi import APIRouter

from ...pipeline import kb
from ...services import workflow

router = APIRouter(tags=["知识库"])


@router.get("/kb/search")
async def search_kb(q: str, top_k: int = 5):
    if not q.strip():
        workflow._err(400, "invalid_param", "q 不能为空")
    entries = kb.search(q, top_k)
    return {"results": [{"id": e["id"], "name": e["name"], "city": e.get("city", ""),
                         "category": e.get("category", ""), "facts": e.get("facts", [])[:3],
                         "source": e.get("source", ""), "verified": e.get("verified", False)}
                        for e in entries]}
