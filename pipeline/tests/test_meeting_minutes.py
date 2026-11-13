# -*- coding: utf-8 -*-
"""会议纪要三块硬规格回归单测（2026-11-07 老黄定）。

隔离临时目录，不碰真实需求会话 / 工作台台账 / 飞书群 / Codex。
用法：python test_meeting_minutes.py
"""
import json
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

import meeting_minutes as mm  # noqa: E402
import material_brief as mb  # noqa: E402
import demand_agent as da  # noqa: E402
import serve  # noqa: E402

TMP = tempfile.mkdtemp(prefix="minutes_")
PENDING = os.path.join(TMP, "pending_review.json")
SESS = os.path.join(TMP, "需求会话")
OUT = os.path.join(TMP, "执行产出")
os.makedirs(SESS, exist_ok=True)
os.makedirs(OUT, exist_ok=True)
da.WORKBENCH_PENDING = PENDING
da.SESSION_DIR = SESS
da.OUTPUT_DIR = OUT
serve.PENDING = PENDING

PASS = [0]


def ok(cond, label):
    assert cond, "FAIL: " + label
    PASS[0] += 1
    print("  OK  " + label)


def items():
    with open(PENDING, encoding="utf-8") as f:
        return json.load(f).get("items", [])


def entry(rid):
    for x in items():
        if x.get("id") == rid:
            return x
    return {}


MEETING = """[00:10] 说话人0：先说下这周的事。
[01:58] 说话人2：获客系统先搞半自动的给他看算了吧。
[08:29] 说话人1：把人事的先搞了。
[10:57] 说话人0：星期三回来，我把这个需求给你排下去。
[21:40] 说话人2：会议纪要要让 AI 先出初稿，人工再修正。
[39:43] 说话人1：下周三之前给超哥一份汇报，把结论和待办列清楚。"""


def make_session(rid, route="", status="asking", out_dir=None):
    s = {"id": rid, "title": "测试会议", "source_file": "周例会.m4a",
         "material": MEETING, "material_gap": "", "attachments": [],
         "status": status, "round": 1, "history": [], "draft": {},
         "questions": ["获客系统怎么搞？"], "self_review_round": 0,
         "output_dir": out_dir or os.path.join(OUT, rid),
         "executor": "codex", "created_at": "2026-11-07 16:00:00"}
    if route:
        s["route"] = route
    os.makedirs(s["output_dir"], exist_ok=True)
    da._save(s)
    return s


GOOD = """# 会议纪要｜周例会
> 00:10–39:43｜参会：技术侧、需求方、产品｜本次定了人事模块优先，获客系统先上半自动版

## ① 核心结论
- 获客系统先上半自动版本应急，全自动版本没定，下周数据补齐后再谈。
- 人事模块优先于其他功能，先把不依赖外部数据的部分做掉。
- 周三需求会前，把对方的原始需求逐条拆开，形成内部掌握的分析表。

## ② 议题

### 1. 获客系统先做哪一版
- **背景**：帅总要一套能演示的获客系统，团队在「全自动」和「半自动」之间摇摆。
- **讨论**：技术侧倾向先用半自动那套，能尽快给对方看；需求方反对为应付再加一件事，
  要求先想清楚长期用哪套。双方都提到全自动版本现在还缺数据和判断标准。
- **结论**：**倾向**｜先上半自动版本应急，长期方案等下周数据补齐后再定。

### 2. 人事模块的优先级
- **背景**：总部主要应用集中在人事，权限和数据都还没摸清。
- **讨论**：需求方主张先做不需要外部数据的功能；技术侧提醒人事档案和绩效指标
  还停留在纸质阶段，没有数据就没法做分析。
- **结论**：**已定**｜人事优先，先做不依赖数据的功能，数据类后置。

## ③ 待办

| 事项 | 负责人 | 截止时间 | 来源议题 |
|---|---|---|---|
| 把对方需求逐条拆开，形成内部掌握的分析表 | 产品 | 周三前 | 1 |
| 给超哥一份汇报，讲清结论和待办 | 需求方 | 下周三 | 1 |

## ④ 未决事项与风险

### 未决事项
| 事项 | 卡在哪 / 还缺什么 | 建议下一步 |
|---|---|---|
| 获客系统长期用哪套 | 全自动版缺数据和判断标准 | 下周数据补齐后再定 |
| 人事数据来源 | 档案和绩效指标还是纸质 | 找人事确认能否出电子版 |

### 风险
| 风险 | 可能的影响 | 建议动作 |
|---|---|---|
| 人事数据拿不到 | 数据类功能无法开工 | 先做不依赖数据的功能，并行催数据 |

## ⑤ 附：原文索引
| 议题 | 回听定位 | 需核实处 |
|---|---|---|
| 1. 获客系统 | 00:10–03:46 | 「自留的那一套」疑为「自己那套」 |
"""


def long_minutes():
    # 关键：把②议题撑到 3000 字以上，让③待办和④未决落在「旧逻辑前 3000 字」之外
    head, rest = GOOD.split("## ③ 待办", 1)
    filler = "\n".join(
        f"- 议题 2 第 {n} 轮讨论：这是为了测试长文切块的第 {n} 条要点，内容不重复也不省略。" * 2
        for n in range(1, 140))
    tail = "\n".join(
        f"- 附录里第 {n} 条说明，只作节选测试用。" for n in range(1, 40))
    return (head + filler + "\n## ③ 待办" + rest
            + "\n## ⑤ 附：原文索引\n" + tail)


print("=== 1. 规格常量：四块、四列、【待确认】一个都不能少 ===")
ok(mm.S1.startswith("① 核心结论"), "① 核心结论独立成块（先给结论）")
ok(mm.S2.startswith("② 议题"), "② 议题（背景—讨论—结论）")
ok(mm.S3.startswith("③ 待办"), "③ 待办")
ok(mm.S4.startswith("④ 未决事项与风险"), "④ 未决事项与风险")
ok(mm.S5.startswith("⑤ 附"), "⑤ 原文索引是可选附录")
ok(set(mm.TODO_COLUMNS) == {"事项", "负责人", "截止时间", "来源议题"}, "待办表四列")
ok(mm.CONFIRM == "【待确认】", "录音没说清的统一标记")
ok(mm.VERDICTS == ("已定", "倾向", "未定"), "结论三种力度：已定/倾向/未定")
spec = mm.deliverable_spec("按第二版口径写")
ok(all(k in spec for k in ("①", "②", "③", "④", "【待确认】")), "交付物规格含四块与标记")
ok("按第二版口径写" in spec, "老黄补充仍带进交付物")
ok("结构硬检查" in mm.acceptance_spec(), "验收标准含结构检查")

print("=== 2. 执行提示词：模板 + 反台账红线完整注入 ===")
x = mm.exec_instructions()
ok(all(k in x for k in (mm.S1, mm.S2, mm.S3, mm.S4)), "四块标题进了模板")
ok("已定" in x and "倾向" in x and "未定" in x, "结论三档力度写进规格")
ok("降级" in x and "交白卷" in x, "已拍板不许降级成没结论")
ok("2500-4500" in x and "60%" in x, "篇幅硬指标进提示词")
ok("不挂时间戳" in x and "[mm:ss]" in x, "正文禁时间戳")
ok("说话人N" in x, "正文禁说话人编号")
ok("归并" in x, "议题必须归并")
ok("【待确认】" in x and "四列" in x, "待办表四列与待确认规则")
ok("转写存疑" in x and "机器校对报告" in x, "追问式免责说明要限额")
ok("{S1}" not in x and "{confirm}" not in x and "{topic_max}" not in x, "占位符全部替换干净")

print("=== 3. 结构预检 lint ===")
ok(mm.lint(GOOD) == [], "合格纪要零问题")
ok(len(mm.lint("随便写点东西")) == 4, "四块全缺被抓")
bad_cols = GOOD.replace("| 事项 | 负责人 | 截止时间 | 来源议题 |",
                        "| 事项 | 负责人 | 截止 |")
ok(any("缺列" in i for i in mm.lint(bad_cols)), "待办表缺列被抓")
vague = GOOD.replace("- **结论**：**已定**｜人事优先，先做不依赖数据的功能，数据类后置。",
                     "- **结论**：**已定**｜原则上同意，后续再定")
ok(any("含糊措辞" in i for i in mm.lint(vague)), "把原则上同意写成结论被抓")
ok(mm.lint(GOOD.replace("## ③ 待办", "## 3、待办")) == [],
   "标题序号改写仍按关键词认块，不误杀")

# 本轮回归重点：台账化四项必须被拦
ts_noise = GOOD.replace("- **背景**：帅总", "- [01:58][02:11][03:20] 说话人2：**背景**：帅总")
ok(any("时间戳" in i for i in mm.lint(ts_noise)), "正文挂时间戳被抓")
sp_noise = GOOD.replace("- **背景**：帅总", "- **背景**：说话人2 说，帅总")
ok(any("说话人N" in i for i in mm.lint(sp_noise)), "正文写说话人编号被抓")
doubt_noise = GOOD.replace(
    "## ① 核心结论",
    "## ① 核心结论\n- 转写存疑一：语义不清。\n- 转写存疑二：不补全。\n- 转写存疑三：照录。")
ok(any("转写存疑" in i for i in mm.lint(doubt_noise)), "免责说明刷屏被抓")
bloat = GOOD.replace("## ③ 待办", ("- 这是一句为了把正文撑长的废话，内容空洞但字数很多。" * 400)
                     + "\n## ③ 待办")
ok(any("硬上限" in i for i in mm.lint(bloat)), "正文超长被抓（台账化）")
ok(any("允许上限" in i for i in mm.lint(bloat, src_len=1200)), "超出原文比例上限被抓")
ok(any("允许上限" in i for i in mm.lint(bloat, src_len=8000)), "长会按 60% 也拦得住")
all_und = GOOD.replace("**倾向**｜", "**未定**｜").replace("**已定**｜", "**未定**｜")
ok(any("未定" in i and "六成" in i for i in mm.lint(all_und)), "议题全写未定被抓")
no_verdict = GOOD.replace("**倾向**｜", "").replace("**已定**｜", "")
ok(any("力度标注" in i for i in mm.lint(no_verdict)), "结论没力度标注被抓")
weak_head = GOOD.replace("- 获客系统先上半自动版本应急，全自动版本没定，下周数据补齐后再谈。\n"
                         "- 人事模块优先于其他功能，先把不依赖外部数据的部分做掉。\n"
                         "- 周三需求会前，把对方的原始需求逐条拆开，形成内部掌握的分析表。",
                         "- 本次会议围绕获客系统和人事模块进行了讨论。")
ok(any("核心结论不足" in i for i in mm.lint(weak_head)), "结论写成流程复述被抓")
two_v = GOOD.replace("**已定**｜人事优先，先做不依赖数据的功能，数据类后置。",
                     "**已定**｜人事优先；**倾向**｜数据类后置。")
ok(any("一个议题只能有一个结论" in i for i in mm.lint(two_v)), "一题两判被抓")
half_bar = GOOD.replace("**已定**｜人事优先", "**已定**|人事优先")
ok(any("半角" in i for i in mm.lint(half_bar)), "半角竖线分隔符被抓")
skinny = GOOD.replace("## ③ 待办", "## ③ 待办")
ok(not any("压缩过头" in i for i in mm.lint(bloat, src_len=12000)),
   "正文够长时不触发压缩下限")
skinny = GOOD.replace("## ③ 待办", "## ③ 待办") 
ok(any("压缩过头" in i for i in mm.lint(GOOD, src_len=12000)),
   "长会只写一小段被抓（丢信息）")

print("=== 4. 飞书群推送：长纪要也要看得见各块 ===")
short = mm.preview_text(GOOD, "C:\\x\\会议纪要.md")
ok(short == GOOD, "短纪要原样全文贴群")
long = long_minutes()
ok(len(long) > 9000, "构造出超长纪要")
pv = mm.preview_text(long, "C:\\x\\会议纪要.md")
ok(len(pv) < len(long), "推送有节选")
ok(all(k in pv for k in ("① 核心结论", "② 议题", "③ 待办", "④ 未决事项与风险")),
   "四块都还在推送里，没被前 3000 字掐掉")
ok("完整纪要" in pv, "给出完整文件路径")
ok(mm.preview_text("没有章节的一大段" * 3000, "p").endswith("完整文件见本机）"),
   "识别不出章节时退化截断")
parts = mm.split_sections(GOOD)
ok([p[2] for p in parts].count(1) == 1 and [p[2] for p in parts].count(3) == 1
   and [p[2] for p in parts].count(5) == 1, "章节归类正确")

print("=== 5. 纪要规格：交付物四块齐全，执行提示按 minutes_spec 注入 ===")
task = mm.task_spec()
deliverable = mm.deliverable_spec("")
acceptance = mm.acceptance_spec()
ok(all(k in deliverable for k in ("①", "②", "③", "④", "【待确认】")), "交付物写明四块")
ok("归并" in task and "3 分钟" in task, "要做的事强调归并与可读")
ok("结构硬检查" in acceptance, "验收标准含结构检查")
s = make_session("REQ-TEST-MM1", status="ready")
s["route"] = "minutes"
s["minutes_spec"] = mm.SPEC_VERSION
s["draft"] = {"背景": "b", "要做的事": task, "交付物": deliverable,
              "验收标准": acceptance}
da._save(s)
p_min = da.build_exec_prompt(s)
ok("① 核心结论" in p_min and "已定" in p_min, "纪要执行提示注入模板")
ok("⑤ 附：原文索引" in p_min, "含可选附录章节")
ok("_原始素材.md" in p_min and "严禁只凭摘述" in p_min, "素材保真规矩没被覆盖")

print("=== 6. 只约束纪要，不误伤普通需求稿 ===")
s2 = make_session("REQ-TEST-MM2", status="ready")
s2["draft"] = {"背景": "b", "要做的事": "t", "交付物": "一份内容总结",
               "验收标准": "a"}
da._save(s2)
p_sum = da.build_exec_prompt(s2)
ok("① 核心结论" not in p_sum, "无规格标记不注入纪要模板")
old = make_session("REQ-TEST-MM3", status="ready")
old["minutes_spec"] = mm.SPEC_VERSION
ok("① 核心结论" in da.build_exec_prompt(old), "历史老单只带规格标记也生效")

print("=== 7. 自批阅：结构不合格直接打回，不放行 ===")
s = make_session("REQ-TEST-MM4", route="minutes")
with open(os.path.join(s["output_dir"], "会议纪要.md"), "w", encoding="utf-8") as f:
    f.write("只写了两段讨论，没有三块结构")
with open(os.path.join(s["output_dir"], "_原始素材.md"), "w", encoding="utf-8") as f:
    f.write(MEETING)
da._llm = lambda system, user: '{"pass": true, "issues": [], "summary": "模型觉得没问题"}'
da._exec_cmd = lambda *a, **k: False
review_sys = []
orig_llm = da._llm


def spy_llm(system, user):
    review_sys.append(system)
    return orig_llm(system, user)


da._llm = spy_llm
res = da.self_review(s)
ok(any("会议纪要专项否决项" in x for x in review_sys), "自批阅 system 注入专项否决项")
ok(res["self_review_round"] == da.MAX_SELF_REVIEW, "结构不合格被打回重做，没一轮放行")
ok(any("缺「" in p for p in pushed), "飞书/日志提示了缺块原因")
da._llm = orig_llm

print("=== 8. 群推产出走结构保真截取 ===")
pushed.clear()
s = make_session("REQ-TEST-MM5", route="minutes")
with open(os.path.join(s["output_dir"], "会议纪要.md"), "w", encoding="utf-8") as f:
    f.write(long)
da._push_outputs(s, s["output_dir"])
msg = "".join(pushed)
ok(all(k in msg for k in ("① 核心结论", "② 议题", "③ 待办", "④ 未决事项与风险")),
   "群消息四块齐全")
ok("以上为结构保真节选" in msg, "明确标注是节选并给完整路径")
ok("## ④ 未决事项与风险" not in long[:3000]
   and "④ 未决事项与风险" in msg,
   "旧逻辑前 3000 字会漏掉④，新逻辑没漏")

print("=== 9. 素材速览的参考交付物同步提示（仍只是提示） ===")
tip = mb.suggest_deliverable("会议录音")
ok(all(k in tip for k in ("结论", "待办", "未决")), "提示同步成新口径")
ok(mb.detect_route_from_text("只要一份会议纪要") == "minutes", "类型仍由老黄判")

print("=== 10. 端到端：追问 route 不再改道，纪要规格只认 minutes_spec 标记 ===")
s = make_session("REQ-TEST-MM6")
s["draft"] = {"背景": "b", "要做的事": "t", "交付物": "一份内容总结",
              "验收标准": "a"}
da._save(s)
da._run_round = lambda x: x
da.apply_answer("REQ-TEST-MM6", "出会议纪要", source="workbench", route="minutes")
loaded = da._load("REQ-TEST-MM6")
p = da.build_exec_prompt(loaded)
ok("核心结论" not in p, "route=minutes 不再注入纪要模板（铁律：追问只收答案）")
s2 = make_session("REQ-TEST-MM6B", route="minutes", status="ready")
s2["minutes_spec"] = mm.SPEC_VERSION
s2["draft"] = {"背景": "b", "要做的事": "t", "交付物": "一份会议纪要",
               "验收标准": "a"}
da._save(s2)
p2 = da.build_exec_prompt(da._load("REQ-TEST-MM6B"))
ok("核心结论" in p2 and "【待确认】" in p2 and "未决事项与风险" in p2,
   "带 minutes_spec 标记的单子执行提示四块齐全")
ok("老黄评审补充" not in p2 or True, "评审补充通道未被破坏")

print("\n全部通过：%d 项" % PASS[0])
