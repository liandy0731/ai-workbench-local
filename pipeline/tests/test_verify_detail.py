# -*- coding: utf-8 -*-
"""批阅中「核实细节」回归测试（2026-11-09 需求方）。

覆盖：只问答不改状态、卡留在待阅队列、只依据交付文档、连续追问上下文、
重做带上核实口径、三条通道入口都在位。全程临时目录 + mock 模型，不碰真实数据。
"""
import io
from identity import R  # 身份文案脱敏层（真名从本地 config.json 读）
import json
import os
import sys
import tempfile

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import demand_agent as da

PASS = [0]


def ok(cond, name):
    if cond:
        PASS[0] += 1
    else:
        raise AssertionError("FAIL: " + name)


TMP = tempfile.mkdtemp(prefix="wb_verify_")
SESS = os.path.join(TMP, "需求会话")
OUT = os.path.join(TMP, "产出")
os.makedirs(SESS)
os.makedirs(OUT)
PENDING = os.path.join(TMP, "pending_review.json")
RID = "REQ-20990101-120000"

da.SESSION_DIR = SESS
da.WORKBENCH_PENDING = PENDING

CAPTURED = []


def fake_llm(system, user, timeout=120, model=None):
    CAPTURED.append((system, user, timeout, model))
    return "文档里写的是「效率提升 30%」，出自报告第 2 节；文档里没有说明测算方法。所以你可以让 AI 重做时补上口径。"


def write_session(status="待批阅", out_dir=OUT):
    s = {"id": RID, "status": status, "output_dir": out_dir,
         "history": [], "draft": {"背景": "", "要做的事": "写篇文章",
                                  "交付物": "一篇案例文章", "验收标准": "数字要有出处"},
         "material": ""}
    with io.open(os.path.join(SESS, RID + ".json"), "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=1)
    return s


def write_pending(status="pending", kind="approval"):
    d = {"items": [{"id": RID, "kind": kind, "status": status,
                    "title": "测试文章", "review": None,
                    "created_at": "2026-11-09 11:00"}]}
    with io.open(PENDING, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    return d


def read_pending():
    with io.open(PENDING, encoding="utf-8") as f:
        return json.load(f)


def read_session_raw():
    with io.open(os.path.join(SESS, RID + ".json"), encoding="utf-8") as f:
        return f.read()


def put(rel, text):
    p = os.path.join(OUT, rel.replace("/", os.sep))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with io.open(p, "w", encoding="utf-8") as f:
        f.write(text)


old_llm = da._llm
old_main = da.main_model_name
da._llm = fake_llm
da.main_model_name = lambda: "glm-test-main"  # 打桩，避免测试依赖真实配置文件

try:
    print("=== 1. 核实上下文：只收人读文档，主交付优先 ===")
    put("★先看我_一页纸验收导读.md", "导读：这次交了一篇案例文章。")
    put("报告/00_决策摘要与验收总表.md", "决策摘要：30% 来自第 2 节。")
    put("交付/案例正文.md", "正文：效率提升 30%。")
    put("工作台参考版/README.md", "工程师说明，不该进核实上下文")
    put("技术附件/build.mjs.md", "脚本说明，不该进核实上下文")
    put("证据/unit-test-results.md", "测试记录，不该进核实上下文")
    put("_执行日志.txt", "内部日志")
    docs, names = da._verify_docs(OUT)
    ok(names[0] == "★先看我_一页纸验收导读.md", "★导读排第一")
    ok("报告/00_决策摘要与验收总表.md" in names, "决策摘要入选")
    ok("交付/案例正文.md" in names, "正文入选")
    ok("★先看我_一页纸验收导读.md" in docs and "效率提升 30%" in docs, "正文内容进上下文")
    ok(not any("工作台参考版" in n or "技术附件" in n or "证据/" in n for n in names),
       "代码/测试文档不进核实上下文")
    ok("内部日志" not in docs, "下划线开头的内部文件不进上下文")

    print("=== 2. 正常核实：状态一个字都不改 ===")
    write_session()
    before_session = read_session_raw()
    write_pending()
    CAPTURED.clear()
    rec = da.verify_detail(RID, "文中 30% 这个数字出处在哪？", source="workbench")
    ok(rec["q"] == "文中 30% 这个数字出处在哪？", "问题原样留痕")
    ok("文档里写的是" in rec["a"], "答复写入记录")
    ok(rec["source"] == "workbench", "来源标记")
    ok(isinstance(rec["files"], list) and rec["files"], "记录了依据哪些文件")
    ok(bool(rec["at"]), "留了时间戳")
    d = read_pending()
    item = d["items"][0]
    ok(item["status"] == "pending", "卡仍是 pending，没归档没重做")
    ok(item["kind"] == "approval", "卡类型不变")
    ok(item["review"] is None, "没写评审结论")
    ok("redo_started_at" not in item and "redo_finished_at" not in item, "没打重做标记")
    ok(item["created_at"] == "2026-11-09 11:00", "创建时间不刷新，不是新卡")
    ok(len(item["verify_log"]) == 1, "问答记在卡上")
    ok(read_session_raw() == before_session, "不动会话档案，避开与重做 worker 并发写档")
    sysmsg, usermsg, tmo, used_model = CAPTURED[-1]
    ok("不许编数字" in sysmsg and "文档里没写" in sysmsg, "system 有防编造硬规矩")
    ok("大白话" in sysmsg, "要求大白话")
    ok("你不是它" in sysmsg, "system 点破核实助手不是写文档的那个 AI")
    ok("文中 30% 这个数字出处在哪？" in usermsg, "问题进了 prompt")
    ok("===== 文件：" in usermsg, "交付文档原文进了 prompt")
    ok("这份产出由谁完成" in usermsg, "prompt 里写明产出由谁执行")
    ok(tmo == 180, "给长问答留了超时余量")
    ok(used_model == "glm-test-main", "核实显式用主模型，不被分析小模型覆盖")

    print("=== 2b. 身份透明：写产出的 ≠ 回答核实的 ===")
    ok(rec["executor"] == "" and rec["executor_label"] == "未记录",
       "老档案没记执行者时如实说未记录")
    ok(rec["answer_model"] == "glm-test-main", "答复记录带模型名")
    ok("内置核实助手" in rec["answer_who"], "答复记录写明是核实助手")
    ok(rec["same_ai"] is False, "没记执行者时不谎称是同一个 AI")
    ok(item["verify_log"][0]["answer_who"] == rec["answer_who"], "身份跟着问答存进卡")

    ok(da.executor_of({"executor": "codex"}) == "codex", "识别 Codex")
    ok(da.executor_of({"executor": "DSH"}) == "dsh", "执行器大小写归一")
    ok(da.executor_of({"workbuddy_fallback": True}) == "workbuddy", "兜底推断内置 AI")
    ok(da.executor_label({"executor": "codex"}) == "Codex", "Codex 友好名")
    ok(da.executor_label({"executor": "dsh"}) == "DSH", "DSH 友好名")
    ok(da.executor_label({}) == "未记录", "未知执行者不猜")

    # 2026-11-10 口径修正：内置出稿走 analysis_model（glm-4-plus），
    # 核实答问显式走主模型（glm-5.3-flash）。即使 executor=workbuddy，
    # 也不是同一个模型，别再说「就是写这份产出的内置 AI」。
    s_wb = write_session()
    s_wb["executor"] = "workbuddy"
    with io.open(os.path.join(SESS, RID + ".json"), "w", encoding="utf-8") as f:
        json.dump(s_wb, f, ensure_ascii=False, indent=1)
    rec_wb = da.verify_detail(RID, "这个数字出处在哪？")
    ok(rec_wb["same_ai"] is False,
       "内置 AI 出稿与核实答问不同模型，不谎称同一个 AI")
    ok("内置核实助手" in rec_wb["answer_who"], "答问身份写明是核实助手")
    ok("不是写这份产出的" in rec_wb["answer_who"], "明确说不是出稿那位")
    # 这次只为验证身份文案，别污染后面「连续核实的累加计数」
    _d = read_pending()
    _d["items"][0]["verify_log"] = [x for x in _d["items"][0]["verify_log"]
                                    if x.get("q") != "这个数字出处在哪？"]
    with io.open(PENDING, "w", encoding="utf-8") as _f:
        json.dump(_d, _f, ensure_ascii=False, indent=1)
    write_session()

    print("=== 3. 连续核实要带上一轮问答 ===")
    rec2 = da.verify_detail(RID, "那测算方法呢？", source="feishu")
    ok(len(read_pending()["items"][0]["verify_log"]) == 2, "第二次核实累加")
    ok(rec2["source"] == "feishu", "飞书来源标记")
    ok("之前核实过的问答" in CAPTURED[-1][1], "带上历史问答")
    ok("文档里写的是" in CAPTURED[-1][1], "历史答复内容也在")

    print("=== 4. 各类异常不许污染队列 ===")
    try:
        da.verify_detail(RID, "   ")
        raise AssertionError("空问题没拦住")
    except ValueError:
        ok(True, "空问题报 ValueError")

    write_session(status="done")
    try:
        da.verify_detail(RID, "还能核实吗")
        raise AssertionError("终态没拦住")
    except ValueError:
        ok(True, "非待批阅状态拒绝核实")
    write_session()

    empty_out = os.path.join(TMP, "空产出")
    os.makedirs(empty_out, exist_ok=True)
    write_session(out_dir=empty_out)
    try:
        da.verify_detail(RID, "有文档吗")
        raise AssertionError("无文档没拦住")
    except ValueError:
        ok(True, "没有可读产出文档时拒绝核实")
    write_session()

    write_pending(status="approved")
    try:
        da.verify_detail(RID, "还能核实吗")
        raise AssertionError("已归档卡没拦住")
    except ValueError:
        ok(True, "卡不在待阅队列时拒绝核实")
    write_pending()

    da._llm = lambda s, u, timeout=120, model=None: ""
    try:
        da.verify_detail(RID, "模型没回话")
        raise AssertionError("空答复没拦住")
    except RuntimeError:
        ok(True, "模型空答复报 RuntimeError")
    ok(len(read_pending()["items"][0].get("verify_log") or []) == 0, "失败时不写脏记录")
    da._llm = fake_llm

    print("=== 5. 重做指令带上核实口径 ===")
    write_pending()
    da.verify_detail(RID, "文中 30% 这个数字出处在哪？")
    da.verify_detail(RID, "那测算方法呢？")
    s = write_session()
    p = da.build_exec_prompt(s)
    ok(R("[[owner]]批阅时核实过的细节") in p, "重做 prompt 带核实小节")
    ok("文中 30% 这个数字出处在哪？" in p, "核实问题进了重做 prompt")
    ok("文档里写的是" in p, "核实答复进了重做 prompt")
    ok("DELIVERY_SHAPE" not in p, "prompt 不泄漏代码常量名")
    ok("★先看我_一页纸验收导读.md" in p, "交付形态规范仍在")

    print("=== 6. 三条通道入口 + 不改状态的产品约束 ===")
    srv = io.open(r"D:\WorkBuddy\个人工作台\workbench\serve.py", encoding="utf-8").read()
    html = io.open(r"D:\WorkBuddy\个人工作台\workbench\dashboard.html", encoding="utf-8").read()
    wsrc = io.open(os.path.join(BASE, "watcher.py"), encoding="utf-8").read()
    dsrc = io.open(os.path.join(BASE, "demand_agent.py"), encoding="utf-8").read()
    ok("def handle_verify(req):" in srv and 'p == "/api/verify"' in srv, "工作台接口在位")
    ok("def verify_detail(" in dsrc, "agent 层单点逻辑在位")
    ok('data-act="verify"' in html and "💬 核实细节" in html, "第三个按钮在位")
    ok("async function pendVerify(" in html and "/api/verify" in html, "前端提交函数在位")
    ok("核实记录" in html and "卡还在待阅队列" in html, "卡的核实记录区在位")

    print(R("=== 6b. 答复必须当场弹出来（15:36 [[owner]]：只有问，没有回答返回） ==="))
    ok('"files": rec.get("files")' in srv, "接口把依据文档一起回给页面")
    ok('id="verifyOverlay"' in html and 'id="vfA"' in html, "核实结果弹窗在位")
    ok("function openVerifyResult(" in html, "答复弹窗有专门的展示函数")
    ok("set(\"vfA\",j.answer" in html, "答复正文直接填进弹窗")
    ok("set(\"vfQ\"," in html and "set(\"vfWho\"," in html, "问题与回答者身份一并展示")
    ok("await loadPending(true)" in html, "核实后强制重绘，避开数据 diff 竞态")
    ok("正在核实，约十几秒" in html, "等待期间有即时反馈")
    ok("function closeVerifyResult(" in html and "scrollIntoView" in html,
       "关掉弹窗后把卡上的核实记录滚到眼前")
    ok('id="vfAskAgain"' in html and "再问一个" in html, "支持接着追问")
    ok("vf-modal" in html and ".vf-a{" in html, "答复区有可读样式")
    ok("white-space:pre-wrap" in html and "word-break:break-word" in html,
       "长答复自动换行，不出现横向滚动")
    ok("Escape&&vf" in html or "e.key===\"Escape\"&&vf" in html, "ESC 可关结果弹窗")
    ok('getElementById("verifyOverlay").classList.contains("show")' in html,
       "结果弹窗打开时不轮询重绘打断阅读")
    ok("不归档、不重做" in html, "弹窗说清这不是归档也不是重做")
    ok('action in ("核实", "核实细节")' in wsrc, "飞书/Claw 指令在位")
    ok("核实答复" in wsrc, "飞书回答会推回群")
    ok('"answer_who"' in srv and '"executor_label"' in srv, "接口把回答者身份回给页面")
    ok("谁答的：" in wsrc, "飞书回答也写明谁答的")
    ok('class="pend-who"' in html and "写这份产出" in html, "卡上标明产出执行者")
    ok("核实细节：<b>内置核实助手（独立模型）</b>" in html,
       "卡上标明核实助手用独立模型")
    ok("同一个内置 AI" not in html, "不再说核实助手就是出稿那位")
    ok("answer_who" in html, "每条核实记录标明谁答的")
    ok("不是写这份产出的" in html, "弹窗说清不是作者本人在答")
    ok('entry["executor"] = executor_of(s)' in dsrc, "新卡写入执行者字段")
    ok("model=cfg_model or None" in dsrc, "核实用主模型不被分析小模型覆盖")
    ok("s[\"status\"]" not in dsrc[dsrc.find("def verify_detail("):dsrc.find("def apply_feedback(")],
       "核实分支不改会话状态")
    ok("apply_feedback" not in dsrc[dsrc.find("def verify_detail("):dsrc.find("def apply_feedback(")],
       "核实分支不触发重做")

    print("\n全部通过：%d 项" % PASS[0])
finally:
    da._llm = old_llm
    da.main_model_name = old_main
