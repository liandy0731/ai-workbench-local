# -*- coding: utf-8 -*-
"""执行兜底回归单测（2026-11-08 需求方：待阅队列里都是「无产出文件」）。

覆盖：① 执行器 0 产出自动切 workbuddy 补出稿 ② 补救也失败 → 如实标「执行未产出」
      ③ 不达标重做走 workbuddy 带问题重写 ④ workbuddy 不走外部 CLI
      ⑤ 工作台空产出卡给「用 workbuddy 补出稿」按钮 + 诚实提示 ⑥ serve 补出稿接口
隔离临时目录，不碰真实台账 / 飞书群。用法：python test_exec_fallback.py
"""
import json
import os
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

TMP = tempfile.mkdtemp(prefix="wb_fallback_")
SESS = os.path.join(TMP, "需求会话")
os.makedirs(SESS, exist_ok=True)
da.SESSION_DIR = SESS
da.WORKBENCH_PENDING = os.path.join(TMP, "pending_review.json")
with open(da.WORKBENCH_PENDING, "w", encoding="utf-8") as f:
    json.dump({"items": []}, f, ensure_ascii=False)

PASS = [0]


def ok(cond, label):
    assert cond, "FAIL: " + label
    PASS[0] += 1
    print("  OK  " + label)


def mk_sess(rid, **kw):
    s = {"id": rid, "status": "executing", "title": "兜底测试",
         "executor": "dsh", "output_dir": os.path.join(TMP, rid),
         "self_review_round": 0, "draft": {"背景": "b", "要做的事": "t",
                                           "交付物": "d", "验收标准": "a"},
         "history": [], "material": "原文内容", "material_gap": ""}
    os.makedirs(s["output_dir"], exist_ok=True)
    s.update(kw)
    return s


old_save = da._save
old_sync = da._sync_workbench
old_llm = da._llm
old_wb = da.run_workbuddy_exec
da._save = lambda s: s
syncs = []
da._sync_workbench = lambda s, kind, output_files=None: syncs.append(
    (s.get("id"), kind, list(output_files or []), bool(s.get("exec_failed"))))

print("=== 1. workbuddy 不走外部 CLI ===")
ok(da._exec_cmd("prompt", "workbuddy") is None, "_exec_cmd 对 workbuddy 返回 None")

print("=== 2. 执行器 0 产出 → 自动 workbuddy 补出稿一次 ===")
calls = []


def fake_wb(s, redo_note=""):
    calls.append((s["id"], redo_note))
    with open(os.path.join(s["output_dir"], "交付物.md"), "w", encoding="utf-8") as f:
        f.write("# 交付物\n补出稿内容\n")


da.run_workbuddy_exec = fake_wb
da._llm = lambda sys_, usr, timeout=120: json.dumps(
    {"pass": True, "issues": [], "summary": "有产出了，合格"}, ensure_ascii=False)
s1 = mk_sess("REQ-20261108-FB01")
pushed.clear()
r1 = da.self_review(s1)
ok(len(calls) == 1 and calls[0][0] == "REQ-20261108-FB01",
   "0 产出自动调 workbuddy 补出稿（只补一次）")
ok(r1["status"] == "待批阅" and not r1.get("exec_failed"),
   "补出稿后正常自检进待阅，不是失败态")
ok(any("已自动改用 workbuddy" in p for p in pushed), "飞书如实告知自动兜底")
ok(syncs[-1][2] == ["交付物.md"], "工作台条目带上补出的产出文件")

print("=== 3. 补救也失败 → 如实标「执行未产出」，不假称已干完 ===")


def fake_wb_fail(s, redo_note=""):
    raise RuntimeError("模型也挂了")


da.run_workbuddy_exec = fake_wb_fail
s2 = mk_sess("REQ-20261108-FB02")
pushed.clear()
r2 = da.self_review(s2)
ok(r2["status"] == "待批阅" and r2.get("exec_failed") is True,
   "补救失败 → 待批阅 + exec_failed 标记")
ok(any("都没产出文件" in p for p in pushed), "飞书明说执行器和补救都没产出")
ok(not any("已干完" in p for p in pushed), "不再假称「已干完并自检」")
ok(syncs[-1][3] is True and syncs[-1][2] == [],
   "工作台条目带 exec_failed 且产出列表为空")

print("=== 4. 不达标重做：兜底过的单子用 workbuddy 带问题重写 ===")
da.run_workbuddy_exec = fake_wb
rounds = {"n": 0}


def fake_llm2(sys_, usr, timeout=120):
    rounds["n"] += 1
    if rounds["n"] == 1:
        return json.dumps({"pass": False, "issues": ["缺待办表"],
                           "summary": "结构不全"}, ensure_ascii=False)
    return json.dumps({"pass": True, "issues": [], "summary": "改好了"}, ensure_ascii=False)


da._llm = fake_llm2
s3 = mk_sess("REQ-20261108-FB03", workbuddy_fallback=True)
with open(os.path.join(s3["output_dir"], "交付物.md"), "w", encoding="utf-8") as f:
    f.write("# 旧产出\n不达标的内容\n")
calls.clear()
r3 = da.self_review(s3)
ok(len(calls) >= 1 and "缺待办表" in calls[-1][1],
   "重做走 run_workbuddy_exec 且带上不达标意见")
ok(r3["status"] == "待批阅", "重写后自检通过进待阅")
log_r = [f for f in os.listdir(s3["output_dir"]) if f.startswith("_执行日志_round")]
ok(log_r and "workbuddy 带问题重写" in open(
    os.path.join(s3["output_dir"], log_r[0]), encoding="utf-8").read(),
   "重做留执行日志（workbuddy 重写）")

print("=== 5. 前端：空产出卡提示 + 补出稿按钮 ===")
html = open(os.path.join(WORKBENCH_DIR, "dashboard.html"), encoding="utf-8").read()
ok("用 workbuddy 补出稿" in html and 'data-act="regen"' in html,
   "空产出卡给「用 workbuddy 补出稿」按钮")
ok("/api/req_regen" in html, "按钮接补出稿接口")
ok("执行没有产出文件" in html and "不再假装" not in html, "卡上如实提示没产出（不再干巴巴一句）")
ok("AI 已干完并自检" in html and "noOut" in html, "有产出才说已干完（noOut 分支）")

print("=== 6. serve：补出稿接口与后台线程 ===")
srv = open(os.path.join(WORKBENCH_DIR, "serve.py"), encoding="utf-8").read()
ok('"/api/req_regen"' in srv and "def _regen_worker" in srv,
   "serve 有 /api/req_regen + 后台补出稿函数")
ok("threading.Thread(target=_regen_worker" in srv, "补出稿丢后台线程，不堵请求")

print("=== 7. run_workbuddy_exec 支持 redo_note ===")
da_src = open(da.__file__, encoding="utf-8").read()
ok("def run_workbuddy_exec(s, redo_note=\"\"):" in da_src, "出稿函数带 redo_note 参数")
ok("上一轮产出被认为不合格" in da_src, "redo_note 拼进 prompt")

print("=== 8. 产出清单/自检跳过工程垃圾目录 + 封顶 ===")
ok("OUTPUT_JUNK_DIRS" in da_src and "node_modules" in da_src,
   "demand_agent 定义垃圾目录集合")
ok("if d not in OUTPUT_JUNK_DIRS and not d.startswith" in da_src,
   "自检收集跳过 node_modules/.git 等（并排除 _审阅版 这类内部目录）")
ok('room = 50 - len(picked)' in srv and '"truncated": truncated' in srv,
   "产出清单按人读优先封顶 50 条并带 truncated 标记")
ok("d not in da.OUTPUT_JUNK_DIRS" in srv, "产出清单同款垃圾目录过滤")
ok("清单只列前 50 个" in html, "前端提示清单封顶")

da._save = old_save
da._sync_workbench = old_sync
da._llm = old_llm
da.run_workbuddy_exec = old_wb
print("\n全部通过：%d 项" % PASS[0])
