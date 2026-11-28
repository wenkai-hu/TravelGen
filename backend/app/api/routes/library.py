# -*- coding: utf-8 -*-
"""素材库接口：视频、音色、图片素材，以及素材下载。"""
from __future__ import annotations

import asyncio
import os
import tempfile
import zipfile
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from ...domain import project as P
from ...pipeline import image_index, model_client, visual_rag
from ...schemas import ImageIds, ImagePatch, NamePatch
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


# ---- 图片素材库（个人上传 / 机构图库接入 / 千帆选图归档 / 系统预置）----

# 单次上传并发数：VLM 单张 3-10s，串行处理大批量会等太久
_TAG_CONCURRENCY = 4


async def _run_image_tagging(user: str, items: list[tuple[str, str, bool]]) -> None:
    """后台 RAG 索引：VLM 打标（含景点识别）+ embedding 向量化，回写 tags/description/地点/vector。

    items 为 (image_id, storage_key, keep_place)。
    - 并发跑 VLM，避免机构批量导入时串行等太久；
    - VLM 认出的景点写进 metadata.place_name/city，检索时可按地点精确加权；
    - keep_place=True（机构导入的文件夹名）表示地点已有权威来源，VLM 结果只作参考，
      不覆盖文件夹名 —— 人给的标准答案优先于模型判断；
    - VLM/embedding 未配置或失败都不影响图片已入库，只落 analysis_status 供前端展示。
    """
    provider = model_client.load_vlm_config()
    semaphore = asyncio.Semaphore(_TAG_CONCURRENCY)

    async def tag_one(iid: str, storage_key: str, keep_place: bool) -> None:
        empty = {"summary": "", "description": "", "tags": [], "spot": "", "city": "",
                 "spot_confidence": "", "spot_reason": ""}
        result = dict(empty, analysis_status="unavailable" if not provider else "failed")
        async with semaphore:
            try:
                if provider:
                    path = await asyncio.to_thread(_storage().asset_path, storage_key)
                    if path.is_file():
                        result = await asyncio.to_thread(
                            image_index.tag_image, provider, str(path))
            except Exception:
                result = dict(empty, analysis_status="failed")
        patch = {"analysis_status": result.get("analysis_status", "failed")}
        spot = str(result.get("spot") or "").strip()
        city = str(result.get("city") or "").strip()
        if spot:
            patch["spot_confidence"] = result.get("spot_confidence") or ""
            patch["spot_reason"] = result.get("spot_reason") or ""
            if keep_place:
                # 文件夹名已给出权威地点，VLM 的判断只留档备查
                patch["vlm_place_name"] = spot
                if city:
                    patch["vlm_city"] = city
            else:
                patch["place_name"] = spot
                patch["place_source"] = "vlm"
                if city:
                    patch["city"] = city
        _storage().set_image_analysis(
            user, iid,
            tags=result.get("tags") or [],
            description=(result.get("description") or None),
            metadata_patch=patch)

    await asyncio.gather(*(tag_one(iid, key, keep) for iid, key, keep in items))
    if not items:
        return
    # 向量统一补：文本向量（索引文本含刚写入的标签与地点）+ 画面向量（多模态直接看画面）
    try:
        current = {img["id"]: img for img in _storage().images(user)}
    except Exception:
        return
    for iid, storage_key, _keep in items:
        record = current.get(iid)
        if record is None:
            continue
        try:
            vector = await asyncio.to_thread(image_index.embed_image, record)
            _storage().set_image_vector(user, iid, vector)
        except Exception:
            pass
        try:
            path = await asyncio.to_thread(_storage().asset_path, storage_key)
            if path.is_file():
                visual = await asyncio.to_thread(image_index.embed_visual, str(path))
                _storage().set_image_visual_vector(user, iid, visual)
        except Exception:
            pass


def _safe_name(filename: str | None) -> str:
    """文件名（含路径）→ 图片名称：去目录、去后缀、兜底。"""
    base = os.path.basename(str(filename or "").replace("\\", "/"))
    stem = os.path.splitext(base)[0].strip()
    return stem or "未命名图片"


def _folder_place(relative_path: str | None) -> str:
    """相对路径 → 地点名：只取「所选文件夹内部」的子目录，绝不使用所选文件夹自己的名字。

    浏览器选中文件夹后，webkitRelativePath 会把所选文件夹本身也带进来：
      「浙江图库/西湖/001.jpg」 → dirs=[浙江图库, 西湖] → 地点=西湖 ✓
      「train_dataset/001.jpg」 → dirs=[train_dataset]   → 地点=空 ✓
    因为用户选的文件夹名未必是景点名（train_dataset、素材库、2026 采集 都可能），
    把它当地点会污染检索。没有子目录时一律留空，交给 VLM 识别；
    VLM 认不出就显示「地点未识别」，用户可手动补。
    """
    parts = [p for p in str(relative_path or "").replace("\\", "/").split("/") if p]
    dirs = parts[:-1]  # 去掉文件名，只留目录（第 0 层是所选文件夹自身）
    if len(dirs) < 2:
        return ""
    return dirs[1].strip()


def _safe_filename(name: str | None, fallback: str = "图片") -> str:
    """去掉 Windows 文件名与 HTTP 头里非法的字符，空则兜底。"""
    cleaned = "".join(c for c in str(name or "") if c not in '\\/:*?"<>|\r\n\t').strip()
    return cleaned or fallback


def _unique_zip_name(name: str, used: set[str]) -> str:
    """zip 内同名文件加 (2)(3) 后缀，避免解压时互相覆盖。"""
    if name not in used:
        used.add(name)
        return name
    stem, suffix = os.path.splitext(name)
    index = 2
    while f"{stem}({index}){suffix}" in used:
        index += 1
    unique = f"{stem}({index}){suffix}"
    used.add(unique)
    return unique


def _archive_images(files: list[tuple[Path, str]]) -> Path:
    """把 [(图片文件, 展示名)] 打成一个 zip 临时文件，返回路径。

    图片本身就是 JPEG/PNG，zip 只是「一次下载多张」的容器，用 ZIP_STORED 不再压缩
    （再压一遍只烧 CPU，体积几乎不变）。文件名优先用地点，天然更可读。
    """
    fd, tmp = tempfile.mkstemp(prefix="travelgen-images-", suffix=".zip")
    os.close(fd)
    tmp_path = Path(tmp)
    try:
        used: set[str] = set()
        with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_STORED) as zf:
            for path, label in files:
                zf.write(path, _unique_zip_name(_safe_filename(label) + path.suffix, used))
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return tmp_path


@router.get("/library/images")
def library_images(source: str | None = None, q: str | None = None,
                   user: str = Depends(get_current_user)):
    return {"images": _storage().images(user, source=source, q=q)}


@router.post("/library/images", status_code=201)
async def upload_library_images(
    files: list[UploadFile] = File(...),
    user: str = Depends(get_current_user),
):
    """第一档：用户手动上传（支持多张，零输入）。

    名称取文件名；描述、标签、拍摄地点全部由 VLM 自动生成，用户事后可在图库中修改。
    """
    if not files:
        workflow._err(400, "invalid_param", "请选择要上传的图片")
    uploaded, failed, to_tag = [], [], []
    for f in files:
        if not f.filename:
            continue
        data = await f.read(visual_rag.MAX_IMAGE_BYTES + 1)
        if len(data) > visual_rag.MAX_IMAGE_BYTES:
            failed.append({"filename": f.filename,
                           "error": f"超过 {visual_rag.MAX_IMAGE_BYTES // 1024 // 1024}MB 限制"})
            continue
        try:
            stored = await asyncio.to_thread(image_index.store_image, data)
        except Exception as exc:
            failed.append({"filename": f.filename, "error": f"{type(exc).__name__}: {exc}"})
            continue
        record = _storage().add_image(
            user, source="manual", name=_safe_name(f.filename),
            storage_key=stored["storage_key"],
            metadata={"sha256": stored["sha256"], "width": stored["width"],
                      "height": stored["height"], "analysis_status": "pending"})
        uploaded.append(record)
        to_tag.append((record["id"], stored["storage_key"], False))
    if to_tag:
        asyncio.create_task(_run_image_tagging(user, to_tag))
    return {"uploaded": uploaded, "failed": failed, "total": len(uploaded)}


@router.post("/library/images/import", status_code=201)
async def import_library_images(
    files: list[UploadFile] = File(...),
    paths: list[str] = Form(None),
    user: str = Depends(get_current_user),
):
    """第二档：机构图库接入——按整个文件夹导入，文件夹名作为景点名。

    - paths 为浏览器给出的相对路径（webkitRelativePath），顺序与 files 对齐；
      取第一层目录作为 metadata.place_name + city 之外的权威地点；
    - 图片归属当前登录账号（user_id=该账号），即机构自己的私有图库；
    - 机构名由账号自动记录在 metadata.owner_org，无需用户填写；
    - 描述、视觉标签仍由 VLM 补充。
    """
    if not files:
        workflow._err(400, "invalid_param", "请选择要导入的文件夹")
    path_list = list(paths or [])
    imported, failed, to_tag = [], [], []
    for index, f in enumerate(files):
        if not f.filename:
            continue
        rel = path_list[index] if index < len(path_list) else f.filename
        data = await f.read(visual_rag.MAX_IMAGE_BYTES + 1)
        if len(data) > visual_rag.MAX_IMAGE_BYTES:
            failed.append({"filename": f.filename,
                           "error": f"超过 {visual_rag.MAX_IMAGE_BYTES // 1024 // 1024}MB 限制"})
            continue
        try:
            stored = await asyncio.to_thread(image_index.store_image, data)
        except Exception as exc:
            failed.append({"filename": f.filename, "error": f"{type(exc).__name__}: {exc}"})
            continue
        place = _folder_place(rel)
        metadata = {"sha256": stored["sha256"], "width": stored["width"],
                    "height": stored["height"], "analysis_status": "pending",
                    "owner_org": user, "source_type": "folder_import",
                    "relative_path": str(rel or "")}
        if place:
            metadata["place_name"] = place
            metadata["place_source"] = "folder_name"
        record = _storage().add_image(
            user, source="partner", name=place or _safe_name(f.filename),
            storage_key=stored["storage_key"], metadata=metadata)
        imported.append(record)
        # 文件夹名是权威地点，VLM 结果只作参考，不覆盖
        to_tag.append((record["id"], stored["storage_key"], bool(place)))
    if to_tag:
        asyncio.create_task(_run_image_tagging(user, to_tag))
    places = sorted({r["metadata"].get("place_name") for r in imported
                     if r["metadata"].get("place_name")})
    return {"imported": imported, "failed": failed,
            "total": len(imported), "places": places, "owner_org": user}


@router.patch("/library/images/{iid}")
def update_image(iid: str, req: ImagePatch, user: str = Depends(get_current_user)):
    """修改地点 / 描述 —— VLM 认错景点或没认出来时，用户可手动纠正。

    改完必须重算语义向量：召回用的向量由「地点 + 描述 + 标签」拼成的索引文本生成，
    元数据变了而向量不变的话，检索会继续用旧语义，等于改了等于没改。
    """
    patch = {}
    if req.place_name is not None:
        patch["place_name"] = req.place_name.strip()
        patch["place_source"] = "user_edited"
    if req.city is not None:
        patch["city"] = req.city.strip()
    description = req.description.strip() if req.description is not None else None
    if description is None and not patch:
        workflow._err(400, "invalid_param", "没有需要修改的字段")
    if not _storage().edit_image(user, iid, name=None, description=description,
                                 metadata_patch=patch or None):
        workflow._err(404, "image_not_found", "图片不存在")
    reindexed = False
    try:
        record = _storage().image(user, iid)
        if record:
            _storage().set_image_vector(user, iid, image_index.embed_image(record))
            # 手动改地点/描述只影响文本语义，画面向量不变，无需重算
            reindexed = True
    except Exception:
        # embedding 不可用不应让编辑失败：向量留旧值，等下次打标/编辑再补
        pass
    return {"updated": True, "reindexed": reindexed}


@router.post("/library/images/{iid}/retag", status_code=202)
async def retag_image(iid: str, user: str = Depends(get_current_user)):
    """重新跑 RAG 打标（VLM + embedding）。

    打标在后台协程里跑，进程重启或异常会让图片卡在 pending / failed，
    界面上一直是「RAG 分析中…」；这个接口给用户一个自愈入口。
    """
    record = _storage().image_for_retag(user, iid)
    if not record:
        workflow._err(404, "image_not_found", "图片不存在")
    _storage().set_image_analysis(
        user, iid, metadata_patch={"analysis_status": "pending", "analysis_error": ""})
    asyncio.create_task(_run_image_tagging(
        user, [(record["id"], record["storage_key"], record["keep_place"])]))
    return {"queued": True, "image_id": iid}


@router.delete("/library/images/{iid}")
def delete_image(iid: str, user: str = Depends(get_current_user)):
    if not _storage().edit_image(user, iid, delete=True):
        workflow._err(404, "image_not_found", "图片不存在")
    return {"deleted": True}


@router.post("/library/images/batch-delete")
def batch_delete_images(req: ImageIds, user: str = Depends(get_current_user)):
    """批量删除选中的图片。

    只删当前账号自己的图；系统预置图（全平台共享）跳过并在 skipped 里回传，
    前端据此提示「N 张未删除」，避免用户以为系统图被误删过。
    """
    deleted, skipped = _storage().delete_images(user, req.ids)
    return {"deleted": deleted, "skipped": skipped}


@router.get("/library/images/{iid}/download")
def download_image(iid: str, user: str = Depends(get_current_user)):
    result = _storage().image_for_download(user, iid)
    if not result or not result[0].is_file():
        workflow._err(404, "image_not_found", "文件不存在或无权访问")
    path, name = result
    return FileResponse(path, filename=_safe_filename(name) + Path(path).suffix)


@router.post("/library/images/archive")
def download_images_archive(req: ImageIds, user: str = Depends(get_current_user)):
    """批量下载：把选中的图片打成一个 zip 返回。

    浏览器不允许一次点击连续触发多个下载（第二个起会被拦成「多文件下载」询问），
    所以在后端打包成 zip，前端只下一个文件，几十张图也不用一张张点。
    文件先落到临时 zip 再返回，响应结束后由后台任务删掉，避免大图库占内存。
    """
    storage = _storage()
    files: list[tuple[Path, str]] = []
    for iid in dict.fromkeys(req.ids):
        result = storage.image_for_download(user, iid)
        if result and result[0].is_file():
            files.append(result)
    if not files:
        workflow._err(404, "image_not_found", "选中的图片文件都不存在，可能已被删除")
    archive = _archive_images(files)
    return FileResponse(
        archive,
        media_type="application/zip",
        filename="travelgen-images.zip",
        background=BackgroundTask(archive.unlink, missing_ok=True),
    )
