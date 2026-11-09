#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""看板服务守护：检查 serve.py 是否存活，死了就用 pythonw 无窗口拉起。

供 Windows 计划任务调用（登录触发 + 定时重复触发）。
设计要点：
- 存活判定走 /api/ping 且校验 app 标签（避免被其他程序占端口误判）
- 用 ProxyHandler({}) 禁用环境代理，保证 127.0.0.1 直连
- 自身用 pythonw 运行（无窗口、无 stdout），全程不 print
"""
import json
import os
import subprocess
import sys
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
PORT_FILE = os.path.join(BASE, "_server_port.txt")
SERVE = os.path.join(BASE, "serve.py")
APP_TAG = "workbench-v2"
DEFAULT_PORT = 8765


def _opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def alive(port):
    try:
        with _opener().open(f"http://127.0.0.1:{port}/api/ping", timeout=2) as r:
            return json.loads(r.read().decode("utf-8")).get("app") == APP_TAG
    except Exception:
        return False


def read_port():
    try:
        return int(open(PORT_FILE, encoding="utf-8").read().strip())
    except Exception:
        return DEFAULT_PORT


def start_service():
    python_dir = os.path.dirname(os.path.abspath(sys.executable))
    pythonw = os.path.join(python_dir, "pythonw.exe")
    if not os.path.exists(pythonw):
        pythonw = sys.executable  # 兜底：找不到 pythonw 就用当前解释器
    # DETACHED_PROCESS：完全脱离父进程，计划任务结束后服务继续存活
    DETACHED_PROCESS = 0x00000008
    subprocess.Popen(
        [pythonw, SERVE, "--no-browser"],
        cwd=BASE,
        creationflags=DETACHED_PROCESS,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def main():
    port = read_port()
    for p in (port,) if port == DEFAULT_PORT else (port, DEFAULT_PORT):
        if alive(p):
            return  # 服务正常，什么都不做
    start_service()


if __name__ == "__main__":
    main()
