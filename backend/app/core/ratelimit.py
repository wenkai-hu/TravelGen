# -*- coding: utf-8 -*-
"""进程内滑动窗口限流（无第三方依赖）。

服务是单进程假设（uvicorn workers=1），所以内存限流即可覆盖全部请求；
重启后计数清零，可接受。若将来做多进程，再换 Redis 之类的外部存储。
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque


class RateLimiter:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._events: dict[str, deque] = defaultdict(deque)

    def allow(self, key: str, limit: int, window_seconds: int) -> bool:
        """返回是否放行本次请求。窗口内累计超过 limit 次则拒绝。"""
        now = time.monotonic()
        with self._lock:
            q = self._events[key]
            cutoff = now - window_seconds
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            return True

    def reset(self, key: str) -> None:
        """清除某 key 的计数（例如登录成功后清掉该用户名上的失败尝试）。"""
        with self._lock:
            self._events.pop(key, None)
