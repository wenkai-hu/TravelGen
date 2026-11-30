# -*- coding: utf-8 -*-
"""Agent 会话历史：空壳会话不罗列（unittest + 内存 SQLite，不依赖 MySQL）。

背景：点「+ 新会话」只会清空现场，但旧版本前端清空后立刻分配了 sessionId，
紧接着那次防抖自动保存把「空快照」PUT 了上去，于是侧边栏每点一次「+」
就多一条「新会话 刚刚」。修复分两层：
  1) 前端 sessionHasContent() —— 空会话根本不写后端；
  2) 后端 session_has_content() —— 已存在的空壳记录不再出现在列表里。
"""
import os
import sys
import unittest

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import Session as OrmSession  # noqa: E402

from app.db.base import Base  # noqa: E402
from app.db.models import AgentSessionRecord, User, utcnow  # noqa: E402
from app.db.repository import Library, session_has_content  # noqa: E402


def user_message(text):
    return {"id": "m1", "role": "user", "content": text}


class SessionHasContentTest(unittest.TestCase):
    """判据：有用户消息 / 有答复 / 已进入项目模式才算有内容。"""

    def test_blank_sessions_are_empty(self):
        self.assertFalse(session_has_content({}))
        self.assertFalse(session_has_content(None))
        self.assertFalse(session_has_content({"messages": []}))
        # 只有空白 / 只有草稿 / 只有空 assistant 占位，都还是空壳
        self.assertFalse(session_has_content(
            {"messages": [{"role": "user", "content": "   "}]}))
        self.assertFalse(session_has_content(
            {"messages": [], "draft": {"theme": "西湖"}}))
        self.assertFalse(session_has_content({"messages": [
            {"role": "assistant", "blocks": [{"kind": "thinking", "text": "…"}],
             "answer": ""}]}))
        # 突发脏数据（非 dict）不能把列表打挂
        self.assertFalse(session_has_content({"messages": ["bad", None]}))

    def test_message_means_content(self):
        self.assertTrue(session_has_content({"messages": [user_message("西湖宣传片")]}))
        self.assertTrue(session_has_content(
            {"messages": [{"role": "assistant", "answer": "好的，先整理参数"}]}))

    def test_project_mode_means_content(self):
        self.assertTrue(session_has_content({"messages": []}, project_id="p_1"))


class ListSessionsTest(unittest.TestCase):
    """列表只返回真有内容的会话；空壳留库但不再罗列。"""

    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        with OrmSession(self.engine) as db, db.begin():
            db.add(User(id=1, username="u", password_hash="x"))
        # 这些用例不碰素材文件，asset_root 只用于路径解析，给仓库目录即可
        self.library = Library(engine=self.engine, asset_root=BACKEND)

    def tearDown(self):
        self.engine.dispose()

    def test_blank_sessions_are_hidden(self):
        self.library.upsert_session(
            "u", "s_chat", title="西湖的秋", data={"messages": [user_message("西湖的秋")]})
        self.library.upsert_session(
            "u", "s_blank", title="新会话", data={"messages": [], "draft": {}})
        self.library.upsert_session(
            "u", "s_project", title="西湖的雪", project_id="p_1",
            data={"messages": [], "step": 2})

        ids = [item["id"] for item in self.library.list_sessions("u")]
        self.assertEqual(sorted(ids), ["s_chat", "s_project"],
                         "空壳会话不该出现在会话历史里")

    def test_legacy_blank_rows_are_hidden(self):
        # 旧版本前端写下的空壳（data 为空 / 没有 messages 字段）也要挡住
        with OrmSession(self.engine) as db, db.begin():
            db.add(AgentSessionRecord(
                id="s_legacy_empty", user_id=1, title="新会话", status="active",
                data={}, created_at=utcnow(), updated_at=utcnow()))
            db.add(AgentSessionRecord(
                id="s_legacy_none", user_id=1, title="新会话", status="active",
                data={"messages": []}, created_at=utcnow(), updated_at=utcnow()))
        self.assertEqual(self.library.list_sessions("u"), [])

    def test_hidden_blank_row_still_writable(self):
        # 空壳只是不罗列，不该让「接着聊」这类写入 404：用户真发消息后照常进历史
        self.library.upsert_session("u", "s_blank", title="新会话", data={"messages": []})
        self.assertEqual(self.library.list_sessions("u"), [])
        self.library.upsert_session(
            "u", "s_blank", title="西湖的秋", data={"messages": [user_message("西湖的秋")]})
        ids = [item["id"] for item in self.library.list_sessions("u")]
        self.assertEqual(ids, ["s_blank"])

    def test_soft_deleted_sessions_stay_hidden(self):
        self.library.upsert_session(
            "u", "s_gone", title="删掉的", data={"messages": [user_message("删掉的")]})
        self.assertTrue(self.library.delete_session("u", "s_gone"))
        self.assertEqual(self.library.list_sessions("u"), [])


if __name__ == "__main__":
    unittest.main()
