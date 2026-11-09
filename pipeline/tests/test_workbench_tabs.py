# -*- coding: utf-8 -*-
"""工作台四页卡 + 追问轮次 + 回答后流转提示（2026-11-07 17:14 老黄）。

隔离临时目录，不碰真实 pending_review.json / 需求会话 / 飞书群。
用法：python test_workbench_tabs.py
"""
import json
import os
import re
import subprocess
import sys
import tempfile

BASE = os.path.dirname(os.path.abspath(__file__))
WORKBENCH_DIR = r"D:\WorkBuddy\个人工作台\workbench"
sys.path.insert(0, BASE)
sys.path.insert(0, WORKBENCH_DIR)

import watcher  # noqa: E402

pushed = []
watcher.feishu_push = lambda t: pushed.append(t)
watcher.log = lambda t: None

import demand_agent as da  # noqa: E402
import serve  # noqa: E402

TMP = tempfile.mkdtemp(prefix="wb_tabs_")
PENDING = os.path.join(TMP, "pending_review.json")
da.WORKBENCH_PENDING = PENDING
serve.PENDING = PENDING

PASS = [0]


def ok(cond, label):
    assert cond, "FAIL: " + label
    PASS[0] += 1
    print("  OK  " + label)


def items():
    with open(PENDING, encoding="utf-8") as f:
        return json.load(f).get("items", [])


def card(rid):
    return next((x for x in items() if x.get("id") == rid), None)


def session(rid="REQ-20261107-TAB01", status="asking", **kw):
    s = {"id": rid, "status": status, "title": "四页卡测试需求",
         "source_file": "claw_待归属_测试录音.m4a", "project": "超哥需求",
         "round": 2, "questions": ["这份要出纪要还是待办？", "截止时间按哪版？"],
         "material": "[00:12] 说话人1：这里讨论一下纪要的口径。\n[03:40] 说话人2：下周三之前给。",
         "material_gap": "", "output_dir": None,
         "draft": {"背景": "录音里提到要做一份汇报", "要做的事": "按原文整理",
                   "交付物": "一页纪要", "验收标准": "老黄点头"},
         "history": []}
    s.update(kw)
    return s


def answered(s, route="minutes", at="2026-11-07 17:15", rnd=2):
    s["answer_count"] = 1
    s["last_answer_at"] = at
    s["last_answer_route"] = route
    s["last_answer_round"] = rnd
    s["last_answer_source"] = "workbench"
    return s


print("=== 1. 三类卡片与四个页卡一一对应 ===")
da._sync_workbench(session("REQ-A", status="asking", round=1), "req_ask")
da._sync_workbench(session("REQ-B", status="ready"), "req_review")
da._sync_workbench(session("REQ-C", status="待批阅"), "approval", ["产出.md", "附件.csv"])
by = {x["id"]: x["kind"] for x in items()}
ok(by == {"REQ-A": "req_ask", "REQ-B": "req_review", "REQ-C": "approval"},
   "追问 / 待审 / 待阅三种 kind 都落盘")
ok(len(serve.load_pending()["items"]) == 3, "serve 数据层三种卡全放行（不再屏蔽 approval）")
ok(card("REQ-C")["output_files"] == ["产出.md", "附件.csv"], "待阅卡带产出文件清单")
ok(card("REQ-A")["round"] == 1 and card("REQ-C")["req_status"] == "待批阅", "轮次与会话状态同步")

print("=== 2. 回答追问生成的卡必须自证来路（老黄 17:14：不然会懵） ===")
s = answered(session("REQ-D", status="ready", round=2), "minutes")
da._sync_workbench(s, "req_review")
d = card("REQ-D")
ok(d.get("from_ask") is True, "打了 from_ask 标记")
ok(d.get("route_label") == "直接出会议纪要", "带上老黄判定的类型")
ok(d.get("answer_round") == 2 and d.get("answered_at") == "2026-11-07 17:15", "带上回答轮次与时间")
ok("第 2 轮追问的回答" in d["transition_note"], "来路文案说清是第几轮回答生成的")
ok("确认后才开工" in d["transition_note"], "明确不会自动开工")
ok(bool(d.get("generated_at")), "带生成时间，前端可标「刚刚生成」")

print("=== 3. 没经过追问的素材不冒充「由回答生成」 ===")
s2 = session("REQ-E", status="ready")
da._sync_workbench(s2, "req_review")
e = card("REQ-E")
ok(not e.get("from_ask") and not e.get("transition_note"), "普通需求稿不带流转标记")
ok("route_label" not in e and "answered_at" not in e, "不留上一次的脏字段")

print("=== 4. 同一条换环节时旧标记会被清掉 ===")
da._sync_workbench(session("REQ-D", status="ready"), "req_review")
ok(not card("REQ-D").get("from_ask"), "无回答元信息时旧来路不会残留")
s3 = answered(session("REQ-D", status="待批阅", round=2), "summary")
da._sync_workbench(s3, "approval", ["产出.md"])
ap = card("REQ-D")
ok(ap["kind"] == "approval" and ap.get("from_ask") is True, "待阅卡也能带上来路")
ok("这份产出来自" in ap["transition_note"], "待阅卡用产出专用文案")
ok("确认后才开工" not in ap["transition_note"], "待阅卡不写需求确认的话术")

print("=== 5. apply_answer 记录回答元信息 ===")
cur = session("REQ-F", status="asking", round=3)
da._load = lambda rid: cur
da._save = lambda x: None
da._start_analysis_worker = lambda rid: True
da._run_round = lambda s: s
pushed.clear()
da.apply_answer("REQ-F", "1. 一页；2. 按 11 月版", source="workbench",
                background=True, route="extract")
ok(cur["answer_count"] == 1, "回答次数累计")
ok(cur["last_answer_route"] == "extract" and cur["last_answer_round"] == 3,
   "记住判定的类型与追问轮次")
ok(bool(cur["last_answer_at"]) and cur["last_answer_source"] == "workbench", "记住时间与来源")
ok(any("待审队列" in t or "追问队列" in t for t in pushed), "飞书状态同步点明目标页卡")

print("=== 6. 判「出纪要」时同步生成待审卡且带流转说明 ===")
cur2 = session("REQ-G", status="asking", round=1)
da._load = lambda rid: cur2
da.apply_answer("REQ-G", "只要一份会议纪要", source="workbench", route="minutes")
g = card("REQ-G")
ok(g["kind"] == "req_review" and g["status"] == "pending", "生成需求确认卡")
ok(g.get("from_ask") is True and "确认后才开工" in g["transition_note"], "卡上自带来龙去脉")
ok(any("由你刚才的回答生成" in t and "待审队列" in t for t in pushed),
   "飞书回执也说明这张卡的来路")

print("=== 7. 产出文件名只收可阅读的正文 ===")
out = os.path.join(TMP, "out")
os.makedirs(out, exist_ok=True)
for n in ("_原始素材.md", "_执行日志_round1.txt", "纪要.md", "数据.csv"):
    open(os.path.join(out, n), "w", encoding="utf-8").write("x")
ok(da._output_names(out) == ["数据.csv", "纪要.md"], "下划线内部文件不算产出（按文件名排序）")
ok(da._output_names(os.path.join(TMP, "不存在")) == [], "目录不存在不炸")

print("=== 8. 前端四页卡结构（静态检查） ===")
html = open(os.path.join(WORKBENCH_DIR, "dashboard.html"), encoding="utf-8").read()
for tab, label in (("ask", "追问队列"), ("review", "待审队列"),
                   ("tasks", "事项管理"), ("read", "待阅队列")):
    ok('data-tab="%s"' % tab in html and label in html, "第 %s 页卡存在：%s" % (tab, label))
for el in ("tabAskCount", "tabReviewCount", "tabTaskCount", "tabReadCount",
           "tabAskPlus", "taskPanel", "askRounds", "pendEmpty", "pendTitle"):
    ok('id="%s"' % el in html, "关键容器 %s 存在" % el)
ok("function tabOf(it)" in html and "function setTab(tab)" in html, "分流与切页函数齐全")
ok("function renderAskGroups" in html and "function renderRoundBar" in html, "轮次分组与筛选函数齐全")
ok("wb-round-badge" in html and "第 ${rnd} / ${rndMax} 轮" in html,
   "卡片上有第 N / 3 轮徽章（含轮次上限）")
ok("wb-from-ask" in html and "it.transition_note" in html, "由回答生成的卡显示来龙去脉")
ok("function addFlow" in html and "flowWrap" not in html and "wb-flow-item" not in html,
   "流转横幅展示整体移除，只留 addFlow 数据记录")
ok("data-flow-go" not in html and "data-flow-ack" not in html,
   "横幅跳转/知道了按钮随展示一起移除")
ok("wb-tab-plus" in html and 'id="tabAskPlus"' in html, "页卡角标带 +N 新增标占位")

print("=== 9. 回答后不自动跳页卡，只提示 ===")
m = re.search(r"async function pendSubmitAnswer\(.*?\n\}", html, re.S)
ok(bool(m), "找到回答提交函数")
body = m.group(0)
ok("addFlow(id,route)" in body, "提交后写一条流转记录")
ok("setTab(" not in body, "提交后不自动切换页卡（避免页面突然变身）")
ok("页面不跳转" in body, "提示文案明说不跳页")
ok("function renderFlows" not in html and "renderFlows();" not in html,
   "流转横幅渲染函数与调用已全部去掉")
ok(".filter(isFresh).length" in html and '"+"+freshN' in html,
   "角标总数后按新鲜卡数显示 +N")

print("=== 10. 排版硬规则：不出现横向滚动条 ===")
ok("html,body{max-width:100%;overflow-x:hidden;}" in html, "根容器禁止横向滚动")
ok("word-break:break-word;overflow-wrap:anywhere" in html, "正文自动换行")
ok(".wb-tabs{display:flex;flex-wrap:wrap;" in html, "页卡栏窄屏自动换行")
ok("minmax(min(280px,100%),1fr)" in html, "自适应网格不撑破容器")

print("=== 11. JS 纯函数行为（node 实测分流/轮次/新卡判定） ===")
js = "\n".join(re.findall(r"<script[^>]*>(.*?)</script>", html, re.S))
start = js.index("function tabOf(it){")
end = js.index("function setTab(tab){")
pure = js[start:end]
now = __import__("datetime").datetime.now()
fresh = now.strftime("%Y-%m-%d %H:%M")
old = (now - __import__("datetime").timedelta(hours=2)).strftime("%Y-%m-%d %H:%M")
probe = """
let seenTabs={};
%s
function eq(a,b,l){ if(a!==b){ console.error("FAIL "+l+" got "+a+" want "+b); process.exit(1); } }
eq(tabOf({kind:"req_ask"}),"ask","追问卡→追问队列");
eq(tabOf({kind:"approval"}),"read","产出卡→待阅队列");
eq(tabOf({kind:"req_review"}),"review","需求稿→待审队列");
eq(tabOf({}),"review","旧草稿兜底→待审队列");
eq(roundOf({round:3}),3,"第3轮");
eq(roundOf({round:0}),1,"轮次0兜底成1");
eq(roundOf({}),1,"没轮次兜底成1");
eq(isFresh({generated_at:"%s"}),true,"半小时内算刚刚生成");
eq(isFresh({created_at:"%s"}),false,"两小时前不算新卡");
eq(recentSeen("ask"),false,"没看过时角标可高亮");
console.log("JS_BEHAVIOR_OK");
""" % (pure, fresh, old)
p = os.path.join(TMP, "probe.js")
open(p, "w", encoding="utf-8").write(probe)
r = subprocess.run(["node", p], capture_output=True, text=True, encoding="utf-8")
ok(r.returncode == 0 and "JS_BEHAVIOR_OK" in (r.stdout or ""),
   "分流/轮次/新卡判定 9 项 node 实测通过" + (("｜" + r.stderr.strip()) if r.returncode else ""))

print("\n全部通过：%d 项" % PASS[0])
