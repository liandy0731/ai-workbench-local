# -*- coding: utf-8 -*-
"""批阅「重做」后旧卡退出待阅队列 + 重做完成推新卡（2026-11-09 需求方）。

隔离临时目录，不碰真实 pending_review.json / 需求会话 / 飞书群 / 执行器。
用法：python test_redo_queue.py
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

TMP = tempfile.mkdtemp(prefix="wb_redo_")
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


def save(its):
    with io.open(PENDING, "w", encoding="utf-8") as f:
        json.dump({"items": its}, f, ensure_ascii=False, indent=2)


def card(rid):
    return next((x for x in items() if x.get("id") == rid), None)


def make_session(rid, status="待批阅"):
    s = {"id": rid, "status": status, "title": "重做队列测试需求",
         "source_file": "claw_待归属_测试录音.m4a", "project": "需求流水线",
         "round": 1, "questions": [], "material": "[00:12] 说话人1：这里讨论纪要口径。",
         "material_gap": "", "output_dir": None, "answer_count": 1,
         "last_answer_route": "minutes", "last_answer_round": 1,
         "draft": {"背景": "录音里提到要做一份汇报", "要做的事": "按原文整理",
                   "交付物": "一页纪要", "验收标准": R("[[owner]]点头")},
         "history": [], "self_review_round": 0, "executor": "workbuddy"}
    da._save(s)
    return s


def make_card(rid, kind="approval", status="pending"):
    save([{"id": rid, "kind": kind, "status": status, "title": "重做队列测试需求",
           "created_at": "2026-11-09 10:00", "generated_at": "2026-11-09 10:00",
           "review": None, "review_history": [], "source_file": "测试.md",
           "output_files": ["交付物.md"], "output_dir": None,
           "draft": {"title": "重做队列测试需求", "requirement": "〖交付物〗一页纪要"}}])


def stub_worker():
    """只拦真正的外部动作：起进程、跑 CLI、调模型。"""
    calls = []
    da._exec_cmd = lambda *a, **k: ["echo", "ok"]
    da.build_exec_prompt = lambda s: "prompt"
    da._start_worker = lambda r, o, m: calls.append((r, o, m))
    return calls


print("\n[1] 工作台点「重做」→ 旧卡立刻退出待阅队列")
rid = "REQ-TEST-REDO1"
make_session(rid)
make_card(rid)
calls = stub_worker()
res = serve.handle_review({"id": rid, "action": "reject", "kind": "approval",
                           "payload": {"reason": "这不是一份会议纪要"}})
c = card(rid)
ok(res.get("ok") and res.get("status") == "redoing", "接口返回 redoing")
ok(c["status"] == "redoing", "卡片状态改为 redoing")
ok(c["review"]["action"] == "reject"
   and c["review"]["reason"] == "这不是一份会议纪要", "用户意见写进评审记录")
ok(bool(c.get("redo_started_at")), "记录重做开始时间")
ok(not [x for x in items() if x["status"] == "pending"], "前端待阅队列取不到这张卡")
s = da._load(rid)
ok(s["status"] == "executing" and s["redo_opinion"] == "这不是一份会议纪要",
   "会话进入执行态且留下重做意见")
ok(len(calls) == 1 and calls[0][2] == "redo", "重做走独立 worker，不再是 daemon 线程")

print("\n[2] 重做完成 → 推回一张可辨认的「新产出」卡")
s["status"] = "待批阅"
da._sync_workbench(s, "approval", ["交付物.md"])
c = card(rid)
ok(c["status"] == "pending", "新产出重新进入待阅队列")
ok(c["review"] is None, "旧的重做意见不再挂在新卡上")
ok(len(c.get("review_history") or []) >= 1, "旧评审结论留档，不丢")
ok(bool(c.get("redo_finished_at")), "打上重做完成标记")
ok(c.get("redo_note") == "这不是一份会议纪要", "带上当初的批阅意见")

print("\n[3] 飞书备用通道 / 不传 kind 的旧页面同样销卡")
rid2 = "REQ-TEST-REDO2"
make_session(rid2)
make_card(rid2)
stub_worker()
da.apply_feedback(rid2, "请给我一份能看的纪要")
ok(card(rid2)["status"] == "redoing", "飞书通道点重做，卡也退出队列")
ok(card(rid2)["review"]["note"] == "请给我一份能看的纪要", "意见留在卡片评审记录里")
rid3 = "REQ-TEST-REDO3"
make_session(rid3)
make_card(rid3)
stub_worker()
serve.handle_review({"id": rid3, "action": "reject", "payload": {"reason": "重写"}})
ok(card(rid3)["status"] == "redoing", "不传顶层 kind 时按台账识别为 approval")

print("\n[4] 回归：批阅通过 / 需求稿驳回 不受影响")
rid4 = "REQ-TEST-REDO4"
make_session(rid4)
make_card(rid4)
stub_worker()
serve.handle_review({"id": rid4, "action": "approve", "kind": "approval", "payload": {}})
ok(card(rid4)["status"] == "approved", "批阅通过仍标 approved")
rid5 = "REQ-TEST-REDO5"
make_session(rid5, "ready")
make_card(rid5, "req_review")
da.apply_review = lambda *a, **k: None
serve.handle_review({"id": rid5, "action": "reject", "kind": "req_review",
                     "payload": {"reason": "交付物写得太虚"}})
ok(card(rid5)["status"] == "rejected", "需求稿驳回仍标 rejected")

print("\n[5] 前端与 worker 静态检查")
html = io.open(os.path.join(WORKBENCH_DIR, "dashboard.html"), encoding="utf-8").read()
ok('filter(x=>x.status==="pending")' in html, "前端只渲染 pending 卡")
ok("redoBadge" in html and "重做后的新产出" in html, "新产出卡带可辨认标记")
ok("kind:payload&&payload.kind" in html, "重做请求把 kind 提到顶层")
worker = io.open(os.path.join(BASE, "exec_worker.py"), encoding="utf-8").read()
ok('mode == "redo"' in worker and "_redo_sync" in worker, "worker 支持 redo 模式")
review_html = io.open(os.path.join(WORKBENCH_DIR, "review.html"), encoding="utf-8").read()
ok("i.status === current" in review_html, "旧评审页按状态分栏，redoing 不会混进待审")
src = io.open(os.path.join(BASE, "demand_agent.py"), encoding="utf-8").read()
ok('"redo_opinion"' in src and '_start_worker(s["id"], out_dir, "redo")' in src,
   "agent 层留下意见并拉独立进程")

shutil.rmtree(TMP, ignore_errors=True)
print("\n全部通过：%d 项\n" % PASS[0])
