#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""WebClash 启动入口。

面板逻辑都在 app.py 里；这里只做一次 import 再调 main()。
直接把 app.py 当脚本跑时，Python 每次启动都要重新编译这 100KB 源码（约 10ms，脚本不走 pyc 缓存）；
改成 import 方式后直接命中 /opt/webclash/__pycache__ 里的字节码，冷启动更快。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import app

if __name__ == "__main__":
    app.main()
