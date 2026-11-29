# -*- coding: utf-8 -*-
"""数据仓库（同步 SQLAlchemy）：项目 / 任务 / 素材 / 音色的持久化与查询。

异步登录接口与本仓库共用同一个 MySQL 数据库。每次写入使用短事务；
媒体文件仍落盘在 assets/ 下，数据库只记 storage_key。
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote

from sqlalchemy import create_engine, or_, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from ..core.config import ASSET_ROOT, db_async_url
from .models import AgentSessionRecord, AssetRecord, ImageRecord, ProjectRecord, TaskRecord, User, VoiceRecord, utcnow

log = logging.getLogger(__name__)


def timestamp(value):
    if not value:
        return utcnow()
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc).replace(tzinfo=None)


def iso(value):
    return value.replace(tzinfo=timezone.utc).isoformat() if value else None


# 会话快照里只影响界面、不属于「内容」的瞬时字段：卡片是否展开、正在流式、
# 行内编辑态、阶段秒数的起点。前端打开会话时会把这些抹平成初始值再回填，
# 比较快照内容时忽略掉它们，否则「只是点开看一眼」也会被当成一次新的活动。
_SESSION_TRANSIENT_KEYS = {"running", "editing", "editBuf", "open", "startedAt"}


def _session_content_key(data):
    """把会话快照压成可比较的字符串（忽略瞬时字段，键顺序无关）。"""
    def clean(value):
        if isinstance(value, dict):
            return {k: clean(v) for k, v in value.items()
                    if k not in _SESSION_TRANSIENT_KEYS}
        if isinstance(value, list):
            return [clean(v) for v in value]
        return value

    try:
        return json.dumps(clean(data or {}), ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):  # 非 JSON 值：退化成不可比较，按「有变化」处理
        return repr(data)


def session_has_content(data, project_id=None) -> bool:
    """这条会话是否真的有内容（有用户消息 / 有答复 / 已进入项目模式）。

    用来把「点了新建会话但一句话都没说」的空壳挡在会话历史之外：这类记录
    messages 为空、也没有 project_id，列表里只会显示「新会话 刚刚」，点开是空的。
    空壳是旧版本前端在「+ 新会话」后立刻自动保存产生的，数据里留着但不再罗列。
    """
    if project_id:
        return True
    for message in (data or {}).get("messages") or []:
        if not isinstance(message, dict):
            continue
        if str(message.get("content") or "").strip():
            return True
        if str(message.get("answer") or "").strip():
            return True
    return False


class Library:
    """项目/任务/素材的同步数据仓库。"""

    def __init__(self, engine=None, asset_root=None):
        url = make_url(db_async_url()).set(drivername="mysql+pymysql") if engine is None else None
        self.engine = engine if engine is not None else create_engine(url, pool_pre_ping=True)
        self.asset_root = Path(asset_root or ASSET_ROOT).resolve()

    def save_project(self, data, *, importing=False):
        with Session(self.engine) as db, db.begin():
            user_id = db.scalar(select(User.id).where(User.username == data.get("username", "")))
            if user_id is None:
                if importing:
                    return False
                raise ValueError("项目所属用户不存在")
            row = db.get(ProjectRecord, data["project_id"])
            if row and importing:
                return False
            if row is None:
                row = ProjectRecord(id=data["project_id"], user_id=user_id,
                                    created_at=timestamp(data.get("created_at")))
                db.add(row)
            row.name = data.get("name") or data.get("request", {}).get("theme") or "未命名项目"
            row.status = data["status"]
            row.draft = data.get("draft", {})
            row.data = data
            row.updated_at = timestamp(data.get("updated_at"))
            row.deleted_at = timestamp(data["deleted_at"]) if data.get("deleted_at") else None
            return True

    def get_project(self, pid):
        with Session(self.engine) as db:
            row = db.get(ProjectRecord, pid)
            return dict(row.data) if row and not row.deleted_at else None

    def projects(self, username=None):
        with Session(self.engine) as db:
            query = select(ProjectRecord).where(ProjectRecord.deleted_at.is_(None))
            if username is not None:
                query = query.join(User).where(User.username == username)
            return [dict(row.data) for row in db.scalars(query.order_by(ProjectRecord.updated_at.desc()))]

    def get_task(self, tid, kind=None):
        with Session(self.engine) as db:
            row = db.get(TaskRecord, tid)
            return dict(row.data) if row and (kind is None or row.kind == kind) else None

    def save_task(self, data, kind, *, importing=False):
        with Session(self.engine) as db, db.begin():
            project = db.get(ProjectRecord, data["project_id"])
            if not project:
                if importing:
                    return False
                raise ValueError("请先保存任务所属项目")
            row = db.get(TaskRecord, data["task_id"])
            if row and importing:
                return False
            if row is None:
                row = TaskRecord(id=data["task_id"], project_id=project.id, kind=kind,
                                 created_at=timestamp(data.get("created_at")))
                db.add(row)
            row.status, row.data = data["status"], data
            row.updated_at = timestamp(data.get("updated_at"))
            db.flush()
            self._archive_outputs(db, project, row)
            return True

    def _key(self, path=None, url=None):
        if path:
            candidate = Path(path).resolve()
        elif url and url.startswith("/assets/"):
            candidate = (self.asset_root / unquote(url[len("/assets/"):])).resolve()
        else:
            return None  # Remote provider links are not durable library files.
        try:
            return candidate.relative_to(self.asset_root).as_posix()
        except ValueError:
            return None

    def _asset(self, db, project, task, kind, output_key, name, path=None, url=None, metadata=None):
        key = self._key(path, url)
        if not key:
            return None
        asset_id = "a_" + hashlib.sha256(f"{task.id}:{output_key}".encode()).hexdigest()[:40]
        asset = db.get(AssetRecord, asset_id)
        if asset:
            return asset  # Immutable output and soft deletion survive later progress saves.
        asset = AssetRecord(id=asset_id, user_id=project.user_id, project_id=project.id,
                            task_id=task.id, kind=kind, output_key=output_key, name=name,
                            storage_key=key, metadata_json=metadata or {}, created_at=task.created_at)
        db.add(asset)
        db.flush()
        return asset

    def _archive_outputs(self, db, project, task):
        data = task.data
        if task.kind == "voice" and task.status == "completed":
            result = data.get("result", {})
            asset = self._asset(db, project, task, "voice_audio", "reference_audio", "音色参考音频",
                                path=result.get("reference_path"), url=result.get("preview_url"),
                                metadata={"sha256": result.get("reference_sha256"),
                                          "analysis": result.get("analysis", {})})
            if asset:
                vid = result.get("voice_id") or "custom_" + task.id
                if not db.get(VoiceRecord, vid):
                    request = data.get("request", {})
                    description = (request.get("description")
                                   or result.get("description") or "").strip()
                    # 用户上传的音色可自带名字；Seedance 生成的候选仍沿用描述前 24 字。
                    label = (request.get("name") or description or "").strip()
                    db.add(VoiceRecord(id=vid, user_id=project.user_id, asset_id=asset.id,
                                       name=label[:24] or "自定义音色",
                                       description=description or label,
                                       created_at=task.created_at))
        elif task.kind == "segment":
            planned = {s["segment_id"]: s for s in project.data.get("storyboard", {}).get("segments", [])}
            for segment in data.get("segments", []):
                if segment.get("status") != "completed":
                    continue
                sid = segment["segment_id"]
                shot_ids = segment.get("shot_ids", [])
                label = " / ".join(f"Shot {shot}" for shot in shot_ids) or sid
                plan = planned.get(sid, {})
                continuation_count = sum(1 for item in planned.values() if item.get("shot_ids") == shot_ids)
                if continuation_count > 1:
                    label += f" · 第 {plan.get('continuation_index', 1)} 段"
                self._asset(db, project, task, "shot_video", sid, label,
                            path=segment.get("normalized_av_path") or segment.get("raw_path"),
                            url=segment.get("video_url"), metadata={
                                "segment_id": sid, "shot_ids": shot_ids,
                                "continuation_index": plan.get("continuation_index", 1),
                                "duration_s": plan.get("duration_ms", 0) / 1000,
                                "voice_version": segment.get("voice_version"),
                                "prompt_hash": segment.get("prompt_hash")})
        elif task.kind == "render" and task.status == "completed":
            result = data.get("result", {})
            for variant, label in (("clean", "完整视频 · 原声版"), ("with_bgm", "完整视频 · 配乐版")):
                item = result.get(variant)
                if item:
                    self._asset(db, project, task, "final_video", variant, label,
                                path=item.get("local_path"), url=item.get("url"), metadata={
                                    "variant": variant, "duration_s": result.get("duration_s", 0),
                                    "version": result.get("version", 1), "mix_version": result.get("mix_version", 0)})

    def asset_path(self, storage_key):
        candidate = (self.asset_root / storage_key).resolve()
        if not candidate.is_relative_to(self.asset_root):
            raise ValueError("无效素材路径")
        return candidate

    def _public_asset(self, row):
        return {"id": row.id, "project_id": row.project_id, "task_id": row.task_id,
                "kind": row.kind, "name": row.name, "output_key": row.output_key,
                "url": "/assets/" + row.storage_key,
                "available": self.asset_path(row.storage_key).is_file(),
                "metadata": row.metadata_json, "created_at": iso(row.created_at)}

    def videos(self, username):
        with Session(self.engine) as db:
            rows = db.execute(select(AssetRecord, ProjectRecord)
                .join(ProjectRecord, AssetRecord.project_id == ProjectRecord.id)
                .join(User, AssetRecord.user_id == User.id)
                .where(User.username == username, AssetRecord.deleted_at.is_(None),
                       AssetRecord.kind.in_(["shot_video", "final_video"]))
                .order_by(AssetRecord.created_at.desc(), AssetRecord.id)).all()
            groups = {}
            for asset, project in rows:
                group = groups.setdefault(project.id, {
                    "project_id": project.id, "name": project.name,
                    "project_deleted": bool(project.deleted_at), "assets": []})
                group["assets"].append(self._public_asset(asset))
            return list(groups.values())

    def voices(self, username):
        with Session(self.engine) as db:
            rows = db.execute(select(VoiceRecord, AssetRecord).join(AssetRecord)
                .join(User, VoiceRecord.user_id == User.id)
                .where(User.username == username, VoiceRecord.deleted_at.is_(None), AssetRecord.deleted_at.is_(None))
                .order_by(VoiceRecord.created_at.desc())).all()
            return [{"voice_id": voice.id, "name": voice.name, "description": voice.description,
                     "preview_url": "/assets/" + asset.storage_key, "asset_id": asset.id,
                     "available": self.asset_path(asset.storage_key).is_file(),
                     "created_at": iso(voice.created_at)} for voice, asset in rows]

    def voice_for_selection(self, username, vid):
        with Session(self.engine) as db:
            row = db.execute(select(VoiceRecord, AssetRecord).join(AssetRecord)
                .join(User, VoiceRecord.user_id == User.id)
                .where(User.username == username, VoiceRecord.id == vid,
                       VoiceRecord.deleted_at.is_(None), AssetRecord.deleted_at.is_(None))).first()
            if not row:
                return None
            voice, asset = row
            path = self.asset_path(asset.storage_key)
            if not path.is_file():
                raise FileNotFoundError("音色文件不存在，请重新生成")
            return {"source": "custom", "voice_id": voice.id, "name": voice.name,
                    "description": voice.description, "reference_path": str(path),
                    "preview_url": "/assets/" + asset.storage_key,
                    "reference_sha256": asset.metadata_json.get("sha256") or hashlib.sha256(path.read_bytes()).hexdigest()}

    def edit_voice(self, username, vid, name=None, delete=False):
        with Session(self.engine) as db, db.begin():
            voice = db.scalar(select(VoiceRecord).join(User)
                .where(User.username == username, VoiceRecord.id == vid, VoiceRecord.deleted_at.is_(None)))
            if not voice:
                return False
            if delete:
                voice.deleted_at = utcnow()
            elif name is not None:
                voice.name = name
            return True

    # ---- Agent 会话历史 ----

    @staticmethod
    def _session_preview(data: dict) -> str:
        """用最近一条用户消息（否则第一条助手答复）做列表预览。"""
        messages = (data or {}).get("messages") or []
        for m in reversed(messages):
            if m.get("role") == "user" and str(m.get("content") or "").strip():
                return str(m["content"]).strip()
        for m in messages:
            if m.get("role") == "assistant" and str(m.get("answer") or "").strip():
                return str(m["answer"]).strip()
        return ""

    def _public_session(self, row, include_data: bool = False) -> dict:
        data = dict(row.data or {})
        messages = data.get("messages") or []
        item = {
            "id": row.id,
            "title": row.title or "未命名会话",
            "title_locked": bool(row.title_locked),
            "status": row.status,
            "project_id": row.project_id,
            "message_count": len(messages),
            "preview": self._session_preview(data),
            "created_at": iso(row.created_at),
            "updated_at": iso(row.updated_at),
        }
        if include_data:
            item["data"] = data
        return item

    def upsert_session(self, username, sid, *, title="", status="active",
                       project_id=None, data=None):
        """创建或更新一条会话记录（幂等）。返回公开摘要。

        标题只在用户没手动改过时跟随前端自动生成（title_locked=False）；
        重命名过的会话保持用户设定的名字，前端继续对话也不会被覆盖。

        updated_at 只在内容真的变了才往前走 —— 前端打开一条历史会话时会先把
        快照回填/落本地，不该因此把这条记录顶到列表最前面（列表按 updated_at
        倒序，一打开就跳到顶部、时间显示「刚刚」，看起来像被误触发了上一步）。
        """
        with Session(self.engine) as db, db.begin():
            user_id = db.scalar(select(User.id).where(User.username == username))
            if user_id is None:
                raise ValueError("会话所属用户不存在")
            row = db.get(AgentSessionRecord, sid)
            created = row is None
            if created:
                row = AgentSessionRecord(id=sid, user_id=user_id, created_at=utcnow())
                db.add(row)
            if row.user_id != user_id:
                raise ValueError("会话不属于当前用户")
            new_title = title if (title and not row.title_locked) else row.title
            new_project = project_id or row.project_id
            content_changed = (
                created
                or row.title != new_title
                or row.status != status
                or row.project_id != new_project
                or _session_content_key(row.data) != _session_content_key(data)
            )
            row.title = new_title
            row.status = status
            row.project_id = new_project
            row.data = dict(data or {})
            if content_changed:
                row.updated_at = utcnow()
            db.flush()
            return self._public_session(row)

    def rename_session(self, username, sid, title):
        """手动重命名会话：标记 title_locked，后续自动同步不会覆盖。

        故意不动 updated_at ——「最近活动」排序不该因为改个名字就跳变。
        """
        title = str(title or "").strip()
        if not title:
            raise ValueError("会话名称不能为空")
        title = title[:200]
        with Session(self.engine) as db, db.begin():
            row = db.scalar(select(AgentSessionRecord).join(User)
                .where(User.username == username, AgentSessionRecord.id == sid,
                       AgentSessionRecord.deleted_at.is_(None)))
            if row is None:
                return None
            row.title = title
            row.title_locked = True
            db.flush()
            return self._public_session(row)

    def list_sessions(self, username):
        """列出当前用户的会话历史（按更新时间倒序，排除软删与空壳）。

        空壳 = 没说过话、也没进入项目模式的会话记录（见 session_has_content）。
        这类记录不会被删除，只是不罗列：列表里只有真正聊过的会话。
        """
        with Session(self.engine) as db:
            rows = db.scalars(select(AgentSessionRecord).join(User)
                .where(User.username == username, AgentSessionRecord.deleted_at.is_(None))
                .order_by(AgentSessionRecord.updated_at.desc(), AgentSessionRecord.id.desc())).all()
            return [self._public_session(row) for row in rows
                    if session_has_content(row.data, row.project_id)]

    def get_session(self, username, sid):
        """取单条会话（含完整 data 快照）。"""
        with Session(self.engine) as db:
            row = db.scalar(select(AgentSessionRecord).join(User)
                .where(User.username == username, AgentSessionRecord.id == sid,
                       AgentSessionRecord.deleted_at.is_(None)))
            return self._public_session(row, include_data=True) if row else None

    def delete_session(self, username, sid):
        """软删除一条会话。"""
        with Session(self.engine) as db, db.begin():
            row = db.scalar(select(AgentSessionRecord).join(User)
                .where(User.username == username, AgentSessionRecord.id == sid,
                       AgentSessionRecord.deleted_at.is_(None)))
            if not row:
                return False
            row.deleted_at = utcnow()
            return True

    def download_asset(self, username, aid):
        with Session(self.engine) as db:
            asset = db.scalar(select(AssetRecord).join(User)
                .where(User.username == username, AssetRecord.id == aid, AssetRecord.deleted_at.is_(None)))
            if asset:
                return self.asset_path(asset.storage_key), asset.name
            return None

    # ---- 图片素材库（三档：manual / partner / qianfan）----

    def _public_image(self, row):
        return {"id": row.id, "source": row.source,
                "name": row.name, "description": row.description,
                "tags": list(row.tags or []),
                "url": "/assets/" + row.storage_key,
                "available": self.asset_path(row.storage_key).is_file(),
                "metadata": dict(row.metadata_json or {}),
                "created_at": iso(row.created_at)}

    def add_image(self, username, *, source, name, storage_key,
                  metadata=None, tags=None, description=""):
        """入库一张图片。以 (用户, 内容哈希) 内容寻址，同一张图重复入库幂等。

        返回入库后的公开视图；已软删的同内容图片会被原地恢复。
        """
        metadata = dict(metadata or {})
        sha = metadata.get("sha256") or hashlib.sha256(storage_key.encode()).hexdigest()
        with Session(self.engine) as db, db.begin():
            user_id = db.scalar(select(User.id).where(User.username == username))
            if user_id is None:
                raise ValueError("图片所属用户不存在")
            iid = "img_" + hashlib.sha256(f"{user_id}:{sha}".encode()).hexdigest()[:40]
            image = db.get(ImageRecord, iid)
            if image is not None:
                if image.deleted_at:
                    image.deleted_at = None
                    image.name = name or image.name
                    image.source = source
                    if description:
                        image.description = description
                    if tags:
                        image.tags = list(tags)
                return self._public_image(image)
            db.add(ImageRecord(id=iid, user_id=user_id, source=source, name=name or "未命名图片",
                               description=description, tags=list(tags or []),
                               storage_key=storage_key, metadata_json=metadata))
            db.flush()
            return self._public_image(db.get(ImageRecord, iid))

    def add_system_image(self, *, source="system", name, storage_key,
                         metadata=None, tags=None, description="", vector=None):
        """入库/更新一张「系统共享」图片（初始 RAG 图库，user_id=NULL，全平台可见）。

        以内容哈希寻址，重复导入幂等；已存在的记录会原地刷新元数据与向量，
        便于图库升级后重跑导入脚本覆盖为最新版。
        """
        metadata = dict(metadata or {})
        sha = metadata.get("sha256") or hashlib.sha256(storage_key.encode()).hexdigest()
        with Session(self.engine) as db, db.begin():
            iid = "img_" + hashlib.sha256(f"system:{sha}".encode()).hexdigest()[:40]
            image = db.get(ImageRecord, iid)
            if image is None:
                image = ImageRecord(id=iid, user_id=None, source=source, name=name or "未命名图片")
                db.add(image)
            # 幂等刷新：图库升级重跑时覆盖为最新元数据
            image.name = name or image.name
            image.description = description or ""
            image.tags = list(tags or [])
            image.vector = list(vector) if vector else image.vector
            image.storage_key = storage_key
            image.metadata_json = metadata
            image.deleted_at = None
            db.flush()
            return self._public_image(image)

    def images_for_retrieval(self, username):
        """返回用户可召回的全部图片（含两路向量）：个人图 + 系统共享图。"""
        with Session(self.engine) as db:
            user_id = db.scalar(select(User.id).where(User.username == username))
            rows = db.scalars(select(ImageRecord).where(
                ImageRecord.deleted_at.is_(None),
                or_(ImageRecord.user_id == user_id, ImageRecord.user_id.is_(None)),
            ).order_by(ImageRecord.created_at.desc(), ImageRecord.id)).all()
        result = []
        for row in rows:
            item = self._public_image(row)
            item["vector"] = list(row.vector or [])
            item["visual_vector"] = list(row.visual_vector or [])
            result.append(item)
        return result

    def set_image_visual_vector(self, username, iid, vector):
        """写入图片向量（多模态直接编码画面）。username=None 表示系统图。"""
        with Session(self.engine) as db, db.begin():
            image = self._scoped_image(db, username, iid)
            if not image:
                return False
            image.visual_vector = list(vector) if vector else None
            return True

    def images(self, username, source=None, q=None):
        """列出用户可见图片（个人图 + 系统共享图）；可按来源过滤、按语义标签关键词检索。"""
        with Session(self.engine) as db:
            user_id = db.scalar(select(User.id).where(User.username == username))
            query = select(ImageRecord).where(
                ImageRecord.deleted_at.is_(None),
                or_(ImageRecord.user_id == user_id, ImageRecord.user_id.is_(None)),
            )
            if source and source != "all":
                query = query.where(ImageRecord.source == source)
            rows = db.scalars(query.order_by(ImageRecord.created_at.desc(), ImageRecord.id)).all()
        result = [self._public_image(row) for row in rows]
        if q and q.strip():
            result = [item for item in result if self._image_matches(item, q.strip())]
        return result

    @staticmethod
    def _image_matches(image, q):
        text = " ".join(str(value) for value in (
            image.get("name", ""), image.get("description", ""),
            " ".join(image.get("tags") or []),
            image.get("metadata", {}).get("place_name", ""),
            image.get("metadata", {}).get("city", ""),
            image.get("metadata", {}).get("provider", ""),
            image.get("metadata", {}).get("source_name", ""),
        )).lower()
        q = q.lower()
        return q in text or any(keyword in text for keyword in q.split())

    def _scoped_image(self, db, username, iid):
        """按 (归属, id) 定位图片。username=None 表示系统共享图库（user_id IS NULL）。

        系统图不属于任何用户，用 join User 永远查不到，所以这里用子查询而非 join。
        """
        if username is None:
            owner = ImageRecord.user_id.is_(None)
        else:
            owner = ImageRecord.user_id == select(User.id).where(
                User.username == username).scalar_subquery()
        return db.scalar(select(ImageRecord).where(
            ImageRecord.id == iid, ImageRecord.deleted_at.is_(None), owner))

    def edit_image(self, username, iid, name=None, delete=False,
                   description=None, metadata_patch=None):
        """改名 / 改描述 / 改地点。VLM 认错地点时用户可手动纠正 place_name。"""
        with Session(self.engine) as db, db.begin():
            image = self._scoped_image(db, username, iid)
            if not image:
                return False
            if delete:
                image.deleted_at = utcnow()
                return True
            if name is not None:
                image.name = name
            if description is not None:
                image.description = description
            if metadata_patch:
                merged = dict(image.metadata_json or {})
                merged.update(metadata_patch)
                image.metadata_json = merged
            return True

    def delete_images(self, username, ids):
        """批量软删除图片，返回 (已删除 id 列表, 被跳过的 id 列表)。

        只删当前账号自己的图：系统共享图（user_id 为 NULL）对所有人可见但谁都不该删；
        不存在 / 已删除的 id 也进 skipped，前端可以据此提示「N 张未删除」。
        两个列表都保持入参顺序并去重，方便前端一一对应。
        """
        wanted = list(dict.fromkeys(str(i) for i in ids if str(i or "").strip()))
        if not wanted:
            return [], []
        with Session(self.engine) as db, db.begin():
            user_id = db.scalar(select(User.id).where(User.username == username))
            if user_id is None:
                return [], wanted
            rows = db.scalars(select(ImageRecord).where(
                ImageRecord.id.in_(wanted),
                ImageRecord.deleted_at.is_(None),
                ImageRecord.user_id == user_id,
            )).all()
            now = utcnow()
            for row in rows:
                row.deleted_at = now
            deleted = {row.id for row in rows}
            return ([iid for iid in wanted if iid in deleted],
                    [iid for iid in wanted if iid not in deleted])

    def set_image_analysis(self, username, iid, tags=None, description=None, metadata_patch=None):
        """RAG 后台打标完成后回写标签/描述。username=None 时作用于系统共享图。"""
        with Session(self.engine) as db, db.begin():
            image = self._scoped_image(db, username, iid)
            if not image:
                return False
            if tags is not None:
                image.tags = list(tags)
            if description is not None:
                image.description = description
            if metadata_patch:
                merged = dict(image.metadata_json or {})
                merged.update(metadata_patch)
                image.metadata_json = merged
            return True

    def image(self, username, iid):
        """按 id 取单张图片的公开视图（含 metadata），用于改完元数据后重算向量。"""
        with Session(self.engine) as db:
            user_id = db.scalar(select(User.id).where(User.username == username))
            row = db.scalar(select(ImageRecord).where(
                ImageRecord.id == iid,
                ImageRecord.deleted_at.is_(None),
                or_(ImageRecord.user_id == user_id, ImageRecord.user_id.is_(None)),
            ))
            return self._public_image(row) if row else None

    def set_image_vector(self, username, iid, vector):
        """RAG 索引：把图片语义文本的 embedding 向量回写进记录。username=None 表示系统图。"""
        with Session(self.engine) as db, db.begin():
            image = self._scoped_image(db, username, iid)
            if not image:
                return False
            image.vector = list(vector) if vector else None
            return True

    def find_image_by_sha(self, username, sha):
        """按内容哈希查找用户可见的图片（个人图或系统共享图）。

        用于避免同一张图被重复入库：例如用户从素材库选中系统图后，
        归档逻辑不应再给这个用户建一份个人副本。
        """
        if not sha:
            return None
        with Session(self.engine) as db:
            user_id = db.scalar(select(User.id).where(User.username == username))
            row = db.scalar(select(ImageRecord).where(
                ImageRecord.deleted_at.is_(None),
                or_(ImageRecord.user_id == user_id, ImageRecord.user_id.is_(None)),
                text("JSON_UNQUOTE(JSON_EXTRACT(metadata,'$.sha256')) = :sha"),
            ).params(sha=str(sha)))
            if not row:
                return None
            return {"id": row.id, "source": row.source,
                    "shared": row.user_id is None}

    def reset_stale_image_analysis(self, minutes=30):
        """把长时间停在 pending 的打标任务标记为 failed，避免界面永远转圈。

        进程重启会丢失后台打标协程，这些图片本该有失败态好让用户点「重新分析」。
        """
        from datetime import timedelta
        cutoff = utcnow() - timedelta(minutes=minutes)
        with Session(self.engine) as db, db.begin():
            rows = db.scalars(select(ImageRecord).where(
                ImageRecord.deleted_at.is_(None),
                ImageRecord.created_at < cutoff,
            )).all()
            fixed = 0
            for row in rows:
                meta = dict(row.metadata_json or {})
                if meta.get("analysis_status") == "pending":
                    meta["analysis_status"] = "failed"
                    meta["analysis_error"] = "分析任务中断（服务重启），可重新分析"
                    row.metadata_json = meta
                    fixed += 1
            return fixed

    def image_for_retag(self, username, iid):
        """取一张待重新打标的图片（含 storage_key），供 /retag 接口使用。"""
        with Session(self.engine) as db:
            user_id = db.scalar(select(User.id).where(User.username == username))
            row = db.scalar(select(ImageRecord).where(
                ImageRecord.id == iid,
                ImageRecord.deleted_at.is_(None),
                or_(ImageRecord.user_id == user_id, ImageRecord.user_id.is_(None)),
            ))
            if not row:
                return None
            return {"id": row.id, "storage_key": row.storage_key,
                    "keep_place": bool((row.metadata_json or {}).get("place_source")
                                       in ("folder_name", "user_edited"))}

    def image_for_download(self, username, iid):
        with Session(self.engine) as db:
            user_id = db.scalar(select(User.id).where(User.username == username))
            image = db.scalar(select(ImageRecord).where(
                ImageRecord.id == iid,
                ImageRecord.deleted_at.is_(None),
                or_(ImageRecord.user_id == user_id, ImageRecord.user_id.is_(None)),
            ))
            if image:
                # 名称字段不再对外展示，下载时优先用识别出的地点做文件名，更可读
                label = str((image.metadata_json or {}).get("place_name") or image.name or "图片")
                return self.asset_path(image.storage_key), label
            return None

    def import_legacy(self, root):
        """幂等导入：不覆盖已有数据库行，也不复活已删除记录。"""
        import json

        counts = {"projects": 0, "tasks": 0, "skipped": 0}
        for file in sorted((root / "projects").glob("p_*.json")):
            try:
                counts["projects"] += bool(self.save_project(json.loads(file.read_text(encoding="utf-8")), importing=True))
            except (ValueError, KeyError, OSError):
                counts["skipped"] += 1
                log.warning("Skipped invalid legacy project: %s", file.name)
        for folder, kind in (("voice_tasks", "voice"), ("segment_tasks", "segment"), ("render_tasks", "render")):
            for file in sorted((root / folder).glob("*.json")):
                try:
                    counts["tasks"] += bool(self.save_task(json.loads(file.read_text(encoding="utf-8")), kind, importing=True))
                except (ValueError, KeyError, OSError):
                    counts["skipped"] += 1
                    log.warning("Skipped invalid legacy task: %s", file.name)
        return counts

    def interrupt_unfinished(self):
        """单进程 MVP：保留已完成结果，把卡住的任务标记失败供显式重试。"""
        with Session(self.engine) as db, db.begin():
            for row in db.scalars(select(TaskRecord).where(TaskRecord.status.in_(["generating", "rendering"]))):
                data = dict(row.data)
                data.update(status="failed", error="服务中断，已保留完成的结果，请重试未完成部分", message="任务已中断，可重试")
                for segment in data.get("segments", []):
                    if segment.get("status") in ("pending", "generating"):
                        segment.update(status="failed", error="服务中断，请重试")
                row.status, row.data, row.updated_at = "failed", data, utcnow()
            for row in db.scalars(select(ProjectRecord).where(ProjectRecord.deleted_at.is_(None))):
                data = dict(row.data)
                if data.get("status") in ("searching_references", "analyzing_references", "planning", "storyboarding", "generating", "composing"):
                    previous = data["status"]
                    data.update(status="failed", interrupted_stage=previous, message="服务中断，已保存进度，可继续或重试")
                    if previous == "composing":
                        data["render"] = {**data.get("render", {}), "status": "failed"}
                    row.status, row.data = "failed", data
