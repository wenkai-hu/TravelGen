# -*- coding: utf-8 -*-
"""素材库接口：视频、音色、素材下载。"""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse

from ...domain import project as P
from ...schemas import NamePatch
from ...services import workflow
from ..deps import get_current_user

router = APIRouter(tags=["素材库"])


def _storage():
    if P.STORAGE is None:
        raise HTTPException(503, detail={"message": "数据库尚未就绪"})
    return P.STORAGE


@router.get("/library/videos")
def library_videos(user: str = Depends(get_current_user)):
    return {"groups": _storage().videos(user)}


@router.get("/library/voices")
def library_voices(user: str = Depends(get_current_user)):
    return {"voices": _storage().voices(user)}


@router.patch("/library/voices/{vid}")
def rename_voice(vid: str, req: NamePatch, user: str = Depends(get_current_user)):
    name = req.name.strip()
    if not name:
        workflow._err(400, "invalid_name", "名称不能为空")
    if not _storage().edit_voice(user, vid, name=name):
        workflow._err(404, "voice_not_found", "音色不存在")
    return {"name": name}


@router.delete("/library/voices/{vid}")
def delete_voice(vid: str, user: str = Depends(get_current_user)):
    if not _storage().edit_voice(user, vid, delete=True):
        workflow._err(404, "voice_not_found", "音色不存在")
    return {"deleted": True}


@router.get("/library/assets/{aid}/download")
def download_asset(aid: str, user: str = Depends(get_current_user)):
    result = _storage().download_asset(user, aid)
    if not result or not result[0].is_file():
        workflow._err(404, "asset_not_found", "文件不存在或无权访问")
    path, name = result
    # 清理文件名，避免 Windows 下 Content-Disposition 出错。
    name = "".join(c for c in name if c not in '\\/:*?"<>|\r\n')
    return FileResponse(path, filename=name + Path(path).suffix)
