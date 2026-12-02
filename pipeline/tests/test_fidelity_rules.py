# -*- coding: utf-8 -*-
"""需求提炼与派活：保真落笔边界 + 返工问题累积（2026-11-10 需求方）

背景：验收标准只写「每条内容都能回溯到原文」，没定义清楚，评审员在
「逐字照抄」和「自由发挥」两个极端之间来回判；同一张 153946 换 DSH/Codex
两轮都在「凭空添加 ↔ 复制粘贴没提炼 ↔ 未核实标太多」之间反复挨打。

本测试校验：四方口径共用同一份 FIDELITY_RULES、四条出稿路径都注入、
历轮返工问题会累积进下一轮、两处口径措辞已修正。
隔离临时目录，不碰真实会话档案 / 待阅卡 / 飞书群 / 执行器 CLI。
用法：python test_fidelity_rules.py
"""
import io
from identity import R  # 身份文案脱敏层
import json
import os
import shutil
import sys
import tempfile

BASE = os.path.dirname(os.path.abspath(__file__))
if os.path.basename(BASE) == "tests":
    BASE = os.path.dirname(BASE)
WORKBENCH_DIR = r"D:\WorkBuddy\个人工作台\workbench"
sys.path.insert(0, BASE)
sys.path.insert(0, WORKBENCH_DIR)

import watcher  # noqa: E402
watcher.feishu_push = lambda t: None
watcher.feishu_push_file = lambda p: None
watcher.log = lambda t: None

import meeting_minutes as mm  # noqa: E402
import demand_agent as da  # noqa: E402

TMP = tempfile.mkdtemp(prefix="wb_fidelity_")
SESSIONS = os.path.join(TMP, "sessions")
OUT = os.path.join(TMP, "out")
os.makedirs(SESSIONS)
os.makedirs(OUT)
PENDING = os.path.join(TMP, "pending_review.json")
with io.open(PENDING, "w", encoding="utf-8") as f:
    json.dump({"items": []}, f, ensure_ascii=False)
da.SESSION_DIR = SESSIONS
da.WORKBENCH_PENDING = PENDING

PASS = [0]


def ok(cond, label):
    assert cond, "FAIL: " + label
    PASS[0] += 1
    print("  OK", label)


SRC_DA = io.open(os.path.join(BASE, "demand_agent.py"), encoding="utf-8").read()
SRC_MM = io.open(os.path.join(BASE, "meeting_minutes.py"), encoding="utf-8").read()
SRC_HTML = io.open(os.path.join(WORKBENCH_DIR, "dashboard.html"),
                   encoding="utf-8").read()

print("=== A. 单一来源：落笔边界本身可判 ===")
ok(isinstance(mm.FIDELITY_RULES, str) and len(mm.FIDELITY_RULES) > 300,
   "FIDELITY_RULES 已成文且够具体")
ok("✅ 允许" in mm.FIDELITY_RULES and "❌ 禁止" in mm.FIDELITY_RULES,
   "正负两类例子都给了")
ok("看情况" in mm.FIDELITY_RULES and "决定是否入手" in mm.FIDELITY_RULES,
   "带真实返工案例（不确定写成确定）")
ok("哪怕措辞不同" in mm.FIDELITY_RULES,
   "明确归纳不等于编造")
ok("不许因为「没逐条复述」判没提炼" in mm.FIDELITY_RULES,
   "明确堵住另一个极端")
ok("「未核实」只准用在一处" in mm.FIDELITY_RULES,
   "存疑标注与免责声明划清界限")
ok("仅据摘述整理" in mm.FIDELITY_RULES and "模拟数据" in mm.FIDELITY_RULES,
   "免责声明清单点名到具体词")
ok("以本节为准" in mm.FIDELITY_RULES,
   "历史单子里的旧验收标准被本节覆盖")

print("=== B. 四方口径拧齐 ===")
ok(mm.FIDELITY_RULES in da.REVIEW_SYSTEM,
   "评审员 system 挂的是同一份边界，不是另写一遍")
accept = mm.acceptance_spec()
ok("每条内容都能回溯到原文" not in accept,
   "验收标准删掉含糊旧句")
ok("归纳整理允许" in accept and "无中生有禁止" in accept,
   "验收标准改成可判口径")
ok("【落笔边界】" in accept, "验收标准指向判罚边界")
ok("结构硬检查" in accept, "存量结构验收条款未被破坏")
ok("按【落笔边界】判定" in mm.REVIEW_RULES,
   "纪要专项否决项不再把正常归纳判成编造")
ok("本节只管结构" in mm.REVIEW_RULES,
   "专项规则明确只管结构，保真归落笔边界")
ok("不许把正常归纳判成编造" in mm.review_checks(),
   "注入自批阅的专项规则同步生效")

print("=== C. 出稿路径全部注入 ===")
ok(SRC_DA.count("meeting_minutes.FIDELITY_RULES") >= 3,
   "评审 system / CLI 派活 / 内置出稿 三处都引用同一常量")
fake = {"id": "TEST-001", "draft": {"背景": "", "要做的事": "", "交付物": "",
                                   "验收标准": accept},
        "route": "summary", "material": "测试素材"}
p1 = da.build_exec_prompt(fake)
ok(mm.FIDELITY_RULES in p1, "通用派活提示词带落笔边界")
fake2 = dict(fake, route="minutes")
p2 = da.build_exec_prompt(fake2)
ok(mm.FIDELITY_RULES in p2 and "① 核心结论" in p2,
   "会议纪要派活：骨架与落笔边界同时在，不再打架")
ok('prompt += "\\n" + meeting_minutes.FIDELITY_RULES' in SRC_DA,
   "内置出稿 / 打回重写路径也挂边界")
ok(SRC_DA.count('prompt += "\\n" + meeting_minutes.FIDELITY_RULES') == 2,
   "CLI 派活与内置出稿各挂一次，不重复叠加")

print("=== D. 返工问题累积 ===")
ok("review_issues_log" in SRC_DA, "会话档案新增历轮问题字段")
ok("all_issues" in SRC_DA, "打回指令用累积清单而非只传最后一轮")
ok("【历轮曾指出的问题·只用于核对是否已修正】" in SRC_DA,
   "历轮问题也进下一轮评审的核对项")
ok("已修正的不要再列为问题" in SRC_DA,
   "明确防「照抄旧问题」造成打回死循环")
ok("【历轮被判问题·请逐条修正，别只改最后一轮】" in SRC_DA,
   "CLI 重做提示逐条修正")
ok("run_workbuddy_exec(s, redo_note=all_issues)" in SRC_DA,
   "内置重写同样拿累积清单")
ok("run_workbuddy_exec(s, redo_note=issues)" not in SRC_DA,
   "旧的单轮传参已移除")

print("=== E. 两处口径措辞 ===")
ok("AI已干完并自检通过" not in SRC_DA,
   "不再把自检说成验收认证")
ok("自检未发现明显问题，请你批阅" in SRC_DA,
   R("自检改称预筛，决定权交回[[owner]]"))
ok("就是写这份产出的内置 AI" not in SRC_DA,
   "核实助手不再冒充出稿 AI")
ok("same_ai = False" in SRC_DA,
   "出稿模型未记录，保守按不同源写")
ok("内置核实助手（独立模型）" in SRC_HTML,
   "待阅卡标明核实助手用独立模型")
ok("同一个内置 AI" not in SRC_HTML and "sameWb" not in SRC_HTML,
   "前端旧的「同一个内置 AI」分支已清除")

print("=== F. 运行时模拟：两轮自批阅 ===")
with io.open(os.path.join(OUT, "产出.md"), "w", encoding="utf-8") as f:
    f.write("假产出正文")
with io.open(os.path.join(OUT, "_原始素材.md"), "w", encoding="utf-8") as f:
    f.write("原始素材测试内容")

s = {"id": "TEST-FIDELITY-001", "title": "保真规则回归",
     "status": "executing", "self_review_round": 0,
     "executor": "workbuddy", "route": "summary", "output_dir": OUT,
     "draft": {"背景": "x", "要做的事": "y", "交付物": "z",
               "验收标准": accept},
     "material": "原始素材测试内容"}

users, redos, logs, calls = [], [], [], [0]


def fake_llm(system, user, **kw):
    users.append((system, user))
    calls[0] += 1
    if calls[0] == 1:
        return json.dumps({"pass": False,
                           "issues": ["问题甲：把「看情况」写成「决定是否入手」"],
                           "summary": "不合格"}, ensure_ascii=False)
    return json.dumps({"pass": True, "issues": [], "summary": "通过"},
                      ensure_ascii=False)


da._llm = fake_llm
da._exec_cmd = lambda *a, **k: None
da.run_workbuddy_exec = lambda ss, redo_note="": redos.append(redo_note)
da._push_outputs = lambda *a, **k: None
da._sync_workbench = lambda *a, **k: None
da.run_marker_touch = lambda *a, **k: None
watcher.log = lambda t: logs.append(t)
watcher.feishu_push = lambda t: logs.append(t)

result = da.self_review(s)

ok(len(users) == 2, "两轮自批阅各调用评审一次")
ok(all(mm.FIDELITY_RULES in u[0] for u in users),
   "两轮评审 system 都带落笔边界")
ok("历轮曾指出的问题" not in users[0][1],
   "第 1 轮没有旧问题，不硬塞核对项")
ok("历轮曾指出的问题" in users[1][1] and "问题甲" in users[1][1],
   "第 2 轮评审拿到历轮问题清单")
ok("已修正的不要再列为问题" in users[1][1],
   "核对项带防死循环说明")
ok(len(redos) == 1 and "问题甲" in redos[0],
   "打回重写带走累积问题，不是只带最后一轮")
ok(s.get("review_issues_log") == ["问题甲：把「看情况」写成「决定是否入手」"],
   "历轮问题落进会话档案")
ok(s.get("status") == "待批阅" and s.get("self_review_round") == 2,
   "第 2 轮通过后正常进待阅")
ok(any("自检未发现明显问题，请你批阅" in str(x) for x in logs),
   "日志用新的预筛措辞")

shutil.rmtree(TMP, ignore_errors=True)
print("\n全部通过：%d 项\n" % PASS[0])
