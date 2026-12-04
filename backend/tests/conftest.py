"""测试隔离：每个用例使用独立 sqlite 库。

Store.connect 在每次连接时动态读取 WORKBENCH_DB，因此这里只需切换环境变量并为
新库建表/写入种子，不必清空 sys.modules（清空会让残留旧模块各持一套 Store 类）。
triage 独立分类库通过 TRIAGE_DB 同样指向临时文件，避免在仓库内落盘。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

_BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))
_tests_dir = str(Path(__file__).resolve().parent)
while _tests_dir in sys.path:
    sys.path.remove(_tests_dir)

import pytest


@pytest.fixture(autouse=True)
def isolated_store():
    workbench_db = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
    triage_db = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
    workbench_path, triage_path = workbench_db.name, triage_db.name
    workbench_db.close()
    triage_db.close()
    os.environ["WORKBENCH_DB"] = workbench_path
    os.environ["TRIAGE_DB"] = triage_path
    # 为新路径建表并写入种子数据；Store 单例无需重建，连接时会读取新路径。
    from app.store import store
    store._ensure_schema(store.connect())
    yield
    for path in (workbench_path, triage_path):
        try:
            os.unlink(path)
        except OSError:
            pass
