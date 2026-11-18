# -*- coding: utf-8 -*-
"""启动入口。

用法：
    cd backend && python main.py
等价于：
    uvicorn app.main:app --host 0.0.0.0 --port 8000
"""
import os

import uvicorn

if __name__ == "__main__":
    # 内存会话/任务缓存是单进程假设，workers 必须为 1（uvicorn 默认即 1）
    uvicorn.run("app.main:app", host="0.0.0.0", port=8000,
                reload=os.environ.get("TRAVELGEN_RELOAD") == "1")
