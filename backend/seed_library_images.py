# -*- coding: utf-8 -*-
"""把浙江景区图库（assets/zhejiang_gallery）灌入「系统初始 RAG 图库」。

数据源：assets/zhejiang_gallery/（feat/zhejiang-scenic-gallery 分支整理的图库）
  - manifest.jsonl       55 张图片的主清单（景点/城市/标签/描述/来源/版权/SHA-256）
  - rag_documents.jsonl   每图一条已拼好的中文语义文本（embedding 直接用）
  - images/               55 张图片本体，按 城市_景点 分目录

行为：
  - 图片按 SHA256 内容寻址落盘到 assets/library/images/；
  - 以 source=system、user_id=NULL 入库，全平台共享（所有用户 RAG 召回可见）；
  - 元数据已人工整理（tags/caption/scene_tags），不额外跑 VLM，直接 embed rag_documents 的文本建向量；
  - 清单里的 attraction 同时写入 metadata.place_name（place_source=manifest）：前端图片卡片
    用它当标题、检索用它做地点加权，缺了它标题会退化成「地点未识别」；
  - 幂等：重复运行刷新已有记录，不重复造图。

用法（backend 目录下）：
  python seed_library_images.py              # 导入并计算向量
  python seed_library_images.py --no-embed   # 只刷新元数据/标签，不重算向量（补字段用）
  python seed_library_images.py --dry-run    # 只校验不写库
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.core.config import REPO                     # noqa: E402
from app.db.repository import Library                # noqa: E402
from app.pipeline import embedding, image_index      # noqa: E402

GALLERY_ROOT = REPO / "assets" / "zhejiang_gallery"
MANIFEST_PATH = GALLERY_ROOT / "manifest.jsonl"
RAG_DOCS_PATH = GALLERY_ROOT / "rag_documents.jsonl"


def _dedupe(items):
    seen, result = set(), []
    for item in items:
        item = str(item).strip()
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result


def load_jsonl(path):
    items = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                items.append(json.loads(line))
    return items


def metadata_for(item):
    """manifest 单条 → (attraction, place_name, city, caption, tags, metadata)。

    单独抽出来便于测试：place_name 是前端图片卡片的标题来源，缺了它会退化成
    「地点未识别」，而标签里却明明摆着省/市/景点。
    """
    attraction = str(item.get("attraction") or item.get("attraction_id") or "未命名").strip()
    # 清单的景点名是人工整理的权威地点，直接写进 place_name（VLM 判断只作参考）。
    place_name = attraction if attraction and attraction != "未命名" else ""
    city = str(item.get("city") or "").strip()
    caption = str(item.get("caption") or "").strip()
    tags = _dedupe(list(item.get("tags") or [])
                   + list(item.get("scene_tags") or [])
                   + ([item["subspot"]] if item.get("subspot") else []))

    metadata = {
        "city": city,
        "province": str(item.get("province") or ""),
        "attraction_id": str(item.get("attraction_id") or ""),
        "subspot": str(item.get("subspot") or ""),
        "source_tier": str(item.get("source_tier") or ""),
        "source_site": str(item.get("source_site") or ""),
        "source_page": str(item.get("source_page") or ""),
        "image_url": str(item.get("image_url") or ""),
        "attribution": str(item.get("attribution") or ""),
        "rights_status": str(item.get("rights_status") or ""),
        "sha256": str(item.get("sha256") or ""),
        "width": item.get("width"),
        "height": item.get("height"),
        "tag_basis": str(item.get("tag_basis") or ""),
        "analysis_status": "completed",  # 元数据已人工整理，无需 VLM
    }
    if place_name:
        metadata["place_name"] = place_name
        metadata["place_source"] = "manifest"  # 人工整理的标准答案
    return attraction, place_name, city, caption, tags, metadata


def main(dry_run=False, embed=True):
    if not MANIFEST_PATH.is_file():
        print(f"缺少清单: {MANIFEST_PATH}")
        return 1
    manifest = load_jsonl(MANIFEST_PATH)
    rag_docs = {d.get("id"): d for d in load_jsonl(RAG_DOCS_PATH)} if RAG_DOCS_PATH.is_file() else {}

    storage = None if dry_run else Library()

    total = skipped = embedded = 0
    cities = set()
    for item in manifest:
        iid = item.get("id")
        rel = str(item.get("file") or "").replace("\\", "/")
        local = GALLERY_ROOT / rel
        if not local.is_file():
            print(f"  ⚠️ 缺失文件: {rel}")
            skipped += 1
            continue

        attraction, place_name, city, caption, tags, metadata = metadata_for(item)
        cities.add(city)

        data = local.read_bytes()
        if dry_run:
            ext, _w, _h = image_index._validated_bytes(data)
            sha = hashlib.sha256(data).hexdigest()
            stored = {"storage_key": f"library/images/{sha[:24]}{ext}", "sha256": sha}
        else:
            stored = image_index.store_image(data)

        # 向量：优先用团队准备好的 rag_documents 语义文本；缺失则回退自拼标签文本
        doc = rag_docs.get(iid, {})
        index_text = doc.get("text") or image_index.index_text({
            "name": attraction, "description": caption, "tags": tags,
            "metadata": {"place_name": place_name, "city": city},
        })
        vector = None
        visual = None
        if not dry_run and embed:
            try:
                vector = embedding.embed_texts([index_text])[0]
                embedded += 1
            except Exception as exc:
                print(f"  ⚠️ 文本向量失败（降级关键词）: {type(exc).__name__}")
            try:
                visual = embedding.embed_image(str(local))
            except Exception as exc:
                print(f"  ⚠️ 画面向量失败: {type(exc).__name__}")

        if not dry_run:
            # vector=None 时 add_system_image 保留旧向量，所以 --no-embed 只刷新元数据，不动索引
            record = storage.add_system_image(
                source="system", name=attraction, storage_key=stored["storage_key"],
                metadata=metadata, tags=tags, description=caption, vector=vector,
            )
            if visual:
                storage.set_image_visual_vector(None, record["id"], visual)
        total += 1

    mode = "DRY-RUN（未写库）" if dry_run else "已写入数据库"
    vector_text = f"{embedded} 张有向量索引" if embed else "跳过向量计算（--no-embed）"
    print(f"\n完成（{mode}）: {total} 张图入库，覆盖 {len(cities)} 个地市，"
          f"跳过 {skipped} 张缺失文件，{vector_text}")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只校验不写库")
    ap.add_argument("--no-embed", action="store_true",
                    help="只刷新元数据/标签，不重算向量（已入库图补 place_name 等字段用）")
    args = ap.parse_args()
    raise SystemExit(main(dry_run=args.dry_run, embed=not args.no_embed))
