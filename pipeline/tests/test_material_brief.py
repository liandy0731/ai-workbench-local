# -*- coding: utf-8 -*-
"""素材速览 + 「处理类型由需求方判定」分流的回归单测（2026-11-07）。

隔离目录跑，不碰真实 pending_review.json / 需求会话 / 飞书群。
用法：python test_material_brief.py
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

import material_brief as mb  # noqa: E402
import demand_agent as da  # noqa: E402
import serve  # noqa: E402

TMP = tempfile.mkdtemp(prefix="brief_")
PENDING = os.path.join(TMP, "pending_review.json")
SESS = os.path.join(TMP, "需求会话")
os.makedirs(SESS, exist_ok=True)
da.WORKBENCH_PENDING = PENDING
da.SESSION_DIR = SESS
serve.PENDING = PENDING
started, rounds = [], []
REAL_RUN_ROUND = da._run_round
da._start_analysis_worker = lambda rid: started.append(rid) or True
da._run_round = lambda s: rounds.append(s["id"]) or s

PASS = [0]


def ok(cond, label):
    assert cond, "FAIL: " + label
    PASS[0] += 1
    print("  OK  " + label)


def items():
    with open(PENDING, encoding="utf-8") as f:
        return json.load(f).get("items", [])


MEETING = R("""[00:10] 说话人0：那鼠标，先说一下这周的事。
[01:58] 说话人2：获客系统先搞半自动的给他看算了吧，就是破局的那一套，他只有文件夹。
[08:29] 说话人1：把人事的先搞了，那些不需要外部太多数据和知识库的东西先搞了。
[10:57] 说话人0：星期三回来，我把这个需求给你排下去，第一阶段只是去沟通这个项目。
[21:40] 说话人2：会议纪要要让 AI 先出初稿，人工再修正，别直接发出去。
[28:47] 说话人0：视频号里别人拆解的 AI 内容，我用元宝把它解读出来存知识库。
[39:43] 说话人1：下周三之前给[[leader]]一份汇报，把结论和待办列清楚。""")

PAPER = """中关村华戎军民融合装备新技术发展基金会
中军装基函字[2026]26号
关于同意作为「知青长城杯」人工智能创业大赛发起单位的批复
一、原则同意我会作为发起及联合主办单位。
二、本次大赛以知青文化、长城红色文化为核心IP。"""

QS = [
    "获客系统具体要实现哪些功能？破局的那一套指什么？",
    "会议纪要是 AI 先出初稿还是人工直接写？",
    R("下周三之前要给[[leader]]的汇报包含哪些内容？"),
    "这个系统的 API 接口用哪套网关？数据库表结构怎么设计？",
]


def make_session(rid="REQ-TEST-BRIEF", status="asking", material=MEETING,
                 source="2026年11月05日 周例会.m4a", questions=None):
    s = {"id": rid, "title": "测试会议", "source_file": source,
         "material": material, "material_gap": "", "attachments": [],
         "status": status, "round": 1, "history": [], "draft": {},
         "questions": questions if questions is not None else list(QS),
         "created_at": "2026-11-07 16:00:00"}
    da._save(s)
    return s


def entry(rid="REQ-TEST-BRIEF"):
    for x in items():
        if x.get("id") == rid:
            return x
    return {}


print("=== 1. 逐条原文拆分与类型识别 ===")
lines = mb.split_lines(MEETING)
ok(len(lines) == 7 and lines[1]["at"] == "01:58", "时间轴行保留时间戳")
ok("获客系统" in lines[1]["text"], "说话人前缀被剥掉，正文完整")
ok(mb.detect_kind("周例会.m4a", MEETING) == "会议录音", "音频名 → 会议录音")
ok(mb.detect_kind("批复.pdf", PAPER) == "文件/批复", "批复文件识别")
ok(mb.detect_kind("x.md", "[文件] 合同.pdf\n[图片] 截图.pic") == "附件包", "附件占位符识别")

print("=== 2. 引句核对：编造的一律不认 ===")
ok(mb.validate_quote("获客系统先搞半自动的给他看算了吧", MEETING), "真引句通过")
ok(not mb.validate_quote(R("[[leader]]明确要求本周五交付完整方案"), MEETING), "编造引句被拦")
ok(not mb.validate_quote("是", MEETING), "太短引句不算证据")

print("=== 3. 原文直出要点：覆盖全时间轴、条条可核对 ===")
pts = mb.pick_evidence_lines(lines)
ok(2 <= len(pts) <= 6, "要点数量受控")
ok(all(mb.validate_quote(p["quote"].rstrip("…"), MEETING, 5) for p in pts),
   "每条要点的引句都在原文里")
ok(all(p["checked"] and p["src"] == "原文直出" for p in pts), "标注为原文直出")
ok(pts[0]["at"] != pts[-1]["at"], "覆盖不同时间段，便于回忆对应哪段内容")

print("=== 4. 追问依据：找得到就给出处，找不到就明说 ===")
e0 = mb.match_question(QS[0], lines)
ok(e0["checked"] and "获客" in e0["quote"], "能定位到触发追问的原话")
e3 = mb.match_question("请说明量子加密芯片的供应链合规口径", lines)
ok(not e3["checked"], R("原文里没有的追问标为未核对（[[owner]]可判不合理）"))

print("=== 5. build_brief 结构完整 ===")
b = mb.build_brief(MEETING, "周例会.m4a", QS)
ok(b["kind"] == "会议录音" and b["line_count"] == 7, "类型与行数")
ok(b["span"] == "00:10–39:43" and b["speakers"] == 3, "时间跨度与说话人数")
ok(b["mode"] == "rule" and len(b["ask_evidence"]) == len(QS), "逐问都有依据记录")
ok("会议纪要" in b["suggest_deliverable"], "参考交付物只是提示")

print("=== 6. 模型归纳必须过原文校验 ===")
fake = {"读到了什么": [
    {"点": R("[[leader]]要求周五交付"), "原文": R("[[leader]]明确说本周五必须交付全部方案")},
    {"点": "要先搞半自动获客", "原文": "获客系统先搞半自动的给他看算了吧"}]}
b2 = mb.build_brief(MEETING, "周例会.m4a", QS, fake)
ok(len(b2["ai_points"]) == 1, "编造引句的归纳被丢弃")
ok(b2["mode"] == "hybrid", "有核对通过的归纳才标 hybrid")
ok(all(x["checked"] for x in b2["ai_points"]), "留下的归纳已核对原文")

print("=== 7. 自然语言判类型（飞书备用通道兜底） ===")
ok(mb.detect_route_from_text("只要一份会议纪要") == "minutes", "判出会议纪要")
ok(mb.detect_route_from_text("直接出一份内容总结") == "summary", "判出内容总结")
ok(mb.detect_route_from_text("直接归档，不用做") == "archive", "判出直接归档")
ok(mb.detect_route_from_text("这个要提取需求") == "extract", "判出提取需求")
ok(mb.detect_route_from_text("不用出纪要，要提取需求") != "minutes", "带否定不误判成出纪要")
ok(mb.detect_route_from_text("1. 这个要提取需求 2. 另外那段很长的一段补充说明……" * 4) == "",
   "长文本不硬判，退回普通回答")
ok(set(mb.ROUTE_LABELS) >= {"extract", "minutes", "summary", "archive", "other"},
   "五种处理类型齐全")

print("=== 8. 工作台卡片带素材速览 ===")
s = make_session()
da._sync_workbench(s, "req_ask")
it = entry()
ok(it.get("kind") == "req_ask" and it.get("status") == "pending", "追问卡已生成")
ok(it.get("material_brief", {}).get("read_points"), "卡上带原文直出要点")
ok(len(it["material_brief"]["ask_evidence"]) == len(QS), "卡上带逐问依据")

print("=== 9. 追问回答不再按类型改道（铁律：处理方式在进门/分流已定）===")
s = make_session("REQ-TEST-MIN")
da._sync_workbench(s, "req_ask")
out = da.apply_answer("REQ-TEST-MIN", "只要一份会议纪要", source="workbench", route="minutes")
ok("REQ-TEST-MIN" in rounds, "route=minutes 被忽略，仍继续分析轮次")
ok(out["status"] == "analyzing", "回答只进分析，不再直达需求确认")
ok(not out.get("draft"), "不再生成「只要一份纪要」的需求稿")
ok(entry("REQ-TEST-MIN").get("status") == "answered", "旧追问卡已销账")

print("=== 10. route=archive 同样被忽略，不再直接归档 ===")
s = make_session("REQ-TEST-ARC")
da._sync_workbench(s, "req_ask")
out = da.apply_answer("REQ-TEST-ARC", "这条先按纪要路线处理", source="workbench", route="archive")
ok("REQ-TEST-ARC" in rounds, "继续分析，不走直接归档")
ok(out["status"] == "analyzing", "状态仍在分析，不落 done")
ok(entry("REQ-TEST-ARC").get("status") == "answered", "追问卡正常销账")

print(R("=== 11. [[owner]]判「提取需求 / 其它」→ 继续把拿不准的问清楚 ==="))
s = make_session("REQ-TEST-EXT")
da._sync_workbench(s, "req_ask")
out = da.apply_answer("REQ-TEST-EXT", "1. 先按半自动做\n2. 纪要走 AI 初稿",
                      source="workbench", route="extract", background=False)
ok("REQ-TEST-EXT" in rounds, "继续跑分析轮次")
ok(entry("REQ-TEST-EXT").get("status") == "answered", "旧追问卡已销账")
ok(any(h[0] == "u" for h in out["history"]), "回答写进原始记录")

print("=== 12. 接口校验：空答案拦下、route 字段忽略、状态守卫 ===")
make_session("REQ-TEST-API")
try:
    serve.handle_answer({"id": "REQ-TEST-API", "answer": "", "route": "archive"})
    ok(False, "空答案不应通过（route 不再顶替答案）")
except ValueError:
    ok(True, "空答案被拦下（route 无效化）")
try:
    serve.handle_answer({"id": "REQ-TEST-API", "answer": "", "route": ""})
    ok(False, "空答案且无附件应被拦")
except ValueError:
    ok(True, "空答案且无附件被拦下")
make_session("REQ-TEST-BAD")
ok(serve.handle_answer({"id": "REQ-TEST-BAD", "answer": "x",
                        "route": "guess_it"})["ok"],
   "route 字段被忽略（旧类型值不再报错）")
make_session("REQ-TEST-GUARD", status="done")
try:
    serve.handle_answer({"id": "REQ-TEST-GUARD", "answer": "x", "route": "extract"})
    ok(False, "已归档需求不该再接受回答")
except ValueError:
    ok(True, "状态守卫拦下已归档需求")

print("=== 13. 原文全文接口 ===")
make_session("REQ-TEST-RAW")
r = serve.read_req_material("REQ-TEST-RAW")
ok(r["ok"] and r["material"] == MEETING, "全文按需返回，不塞进台账")
ok(r["brief"]["material_len"] == len(MEETING), "接口带速览")
ok(all("material" not in x for x in items()), "台账里没有塞大段原文")

print(R("=== 14. 第二轮追问 [object Object] 修复（[[owner]] 17:00 截图） ==="))
OBJ_QS = [
    {"问题": "获客系统具体要实现哪些功能？破局的那一套指什么？",
     "依据原文": "获客系统先搞半自动的给他看算了吧"},
    {"问题": R("下周三之前要给[[leader]]的汇报包含哪些内容？"),
     "依据原文": R("下周三之前给[[leader]]一份汇报，把结论和待办列清楚。")},
]
texts, evs = mb.normalize_questions(OBJ_QS)
ok(all(isinstance(t, str) for t in texts) and texts[0].startswith("获客系统"),
   "对象型追问拍平成纯文本")
ok(evs[0] == "获客系统先搞半自动的给他看算了吧", "依据原文没丢")
ok(mb.normalize_questions(["正常问题", None, ""])[0] == ["正常问题"], "空值过滤")
b3 = mb.build_brief(MEETING, "周例会.m4a", OBJ_QS)
ok(all("{'问题'" not in e["question"] for e in b3["ask_evidence"]),
   "速览不再把 dict 串当成问题文本")
ok(b3["ask_evidence"][0]["question"].startswith("获客系统"), "逐问依据是纯文本问题")
ok("只能是字符串数组" in da.ANALYST_SYSTEM, "提示词写死 questions 只能是字符串数组")

# 真实跑一轮 _run_round：模型返回对象数组，系统仍应存字符串、证据照样上卡
orig_llm = da._llm
da._llm = lambda system, user: json.dumps({
    "complete": False, "title": "第二轮测试", "project": "测试",
    "draft": {"背景": "x", "要做的事": "y", "交付物": "z", "验收标准": "v"},
    "questions": OBJ_QS,
    "brief": {"读到了什么": [], "拿不准": []}}, ensure_ascii=False)
s14 = make_session("REQ-TEST-QFMT")
before = len(pushed)
out14 = REAL_RUN_ROUND(s14)
da._llm = orig_llm
ok(out14["status"] == "asking" and out14["round"] == 2, "第二轮仍正常进入追问")
ok(all(isinstance(q, str) for q in out14["questions"]), "会话里存的都是字符串")
ok("获客系统具体要实现哪些功能" in out14["questions"][0], "问题文本没被 str(dict) 污染")
ev14 = out14["material_brief"]["ask_evidence"]
ok(any(e.get("src") == "AI 给出的依据" for e in ev14), "模型给的依据原文被保留并标来源")
ok(all(isinstance(q, str) for q in entry("REQ-TEST-QFMT").get("questions", [])),
   "工作台卡片的 questions 全是字符串")
ok(any("获客系统具体" in p for p in pushed[before:]), "飞书群追问文本正常")

print("\n全部通过：%d 项" % PASS[0])