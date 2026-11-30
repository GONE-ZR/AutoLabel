# -*- coding: utf-8 -*-
"""pytest 公共夹具（P1-5）。

关键点：AUTOLABEL_DATA 必须在 utils 被导入前就位——utils 在模块导入期解析数据根目录。
conftest 先于测试模块导入，这里显式指向临时目录，绝不能 setdefault（用户环境里
若已有 AUTOLABEL_DATA 会把测试打到真实数据上）。
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

_TMP_DATA = tempfile.mkdtemp(prefix="autolabel-test-data-")
os.environ["AUTOLABEL_DATA"] = _TMP_DATA
os.environ["AUTOLABEL_NO_BROWSER"] = "1"
os.environ.pop("AUTOLABEL_TRUST_LOOPBACK", None)   # 回环免密：测试走真实 before_request 路径
