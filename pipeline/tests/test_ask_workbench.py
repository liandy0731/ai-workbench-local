# -*- coding: utf-8 -*-
"""追问上工作台的回归单测（2026-11-07）。

隔离目录跑，不碰真实的 pending_review.json / 需求会话 / 飞书群。
用法：python test_ask_workbench.py
"""
import json
from identity import R  # 身份文案脱敏层（真名从本地 config.json 读）
import os
import sys
import tempfile

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
WORKBENCH_DIR = r"D:\WorkBuddy\个人工作台\workbench"
sys.path.insert(0, WORKBENCH_DIR)

import watcher  # noqa: E402

pushed = []
watcher.feishu_push = lambda t: pushed.append(t)
watcher.log = lambda t: None

import demand_agent as da  # noqa: E402
import serve  # noqa: E402

TMP = tempfile.mkdtemp(prefix="ask_wb_")
PENDING = os.path.join(TMP, "pending_review.json")
da.WORKBENCH_PENDING = PENDING
serve.PENDING = PENDING
started = []
REAL_RUN_ROUND = da._run_round
da._start_analysis_worker = lambda rid: started.append(rid) or True
rounds = []
da._run_round = lambda s: rounds.append(s["id"]) or s

PASS = [0]


def ok(cond, label):
    assert cond, "FAIL: " + label
    PASS[0] += 1
    print("  OK  " + label)


def items():
    with open(PENDING, encoding="utf-8") as f:
        return json.load(f).get("items", [])


def session(status="asking", title="测试需求"):
    return {"id": "REQ-20261107-TEST01", "status": status, "title": title,
            "source_file": "claw_待归属_测试录音.m4a", "project": "需求流水线",
            "round": 2, "questions": ["交付物到底要几页？", "截止时间按哪版？", "要不要附原始数据？"],
            "material_gap": "原文提到 2 个附件，本次只收到文件名",
            "draft": {"背景": "录音里提到要做一份汇报", "要做的事": "整理成文",
                      "交付物": "一页纪要", "验收标准": R("[[owner]]点头")},
            "history": [], "output_dir": None}


print("=== 1. 追问生成工作台卡片 ===")
s = session()
da._sync_workbench(s, "req_ask")
it = items()[0]
ok(it["kind"] == "req_ask" and it["status"] == "pending", "生成 req_ask 待办卡")
ok(it["questions"] == s["questions"] and len(it["questions"]) == 3, "问题逐条全文带上卡片")
ok(it["round"] == 2 and "附件" in it["material_gap"], "轮次与素材缺口同步")
ok(it["req_status"] == "asking" and it["title"] == "测试需求", "会话状态与标题同步")
ok(it["source_file"].endswith(".m4a"), "来源文件名保留，便于对照原件")

print("=== 2. 产出批阅回到工作台第④页「待阅队列」（17:14 四页卡后反转旧规则） ===")
_before = open(PENDING, encoding="utf-8").read()
sa = session(status="待批阅")
sa["id"] = "REQ-20261107-TEST02"
da._sync_workbench(sa, "approval", ["产出.md"])
ap = next(x for x in items() if x["id"] == sa["id"])
ok(ap["kind"] == "approval" and ap["status"] == "pending", "approval 会写进工作台待阅卡")
ok(ap["output_files"] == ["产出.md"], "产出文件名同步到卡片")
ok(any(x["kind"] == "approval" for x in serve.load_pending()["items"]),
   "serve 数据层不再屏蔽 approval")
with open(PENDING, "w", encoding="utf-8") as f:
    f.write(_before)
ok(len(items()) == 1, "测完还原，不影响后续断言")

print("=== 3. 工作台回答 → 销卡并留答案 ===")
da._mark_ask_answered(s["id"], "1. 一页；2. 按 11 月版；3. 不用", "workbench")
it = items()[0]
ok(it["status"] == "answered", "卡片不再出现在待办列表")
ok(it["answer_source"] == "workbench" and "一页" in it["answer"], "答案与来源留档")
ok(it["review"]["action"] == "answer", "评审记录写成 answer")

print("=== 4. 分析出稿 → 同一条换成需求确认卡，旧答案不丢 ===")
s2 = session(status="ready")
da._sync_workbench(s2, "req_review")
it = items()[0]
ok(it["kind"] == "req_review" and it["status"] == "pending", "卡片换成需求确认、重新可操作")
ok(len(it.get("review_history", [])) == 1 and it["review"] is None, "旧答案挪进留档，不残留新卡")
ok("〖交付物〗" in it["draft"]["requirement"], "四要素正文完整")

print("=== 5. 连续两轮追问，两轮答案都留档 ===")
with open(PENDING, "w", encoding="utf-8") as f:
    json.dump({"items": []}, f)
da._sync_workbench(session(status="asking"), "req_ask")
da._mark_ask_answered(s["id"], "第一轮答案", "feishu")
da._sync_workbench(session(status="asking"), "req_ask")
da._mark_ask_answered(s["id"], "第二轮答案", "workbench")
da._sync_workbench(session(status="asking"), "req_ask")
it = items()[0]
ok(it["kind"] == "req_ask" and it["status"] == "pending", "新一轮追问重新可见")
ok(len(it.get("review_history", [])) == 2, "两次历史答案都留着")

print("=== 6. apply_answer 状态守卫 ===")
cur = session(status="executing")
da._load = lambda rid: cur
da._save = lambda x: None
before = len(cur["history"])
pushed.clear()
da.apply_answer(cur["id"], "误发的消息", source="workbench")
ok(len(cur["history"]) == before and cur["status"] == "executing", "非追问状态不接受回答、不毁流程")
ok(any("不在回答环节" in t for t in pushed), "给出明确回执")

print("=== 7. 工作台提交走异步，不阻塞页面 ===")
cur = session(status="asking")
da._load = lambda rid: cur
started.clear(); rounds.clear(); pushed.clear()
da.apply_answer(cur["id"], "1. 一页就够", source="workbench", background=True)
ok(cur["status"] == "analyzing" and "一页就够" in cur["history"][0][1], "答案写进原始记录")
ok(started == [cur["id"]] and not rounds, "拉独立 worker，页面不等模型")
ok(items()[0]["status"] == "answered", "追问卡当场销掉，防止重复提交")
ok(any("智能工作台" in t for t in pushed), "飞书群只同步一条状态")

print("=== 8. /api/answer 接口校验 ===")
da._load = lambda rid: cur
serve._pipeline = lambda: da
r = serve.handle_answer({"id": cur["id"], "answer": "再补一句"})
ok(r.get("ok") and r.get("status") == "analyzing", "正常提交立即返回")
for bad, label in [({"id": "abc", "answer": "x"}, "编号不对被拒"),
                   ({"id": cur["id"], "answer": "  "}, "空回答被拒")]:
    try:
        serve.handle_answer(bad)
        ok(False, label)
    except ValueError:
        ok(True, label)
cur2 = session(status="待批阅")
da._load = lambda rid: cur2
try:
    serve.handle_answer({"id": cur2["id"], "answer": "x"})
    ok(False, "状态不对被拒")
except ValueError as e:
    ok("已不在追问环节" in str(e), "状态不对被拒且提示刷新")

print("=== 9. 工作台数据层不吞追问卡 ===")
ok(any(x.get("kind") == "req_ask" for x in serve.load_pending()["items"]), "/api/pending 能返回追问卡")

print("=== 10. 真实 _run_round 追问分支会自动推卡 ===")
real_llm = da._llm
da._llm = lambda *a, **k: json.dumps({
    "title": "联调需求", "complete": False,
    "draft": {"背景": "一段录音", "要做的事": "待定", "交付物": "待定", "验收标准": "待定"},
    "questions": ["要几页？", "给谁看？", "什么时候要？"],
}, ensure_ascii=False)
s3 = session(status="analyzing")
s3["material"] = "普通录音转写文本，没有附件占位符"
s3["material_gap"] = ""
s3["attachments"] = []
s3["round"] = 0
pushed.clear(); rounds.clear()
try:
    REAL_RUN_ROUND(s3)
finally:
    da._llm = real_llm
ok(s3["status"] == "asking" and len(s3["questions"]) == 3, "分析模型判定信息不足 → asking")
ok(items()[-1]["kind"] == "req_ask", "真实分析轮次结束时自动写追问卡")
ok(any("已同步工作台" in t for t in pushed), "飞书群仍收到问题全文并引导工作台")

print("\n全部通过：%d 项" % PASS[0])
