# -*- coding: utf-8 -*-
"""追问队列七条优化（2026-11-07 17:37 老黄）回归单测。

覆盖：① 分部分概要 ③ 补充后更新要点 ⑤ 历轮问答/类型变更/红色星标
      ⑥ 3 轮上限 + 每轮 5 问 ⑦ 回答附件入库
      ② 来源原件与标题编辑 ④ 展开原文不再被轮询冲掉（前端结构 + 状态常量）
隔离临时目录，不碰真实 pending_review.json / 需求会话 / 飞书群。
用法：python test_ask_refine.py
"""
import base64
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

import material_brief as mb  # noqa: E402
import demand_agent as da  # noqa: E402
import serve  # noqa: E402

TMP = tempfile.mkdtemp(prefix="wb_refine_")
PENDING = os.path.join(TMP, "pending_review.json")
SESS = os.path.join(TMP, "需求会话")
SUPP = os.path.join(TMP, "补充素材")
os.makedirs(SESS, exist_ok=True)
os.makedirs(SUPP, exist_ok=True)
with open(PENDING, "w", encoding="utf-8") as f:
    json.dump({"items": []}, f, ensure_ascii=False)
da.WORKBENCH_PENDING = PENDING
da.SESSION_DIR = SESS
da.SUPPLEMENT_DIR = SUPP
serve.PENDING = PENDING

PASS = [0]
MAT = "\n".join([
    "[00:01] 说话人0：今天咱们把人力资源系统的需求先过一下，背景是集团要求各部门数字化",
    "[00:20] 说话人1：要选人育人用人留人淘汰人五个维度，功能清单要列出来",
    "[01:05] 说话人0：演示数据不能是真的生产数据，用构造数据做展示",
    "[01:40] 说话人1：决定下周三之前把功能清单发给超哥确认，负责人是小李",
    "[02:10] 说话人0：获客系统的主动搜还要再定，风险是数据来源没确认",
    "[02:40] 说话人1：另外培训时间没定，是不是先只做人力资源部门也要再确认",
])


def ok(cond, label):
    assert cond, "FAIL: " + label
    PASS[0] += 1
    print("  OK  " + label)


def items():
    with open(PENDING, encoding="utf-8") as f:
        return json.load(f).get("items", [])


def card(rid):
    return next((x for x in items() if x.get("id") == rid), None)


def session(rid="REQ-20261107-REF01", **kw):
    s = {"id": rid, "status": "asking", "title": "追问优化测试",
         "source_file": "2026年11月04日 14点11分.m4a", "project": "需求流水线",
         "round": 1, "questions": ["五个维度具体有哪些功能？", "培训时间定在哪天？"],
         "material": MAT, "material_gap": "", "output_dir": None,
         "draft": {}, "history": [], "ask_history": [],
         "created_at": "2026-11-07 17:30"}
    s.update(kw)
    return s


print("=== 1. 分部分概要（老黄第 1 条：不铺原文，给几个部分几个小点）===")
b = mb.build_brief(MAT, "会议.m4a", ["五个维度有哪些功能？"])
ol = b["outline"]
ok(1 <= len(ol) <= mb.OUTLINE_MAX_PARTS, "概要分 1-4 个部分")
ok(all(1 <= len(p["points"]) <= mb.OUTLINE_MAX_POINTS for p in ol),
   "每部分 1-3 个小点")
ok(all(p.get("part") for p in ol), "每个部分都有标题")
ok(all(all(pt.get("text") for pt in p["points"]) for p in ol), "每个小点都有概要文本")
ok(all(len(pt["text"]) <= 70 for p in ol for pt in p["points"]), "小点是短句，不铺整段原文")
ok(all(mb.validate_quote(pt["quote"], MAT) for p in ol for pt in p["points"] if pt.get("quote")),
   "每条概要都带能在原文核对的连续引句")
ok(b["outline_mode"] == "rule", "无模型归纳时纯规则层也能出概要")
ok(len(b["read_points"]) == 6, "原文直出仍保留，供折叠核对")
ok("分部分" in b["note"] or "概要" in b["note"], "说明文案改为概要口径")

print("=== 2. 模型归纳的概要：引句必须核对，全错要退回规则层 ===")
good = {"内容概要": [{"部分": "会议主题",
                   "点": [{"点": "讨论人力资源五个维度", "原文": "要选人育人用人留人淘汰人五个维度，功能清单要列出来"}]}]}
bg = mb.build_brief(MAT, "会议.m4a", [], good)
ok(bg["outline_mode"] == "llm" and bg["outline_checked"] >= 1, "引句核对通过走模型概要")
ok(bg["outline"][0]["points"][0]["checked"] is True, "该条标已核对原文")
bad = {"内容概要": [{"部分": "瞎编", "点": [{"点": "编的内容", "原文": "原文里根本没有这一句"}]}]}
bb = mb.build_brief(MAT, "会议.m4a", [], bad)
ok(bb["outline_mode"] == "rule", "引句全对不上时整份退回规则层，不拿推测当事实")
mixed = {"内容概要": [{"部分": "混合", "点": [
    {"点": "真的读到", "原文": "决定下周三之前把功能清单发给超哥确认"},
    {"点": "没核对上", "原文": "这句原文里不存在"}]}]}
bm = mb.build_brief(MAT, "会议.m4a", [], mixed)
pts = bm["outline"][0]["points"]
ok(pts[0]["checked"] is True and pts[1]["checked"] is False, "单条引句对不上只标该条，不伪装已读")
ok(pts[1]["src"] == "AI 归纳·引句未核对", "未核对条有明确标识")
ok(mb.validate_quote(" 要选人育人用人 ", MAT) is True, "引句核对忽略空白差异")
ok(mb.validate_quote("太短", MAT) is False, "过短引句不算核对通过")

print("=== 3. 补充后更新要点（老黄第 3 条）===")
hist = [
    {"round": 1, "questions": ["五个维度有哪些功能？"],
     "answer": "1. 五个维度先只做人力资源部门\n2. 演示数据用构造数据，不用真生产数据",
     "answer_at": "11-07 16:58", "route": "extract"},
    {"round": 2, "questions": ["培训时间？"],
     "answer": "1. 培训时间定在下周三", "answer_at": "11-07 17:20", "route": "minutes"},
]
ups = mb.answer_updates(hist)
ok(len(ups) == 3 and all(u["text"] for u in ups), "历轮回答抽成要点")
ok([u["round"] for u in ups][:2] == [1, 1], "要点标明来自第几轮")
ok(any("人力资源部门" in u["text"] for u in ups), "第 1 轮补充内容在要点里")
ok(any("下周三" in u["text"] for u in ups), "第 2 轮补充内容也在要点里")
ok(len(mb.answer_updates([{"round": 1, "answer": "；".join("第%d条内容" % i for i in range(20))}])) <= 8,
   "要点总量有上限，不会刷屏")
bh = mb.build_brief(MAT, "会议.m4a", [], None, hist)
ok(bh["outline_updated_round"] == 2, "概要标记已更新到第 2 轮补充")
last = bh["outline"][-1]
ok(last.get("from_answers") is True and "补充" in last["part"], "最后一块是补充后新增/确认要点")
ok(all(pt["checked"] for pt in last["points"]), "补充要点来源是老黄回答，标可信")
bs = mb.brief_for_session(session(ask_history=hist))
ok(bs["outline_updated_round"] == 2, "会话生成速览会带上 ask_history")

print("=== 4. 追问 3 轮 / 每轮 5 问硬规则（老黄第 6 条）===")
ok(da.MAX_ROUNDS == 3, "最多 3 轮追问")
ok(da.MAX_QUESTIONS == 5, "每轮最多 5 个问题")
A = da.ANALYST_SYSTEM
ok("最多追问 3 轮" in A and "最多 5 个问题" in A, "提示词写明两条上限")
ok("第 3 轮是最后一轮" in A, "提示词点明最后一轮")
ok("不许再开第 4 轮" in A, "提示词禁止第 4 轮追问")
ok("内容概要" in A and "分 3-4 个部分" in A, "提示词要求输出分部分概要")
ok("概要必须体现这些补充" in A, "提示词要求按补充更新概要")
ok("questions **只能是字符串数组**" in A, "questions 类型硬规则仍在（防 [object Object]）")

# _run_round：每轮截断到 5 问；第 4 轮强制出稿
old_llm, old_save = da._llm, da._save
da._save = lambda s: s
six_q = [f"第{i}个拿不准的问题是什么？" for i in range(1, 9)]
da._llm = lambda sys_, usr, timeout=120: json.dumps(
    {"complete": False, "title": "轮次上限测试", "project": "需求流水线",
     "draft": {"背景": "b", "要做的事": "t", "交付物": "d", "验收标准": "a"},
     "questions": six_q, "brief": {}}, ensure_ascii=False)
s3 = session(round=0)
r3 = da._run_round(s3)
ok(len(r3["questions"]) == 5, "模型给了 8 问，代码层截到 5 问")
ok(r3["status"] == "asking", "第 1 轮仍是追问")
s4 = session(round=3, status="analyzing")
r4 = da._run_round(s4)
ok(r4["status"] == "ready" and r4["questions"] == [],
   "第 4 轮不再追问，强制出需求稿")
ok(any("追问上限" in p or "最后一轮" in p for p in pushed),
   "到轮次上限时飞书明确告知停止追问、由老黄拍板")
ok(any("分部分概要" in p for p in pushed), "飞书推送改成分部分概要，不再铺原文摘句")
da._save = old_save
da._llm = old_llm

print("=== 5. 历轮问答台账 + 上次类型带入/变更（老黄第 5 条）===")
s = session()
da.record_questions(s)
ok(s["ask_history"][0]["questions"] == s["questions"], "本轮问题写进台账")
da.record_questions(s)
ok(len(s["ask_history"]) == 1, "同一轮重跑不重复追加")
rec = da.record_answer(s, "1. 先做人力资源部门", "extract", "workbench")
ok(rec["answer"] and rec["route"] == "extract" and rec["source"], "回答/类型/来源都留档")
ok(rec["route_prev"] == "" and rec["route_changed"] is False, "首轮没有上一轮类型，不算变更")
s["round"] = 2
s["questions"] = ["培训时间定在哪天？"]
da.record_questions(s)
rec2 = da.record_answer(s, "1. 改判：只要一份纪要", "minutes", "workbench")
ok(rec2["route_prev"] == "extract", "第 2 轮能查到上一轮选的 extract")
ok(rec2["route_changed"] is True, "本轮由 extract 改成 minutes 标为变更")
ok(s["last_route_changed"] is True and s["prev_answer_route"] == "extract",
   "会话上也记录变更，供工作台/飞书同步")
s["round"] = 3
s["questions"] = ["还有别的吗？"]
da.record_questions(s)
rec3 = da.record_answer(s, "按上一轮来", "minutes", "workbench")
ok(rec3["route_prev"] == "minutes" and rec3["route_changed"] is False,
   "沿用上一轮类型不算变更")
ok([x["round"] for x in s["ask_history"]] == [1, 2, 3], "台账按轮次排序完整")

da._sync_workbench(s, "req_ask")
c = card(s["id"])
ok(c["round_max"] == 3, "卡片上带轮次上限")
ok(len(c["ask_history"]) == 3, "卡片带完整历轮问答，前端能翻上下文")
ok(c["prev_route"] == "minutes" and c["route_changed"] is False,
   "卡片带上一轮类型与变更标记")
ok(c["ask_history"][0]["answer"], "卡片上能看到自己上一轮怎么答的")
ok([x.get("route") for x in s["ask_history"]] == ["extract", "minutes", "minutes"],
   "台账记下每轮各自选的类型（前端「前几轮你定的」数据源）")
da_src = open(da.__file__, encoding="utf-8").read()
ok('s["last_answer_route"] = route' in da_src
   and 'route or "extract"' not in da_src,
   "route 只留痕，空值不再默认 extract（铁律）")
ok('route = s.get("last_answer_route") or s.get("route") or ""' in da_src,
   "出卡/出稿取最后一轮提交的处理类型")
s2 = session(rid="REQ-TEST-PREVROUTE", round=1)
da.record_questions(s2)
da.record_answer(s2, "先提取需求", "extract", "workbench")
s2["round"] = 2
s2["questions"] = ["第二轮问题"]
da.record_questions(s2)
da._sync_workbench(s2, "req_ask")
c2 = card(s2["id"])
ok(c2["prev_route"] == "extract",
   "新一轮追问卡的「上一轮类型」取最近已答轮（下拉默认带入）")

print("=== 6. 回答里贴图片/上传文件（老黄第 7 条）===")
sa = session(rid="REQ-20261107-REF02", round=2)
txt = "这是一份补充要点：交付物只要一页纪要".encode("utf-8")
att = [{"name": "../逃逸/补充.txt", "data": base64.b64encode(txt).decode()}]
note = da.save_answer_attachments(sa, att)
ok("读到" in note and "并入原文" in note, "文本附件读到正文并入会话素材")
ok("这是一份补充要点" in sa["material"], "下一轮分析真能读到附件正文")
ok("【附件正文·已读取】" in sa["material"], "标记已读，可自动销同名附件缺口")
ok(len(sa["answer_attachments"]) == 1, "附件入库留审计")
saved_path = sa["answer_attachments"][0]["path"]
ok(os.path.dirname(saved_path) == os.path.join(SUPP, sa["id"]),
   "文件名被清洗，防路径穿越（只落在本需求目录下）")
ok(os.path.basename(saved_path) == "补充.txt", "basename 生效，未写出目录")
ok(not os.path.exists(os.path.join(SUPP, "逃逸")), "没有在上级目录产生文件")

bad_atts = [
    {"name": "木马.exe", "data": base64.b64encode(b"x").decode()},
    {"name": "坏数据.txt", "data": "不是base64!!!"},
    {"name": "超大.txt", "data": base64.b64encode(b"x" * (da.ANSWER_ATT_MAX + 1)).decode()},
]
note2 = da.save_answer_attachments(sa, bad_atts)
ok("不支持的格式" in note2 and "内容损坏" in note2 and "超过 10MB" in note2,
   "非法扩展名/坏 base64/超限文件都明确拒绝并告知")
ok(len(sa["answer_attachments"]) == 1, "非法附件没有污染审计记录")

orig_read = watcher.read_text
watcher.read_text = lambda p: ""
note3 = da.save_answer_attachments(sa, [{"name": "读不出.png",
                                        "data": base64.b64encode(b"\x89PNG").decode()}])
watcher.read_text = orig_read
ok("正文未读到" in note3 and "未核实" in note3, "OCR 读不到时明确标未核实，不假装读过")
ok("未核实（附件正文未收到）" in sa["material"], "素材里写明相关结论不得推断")
ok(sa["answer_attachments"][-1]["read"] is False, "审计里标 read=False")

print("=== 7. 后端接口：附件透传 / 标题编辑 ===")
s5 = session(rid="REQ-20261107-REF03", status="asking")
da._save(s5)
da._start_analysis_worker = lambda rid: True
out = serve.handle_answer({"id": s5["id"], "answer": "1. 补充内容",
                           "route": "extract", "attachments": att})
ok(out["ok"] and out["attachments"] == 1, "handle_answer 把附件透传给流水线")
s5b = da._load(s5["id"])
ok("这是一份补充要点" in s5b["material"], "附件正文真的进了会话素材")
ok(s5b["ask_history"][0]["answer"].startswith("1. 补充内容"), "回答也记进问答台账")
ok(any("补充附件已入库" in p for p in pushed), "飞书状态同步说明附件已入库")
try:
    serve.handle_answer({"id": s5["id"], "answer": "", "route": "",
                         "attachments": [{}] * 9})
    ok(False, "超过 8 个附件应被拒")
except ValueError as e:
    ok("最多带 8 个" in str(e), "超过 8 个附件明确报错")

# 标题编辑：只改标题，不动状态，不重跑模型
da._sync_workbench(s5b, "req_ask")
r = serve.handle_req_title({"id": s5["id"], "title": "11-04 人力资源五个维度（超哥）"})
ok(r["ok"] and r["title"] == "11-04 人力资源五个维度（超哥）", "标题保存成功")
ok(da._load(s5["id"])["title"] == r["title"], "会话档案标题同步更新")
ok(card(s5["id"])["title"] == r["title"], "工作台卡片标题同步更新")
ok(da._load(s5["id"])["status"] == s5b["status"], "改标题不改状态")
ok(da._load(s5["id"])["title_edited_by"] == "老黄", "记录是老黄手动改的标题")

print("=== 8. 前端结构：概要 / 红星 / 历史 / 附件 / 展开状态保持 ===")
html = open(os.path.join(WORKBENCH_DIR, "dashboard.html"), encoding="utf-8").read()
ok('class="wb-star"' in html and ".wb-star" in html, "必填项有红色星标（样式+标记）")
ok('id="noteHistory"' in html and "noteHistoryHtml" in html, "回答弹窗有历轮问答区")
ok('id="noteRoutePrev"' in html and 'id="noteRouteChange"' in html,
   "回答弹窗显示上次选项与变更提示")
ok('id="noteAttWrap"' in html and 'id="noteAttFile"' in html, "回答弹窗有附件选择入口")
ok("clipboardData" in html and "addNoteFiles" in html, "回答框支持 Ctrl+V 贴图")
ok("pend-outline" in html and "我从原件里读到了什么" in html, "卡片上是分部分概要")
ok("来源原件" in html and "pend-title-edit" in html, "来源原件醒目 + 就地改标题")
ok("restoreRawPanels" in html and "_rawOpen" in html,
   "展开状态持久化，轮询重绘后恢复（第 4 条 bug 修复）")
ok("force||changed" in html, "数据没变时轮询不重绘列表")
ok("round_max" in html and "每轮最多 5 问" in html, "卡片显示 3 轮上限与 5 问规则")
ok("overflow-wrap:anywhere" in html and "min-width:0" in html,
   "新增样式遵守不横向溢出规则")
ok("white-space:nowrap" not in html.split("/* ===== 17:37")[1],
   "新增样式没用 nowrap 撑破容器")
ok("attachments:atts" in html, "提交回答时把附件一起发上去")
ok('"/api/req_title"' in html, "标题编辑有后端接口")
ok("最终处理方式以最后一轮的提交为准" in html and "前几轮你定的处理方式" in html,
   "回答框明示前几轮决定与「最终以最后一轮为准」规则")
ok("makeModalDraggable" in html and "setPointerCapture" in html,
   "所有弹窗可拖动（鼠标+触屏）")
ok("modal-drag-handle" in html and "_dragReset" in html,
   "弹窗拖动把手 + 每次打开自动归位")

js = "\n".join(re.findall(r"<script[^>]*>(.*?)</script>", html, re.S))
jsf = os.path.join(TMP, "dash.js")
with open(jsf, "w", encoding="utf-8") as f:
    f.write(js)
r = subprocess.run(["node", "--check", jsf], capture_output=True, text=True)
ok(r.returncode == 0, "dashboard.html 内联 JS 语法通过")

print("=== 9. 分工下拉加「让 AI 做（workbuddy）」（2026-11-08）===")
ok('value="workbuddy">让 AI 做（workbuddy）' in html, "工作台分工下拉有 workbuddy 选项")
rev = open(os.path.join(WORKBENCH_DIR, "review.html"), encoding="utf-8").read()
ok('["workbuddy", "让 AI 做（workbuddy）"]' in rev, "只读页分工下拉同样有 workbuddy")
ok("run_workbuddy_exec" in da_src and "WORKBUDDY_EXEC_SYSTEM" in da_src,
   "workbuddy 执行器：内置模型直接出稿函数齐全")
ok('if executor == "workbuddy":' in da_src, "dispatch 对 workbuddy 不查 codex/dsh CLI")
ok('if s.get("executor") == "workbuddy":' in da_src, "执行同步分支路由 workbuddy 出稿")
ok('elif executor not in ("codex", "dsh", "workbuddy"):' in da_src,
   "飞书「ai|dsh」的 executor 参数不再被 assignment 覆盖（老 bug 修复）")

# 功能：run_workbuddy_exec 打桩 _llm 出稿
wb_out = os.path.join(TMP, "wb_out")
os.makedirs(wb_out, exist_ok=True)
with open(os.path.join(wb_out, "_原始素材.md"), "w", encoding="utf-8") as f:
    f.write("[00:01] 说话人0：决定下周三之前发功能清单，负责人小李\n")
old_llm2 = da._llm
captured = {}


def fake_llm(sys_, usr, timeout=120):
    captured["sys"], captured["usr"], captured["timeout"] = sys_, usr, timeout
    return "```markdown\n# 交付物\n正文内容\n```"


da._llm = fake_llm
s9 = {"id": "REQ-20261108-WB01", "output_dir": wb_out, "title": "workbuddy出稿测试",
      "draft": {"背景": "b", "要做的事": "t", "交付物": "d", "验收标准": "a"}}
da.run_workbuddy_exec(s9)
ok(os.path.isfile(os.path.join(wb_out, "交付物.md")), "产出写到交付物.md")
txt = open(os.path.join(wb_out, "交付物.md"), encoding="utf-8").read()
ok(txt.startswith("# 交付物") and "```" not in txt, "模型代码围栏剥掉，正文落盘")
ok("逐条原文全文" in captured["usr"] and "决定下周三" in captured["usr"],
   "逐条原文全文随 prompt 给足，不靠模型翻文件")
ok(captured["timeout"] == 600, "出稿调用放宽超时到 600 秒")
ok(os.path.isfile(os.path.join(wb_out, "_执行日志.txt")), "workbuddy 出稿留执行日志")
s9m = {"id": "REQ-20261108-WB02", "output_dir": wb_out, "title": "纪要",
       "route": "minutes", "minutes_spec": True,
       "draft": {"背景": "b", "要做的事": "t", "交付物": "d", "验收标准": "a"}}
da.run_workbuddy_exec(s9m)
ok(os.path.isfile(os.path.join(wb_out, "会议纪要.md")), "判纪要的单子写会议纪要.md")
da._llm = old_llm2

# 功能：apply_review 分工路由（含飞书 executor 参数修复）
old_disp = da.dispatch
got = {}
da.dispatch = lambda s, executor="codex": got.update(executor=executor) or s
s9r = session(rid="REQ-20261108-WB03", status="ready")
da._save(s9r)
da.apply_review("REQ-20261108-WB03", "通过", assignment="workbuddy")
ok(got.get("executor") == "workbuddy", "分工选 workbuddy → workbuddy 执行器")
da.apply_review("REQ-20261108-WB03", "通过", assignment="ai", executor="dsh")
ok(got.get("executor") == "dsh", "飞书「ai|dsh」的 dsh 真正生效（老 bug 修复）")
da.apply_review("REQ-20261108-WB03", "通过", assignment="ai", executor="workbuddy")
ok(got.get("executor") == "workbuddy", "飞书「ai|workbuddy」的 workbuddy 真正生效")
da.dispatch = old_disp

print("\n全部通过：%d 项" % PASS[0])
