#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「跟干活的 agent 当面聊」回归测试（2026-11-25 需求方提）。

脚本式断言：顶层直接执行，打印「全部通过：N 项」。
全程临时目录 + 打桩，不碰真实 pending_review.json、不开真终端、不改需求状态机。
"""
import io
from identity import R  # 身份文案脱敏层（真名从本地 config.json 读）
import json
import os
import shutil
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import serve  # noqa: E402

N = 0


def ok(cond, msg):
    global N
    if not cond:
        raise AssertionError(msg)
    N += 1
    print("  ✓ " + msg)


print("[1] 前后端接口契约（静态）")
src = io.open(os.path.join(BASE, "serve.py"), encoding="utf-8").read()
html = io.open(os.path.join(BASE, "dashboard.html"), encoding="utf-8").read()
for name in ("AGENT_CHAT_CMDS", "def agent_chat_info", "def agent_chat_open",
             "def agent_chat_submit", "def _chat_files", "def _chat_card"):
    ok(name in src, "后端有 " + name)
for route in ('p == "/api/agent_chat"', 'p in ("/api/agent_chat/open", "/api/agent_chat/submit")'):
    ok(route in src, "路由已挂 " + route)
for token in ('data-act="chat"', 'id="agentChatOverlay"', "function openAgentChat",
              'fetch("/api/agent_chat/open"', 'fetch("/api/agent_chat/submit"',
              "chat_finished_at", ".chat-modal{", "word-break:break-word", "min-width:0",
              "_聊前背景_自动生成.md", "背景已落盘", "复制目录路径"):
    ok(token in html, "页面有 " + token)
ok('data-act="redo"' in html and 'data-act="approve"' in html, "原批阅按钮都保留")
ok(set(serve.AGENT_CHAT_CMDS) == {"codex", "claude"}, "只开放 codex / claude 两种 agent")

print("[2] 临时目录 + 打桩（不碰生产数据）")
tmp = tempfile.mkdtemp(prefix="agentchat-test-")
outdir = os.path.join(tmp, "产出")
os.makedirs(os.path.join(outdir, "子目录"))
os.makedirs(os.path.join(outdir, ".git"))
os.makedirs(os.path.join(outdir, "node_modules"))
for rel, txt in (("a.md", "正文A"), ("子目录/b.md", "正文B"),
                 (".git/config", "x"), ("node_modules/y.js", "x"),
                 ("~$临时.docx", "x")):
    io.open(os.path.join(outdir, rel.replace("/", os.sep)), "w", encoding="utf-8").write(txt)
pend_path = os.path.join(tmp, "pending.json")
card = {"id": "REQ-TEST-AGENTCHAT", "kind": "approval", "status": "pending",
        "title": "测试卡", "output_dir": outdir, "output_files": ["a.md"],
        "created_at": "2026-11-25 10:00:00"}
io.open(pend_path, "w", encoding="utf-8").write(
    json.dumps({"items": [card]}, ensure_ascii=False))
_real_pending = serve.PENDING
serve.PENDING = pend_path
try:
    files = serve._chat_files(outdir)
    names = {f["name"] for f in files}
    ok("a.md" in names and "子目录/b.md" in names, "_chat_files 递归收正文")
    ok(not any(n.startswith(".git") or n.startswith("node_modules") or n.startswith("~$")
               for n in names), "_chat_files 跳过隐藏与垃圾目录")

    info = serve.agent_chat_info("REQ-TEST-AGENTCHAT")
    ok(info["ok"] and info["dir_exists"], "info 正常返回且目录存在")
    ok({a["key"] for a in info["agents"]} == {"codex", "claude"}, "info 给出两种 agent")
    ok(info["title"] == "测试卡" and len(info["files"]) == 2, "info 标题与文件清单正确")
    try:
        serve.agent_chat_info("REQ-BAD")
        ok(False, "非法编号应报错")
    except ValueError:
        ok(True, "非法编号被拦下")

    print("[3] 直接收产出：用 output_files 当粗基线")
    io.open(os.path.join(outdir, "new.md"), "w", encoding="utf-8").write("新稿")
    r = serve.agent_chat_submit("REQ-TEST-AGENTCHAT", "补了一版", "codex")
    ok(r["ok"] and "new.md" in r["added"], "新增文件被识别")
    ok(r["changed"] == [], "没开过终端时不瞎猜改动")
    c = json.load(io.open(pend_path, encoding="utf-8"))["items"][0]
    ok(c["status"] == "pending", "收产出不改状态机、卡仍待阅")
    ok(c["chat_finished_at"] and c["chat_handoff"]["note"] == "补了一版", "卡上留下新产出标记与说明")
    ok(set(c["chat_files_before"]) == names | {"new.md"}, "写入全量快照供下一轮比对")

    print("[4] 开终端 + 按快照精确比对（打桩 Popen）")
    calls = []
    _real_popen = serve.subprocess.Popen
    _real_which = serve.shutil.which
    serve.subprocess.Popen = lambda args, **kw: calls.append((args, kw)) or type("P", (), {"pid": 1})()
    serve.shutil.which = lambda _: r"C:\fake\wt.exe"
    try:
        o = serve.agent_chat_open("REQ-TEST-AGENTCHAT", "claude")
        ok(o["ok"] and o["how"] == "Windows Terminal" and o["agent"] == "claude", "open 走 Windows Terminal")
        ok(len(calls) == 1 and calls[0][0][0].endswith("wt.exe"), "只起一次终端进程")
        ok(calls[0][0][1] == "-d" and calls[0][0][2] == outdir, "终端工作目录 = 产出目录")
        ok("claude.ps1" in calls[0][1]["cwd"] or calls[0][0][-1].find("claude.ps1") >= 0,
           "终端加载 Claude Code CLI")
        argv = calls[0][0]
        ok("powershell.exe" in argv and "Bypass" in argv
           and argv[argv.index("Bypass") - 1] == "-ExecutionPolicy",
           "进程级 ExecutionPolicy Bypass（本地 ps1 未被拦）")
        ok("-NoExit" in argv, "CLI 退出后终端窗口保留")
        c2 = json.load(io.open(pend_path, encoding="utf-8"))["items"][0]
        ok(c2["chat_log"][-1]["action"] == "open" and c2["chat_files_before"], "开聊前存了全量快照")

        io.open(os.path.join(outdir, "after.md"), "w", encoding="utf-8").write("聊完的新稿")
        future = time.time() + 30
        os.utime(os.path.join(outdir, "a.md"), (future, future))
        r2 = serve.agent_chat_submit("REQ-TEST-AGENTCHAT", "当面改好了", "claude")
        ok(r2["added"] == ["after.md"], "只认本轮新增")
        ok(r2["changed"] == ["a.md"], "只认本轮真改过的老文件")
        c3 = json.load(io.open(pend_path, encoding="utf-8"))["items"][0]
        ok(c3["status"] == "pending" and c3["chat_handoff"]["agent"] == "claude",
           "两轮对话后卡仍在待阅、留痕完整")
    finally:
        serve.subprocess.Popen = _real_popen
        serve.shutil.which = _real_which

    print("[5] 空提交拦截")
    try:
        serve.agent_chat_submit("REQ-TEST-AGENTCHAT", "", "codex")
        ok(False, "无新文件无说明应报错")
    except ValueError:
        ok(True, "空提交被拦下，不产生空白新产出")
finally:
    serve.PENDING = _real_pending
    shutil.rmtree(tmp, ignore_errors=True)

print("[6] 聊前背景落盘")
ok("def _write_chat_brief" in src, "后端有 _write_chat_brief")
ok("_聊前背景_自动生成.md" in src, "落盘文件名固定")
ok('_write_chat_brief(rid, card, outdir)' in src, "开终端前调用落盘")
ok("brief_chars" in src, "落盘结果写进 chat_log")

real_rid = "REQ-20261124-231029"
real_sess = os.path.join(R(r'D:/WorkBuddy/[[owner]]专享/[[leader]]需求/需求会话'), real_rid + ".json")
brief_tmp = tempfile.mkdtemp(prefix="agentchat-brief-")
try:
    if os.path.exists(real_sess):
        s = json.load(io.open(real_sess, encoding="utf-8"))
        brief = serve._write_chat_brief(real_rid, {}, brief_tmp)
        ok(brief["ok"] and brief["file"] == "_聊前背景_自动生成.md", "真实档案落盘成功")
        body = io.open(brief["path"], encoding="utf-8").read()
        ok("## 一、任务口径" in body, "含重做同一份任务口径")
        ok(R("## 二、[[owner]]追问的回答") in body, "含追问回答")
        ok(R("## 三、[[owner]]的批阅意见") in body and "设立收费价格" in body, "含真实批阅意见")
        ok("## 七、你现在该做什么" in body, "含给执行AI的行动指引")
        ok("_原始素材.md" in body, "指回逐条原文全文")
        ok(brief["errors"] == [], "真实档案落盘无异常")
        ok(s.get("draft", {}).get("背景", "")[:20] in body, "需求稿背景写进去了")
    else:
        ok(False, "真实档案存在（前置条件）")

    # 档案缺失时也要落盘出提示文件，不返回 ok=False 导致开终端失败
    bad = serve._write_chat_brief("REQ-NOT-EXIST", {}, brief_tmp)
    ok(bad["ok"] and bad["errors"], "档案缺失仍生成提示文件，错误记在内容里")
    ok("异常" in io.open(bad["path"], encoding="utf-8").read(), "提示文件写明背景不全")
finally:
    shutil.rmtree(brief_tmp, ignore_errors=True)

print("\n全部通过：%d 项" % N)
