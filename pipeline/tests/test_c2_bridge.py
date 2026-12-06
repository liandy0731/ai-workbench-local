# -*- coding: utf-8 -*-
"""C2 彻底打通的回归测试（2026-11-11）。

四个阶段：进门分流 / 项目归属 / 事项打通 / 两类追问。
一律用临时目录，绝不碰生产 data.json、pending_review.json 和执行产出目录。
"""
import io
from identity import R  # 身份文案脱敏层（真名从本地 config.json 读）
import json
import os
import shutil
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8")
BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
sys.path.insert(0, r"D:\WorkBuddy\个人工作台\workbench")

import watcher  # noqa: E402
watcher.feishu_push = lambda t: None
watcher.log = lambda t: None

import demand_agent as da  # noqa: E402
import intake_router as ir  # noqa: E402
import project_bridge as pb  # noqa: E402
import task_bridge as tb  # noqa: E402
import exec_ask as ea  # noqa: E402
import serve  # noqa: E402

# 2026-11-11 18:0x：测试建会话会经 new_session 真写「录音台账」并可能拉起真实
# exec_worker 子进程（假 req_id 在生产目录里找不到档案，watcher.log 留误报）。
# 这两处桩住，测试一律不碰生产台账、不产生子进程。
import audio_dedup  # noqa: E402
audio_dedup.link_session = lambda *a, **k: None
da._start_worker = lambda *a, **k: True

TMP = tempfile.mkdtemp(prefix="c2_")
SESS = os.path.join(TMP, "需求会话")
OUT = os.path.join(TMP, "执行产出")
PENDING = os.path.join(TMP, "pending_review.json")
DATA = os.path.join(TMP, "data.json")
os.makedirs(SESS)
os.makedirs(OUT)
json.dump({"items": []}, open(PENDING, "w", encoding="utf-8"), ensure_ascii=False)
json.dump({"projects": [{"id": "pr1", "name": "GEO", "status": "进行中"},
                        {"id": "pr2", "name": "企业AI工作台", "status": "进行中"}],
           "tasks": []}, open(DATA, "w", encoding="utf-8"), ensure_ascii=False)

da.SESSION_DIR = SESS
da.WORKBENCH_PENDING = PENDING
da.OUTPUT_DIR = OUT
pb.DATA_JSON = DATA
serve.PENDING = PENDING
serve.DATA = DATA

PASS = [0]


def ok(cond, label):
    assert cond, "FAIL: " + label
    PASS[0] += 1
    print("  OK  " + label)


def items():
    return json.load(open(PENDING, encoding="utf-8"))["items"]


def sess(rid):
    return da._load(rid)


RECORDING = """[00:10] 说话人0：先同步一下上周的情况，数据都归档好了。
[02:15] 说话人1：客户那边没新反馈，等下个月再看。
[08:30] 说话人2：把订单到出库这块做一份 Agent 规划，下周前给我。
[12:40] 说话人0：另外质检那块的口径按 10 月版，不用改。
[18:05] 说话人1：这个方案要落地，安排人跟进一下。
"""
CHAT = R("""2026-11-10 09:12 [[leader]]：昨天聊的那个事我看了，先同步给你。
2026-11-10 09:14 [[owner]]：收到。
2026-11-10 09:20 [[leader]]：内容汇总一下就行，精髓提炼也带上。
2026-11-10 10:02 [[leader]]：另外做一个需求，把 GEO 的问题库补起来，月底前交付。
""")

print("=== 1. 进门分流：判定提前、AI 只给建议 ===")
ok(ir.source_kind("会议.m4a") == "recording", "录音识别为 recording")
ok(ir.source_kind(R("[[leader]]_聊天记录.txt")) == "chat", "微信聊天识别为 chat")
ok(ir.source_kind("批复.pdf") == "doc", "普通文档识别为 doc")
ok(ir.default_doc_kind("会议.m4a") == "minutes", "录音默认出会议纪要")
ok(ir.default_doc_kind(R("[[leader]]_聊天记录.txt")) == "chat_digest", "聊天默认出内容汇总与精髓提炼")
sug_r = ir.suggest_intake("会议.m4a", RECORDING)
# 2026-11-11 需求方改口径：先出纪要再分流，判定建立在纪要上而不是转写原文上
ok(sug_r["route"] == "digest", "录音默认建议「先出纪要再分流」")
ok(sug_r["route_label"].startswith("先出纪要"), "建议文案说清是先出纪要")
ok(len(sug_r["segments"]) >= 1, "录音按时间戳切出可勾选片段")
ok(any(x["suggest"] == "extract" for x in sug_r["segments"]), "含行动词的片段建议转需求")
sug_c = ir.suggest_intake(R("[[leader]]_聊天记录.txt"), CHAT)
ok(sug_c["doc_kind"] == "chat_digest", "聊天建议的形态是 chat_digest")
ok(sug_c["route"] == "digest", "聊天默认也是先出纪要（汇总+精髓）再分流")
ok(ir.suggest_intake("会议.m4a", "[00:10] 说话人0：同步一下情况。")["route"] == "digest",
   "纯信息同步同样先出纪要留档")
ok(ir.suggest_intake("派活.txt", "把首页改一下，明天给我。")["route"] == "extract",
   "一句话纯派活仍建议直接转需求，不为出纪要绕路")
ok("待确认" in ir.deliverable_spec("chat_digest")[1], "聊天出稿模板含待确认")
ok("不添加原文没有的信息" in ir.deliverable_spec("chat_digest")[0], "聊天模板有保真要求")
ok("不是需求稿" in ir.digest_system("chat_digest")
   and "不要写" in ir.digest_system("chat_digest"), "归档稿明确不是需求稿、不写验收标准")
ok(ir.deliverable_spec("minutes")[1].find("纪要") >= 0, "minutes 复用既有纪要规格")
try:
    ir.validate_decision({"route": "错的值"})
    bad = False
except ValueError:
    bad = True
ok(bad, "非法处置被拒")
d0 = ir.validate_decision({"route": "mixed", "segments": []})
ok(d0["route"] == "digest", "「按段处置」不再报错，被并回「先出纪要」（铁律）")
d = ir.validate_decision({"route": "mixed", "segments": [{"idx": 2, "route": "extract"}]})
ok(d["route"] == "digest" and d["segments"] == [{"idx": 2, "route": "extract"}],
   "老口径并回 digest，片段选择仍规范化留档")
p1 = ir.write_archive_doc(OUT, "x_纪要.md", "T", "正文", "minutes", "a.m4a", "REQ-A")
p2 = ir.write_archive_doc(OUT, "x_纪要.md", "T", "正文2", "minutes", "a.m4a", "REQ-A")
ok(p1 != p2 and os.path.isfile(p2), "同名归档稿不覆盖，自动加序号")
ok("逐条原文" in io.open(p1, encoding="utf-8").read() or "归档留存" in io.open(p1, encoding="utf-8").read(),
   "归档稿带来源与形态说明")

print("=== 2. 进门免判定：自动出纪要 → 分流卡（2026-11-12）===")
started = []
da._start_analysis_worker = lambda rid: started.append(rid) or True
da._run_round = lambda s: s
da._llm = lambda system, user, timeout=120, model=None: "# 整理稿\n\n- 结论：按原文整理\n"
s0 = da.new_session("2026年11月11日 10点00分.m4a", RECORDING)
ok(s0["intake_pending"] is False, "新会话不再等进门判定")
ok(s0.get("dispatch_pending") is True, "进门直接进「出纪要」阶段")
ok(s0["status"] == "analyzing", "沿用原状态，不改状态机")
ok(s0["id"] in started, "出纪要走独立 worker，不堵心跳")
ok(not [x for x in items() if x["id"] == s0["id"] and x.get("kind") == "req_intake"],
   "进门不再推判定卡，人只在分流卡出场")

r0 = da.auto_digest(s0["id"], doc_kind="minutes")   # 模拟 worker 出稿
ok(not r0["intake_pending"] and not r0.get("intake_error"), "出纪要后不留判定/失败痕迹")
ok(r0.get("digest_path") and os.path.isfile(r0["digest_path"]), "纪要真落盘")
ok(r0.get("dispatch_pending") is True and r0["status"] == "analyzing",
   "纪要出完停在等分流（靠 dispatch_pending 挡续跑）")
c1 = next(x for x in items() if x["id"] == s0["id"])
ok(c1["kind"] == "req_dispatch" and c1["status"] == "pending", "出完纪要推分流卡")
try:
    da.apply_intake(s0["id"], {"route": "digest", "doc_kind": "minutes"})
    again = False
except ValueError:
    again = True
ok(again, "纪要已出不能重复出稿，去向等分流卡")

# 出稿失败 → 兜底留「重试出纪要」确认卡，素材不丢
s2 = da.new_session("录音B.m4a", RECORDING)
started.clear()
def _llm_boom(system, user, timeout=120, model=None):
    raise RuntimeError("模型挂了")
da._llm = _llm_boom
r2 = da.auto_digest(s2["id"])
ok(r2["intake_pending"] is True and "纪要出稿失败" in (r2.get("intake_error") or ""),
   "出稿失败退回兜底确认卡")
c2 = next(x for x in items() if x["id"] == s2["id"])
ok(c2["kind"] == "req_intake" and "纪要出稿失败" in (c2.get("intake_error") or ""),
   "兜底卡带失败原因（一键重试）")
ok(s2["id"] not in started, "兜底卡也不跑需求分析")
da._llm = lambda system, user, timeout=120, model=None: "# 整理稿\n\n- 结论：按原文整理\n"
r2b = da.apply_intake(s2["id"], {"route": "digest", "doc_kind": "minutes"})
ok(r2b.get("digest_path") and r2b.get("dispatch_pending") is True,
   "重试卡一键重试，纪要出来推分流卡")

# 老口径旁路（整份归档/转需求/按段处置）一律并回先出纪要
for rt, label in (("archived", "整份归档"), ("extract", "整份转需求")):
    sx = da.new_session(f"录音-{label}.m4a", RECORDING)
    rx = da.apply_intake(sx["id"], {"route": rt, "doc_kind": "minutes"})
    ok(rx.get("dispatch_pending") is True and rx.get("digest_path"),
       f"「{label}」旁路已并回先出纪要")
    ok(not rx.get("segments"), "不整单拆段生成子需求，去向改在分流卡逐条定")

s3 = da.new_session("录音C.m4a", RECORDING)
seg = sug_r["segments"]
picks = [{"idx": x["idx"],
          "route": "extract" if i == 0 else "archived"}
         for i, x in enumerate(seg)]
r3 = da.apply_intake(s3["id"], {"route": "mixed", "doc_kind": "minutes",
                                "segments": picks})
ok(r3.get("dispatch_pending") is True, "「按段处置」旁路已并回先出纪要")

print("=== 2a. 一句话纯派活自动短路（铁律唯一例外）===")
started.clear()
s5 = da.new_session("派活.txt", "把首页改一下，明天给我。")
ok(s5["intake_pending"] is False, "一句话派活不进出门卡")
ok(s5["id"] in started, "一句话派活直接拉起分析 worker")
ok((s5.get("intake_decision") or {}).get("auto"), "短路决策留痕（auto 标记）")

print(R("=== 2b. 先出纪要 → 逐条分流（2026-11-11 [[owner]]新顺序）==="))
# 分流会往 data.json 落事项，本节的副作用不外溢到后面的用例
_DATA_SNAP = json.load(open(DATA, encoding="utf-8"))
DIGEST_MD = """# 11月11日 讨论

## 结论
- 首页改版先做 A 方案（00:12）
- 数据看板月底前上线（03:40）

## 待办
- 补 GEO 问题库，月底前交付（05:20）
- 把上周的报价单调出来对一遍（07:05）

<!--DISPATCH
[{"no":"Q1","title":"首页改版先做 A 方案","route":"archive","who":"","due":"","quote":"（00:12）首页改版先做 A 方案"},
 {"no":"Q2","title":"补 GEO 问题库","route":"req","who":"ai","due":"11-30","quote":"（05:20）补 GEO 问题库，月底前交付"},
 {"no":"Q3","title":"对上周报价单","route":"task","who":"self","due":"","quote":"（07:05）把上周的报价单调出来对一遍"}]
DISPATCH-->
"""
da._llm = lambda system, user, timeout=120, model=None: DIGEST_MD
started.clear()
s4 = da.new_session("11月11日 讨论.m4a", RECORDING, project_id="pr1")
ok(s4["intake_suggest"]["route"] == "digest", "录音进门建议「先出纪要」")
ok(s4["id"] in started, "进门直接拉 worker 出纪要（不等判定）")
started.clear()
r4 = da.apply_intake(s4["id"], {"route": "digest", "doc_kind": "minutes"})
ok(r4.get("digest_path") and os.path.isfile(r4["digest_path"]), "纪要真落盘")
ok(len(r4.get("digest_items") or []) == 3, "纪要拆出 3 条待分流条目")
ok(s4["id"] not in started, "出纪要阶段不跑需求追问/分析")
dg = io.open(r4["digest_path"], encoding="utf-8").read()
ok("DISPATCH" not in dg and "<!--" not in dg, "机器清单没写进纪要正文")
ok("待分流条目" in dg and "Q3" in dg, "正文附人可读的分流清单")
ok(r4.get("dispatch_pending") is True and r4.get("status") == "analyzing",
   "纪要出完停在等分流（状态仍 analyzing，靠 dispatch_pending 挡续跑）")
c4 = next(x for x in items() if x["id"] == s4["id"])
ok(c4["kind"] == "req_dispatch" and c4["status"] == "pending", "出完纪要推分流卡")
ok(len(c4["dispatch"]["items"]) == 3 and c4["dispatch"]["file"], "分流卡带条目与纪要文件名")
ok("只归档" in (c4["dispatch"]["labels"] or {}).get("archive", ""), "分流卡带去向下拉文案")

started.clear()
r5 = da.apply_dispatch(s4["id"], [
    {"no": "Q1", "route": "archive"},
    {"no": "Q2", "route": "req", "who": "ai"},
    {"no": "Q3", "route": "task", "who": "self"}])
ok(r5["status"] == "done" and r5["dispatch_pending"] is False, "分流完终态")
rows = {x["no"]: x for x in r5["dispatch_result"]}
ok(rows["Q1"]["route"] == "archive" and not rows["Q1"]["ref"], "只归档不产生任何下游")
ok(rows["Q2"]["ref"].startswith("REQ-"), "转需求生成子需求")
ch2 = sess(rows["Q2"]["ref"])
ok(ch2["parent_id"] == s4["id"] and ch2.get("segment_range") == "条目 Q2",
   "子需求能追回是哪条条目")
ok(ch2.get("assignment") == "ai", "负责人带到子需求分工")
ok(ch2["id"] in started, "转需求才拉分析 worker")
tasks_now = json.load(open(DATA, encoding="utf-8"))["tasks"]
t3 = [x for x in tasks_now if x.get("item_no") == "Q3" and x.get("source_req") == s4["id"]]
ok(len(t3) == 1, "落事项真进事项管理")
ok(t3[0]["assignee"] == "self" and t3[0]["due"], "事项带负责人和截止日期")
ok("GEO" in t3[0]["note"] and "07:05" in t3[0]["note"], "事项备注能追回项目与原文出处")
ok(t3[0]["from_pipeline"] is False, "落事项不冒充需求流水线的产出")
ddup = tb.create_from_item({"title": "对上周报价单", "source_req": s4["id"],
                            "item_no": "Q3"})
ok(ddup["id"] == t3[0]["id"], "同一纪要同一条目不重复落事项")
dg2 = io.open(r4["digest_path"], encoding="utf-8").read()
ok("分流结果" in dg2 and "Q3" in dg2, "纪要末尾追加分流结果，文件本身是最终档案")
c5 = next(x for x in items() if x["id"] == s4["id"])
ok(c5["status"] == "archived", "分流卡进【已完成】")
ok((c5.get("dispatch_counts") or {}).get("req") == 1, "完成卡记着分流计数")
ok(c5.get("dispatch_result"), "完成卡留逐条去向")
try:
    da.apply_dispatch(s4["id"], [{"no": "Q1", "route": "archive"}])
    again2 = False
except ValueError:
    again2 = True
ok(again2, "同一份纪要不能重复分流")

print(R("=== 2b-2. 按事拆：重拆归并 + 名下待办自动落事项（2026-11-11 [[owner]]）==="))
DIGEST_A = """# 讨论

## 结论
- 做建设方案（00:12）

<!--DISPATCH
[{"no":"Q1","title":"交初稿","route":"task","who":"self","due":"","quote":"（00:10）今天交初稿"},
 {"no":"Q2","title":"写场景","route":"task","who":"self","due":"","quote":"（00:12）写场景"},
 {"no":"Q3","title":"开会","route":"task","who":"self","due":"","quote":"（00:15）明天开会"}]
DISPATCH-->
"""
DIGEST_B = """<!--DISPATCH
[{"no":"Q1","title":"产出建设方案","route":"req","who":"ai","due":"","quote":"（00:12）做建设方案","context":"成本2000万包装1亿","todos":["今天交初稿","明天开会"]},
 {"no":"Q2","title":"成本口径留档","route":"archive","who":"","due":"","quote":"（00:20）成本400万","context":"复用成本400至500万","todos":["把口径发群里"]},
 {"no":"Q3","title":"拉合作方进群","route":"task","who":"self","due":"","quote":"（00:25）拉群","context":"","todos":["发群二维码"]}]
DISPATCH-->"""
def _llm_mix(system, user, timeout=120, model=None):
    return DIGEST_B if "不要改动" in (system or "") else DIGEST_A
da._llm = _llm_mix
s6 = da.new_session("11月11日 建设方案.m4a", RECORDING, project_id="pr1")
r6 = da.apply_intake(s6["id"], {"route": "digest", "doc_kind": "minutes"})
ok(len(r6.get("digest_items") or []) == 3, R("重拆前是旧式碎条（复现[[owner]]看到的毛病）"))
r6b = da.rebuild_dispatch_items(s6["id"])
it6 = r6b.get("digest_items") or []
ok(len(it6) == 3 and it6[0].get("context") and len(it6[0].get("todos") or []) == 2,
   "重拆归并成「事」，带口径与名下待办")
dg6 = io.open(r6["digest_path"], encoding="utf-8").read()
ok("做建设方案（00:12）" in dg6, "重拆不动纪要正文")
ok("产出建设方案" in dg6 and "今天交初稿" in dg6 and "DISPATCH" not in dg6,
   "纪要清单段换成按事拆新版")
c6 = next(x for x in items() if x["id"] == s6["id"])
ok(len(c6["dispatch"]["items"]) == 3 and c6["dispatch"]["items"][0]["todos"],
   "分流卡同步成新条目（带名下待办）")
r7 = da.apply_dispatch(s6["id"], [
    {"no": "Q1", "route": "req", "who": "ai"},
    {"no": "Q2", "route": "archive"},
    {"no": "Q3", "route": "task", "who": "self"}])
rows7 = {x["no"]: x for x in r7["dispatch_result"]}
ok(rows7["Q1"]["ref"].startswith("REQ-"), "主条目转需求照旧生成子需求")
ch7 = sess(rows7["Q1"]["ref"])
ok("成本2000万包装1亿" in ch7["material"] and "明天开会" in ch7["material"],
   "子需求带口径与名下待办")
tasks7 = [x for x in json.load(open(DATA, encoding="utf-8"))["tasks"]
          if x.get("source_req") == s6["id"]]
ok({x["item_no"] for x in tasks7} == {"Q1.1", "Q1.2", "Q3.1"},
   "名下待办自动落事项（转需求/落事项都落，编号挂主条目）")
ok(all(x["title"] != "把口径发群里" for x in tasks7),
   "只归档的事连名下待办一起留档，不落事项")
ok(not [x for x in tasks7 if x.get("item_no") == "Q3"],
   "落事项有名下待办时不再重复建主条目事项")

print("=== 2c. 清单解析与兜底（模型写坏了也不废掉纪要）===")
clean, its = ir.parse_dispatch("## 待办\n- 补 GEO 问题库，月底前交付\n- 首页先上线\n")
ok(len(its) == 2 and all(x["route"] == "task" for x in its), "没有清单块时按待办小节兜底")
_, bad = ir.parse_dispatch('<!--DISPATCH\n[{"no":"Q1","title":"改首页","route":"task",}]\nDISPATCH-->')
ok(len(bad) == 1 and bad[0]["route"] == "task", "尾逗号坏 JSON 能修回来")
_, cn = ir.parse_dispatch('<!--DISPATCH\n[{"no":"Q1","title":"“引号”条目","route":"archive"}]\nDISPATCH-->')
ok(cn and "引号" in cn[0]["title"], "正文里的中文引号不会被误伤")
_, none = ir.parse_dispatch("# 只有结论\n\n- 今天聊了聊年度方向\n")
ok(isinstance(none, list), "拆不出条目也不报错（允许整份归档）")
_, rich = ir.parse_dispatch('<!--DISPATCH\n[{"no":"Q1","title":"做建设方案","route":"req",'
                            '"context":"成本2000万","todos":["明天开会","检索目标"],"quote":"x"}]\nDISPATCH-->')
ok(rich and rich[0]["context"] == "成本2000万" and rich[0]["todos"] == ["明天开会", "检索目标"],
   "按事拆新字段（口径/名下待办）解析正常")
ok(ir.validate_dispatch([{"no": "Q1", "route": "req"}])[0]["route"] == "req",
   "分流提交校验通过")
try:
    ir.validate_dispatch([{"no": "Q1", "route": "乱写"}])
    badv = False
except ValueError:
    badv = True
ok(badv, "乱填去向被拒")
# 后面的用例还要用普通出稿桩，恢复回去
da._llm = lambda system, user, timeout=120, model=None: "# 整理稿\n\n- 结论：按原文整理\n"
json.dump(_DATA_SNAP, open(DATA, "w", encoding="utf-8"), ensure_ascii=False)

print("=== 3. 项目主轴：data.json 是唯一主数据 ===")
pid, pname, created = pb.create("公司项目申报")
ok(created and pname == "公司项目申报", "新建项目")
pid2, pname2, created2 = pb.create("公司项目申报")
ok(not created2 and pid2 == pid, "同名项目直接选中，不重复建")
ok(pb.resolve("GEO") == ("pr1", "GEO") and pb.resolve("pr1") == ("pr1", "GEO"),
   "id / 名字都能解析")
ok(pb.name_of("pr2") == "企业AI工作台", "按 id 反查名字")
ok(pb.from_feishu("通过，让AI做，归 GEO") == "GEO", "飞书「归 GEO」读得出项目")
ok(pb.from_feishu("通过，让AI做") == "", "没带项目就留空，不猜")
ok(pb.from_feishu("通过，让AI做，归 codex") == "", "执行器名不会被当项目名")

s4 = da.new_session("录音D.m4a", RECORDING)
da.apply_intake(s4["id"], {"route": "extract"})
s4 = sess(s4["id"])
da._sync_workbench(s4, "req_review")
da.apply_review(s4["id"], "通过", assignment="ai", project_id="pr1")
s4 = sess(s4["id"])
ok(s4["project_id"] == "pr1" and s4["project"] == "GEO", "评审把项目写进会话")
c4 = next(x for x in items() if x["id"] == s4["id"])
ok(c4["project_id"] == "pr1" and c4["draft"]["project"] == "GEO", "项目同步写进卡片")
ok(c4["assignee"] == "ai", "分工同步写进卡片，与事项同口径")

print("=== 4. 批阅通过自动落事项 + 撤销 + 升级 ===")
s5 = sess(s4["id"])
s5["status"] = "待批阅"
s5["output_dir"] = os.path.join(OUT, "单子5")
os.makedirs(s5["output_dir"], exist_ok=True)
io.open(os.path.join(s5["output_dir"], "交付物.md"), "w", encoding="utf-8").write("产出")
da._save(s5)
da._sync_workbench(s5, "approval", ["交付物.md"])
da.apply_feedback(s5["id"], "", final_ok=True)
d5 = json.load(open(DATA, encoding="utf-8"))
t5 = [x for x in d5["tasks"] if x.get("source_req") == s5["id"]]
ok(len(t5) == 1, "批阅通过自动落一条事项")
t = t5[0]
ok(t["project"] == "pr1" and t["assignee"] == "ai", "事项带入项目与分工")
ok(bool(t["due"]) and t["source_req"] == s5["id"] and t["auto_created"],
   "事项带默认截止、来源编号、可撤销标记")
ok(t["output_dir"] == s5["output_dir"], "事项挂住产出目录")
da.apply_feedback(s5["id"], "", final_ok=True)
d5b = json.load(open(DATA, encoding="utf-8"))
ok(len([x for x in d5b["tasks"] if x.get("source_req") == s5["id"]]) == 1,
   "同一需求不重复建事项（幂等）")
ok("进度日志" in tb.to_req_material(t) and "GEO" in tb.to_req_material(t),
   "升级为需求时带项目与进度日志")
focus, stat = tb.today_focus(d5b["tasks"])
ok(len(focus) == 1 and focus[0]["_group"] == "7 天内", "今天页把 +7 天事项归到 7 天内")
ok(stat["no_due"] == 0, "自动事项不算没填截止日期")
ok(tb.undo(s5["id"])[0] is True, "撤销自动登记的事项")
ok(not [x for x in json.load(open(DATA, encoding="utf-8"))["tasks"]
        if x.get("source_req") == s5["id"]], "撤销后事项真的没了")

print("=== 5. 两类追问：需求追问 / 执行追问 ===")
q, rest = ea.extract_question("正文片段\n" + ea.ASK_TAG + "\n用哪版数据？\n" + ea.ASK_TAG_END)
ok(q == "用哪版数据？" and rest == "正文片段", "认得出执行追问标记")
ok(ea.extract_question("正常正文")[0] == "", "没标记不误判")
ask_dir = os.path.join(OUT, "执行追问单")
snap = ea.context_snapshot({"id": "REQ-E1", "title": "T", "output_dir": ask_dir}, 1)
ea.write_question(ask_dir, "用哪版数据？", snap)
ok(ea.read_question(ask_dir) == "用哪版数据？" and ea.pending(ask_dir), "约定文件落盘可读")
ok(len(ea.read_log(ask_dir)) == 1, "追问台账留痕")
ea.save_answer(ask_dir, "按 10 月版")
ok(ea.consume_answer(ask_dir) == "按 10 月版" and not ea.pending(ask_dir),
   "取走回答后清掉约定文件")
ok(ea.parse_feishu("执行回答：按 10 月版") == ("exec", "按 10 月版"), "飞书执行回答分流")
ok(ea.parse_feishu("回答：继续分析") == ("", "回答：继续分析"), "普通回答不串到执行追问")
ok(not ea.at_limit({"exec_ask_round": 1}) and ea.at_limit({"exec_ask_round": 2}),
   "每单最多 2 轮")
ok("未核实" in ea.timeout_note({"output_dir": ask_dir}), "超时兜底要求标未核实")
ok(ea.ask_source_label("exec") == "执行追问", "页卡徽标文案")

# 内置出稿遇到追问标记：不写交付物、不跑自批阅
s6 = dict(s5)
s6["id"] = "REQ-20261111-EXASK"
s6["status"] = "executing"
s6["output_dir"] = ask_dir
s6["draft"] = {"背景": "b", "要做的事": "a", "交付物": "d", "验收标准": "e"}
s6.pop("exec_ask_at", None)
s6["exec_ask_round"] = 0
da._save(s6)
reviews = []
da.self_review = lambda s: reviews.append(s["id"]) or s
da._llm = lambda system, user, timeout=120, model=None: (
    ea.ASK_TAG + "\n用哪版数据？\n" + ea.ASK_TAG_END)
da.run_workbuddy_exec(s6)
s6 = sess(s6["id"])
ok(bool(s6.get("exec_ask_at")) and s6.get("ask_source") == "exec", "内置出稿真暂停并标记")
ok(ea.pending(ask_dir), "执行追问约定文件已生成")
ok(not reviews, "暂停期间不跑自批阅")
c6 = next((x for x in items() if x["id"] == s6["id"]), None)
ok(c6 and c6["kind"] == "req_ask" and c6["ask_source"] == "exec",
   "追问队列出现执行追问卡")
ok(c6["questions"] == ["用哪版数据？"], "追问卡显示的是执行阶段的问题")
da._llm = lambda system, user, timeout=120, model=None: "# 最终稿\n\n按 10 月版"
continued = []
da.run_workbuddy_exec = lambda s, redo_note="": continued.append(redo_note)
da.apply_exec_answer(s6["id"], "按 10 月版")
s6 = sess(s6["id"])
ok(not s6.get("exec_ask_at") and s6.get("ask_source") == "req", "回答后清掉等待状态")
ok(continued and "按 10 月版" in continued[0], "回答被带进出稿续跑")
ok(reviews == [s6["id"]], "续跑后才做自批阅")

print("=== 6. 工作台接口 ===")
r = serve.handle_project_new({"name": "新建线"})
ok(r["ok"] and r["created"] and r["name"] == "新建线", "/api/project_new 新建项目")
ok(not serve.handle_project_new({"name": "新建线"})["created"], "同名不重复建")
# 事项升级为需求
d_now = json.load(open(DATA, encoding="utf-8"))
d_now["tasks"].append({"id": "tk1", "title": "跟进 GEO 问题库", "project": "pr1",
                       "assignee": "self", "status": "进行中", "due": "",
                       "note": "备注", "progress": "已对接口径",
                       "progress_log": [{"at": "2026-11-11 09:00", "text": "已对接口径"}]})
json.dump(d_now, open(DATA, "w", encoding="utf-8"), ensure_ascii=False)
started.clear()
up = serve.handle_task_to_req({"task_id": "tk1"})
ok(up["ok"] and up["id"].startswith("REQ-"), "事项升级为需求接口")
ch = sess(up["id"])
ok(ch.get("project_id") == "pr1" and ch.get("intake_pending") is False,
   "升级出来的需求带项目、不再问处置")
ok("跟进 GEO 问题库" in ch["material"], "升级需求带事项上下文")
ok(serve.handle_task_undo({"source_req": "REQ-20260101-000000"})["ok"] is False,
   "撤销接口对不存在的编号安全返回")
try:
    serve.handle_dispatch({"id": "REQ-20260101-000000", "picks": [{"no": "Q1", "route": "archive"}]})
    no_disp = False
except Exception:
    no_disp = True
ok(no_disp, "/api/dispatch 对没有待分流的编号安全报错")

print("=== 7. 前端静态断言 ===")
h = io.open(r"D:\WorkBuddy\个人工作台\workbench\dashboard.html", encoding="utf-8").read()
src = io.open(os.path.join(BASE, "demand_agent.py"), encoding="utf-8").read()
sv = io.open(r"D:\WorkBuddy\个人工作台\workbench\serve.py", encoding="utf-8").read()
for needle, label in [
    ('data-tab="today"', "有「今天」首页页卡"),
    ("function renderToday", "今天页有渲染函数"),
    ("function pendIntakeCard", "兜底重试卡有渲染函数"),
    ('data-f="intake_doc"', "重试卡有出稿形态选择"),
    ("↻ 重试出纪要", "出稿失败后一键重试（无旁路选项）"),
    ('/api/dispatch', "工作台有纪要分流接口"),
    ("req_dispatch", "分流卡走独立 kind，不混进待审"),
    ('data-f="project_id"', "待审卡有归属项目下拉"),
    ('＋ 新建项目…', "项目下拉有新项目入口"),
    ('id="t_assignee"', "事项弹窗有给谁干"),
    ('data-task-act="toreq"', "事项卡有升级为需求"),
    ('data-task-act="undo"', "事项卡有撤销自动登记"),
    ('执行追问 · AI 卡住了', "追问卡有执行追问徽标"),
    ("grid-template-columns:repeat(auto-fit,minmax(min(240px,100%),1fr))",
     "自适应网格用 min(...,100%) 不撑破容器"),
    ("function pendDispatchCard", "有纪要分流卡渲染函数"),
    ('data-act="dispatch_submit"', "分流卡有确认分流按钮"),
    ('data-act="disp_view"', "分流卡能当场看纪要全文"),
    ('data-act="disp_all"', "分流卡有批量定去向"),
    ('#pendList .pend-ops button, #pendList .disp-bar button',
     "批量/看全文按钮不被 pend-ops 选择器挡掉（2026-11-18 哑按钮回归）"),
    ('id="minutesOverlay"', "看纪要全文有独立弹窗（不再塞卡片底部）"),
    ("function openMinutes", "全文弹窗走 fetch + mdRender 渲染"),
    ('openMinutes(id,', "分流卡看全文改调弹窗"),
    ('id="mDownloadMd"', "全文弹窗有下载 Markdown 按钮"),
    ('id="mDownloadPdf"', "全文弹窗有下载 PDF 按钮"),
    ('/api/req_output_pdf', "前端有 PDF 下载接口"),
    ('_minutesText.replace(/^#\\s+[^\\r\\n]*/', "弹窗正文 H1 兜底对齐卡片标题（历史不同步也能对）"),
    ('j.minutes_synced', "改标题后提示纪要正文是否同步"),
    ("minmax(min(300px,100%),1fr)", "分流条目网格不撑破容器"),
    ("minmax(min(340px,100%),1fr)", "事项卡舒适档 340px 封顶（宽屏不再 5 列）"),
    ("body.tight .tgrid", "紧凑档可切回 260px 多列"),
    ("function setDense", "舒适/紧凑密度开关有状态函数"),
    (".clamp2", "标题/进度/备注 2 行截断样式"),
    ('data-task-act="menu"', "有来源需求的事项才有 ⋯ 其它操作菜单"),
    ('data-task-act="more"', "长文有展开全文按钮"),
    ('id="denseToggle"', "看板有密度切换按钮"),
    ('class="modal task-modal"', "事项弹窗改用宽弹窗"),
    ("min(820px,100%)", "编辑弹窗放大到 820px"),
    ("calc(100vh - 48px)", "编辑弹窗高度接近满屏"),
    ("task-modal-body", "编辑弹窗有独立滚动区"),
    ("overflow-y:auto;overflow-x:hidden", "滚动区只竖滚、不出横向滚动条"),
    ("field-grid", "弹窗短字段双列并排"),
    ('<details class="trace">', "只读留痕默认折叠"),
    ("task-modal-ops", "取消/保存常驻底部"),
    ('e.key==="Escape"', "Esc 关闭 / Ctrl+Enter 保存"),
    ('["fieldDue","fieldIu","fieldAssignee"]', "已完成态联动隐藏无关字段"),
    (r"/^待[\u4e00-\u9fa5]{1,3}$/", "进度占位词识别（待设计/待处理等）"),
    ("tcard-upgrade", "升级为需求按钮常显，不折叠"),
    (".tgrid,body.tight .tgrid,.field-grid{grid-template-columns:1fr}",
     "窄屏事项网格与弹窗字段降为单列"),
    ("grp-grip", "项目组头有拖动手柄"),
    ("function moveProject", "项目排序有独立移动函数"),
    ("function bindGroupDrag", "项目组拖拽有绑定函数"),
    ("drop-before", "拖拽有落点指示样式"),
    ('data-grip="${proj.id}"', "手柄带项目 id 用于排序写回"),
    ("place===\"end\"", "拖到未归属项目 = 移到末尾"),
]:
    ok(needle in h, label)
ok("overflow-x:hidden" in h and "overflow-wrap:anywhere" in h,
   "看板保留禁横向滚动与长文本换行规则")
ok('class="disp-out hide"' not in h,
   R("纪要全文不再内联塞在分流卡底部（2026-11-18 [[owner]]反馈找不到）"))
_new_css = h[h.find("/* 2026-11-11 C2 打通"):h.find("</style>")]
ok("#000" not in _new_css and "#111" not in _new_css
   and "color:#fff" not in _new_css,
   R("新增卡片样式不用黑底深色块（[[owner]] 2026-11-11 明确要求）"))
for needle, label in [
    ("def auto_digest", "流水线有自动出纪要入口（进门免判定）"),
    ("def apply_intake", "流水线保留确认/重试出纪要入口"),
    ("def apply_exec_answer", "流水线有执行追问回答入口"),
    ("task_bridge.create_from_req", "批阅通过接回事项桥"),
    ("project_bridge.assign_session", "评审写项目归属"),
    ("intake_pending", "状态机用标记而非新状态"),
    ("dispatch_pending", "出纪要/等分流用标记挡住需求分析"),
    ("def handle_intake", "工作台保留重试出纪要接口"),
    ("def handle_task_to_req", "工作台有事项升级接口"),
    ("def md_to_print_html", "服务端有 Markdown 转打印 HTML"),
    ("def build_minutes_pdf", "服务端有 Edge 无头生成 PDF"),
    ("def _sync_minutes_title", "改标题同步纪要正文 H1"),
    ('"minutes_synced"', "标题同步结果回前端"),
]:
    ok(needle in src or needle in sv, label)

print("=== 8. 分流卡真渲染一次（node 实测，防字段缺失炸卡）===")
import re as _re  # noqa: E402
import subprocess as _sp  # noqa: E402
_js = "\n".join(_re.findall(r"<script[^>]*>(.*?)</script>", h, _re.S))
_a = _js.index("function pendDispatchCard(")
_b = _js.index("function pendReqCard(")
_probe = """
function esc(s){return String(s==null?"":s).replace(/[&<>"']/g,
  function(c){return {"&":"&amp;","<":"&lt;",">":"&gt;",'\\"':"&quot;","'":"&#39;"}[c];});}
%s
var full=pendDispatchCard({id:"REQ-1",title:"11月11日 讨论",created_at:"2026-11-11 11:00",
  dispatch:{doc_kind:"minutes",doc_kind_label:"会议纪要",file:"x_会议纪要.md",project_name:"GEO",
    items:[{no:"Q1",title:"改首页",route:"task",who:"ai",quote:"原文A"},
           {no:"Q2",title:"补问题库",route:"req",who:"",quote:"原文B"},
           {no:"Q3",title:"留档",route:"archive",who:"",quote:""}],
    labels:{archive:"只归档（留在纪要里）",task:"落事项（要人干）",req:"转需求（走完整流水线）"},
    assignee_options:[["","未指定"],["ai","让 AI 做（codex）"]]}});
var empty=pendDispatchCard({id:"REQ-2",title:"空纪要",dispatch:{items:[]}});
function eq(c,l){ if(!c){ console.error("FAIL "+l); process.exit(1); } }
eq(full.indexOf("Q3")>0,"三条条目都渲染出来了");
eq((full.match(/data-no=/g)||[]).length===3,"每条一张卡");
eq(full.indexOf("落事项")>0 && full.indexOf("转需求")>0,"三个去向都在");
eq(full.indexOf("on-task")>0 && full.indexOf("on-req")>0,"非归档条目有高亮");
eq(full.indexOf('data-act="dispatch_submit"')>0,"有确认分流按钮");
eq(full.indexOf('data-act="disp_view"')>0,"能当场看纪要全文");
eq(empty.indexOf("disp-item")<0,"没有条目时不渲染空列表");
eq(empty.indexOf('data-act="dispatch_submit"')>0,"没有条目也能整份归档");
eq(full.indexOf('data-act="edittitle"')>0,"分流卡标题可就地改");
console.log("DISPATCH_CARD_OK");
""" % _js[_a:_b]
_p = os.path.join(TMP, "_disp_probe.js")
open(_p, "w", encoding="utf-8").write(_probe)
_r = _sp.run(["node", _p], capture_output=True, text=True, encoding="utf-8")
ok(_r.returncode == 0 and "DISPATCH_CARD_OK" in (_r.stdout or ""),
   "分流卡 8 项 node 渲染实测通过" + (("｜" + (_r.stderr or "").strip()) if _r.returncode else ""))

print("=== 9. 事项卡真渲染一次（node 实测：升级按钮不许藏在来源条件里）===")
_a2 = _js.index("function renderTaskCard(")
_b2 = min(x for x in (_js.find("\nfunction ", _a2 + 10),
                      _js.find("\nasync function ", _a2 + 10)) if x > 0)
_probe2 = """
function esc(s){return String(s==null?"":s).replace(/[&<>"']/g,
  function(c){return {"&":"&amp;","<":"&lt;",">":"&gt;",'\\"':"&quot;","'":"&#39;"}[c];});}
var IU_COLOR={},ST_COLOR={},ASSIGNEE_NAME={};
function isClosed(){return false;} function daysLeft(){return null;}
function dueText(){return "";}
%s
function eq(c,l){ if(!c){ console.error("FAIL "+l); process.exit(1); } }
var manual=renderTaskCard({id:"t1",title:"手工事项",status:"进行中"});
eq(manual.indexOf('data-task-act="toreq"')>0,"手工事项（无来源需求）也有升级按钮");
var fromReq=renderTaskCard({id:"t2",title:"流水线事项",status:"进行中",source_req:"REQ-1",
  auto_created:true});
eq(fromReq.indexOf('data-task-act="toreq"')>0,"流水线事项未升级时有升级按钮");
eq(fromReq.indexOf("打开当时的产出")>0,"流水线事项带产出入口");
var up=renderTaskCard({id:"t3",title:"已升级",status:"进行中",upgraded_req:"REQ-9"});
eq(up.indexOf('data-task-act="toreq"')<0,"已升级的不再出升级按钮");
eq(up.indexOf("已升级为需求 REQ-9")>0,"已升级编号直接可见（手工事项升级后也能看到）");
eq(manual.indexOf('data-task-act="toreq"')>0 && manual.indexOf("tcard-upgrade")>0,
   "升级为需求常显，不藏在折叠菜单里");
eq(manual.indexOf('data-task-act="menu"')<0,"手工事项没有其它操作时不显示空菜单");
eq(manual.indexOf("展开全文")<0,"短文本不出展开按钮");
eq(fromReq.indexOf('data-task-act="undo"')>0,"撤销自动登记仍在菜单里");
eq(fromReq.indexOf('data-task-act="menu"')>0,"流水线事项才有 ⋯ 其它操作菜单");
var longNote=renderTaskCard({id:"t4",title:"长备注",status:"进行中",
  note:"来源纪要：REQ-20261111-143550 条目 Q1.1 分工：我自己做 原文出处：什么时候要？今天下午，他星期五走嘛，然后明天一天可能跟他过嘛。",
  progress:"纪要分流时登记，待安排"});
eq(longNote.indexOf('data-task-act="more"')>0,"长文本才出展开全文按钮");
eq(longNote.indexOf('class="tcard-note clamp2"')>0,"备注按 2 行截断");
var src=renderTaskCard({id:"t5",title:"短号",status:"进行中",source_req:"REQ-20261111-143550"});
eq(src.indexOf("REQ-…143550")>0 && src.indexOf('title="REQ-20261111-143550"')>0,
   "来源需求显示短号、完整号留在悬停");
eq(up.indexOf("tcard-actions")<0,"已升级且无来源需求时不留空操作区");
var stub=renderTaskCard({id:"t6",title:"占位",status:"待处理",progress:"待设计"});
eq(stub.indexOf('class="tcard-prog')<0,"占位进度不与状态标签重复显示");
var same=renderTaskCard({id:"t7",title:"同义",status:"待处理",progress:"待处理"});
eq(same.indexOf('class="tcard-prog')<0,"与状态同字的进度不显示");
var auto=renderTaskCard({id:"t8",title:"自动登记",status:"待处理",
  progress:"需求已自动登记，待分析确认"});
eq(auto.indexOf('class="tcard-prog')<0,"流水线自动登记语不冒充进展");
var real=renderTaskCard({id:"t9",title:"真进展",status:"进行中",
  progress:"找物联网问了，这个月啥功能也上不了，先挂着"});
eq(real.indexOf('class="tcard-prog')>0,"实质进展照常显示");
console.log("TASK_CARD_OK");
""" % _js[_a2:_b2]
_p2 = os.path.join(TMP, "_task_probe.js")
open(_p2, "w", encoding="utf-8").write(_probe2)
_r2 = _sp.run(["node", _p2], capture_output=True, text=True, encoding="utf-8")
ok(_r2.returncode == 0 and "TASK_CARD_OK" in (_r2.stdout or ""),
   "事项卡 node 渲染实测通过（常显按钮 / 进度去重 / 长文折叠）" + (("｜" + (_r2.stderr or "").strip()) if _r2.returncode else ""))

print("=== 10. 项目组拖拽排序（node 实测：手柄渲染 + moveProject 移动语义）===")
_a3 = _js.index("function renderGroup(")
_b3 = _js.index("function renderTaskCard(")
_a4 = _js.index("function moveProject(")
_b4 = _js.index("function bindGroupDrag(")
_probe3 = """
function esc(s){return String(s==null?"":s).replace(/[&<>"']/g,
  function(c){return {"&":"&amp;","<":"&lt;",">":"&gt;",'\\"':"&quot;","'":"&#39;"}[c];});}
var IU_COLOR={},ST_COLOR={},ASSIGNEE_NAME={};
var collapsed=new Set(), filterProject=null;
const NOGRP_ID="__nogrp__";
function isClosed(){return false;} function daysLeft(){return null;}
function dueText(){return "";} function renderTaskCard(){return "<div class=tcard></div>";}
%s
var state={projects:[{id:"a",name:"A"},{id:"b",name:"B"},{id:"c",name:"C"}],tasks:[]};
function save(){} function render(){}
%s
function eq(c,l){ if(!c){ console.error("FAIL "+l); process.exit(1); } }
var gh=renderGroup({id:"a",name:"A",proj:{id:"a",name:"A",status:"进行中"},items:[{id:"t1"}]});
eq(gh.indexOf('class="grp-grip"')>0 && gh.indexOf('data-grip="a"')>0,"项目组头渲染拖动手柄（带项目 id）");
eq(gh.indexOf("⠿ 拖动调整项目顺序")>0,"手柄提示写明可拖动排序");
var ng=renderGroup({id:NOGRP_ID,name:"未归属项目",proj:null,items:[{id:"t2"}]});
eq(ng.indexOf("grp-grip")<0,"未归属项目不出手柄（固定最后）");
eq(moveProject("a","c","after") && state.projects.map(p=>p.id).join()==="b,c,a","拖到 C 后面");
eq(moveProject("a","b","before") && state.projects.map(p=>p.id).join()==="a,b,c","拖到 B 前面");
eq(moveProject("b",null,"end") && state.projects.map(p=>p.id).join()==="a,c,b","拖到末尾（未归属/空白区）");
eq(moveProject("b","b","after")===false,"自拖不生效");
eq(moveProject("zzz","a","before")===false && state.projects.map(p=>p.id).join()==="a,c,b","非法 id 不动数据");
console.log("GROUP_DRAG_OK");
""" % (_js[_a3:_b3], _js[_a4:_b4])
_p3 = os.path.join(TMP, "_grp_probe.js")
open(_p3, "w", encoding="utf-8").write(_probe3)
_r3 = _sp.run(["node", _p3], capture_output=True, text=True, encoding="utf-8")
ok(_r3.returncode == 0 and "GROUP_DRAG_OK" in (_r3.stdout or ""),
   "项目组拖拽排序 node 实测通过（手柄渲染 / 前后移动 / 移到末尾 / 自拖与非法 id 防护）"
   + (("｜" + (_r3.stderr or "").strip()) if _r3.returncode else ""))

print(R("=== 11. 待阅卡「我只需要看这一份」（2026-11-18 [[owner]]：导读别抢正文位）==="))
# 后端口径：导读/总表是派生件，必读必须是交付目录里的正文档
import importlib.util as _iu  # noqa: E402
_wbfile = r"D:\WorkBuddy\个人工作台\workbench\serve.py"
_spec = _iu.spec_from_file_location("wb_serve_probe", _wbfile)
_smod = _iu.module_from_spec(_spec)
_spec.loader.exec_module(_smod)
_book = ["★先看我_一页纸验收导读.md", "报告/A 项目可行性评估.md",
         "报告/A 项目可行性评估.docx", "证据/原文溯源.md", "调研工具/对照表.md"]
ok(_smod._pick_must_read(_book) == "报告/A 项目可行性评估.md",
   "必读挑中真报告，不看导读")
ok(_smod._is_guide("★先看我_一页纸验收导读.md") and _smod._is_guide("00_决策摘要.md"),
   "导读/决策摘要识别为派生件")
ok(not _smod._is_guide("报告/A 项目可行性评估.md"), "正文档不误判成派生件")
ok(_smod._pick_must_read(["★先看我_一页纸验收导读.md"]) == "★先看我_一页纸验收导读.md",
   "整批只有导读时兜底它，不挑空")
ok(_smod._pick_must_read(["数据/报价清单.xlsx", "说明.txt"]).endswith(".xlsx"),
   "表格交付物也能当必读（不因扩展名挑空）")
# 前端：主文档独占绿框、导读降为小链接、其余文档折叠
_a5 = _js.index("function buildOutHtml(")
_b5 = _js.index("/* 批阅卡片：加载产出内容 */")
_probe4 = """
function esc(s){return String(s==null?"":s).replace(/[&<>"']/g,
  function(c){return {"&":"&amp;","<":"&lt;",">":"&gt;",'\\"':"&quot;","'":"&#39;"}[c];});}
%s
function eq(c,l){ if(!c){ console.error("FAIL "+l); process.exit(1); } }
function F(n,k,o){var f={name:n,path:"D:/x/"+n,bucket:k,preview:true,content:"#x"};
  for(var key in (o||{})) f[key]=o[key]; return f;}
var files=[F("★先看我_一页纸验收导读.md","read"),
  F("报告/A 项目可行性评估.docx","read",{preview:false}),
  F("报告/A 项目可行性评估.md","read"), F("调研工具/对照表.md","read"),
  F("证据/x.md","ref"), F("技术附件/gen.py","tech",{preview:false})];
var j={ok:true,files:files,guide:{total:6,read:4,ref:1,tech:1,
  must_read:"报告/A 项目可行性评估.md",guide_file:"★先看我_一页纸验收导读.md"}};
var r=buildOutHtml(j,{artifact_review:[{name:"报告/A 项目可行性评估.md",pass:true}]},"R1");
var green=r.body.slice(r.body.indexOf('class="out-guide"'),r.body.indexOf('class="out-more"'));
eq(green.indexOf("报告/A 项目可行性评估.md")>0,"绿框主位是真报告");
eq(green.indexOf("打开这份报告")>0,"绿框有大字打开按钮");
eq(green.indexOf("你要验收的只有这 1 份")>0,"绿框文案写明只看一份");
eq(green.indexOf("打开导读")>0 && green.indexOf("不是交付物本身")>0,"导读降为附注小链接");
eq(r.body.indexOf('class="out-more"')>0,"其余文档收进折叠区");
eq(r.body.indexOf("其余文档 3 份")>0,"折叠区数量=read4-主1-导读1+ref1");
eq(r.body.indexOf("out-sec-h")<0,"旧的平铺标题已去掉");
var r2=buildOutHtml({ok:true,files:[F("报告/B 评估.docx","read",{preview:false})],
  guide:{total:1,read:1,must_read:"报告/B 评估.docx"}},{},"R2");
eq(r2.body.indexOf("out-guide-path")>0 && r2.body.indexOf("/preview.html")<0,
  "Word 主文档给本地路径，不出死链");
var r3=buildOutHtml({ok:true,files:[F("a.py","tech",{preview:false})],guide:{}},{},"R3");
eq(r3.body.indexOf("a.py")>0,"没挑出必读时全清单兜底不丢文件");
var j4={ok:true,files:[F("报告/A 可行性评估.md","read")],
  guide:{total:1,read:1,must_read:"报告/A 可行性评估.md"},
  agent_trace:[{key:"reviewer",name:"④ 产出自检",role:"评审员",
    verdict:"第 3 轮仍卡在 1 份未达标，已转人工处理",
    basis:["逐份判定：通过 0 份 / 未通过 1 份",
           "主文档《报告/A 可行性评估.md》：未通过；依据：正文截断"],
    items:[{name:"报告/A 可行性评估.md",pass:false,issues:["正文截断"]}]}]};
var r4=buildOutHtml(j4,{},"R4");
eq(r4.body.indexOf("agent-trace")>0,"结果页渲染各 agent 关口折叠区");
eq(r4.body.indexOf("第 3 轮仍卡在 1 份未达标")>0,"自检判定结果直接写在摘要里");
eq(r4.body.indexOf("正文截断")>0,"自检依据（逐份 issues）可查");
eq(r4.body.indexOf("agent-role")>0,"关口角色名可见");
console.log("OUT_HTML_OK");
""" % _js[_a5:_b5]
_p4 = os.path.join(TMP, "_out_probe.js")
open(_p4, "w", encoding="utf-8").write(_probe4)
_r4 = _sp.run(["node", _p4], capture_output=True, text=True, encoding="utf-8")
ok(_r4.returncode == 0 and "OUT_HTML_OK" in (_r4.stdout or ""),
   "产出清单 node 渲染实测通过（主文档独占绿框 / 导读降级 / 其余折叠）"
   + (("｜" + (_r4.stderr or "").strip()) if _r4.returncode else ""))

print("=== 12. 技术附件不抢必读位 + 各 agent 关口留痕（2026-11-22）===")
_rid = "REQ-20991122-000001"
_od = os.path.join(TMP, "out_many")
os.makedirs(os.path.join(_od, "报告"), exist_ok=True)
os.makedirs(os.path.join(_od, "技术附件"), exist_ok=True)
open(os.path.join(_od, "★先看我_一页纸验收导读.md"), "w", encoding="utf-8").write("# 导读")
open(os.path.join(_od, "报告", "投标Agent方案.md"), "w", encoding="utf-8").write("# 方案正文")
for _i in range(47):
    open(os.path.join(_od, "技术附件", "f%02d.py" % _i), "w", encoding="utf-8").write("pass")
_s = {"id": _rid, "status": "待批阅", "title": "测试", "output_dir": _od,
      "output_files": ["报告/投标Agent方案.md"],
      "draft": {"交付物": "Word 方案", "验收标准": "正文完整、来源可核"},
      "ask_history": [{"round": 1, "questions": ["要什么？"], "answer": "完整方案"}],
      "executor": "codex", "self_review_round": 3,
      "review_issues_log": ["上轮正文截断"],
      "artifact_review": [
          {"name": "报告/投标Agent方案.md", "pass": False, "issues": ["正文截断"]},
          {"name": "★先看我_一页纸验收导读.md", "pass": True, "issues": []}],
      "verify_log": [{"q": "出处在哪？", "a": "见正文"}]}
os.makedirs(SESS, exist_ok=True)
json.dump(_s, open(os.path.join(SESS, _rid + ".json"), "w", encoding="utf-8"),
          ensure_ascii=False)
_j = serve.read_req_output(_rid)
ok(_j["guide"]["must_read"] == "报告/投标Agent方案.md",
   "47 个技术附件在前也不让导读抢必读位")
ok(any(x["name"] == "报告/投标Agent方案.md" and x["bucket"] == "read"
       for x in _j["files"]), "主报告没被 50 条封顶挤掉")
ok(len(_j["files"]) == 49, "清单仍按 50 条封顶（2 人读 + 47 技术附件）")
ok(not any(x["name"].startswith("技术附件") and x["bucket"] == "read"
           for x in _j["files"]), "技术附件仍归 tech 档")
_at = _j["agent_trace"]
ok([x["key"] for x in _at] == ["analyst", "executor", "reviewer", "verifier"],
   "只展示真留痕的关口，没跑过的不编")
_rv = next(x for x in _at if x["key"] == "reviewer")
ok("第 3 轮" in _rv["verdict"] and "1 份未达标" in _rv["verdict"],
   "自检判定结果写明轮次与未达标份数")
ok(any("正文截断" in b for b in _rv["basis"]), "自检依据带具体问题")
ok(_rv["items"][0]["name"] == "报告/投标Agent方案.md", "主文档判定的证据排最前")

shutil.rmtree(TMP, ignore_errors=True)
print("\n全部通过：%d 项" % PASS[0])
