# -*- coding: utf-8 -*-
"""临时运行脚本，在项目根目录直接运行"""
import sys
from pathlib import Path
import os

# 添加 backend 到路径
BACKEND_DIR = Path("backend")
sys.path.insert(0, str(BACKEND_DIR))

# 设置标准输出编码
if sys.platform == "win32":
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

from tests.test_copywriting import main
import asyncio

if __name__ == "__main__":
    asyncio.run(main())
