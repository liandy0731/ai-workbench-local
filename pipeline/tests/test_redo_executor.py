# -*- coding: utf-8 -*-
"""批阅意见点名执行器：说「用 Codex 重做」就必须真的换 Codex（2026-11-09 需求方）。

隔离临时目录，不碰真实 pending_review.json / 需求会话 / 飞书群 / 执行器 CLI。
用法：python test_redo_executor.py
"""
import io
from identity import R  # 身份文案脱敏层（真名从本地 config.json 读）
import json
import os
import shutil
import sys
import tempfile

BASE = os.path.dirname(os.path.abspath(__file__))
WORKBENCH_DIR = r"D:\WorkBuddy\个人工作台\workbench"
sys.path.insert(0, BASE)
sys.path.insert(0, WORKBENCH_DIR)

import watcher  # noqa: E402
watcher.feishu_push = lambda t: None
watcher.log = lambda t: None

import demand_agent as da  # noqa: E402
import serve  # noqa: E402

TMP = tempfile.mkdtemp(prefix="wb_redoexec_")
PENDING = os.path.join(TMP, "pending_review.json")
SESSIONS = os.path.join(TMP, "sessions")
os.makedirs(SESSIONS)
da.WORKBENCH_PENDING = PENDING
da.SESSION_DIR = SESSIONS
da.OUTPUT_DIR = os.path.join(TMP, "outputs")
serve.PENDING = PENDING

PASS = [0]


def ok(cond, label):
    assert cond, "FAIL: " + label
    PASS[0] += 1
    print("  OK  " + label)


def items():
    with io.open(PENDING, encoding="utf-8") as f:
        return json.load(f).get("items", [])


def card(rid):
    return next((x for x in items() if x.get("id") == rid), None)


def make_session(rid, executor="dsh", **extra):
    s = {"id": rid, "status": "待批阅", "title": "重做执行器测试需求",
         "source_file": "claw_待归属_测试录音.m4a", "project": "需求流水线",
         "round": 1, "questions": [], "material": "[00:12] 说话人1：这里讨论纪要口径。",
         "material_gap": "", "output_dir": None, "answer_count": 1,
         "last_answer_route": "minutes", "last_answer_round": 1,
         "draft": {"背景": "录音里提到要做一份汇报", "要做的事": "按原文整理",
                   "交付物": "一页纪要", "验收标准": R("[[owner]]点头")},
         "history": [], "self_review_round": 0, "executor": executor}
    s.update(extra)
    da._save(s)
    return s


def make_card(rid):
    with io.open(PENDING, "w", encoding="utf-8") as f:
        json.dump({"items": [{"id": rid, "kind": "approval", "status": "pending",
                              "title": "重做执行器测试需求",
                              "created_at": "2026-11-09 23:00", "review": None,
                              "review_history": [], "source_file": "测试.md",
                              "output_files": ["交付物.md"], "output_dir": None,
                              "draft": {"title": "重做执行器测试需求",
                                        "requirement": "〖交付物〗一页纪要"}}]},
                   f, ensure_ascii=False, indent=2)


def stub(available=None):
    """只拦外部动作：起进程、跑 CLI、查本机 CLI 是否存在。"""
    calls = []
    da._exec_cmd = lambda *a, **k: ["echo", "ok"]
    da.build_exec_prompt = lambda s: "prompt"
    da._start_worker = lambda r, o, m: calls.append((r, o, m))
    da.executor_available = (lambda e: True) if available is None else (lambda e: available.get(e, True))
    return calls


def run(rid, opinion, available=None, executor="dsh", via="workbench", **extra):
    make_session(rid, executor=executor, **extra)
    make_card(rid)
    calls = stub(available)
    if via == "workbench":
        serve.handle_review({"id": rid, "action": "reject", "kind": "approval",
                             "payload": {"reason": opinion}})
    else:
        da.apply_feedback(rid, opinion)
    return da._load(rid), card(rid), calls


print("\n[1] 解析器：明确指派才换人，否定与提及不算")
CASES = [
    ("请你用Codex重新做吧", "codex"),
    ("请用 Codex 重新做", "codex"),
    ("改用内置 AI 重做", "workbuddy"),
    ("让 DSH 来做一遍", "dsh"),
    ("不要用 DSH，用 Codex 重做", "codex"),
    ("请指定 Codex", "codex"),
    ("换成 workbuddy", "workbuddy"),
    ("DSH 写的那段不对，重写", None),
    ("这份报告数字对不上，请重新核对", None),
    ("别用 DSH", None),
    ("用 Codex 写的那段不对", None),
    ("", None),
]
for text, exp in CASES:
    got, _ = da.parse_redo_executor(text)
    ok(got == exp, "解析 %r → %s" % (text[:20], exp))

print("\n[2] 工作台通道：DSH 做的，写「用 Codex 重做」→ 真换 Codex")
s, c, calls = run("REQ-TEST-EX1", "请你用Codex重新做吧")
ok(s["executor"] == "codex", "会话执行器改为 codex")
ok(s["redo_executor_from"] == "dsh" and s["redo_executor_to"] == "codex", "记录换前换后")
ok("改由 Codex" in s["redo_executor_note"] and "原来是 DSH" in s["redo_executor_note"],
   "卡片说明写清换人结果")
ok(c["status"] == "redoing" and c.get("redo_executor_note") == s["redo_executor_note"],
   "重做中的卡也带上换人说明（执行中页卡可读）")
ok(len(calls) == 1 and calls[0][2] == "redo", "仍走独立 redo worker")

print("\n[3] 重做完成后的新产出卡：执行者与说明都跟着改")
s["status"] = "待批阅"
da._sync_workbench(s, "approval", ["交付物.md"])
c2 = card("REQ-TEST-EX1")
ok(c2["status"] == "pending", "新产出回到待阅队列")
ok(c2["executor"] == "codex" and c2["executor_label"] == "Codex", "新卡写的是 Codex")
ok(c2.get("redo_executor_to") == "codex" and "改由 Codex" in (c2.get("redo_executor_note") or ""),
   "新卡保留换人说明")

print("\n[4] 指定了但本机没装：保持原执行器，明说不静默")
s, c, calls = run("REQ-TEST-EX2", "请用 Codex 重做", available={"codex": False})
ok(s["executor"] == "dsh", "执行器保持 dsh")
ok("没装这个执行器" in s["redo_executor_note"] and "仍由 DSH" in s["redo_executor_note"],
   "说明写清没换的原因")
ok(len(calls) == 1, "仍正常派重做，不卡死")

print("\n[5] 没点名 / 点名的就是原执行器：行为不变")
s, c, calls = run("REQ-TEST-EX3", "第三段数字不对，重写")
ok(s["executor"] == "dsh" and s["redo_executor_note"] == "", "没点名 → 沿用 dsh、无换人说明")
s, c, calls = run("REQ-TEST-EX4", "还是用 DSH 重新做吧")
ok(s["executor"] == "dsh" and "仍由 DSH" in s["redo_executor_note"], "点名原执行器 → 明确回一句")

print("\n[6] 内置出稿兜底标记必须清掉，否则换了也白换")
s, c, calls = run("REQ-TEST-EX5", "改用 Codex 重做", workbuddy_fallback=True)
ok(s["executor"] == "codex", "执行器改为 codex")
ok(not s.get("workbuddy_fallback"), "workbuddy_fallback 已清")
s, c, calls = run("REQ-TEST-EX6", "改用内置 AI 重做")
ok(s["executor"] == "workbuddy" and len(calls) == 1, "切到内置 AI 仍能派起 worker")

print("\n[7] 飞书 / Claw 备用通道同样生效（agent 层单点）")
s, c, calls = run("REQ-TEST-EX7", "请你用Codex重新做吧", via="feishu")
ok(s["executor"] == "codex" and c["status"] == "redoing", "飞书通道也换成 Codex")

print("\n[8] 前后端静态契约")
html = io.open(os.path.join(WORKBENCH_DIR, "dashboard.html"), encoding="utf-8").read()
ok("redoExecHtml" in html and "it.redo_executor_note" in html, "待阅卡渲染换人说明")
ok("用 Codex 重做" in html and "改用内置 AI" in html, "重做弹窗提示可直接点名执行器")
srv = io.open(os.path.join(WORKBENCH_DIR, "serve.py"), encoding="utf-8").read()
ok('x.get("redo_executor_note")' in srv, "执行中页卡读得到换人说明")
src = io.open(os.path.join(BASE, "demand_agent.py"), encoding="utf-8").read()
ok("def parse_redo_executor" in src and "def executor_available" in src,
   "解析与可用性校验都在 agent 层")
ok('s.pop("workbuddy_fallback", None)' in src, "切换时清兜底标记")

shutil.rmtree(TMP, ignore_errors=True)
print("\n全部通过：%d 项\n" % PASS[0])
