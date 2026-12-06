# -*- coding: utf-8 -*-
"""批阅意见 = 需求变更：说「一个 Excel 表格就行了」就必须按新口径验收（2026-11-10 需求方）。

背景：REQ-20261107-154627 需求方连说三遍「一个 Excel 表格就行了」，产出仍是整套 Agent 系统，
自批阅还照旧验收标准的 5 条逐条挑毛病（覆盖全流程/系统能跑/演示获认可/月底交付/演示数据）。
根因是批阅意见只当补丁追加在旧需求后面，旧「交付物/验收标准」继续生效。

本测试校验：意见认得出交付形态 → 需求稿重写、旧标准作废、历轮旧问题清掉、
执行 prompt 换成单文件形态、自批阅按新口径机器校验、内置出稿能真出 xlsx。
隔离临时目录，不碰真实会话档案 / 待阅卡 / 飞书群 / 执行器 CLI。
用法：python test_spec_change.py
"""
import io
from identity import R  # 身份文案脱敏层（真名从本地 config.json 读）
import json
import os
import shutil
import sys
import tempfile
import zipfile

BASE = os.path.dirname(os.path.abspath(__file__))
WORKBENCH_DIR = r"D:\WorkBuddy\个人工作台\workbench"
sys.path.insert(0, BASE)
sys.path.insert(0, WORKBENCH_DIR)

import watcher  # noqa: E402
watcher.feishu_push = lambda t: None
watcher.feishu_push_file = lambda p: None
watcher.log = lambda t: None

import demand_agent as da  # noqa: E402

TMP = tempfile.mkdtemp(prefix="wb_specchange_")
SESSIONS = os.path.join(TMP, "sessions")
os.makedirs(SESSIONS)
PENDING = os.path.join(TMP, "pending_review.json")
with io.open(PENDING, "w", encoding="utf-8") as f:
    json.dump({"items": []}, f, ensure_ascii=False)
da.SESSION_DIR = SESSIONS
da.WORKBENCH_PENDING = PENDING

PASS = [0]


def ok(cond, label):
    assert cond, "FAIL: " + label
    PASS[0] += 1
    print("  OK  " + label)


OLD_DRAFT = {
    "背景": R("[[company]]要做制造业 Agent 系统"),
    "要做的事": "开发订单、采购、生产、质检、仓储各环节 Agent",
    "交付物": "一套完整的制造业Agent系统，包括订单、物料采购、生产执行、质检、仓储等模块",
    "验收标准": (R("1. 系统能够覆盖制造业全流程的主要环节；2. 各个Agent能够正常运转并生成有效输出；"
             "3. 在[[company]]的演示能够获得认可；4. 系统能够在月底前完成优化并交付；"
             "5. 演示数据能够支撑系统正常运行")),
}
OPINION = (R("我实际上，更希望看到的是一份规划，基于[[company]]这家制造业企业，从订单来了，到成品出库，"
           "整个流程中，各个环节可以值得做成agent的都有哪些，以及这些agent的定位，目标，"
           "预期能在哪些方面做到提效和赋能。一个Excel表格就行了，你搞这么复杂干嘛呢？"
           "直接Codex重新出一份"))


def session(rid="REQ-SPEC-1", **extra):
    s = {"id": rid, "status": "待批阅", "title": "制造业Agent系统开发",
         "source_file": "2026年11月06日 09点43分.m4a", "project": "需求流水线",
         "round": 3, "questions": [], "material": "[00:12] 说话人0：讨论制造业 agent。",
         "material_gap": "", "output_dir": os.path.join(TMP, "out_" + rid),
         "draft": dict(OLD_DRAFT), "history": [], "self_review_round": 0,
         "executor": "codex", "review_issues_log": [], "review_note": ""}
    s.update(extra)
    return s


print("\n[1] 认交付形态：要什么文件说什么话，否定句不算")
CASES = [
    ("一个Excel表格就行了", "xlsx"),
    ("直接用一个Excel表格，告诉我你的结果", "xlsx"),
    ("给我一份 PPT 讲清楚", "pptx"),
    ("想要一份 word 文档", "docx"),
    ("给个能双击打开的 html", "html"),
    ("不要 excel，给一份 md", "md"),
    ("不用表格，写份纪要", "md"),
    ("直接Codex重新出一份", ""),
    ("这份报告数字对不上，请重新核对", ""),
    ("", ""),
]
for text, exp in CASES:
    got = da.detect_deliver_format(text)
    ok(got == exp, "形态识别 %r → %s" % (text[:24], exp or "（不变）"))

print("\n[2] 需求变更：旧交付物/旧验收标准整条作废")
s = session()
s["review_issues_log"] = [
    "验收标准第2条「各个Agent能够正常运转并生成有效输出」未达成",
    "验收标准第5条「演示数据能够支撑系统正常运行」部分完成",
    "产出出现「未核对原始聊天」免责声明，说明没读原文",
]
s["review_note"] = "旧补充：按五条验收标准逐条自查"
note = da.rewrite_spec_by_opinion(s, OPINION)
ok(bool(note) and "第2版" in note, "返回需求变更说明并标版本")
ok(s["draft_version"] == 2, "需求稿版本 +1")
ok(s["deliver_format"] == "xlsx", "会话记下交付形态 xlsx")
ok("Excel" in s["draft"]["交付物"] and ".xlsx" in s["draft"]["验收标准"],
   "新交付物/新验收标准都指向 xlsx")
ok("覆盖制造业全流程的主要环节" not in s["draft"]["验收标准"],
   "旧验收标准不再残留")
ok("定位" in s["draft"]["要做的事"] and "提效" in s["draft"]["要做的事"],
   "要做的事换成本轮意见里的规划口径")
ok("Codex" not in s["draft"]["要做的事"] and "搞这么复杂" not in s["draft"]["要做的事"],
   "执行指令与情绪话被剔出需求内容")
ok(len(s.get("review_issues_log") or []) == 1
   and "未核对原始聊天" in s["review_issues_log"][0],
   "旧标准判的问题清掉，保真类问题保留")
ok(s.get("review_note") == "", "旧的评审补充一并作废")
ok(len(s["draft_history"]) == 1 and s["draft_history"][0]["draft"]["验收标准"]
   == OLD_DRAFT["验收标准"], "旧需求稿留档可回溯")
ok(s["spec_override"]["version"] == 2 and s["spec_override"]["format"] == "xlsx",
   "spec_override 记下变更版本与形态")

print("\n[3] 再说一遍同样的话：版本继续加，口径不跑偏")
note3 = da.rewrite_spec_by_opinion(s, "还是只要一个 Excel 表格")
ok(s["draft_version"] == 3 and "第3版" in note3, "重复意见也走变更，版本 +1")
ok(s["deliver_format"] == "xlsx" and ".xlsx" in s["draft"]["验收标准"],
   "形态不变，验收口径仍是 xlsx")

print("\n[4] 执行 prompt：单文件形态，不再要求一页纸导读+分层目录")
p = da.build_exec_prompt(s)
ok(R("需求已按[[owner]]批阅意见变更") in p, "prompt 开头带需求变更说明")
ok("旧标准补交系统/文档/代码，一律判不合格" in p, "明确旧交付不算数")
ok("只放这一份主交付" in p, "交付形态改成单文件")
ok("★先看我_一页纸验收导读" not in p, "变更后不再要求一页纸导读（那本身是多文件）")
s_no = session("REQ-SPEC-2")
p2 = da.build_exec_prompt(s_no)
ok("★先看我_一页纸验收导读" in p2, "没变更的单子仍走原交付形态")

print("\n[5] 交付形态机器校验：要 xlsx 却只有 md，直接判不合格")
out = s["output_dir"]
os.makedirs(out, exist_ok=True)
with io.open(os.path.join(out, "交付物.md"), "w", encoding="utf-8") as f:
    f.write("# 一套 Agent 系统\n")
issue = da.deliver_format_issue(s, out)
ok("交付形态不符" in issue and "xlsx" in issue, "只有 md 时报交付形态不符")
ok(da.deliver_format_issue(s_no, out) == "", "没指定形态的单子不误判")
with io.open(os.path.join(out, "交付物.xlsx"), "wb") as f:
    f.write(b"PK\x03\x04")
ok(da.deliver_format_issue(s, out) == "", "目录里有 xlsx 就通过")

print("\n[6] Markdown 表转真 xlsx（内置出稿也用得上）")
md = ("## 规划表\n\n| 环节 | Agent | 定位 | 提效点 |\n|---|---|---|---|\n"
      "| 订单 | 订单Agent | 接单即排产 | 减少人工转录 |\n"
      "| 出库 | 仓储Agent | 库位推荐 | 降低找货时间 |\n")
xp = os.path.join(TMP, "t.xlsx")
sheets = da.md_tables_to_xlsx(md, xp)
ok(sheets == ["规划表"], "sheet 名取 Markdown 小标题")
ok(os.path.isfile(xp) and os.path.getsize(xp) > 0, "真的写出 xlsx 文件")
with zipfile.ZipFile(xp) as z:
    names = z.namelist()
    wbxml = z.read("xl/workbook.xml").decode("utf-8", "replace")
ok("xl/worksheets/sheet1.xml" in names, "xlsx 结构完整（含 worksheet）")
ok("规划表" in wbxml, "sheet 名写进 workbook.xml")
ok(da.md_tables_to_xlsx("没有表格的正文\n第二行", os.path.join(TMP, "t2.xlsx"))
   == ["Sheet1"], "没表格时退化成单列正文，不崩")

print("\n[7] 内置出稿：要求 xlsx 就交 xlsx，不再落一份 md 当交付")
s7 = session("REQ-SPEC-7")
s7.update({"executor": "workbuddy", "deliver_format": "xlsx",
           "draft_version": 2, "spec_override": s["spec_override"],
           "draft": dict(s["draft"])})
os.makedirs(s7["output_dir"], exist_ok=True)
da._llm = lambda system, user, **kw: md
da.run_workbuddy_exec(s7, redo_note="")
files = sorted(os.listdir(s7["output_dir"]))
ok("交付物.xlsx" in files, "产出目录里是真 xlsx")
ok("交付物.md" not in files, "没有遗留 md 冒充交付")
ok("_原始出稿.md" in files, "原始 markdown 存成下划线文件留档")
ok(da.deliver_format_issue(s7, s7["output_dir"]) == "", "机器校验通过")

print("\n[8] 自批阅：评审员放行也没用，形态不符照样打回")
s8 = session("REQ-SPEC-8")
s8.update({"deliver_format": "xlsx", "spec_override": s["spec_override"],
           "draft": dict(s["draft"]), "draft_version": 2})
os.makedirs(s8["output_dir"], exist_ok=True)
with io.open(os.path.join(s8["output_dir"], "交付物.md"), "w", encoding="utf-8") as f:
    f.write("# 旧的整套系统说明\n")
seen, redos = [], []


def fake_llm(system, user, **kw):
    seen.append(user)
    return json.dumps({"pass": True, "issues": [], "summary": "看着挺全"},
                      ensure_ascii=False)


da._llm = fake_llm
da._exec_cmd = lambda *a, **k: None      # 模拟外部 CLI 不可用，走内置出稿分支
da.run_workbuddy_exec = lambda ss, redo_note="": redos.append(redo_note)
_REAL_SYNC = da._sync_workbench      # [15] 要验真实落卡，先留一份原函数
da._sync_workbench = lambda *a, **k: None
da._push_outputs = lambda *a, **k: None
da.run_marker_touch = lambda *a, **k: None
s8 = da.self_review(s8)
ok(s8.get("status") == "待批阅", "打回到底后转人工，不假通过")
ok(any("交付形态不符" in str(x) for x in (s8.get("review_issues_log") or [])),
   "形态不符写进历轮问题（可追溯）")
ok(any("本轮验收口径" in u for u in seen), "评审 prompt 明确本轮只认 xlsx、旧标准作废")
ok(len(redos) >= 1 and any("交付形态不符" in str(r) for r in redos),
   "打回时把形态问题带给执行方")

print("\n[9] 批阅通道端到端：意见直接改需求，worker 按新口径重做")
s9 = session("REQ-SPEC-9")
os.makedirs(s9["output_dir"], exist_ok=True)
da._save(s9)
with io.open(PENDING, "w", encoding="utf-8") as f:
    json.dump({"items": [{"id": "REQ-SPEC-9", "kind": "approval", "status": "pending",
                          "title": "制造业Agent系统开发", "created_at": "2026-11-10 15:00",
                          "review": None, "review_history": [], "source_file": "录音.m4a",
                          "output_files": ["交付物.md"], "output_dir": s9["output_dir"],
                          "draft": {"title": "制造业Agent系统开发",
                                    "requirement": "〖交付物〗一套Agent系统"}}]},
              f, ensure_ascii=False, indent=2)
pushes, workers = [], []
da._exec_cmd = lambda *a, **k: ["echo", "ok"]
da._start_worker = lambda r, o, m: workers.append((r, m))
watcher.feishu_push = lambda t: pushes.append(t)
da.run_workbuddy_exec = lambda ss, redo_note="": None
s9 = da.apply_feedback("REQ-SPEC-9", OPINION)
ok(s9["deliver_format"] == "xlsx" and s9["draft_version"] == 2,
   "批阅意见当场改成需求变更")
ok("系统能够覆盖制造业全流程的主要环节" not in (s9.get("draft") or {}).get("验收标准", ""),
   "旧验收标准不再用于重做")
ok(workers and workers[0][1] == "redo", "仍走独立 redo worker")
ok(any("改的是需求本身" in t for t in pushes), "群里明说这是需求变更，不是打补丁")
ok(s9.get("redo_opinion") and "Excel" in s9["redo_opinion"], "原意见原样留档")

print("\n[10] 评审读得懂 xlsx：喂进去的是单元格正文，不是二进制乱码")
dirx = os.path.join(TMP, "out_xlsx")
os.makedirs(dirx)
xp2 = os.path.join(dirx, "规划.xlsx")
da.md_tables_to_xlsx("## 规划\n\n| 环节 | Agent |\n|---|---|\n| 订单 | 订单Agent |\n", xp2)
ok("订单Agent" in da.xlsx_to_text(xp2), "xlsx_to_text 读得出中文单元格")
ok("sheet：规划" in da.xlsx_to_text(xp2), "xlsx_to_text 带上 sheet 名")
bad = os.path.join(TMP, "bad.xlsx")
with io.open(bad, "wb") as f:
    f.write(b"not a zip")
ok(da.xlsx_to_text(bad) == "", "坏文件不抛异常，返回空")
s10 = session("REQ-SPEC-10", deliver_format="xlsx", output_dir=dirx)
s10["spec_override"] = s["spec_override"]
s10["draft"] = dict(s["draft"])
s10["draft_version"] = 2
got_user = []


def pass_llm(system, user, **kw):
    got_user.append(user)
    return json.dumps({"pass": True, "issues": [], "summary": "表格读得懂"},
                      ensure_ascii=False)


da._llm = pass_llm
da.run_workbuddy_exec = lambda ss, redo_note="": None
s10 = da.self_review(s10)
ok(bool(got_user) and "订单Agent" in got_user[0],
   "评审 prompt 里能看到单元格正文")
ok("\ufffd" not in got_user[0], "没有乱码替换字符")
ok(s10["status"] == "待批阅", "读得懂就正常进待阅")

print(R("\n[11] Excel 也能用网页看：xlsx → HTML 预览（[[owner]] 2026-11-10）"))
dirh = os.path.join(TMP, "out_html")
os.makedirs(dirh)
hp = os.path.join(dirh, "规划表.xlsx")
import xlsxwriter  # noqa: E402

wb = xlsxwriter.Workbook(hp)
ws = wb.add_worksheet("规划")
ws.write(0, 0, R("[[company]] Agent 规划"))          # A1 大标题
ws.write(1, 0, "范围：订单到成品出库")          # 说明行
ws.write(2, 0, "序号"); ws.write(2, 1, "环节"); ws.write(2, 2, "Agent")
ws.write(3, 0, "1"); ws.write(3, 1, "订单"); ws.write(3, 2, "订单Agent")
wb.close()

sheets = da.xlsx_to_sheets(hp)
ok(len(sheets) == 1 and sheets[0][0] == "规划", "xlsx_to_sheets 读得出 sheet 名")
ok(any("订单Agent" in r for r in sheets[0][1]), "xlsx_to_sheets 读得出单元格正文")
pre, rest = da._split_table_head(sheets[0][1])
ok(len(pre) == 2 and rest and rest[0][0] == "序号",
   "表头行认在第 3 行，标题/说明归前言")
html = da.xlsx_to_html(hp, subtitle="测试")
ok("<th>序号</th>" in html and "<th>Agent</th>" in html, "表头渲染正确")
ok("订单Agent" in html and R("[[company]] Agent 规划") in html, "正文与标题都进页面")
ok("overflow-x:hidden" in html and "break-word" in html,
   "长文本换行、禁横向滚动（排版硬规则）")
ok('data-l="环节"' in html, "窄屏卡片式带字段名")
ok("<th>列1</th>" not in html, "标题行没被误当表头（不出现占位列名）")
made = da.export_sheets_preview(dirh, note="测试")
ok(len(made) == 1 and os.path.isfile(made[0][1]), "导出网页版到 _审阅版/")
ok(os.path.isfile(hp), "原 xlsx 保留，交付物仍是那一份 Excel")
ok(sorted(os.listdir(dirh)) == ["_审阅版", "规划表.xlsx"],
   "根目录仍只有那一份 Excel（网页版不污染交付清单）")
ok(da.xlsx_to_html(os.path.join(TMP, "bad.xlsx")) == "", "坏文件不抛异常，返回空")
ok(da.xlsx_summary(hp) == (1, 1, 3), "规模摘要只数数据行：1 sheet / 1 行 / 3 列")
got2 = []


def cap_llm(system, user, **kw):
    got2.append(user)
    return json.dumps({"pass": True, "issues": [], "summary": "ok"}, ensure_ascii=False)


da._llm = cap_llm
da.run_workbuddy_exec = lambda ss, redo_note="": None
s11 = session("REQ-SPEC-11", deliver_format="xlsx", output_dir=dirh)
s11["draft"] = dict(s["draft"])
s11["draft_version"] = 2
s11 = da.self_review(s11)
ok(bool(got2) and "<table" not in got2[0],
   "评审只读表格正文，不把网页版的 HTML 标签当产出")

print(R("\n[12] 产物级验收：一份过、一份不过，只返工没过的那份（[[owner]] 2026-11-10）"))
dirp = os.path.join(TMP, "out_multi")
os.makedirs(dirp)
good = os.path.join(dirp, "01_总览.md")
badp = os.path.join(dirp, "02_规划.md")
io.open(good, "w", encoding="utf-8").write("# 总览\n\n订单到成品出库全流程。\n")
io.open(badp, "w", encoding="utf-8").write("# 规划\n\n待补充\n")
ok(sorted(da.artifact_files(dirp)) == ["01_总览.md", "02_规划.md"],
   "只有人读文档才算一份产物（代码/日志不进逐份验收）")

s12 = session("REQ-SPEC-12", output_dir=dirp)
s12["draft"] = dict(s["draft"])
s12["draft_version"] = 2
da._save(s12)
rounds = {"n": 0}
snap = {}


def per_llm(system, user, **kw):
    rounds["n"] += 1
    if rounds["n"] == 1:
        return json.dumps({"pass": False, "files": [
            {"name": "01_总览.md", "pass": True, "issues": []},
            {"name": "02_规划.md", "pass": False, "issues": ["只有占位，没写具体环节"]}],
            "issues": [], "summary": "两份里一份不合格"}, ensure_ascii=False)
    # 第二轮进来时，先看一眼上一轮留下的范围与冻结结果
    snap["scope"] = list(s12.get("redo_scope") or [])
    snap["frozen01"] = os.path.isfile(os.path.join(dirp, "_已通过", "01_总览.md"))
    snap["frozen02"] = os.path.isfile(os.path.join(dirp, "_已通过", "02_规划.md"))
    return json.dumps({"pass": True, "files": [
        {"name": "01_总览.md", "pass": True, "issues": []},
        {"name": "02_规划.md", "pass": True, "issues": []}],
        "issues": [], "summary": "都行了"}, ensure_ascii=False)


da._llm = per_llm
da._exec_cmd = lambda *a, **k: ["echo", "ok"]
da._start_worker = lambda r, o, m: None
da.run_workbuddy_exec = lambda ss, redo_note="": None
s12 = da.self_review(s12)
ok(snap.get("scope") == ["02_规划.md"], "重做范围只有没通过的那一份")
ok(snap.get("frozen01") and not snap.get("frozen02"),
   "通过的那份当场冻结，没通过的不冻结")
ok(s12["status"] == "待批阅" and rounds["n"] == 2,
   "只返工一次就收敛，不必整单重来")
ok(all(x["pass"] for x in (s12.get("artifact_review") or [])),
   "逐份判定都落到了会话台账")

print("\n[13] 已通过的产物被重做改坏 → 按快照还原")
s13 = session("REQ-SPEC-13", output_dir=dirp)
s13["artifact_review"] = [{"name": "01_总览.md", "pass": True, "issues": []},
                          {"name": "02_规划.md", "pass": False, "issues": ["占位"]}]
da.freeze_passed(s13, dirp)
io.open(good, "w", encoding="utf-8").write("# 总览\n\n被重写坏了\n")
fixed = da.restore_frozen(s13, dirp)
ok(fixed == ["01_总览.md"] and "全流程" in io.open(good, encoding="utf-8").read(),
   "已通过的那份被改坏，自动还原成通过时的版本")
s13["redo_scope"] = ["02_规划.md"]
p = da.build_exec_prompt(s13)
ok("产物级批阅" in p and "只重做" in p, "重做 prompt 明确只许动没通过的那几份")
ok("01_总览.md" in p, "已通过的产物写进「原样保留」清单")

print("\n[14] 工作台「只重做未通过项」：范围与回执")
s14 = session("REQ-SPEC-14", output_dir=dirp)
s14["artifact_review"] = [{"name": "01_总览.md", "pass": True, "issues": []},
                          {"name": "02_规划.md", "pass": False, "issues": ["占位"]}]
da._save(s14)
pushes2 = []
watcher.feishu_push = lambda t: pushes2.append(t)
da._exec_cmd = lambda *a, **k: ["echo", "ok"]
da._start_worker = lambda r, o, m: None
out14 = da.apply_feedback("REQ-SPEC-14", "", only_failed=True)
ok(out14.get("redo_scope") == ["02_规划.md"], "只重做未通过项：范围只含那一份")
ok(any("只重做未通过的 1 份" in t for t in pushes2), "回执写明只返工哪几份")
ok(any("已通过的 1 份原样保留" in t for t in pushes2), "回执写明通过的那份保留")
watcher.feishu_push = lambda t: None

print("\n[15] 飞书意见点名文件 → 只返工点到的；卡片带逐份状态")
two = {"artifact_review": [{"name": "01_总览.md", "pass": True},
                           {"name": "02_规划.md", "pass": True}]}
ok(da.scope_from_opinion(two, "02_规划 太空了，补细一点") == ["02_规划.md"],
   "点名一份就只返工这一份")
ok(da.scope_from_opinion(two, "01_总览 和 02_规划 都不行") == [],
   "全点名＝整单重做，不限定范围")
ok(da.scope_from_opinion(two, "整体再细一点") == [], "没点名不瞎猜，按整单处理")
_logs = []
watcher.log = lambda t: _logs.append(str(t))
da._sync_workbench = _REAL_SYNC          # 这条要验真的写进待阅台账
da._sync_workbench(s12, "approval", ["01_总览.md", "02_规划.md"])
watcher.log = lambda t: None
ent12 = next((x for x in da._read_pending_raw()["items"] if x["id"] == "REQ-SPEC-12"), {})
ok(len(ent12.get("artifact_review") or []) == 2
   and all("pass" in x for x in ent12["artifact_review"]),
   "待阅卡带上逐份状态（工作台据此显示 ✅/❌）")

shutil.rmtree(TMP, ignore_errors=True)
print("\n全部通过：%d 项\n" % PASS[0])
