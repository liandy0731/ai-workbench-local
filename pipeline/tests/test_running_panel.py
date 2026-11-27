# -*- coding: utf-8 -*-
"""「执行中」页卡回归测试（2026-11-09 需求方：后台几个任务在跑、是 Codex 还是 DSH）。

覆盖：三路数据合并（会话档案 / 重做卡 / 运行台账）、执行器识别、
卡住判定、残留牌子自愈、汇总与排序、worker 立牌报平安撤牌、前后端契约。
全程临时目录 + monkeypatch，不碰真实数据。
"""
import datetime
import io
import json
import os
import shutil
import sys
import tempfile

BASE = os.path.dirname(os.path.abspath(__file__))
WORKBENCH = r"D:\WorkBuddy\个人工作台\workbench"
sys.path.insert(0, BASE)
sys.path.insert(0, WORKBENCH)
import demand_agent as da  # noqa: E402
import serve  # noqa: E402

PASS = [0]


def ok(cond, name):
    if cond:
        PASS[0] += 1
    else:
        raise AssertionError("FAIL: " + name)


def ts(sec_ago=0, with_sec=True):
    fmt = "%Y-%m-%d %H:%M:%S" if with_sec else "%Y-%m-%d %H:%M"
    return (datetime.datetime.now() - datetime.timedelta(seconds=sec_ago)).strftime(fmt)


def setup(pending=None):
    """每个用例一套干净的临时流水线目录。"""
    tmp = tempfile.mkdtemp(prefix="wb_running_")
    sess = os.path.join(tmp, "需求会话")
    run = os.path.join(tmp, "运行台账")
    os.makedirs(sess)
    os.makedirs(run)
    serve.PIPELINE_DIR = tmp
    serve.load_pending = lambda: {"items": pending or []}
    da.SESSION_DIR = sess
    da.RUN_DIR = run
    return tmp, sess, run


def write_sess(sess, rid, status="executing", **kw):
    s = {"id": rid, "status": status, "title": "测试需求：" + rid[-6:],
         "executor": "codex", "updated_at": ts(120, False),
         "created_at": ts(600, False), "output_dir": r"D:\产出\demo",
         "self_review_round": 0}
    s.update(kw)
    with io.open(os.path.join(sess, rid + ".json"), "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=1)
    return s


def write_marker(run, rid, **kw):
    m = {"req_id": rid, "pid": 4242, "executor": "codex", "mode": "exec",
         "stage": "正在写产出", "title": "", "output_dir": "",
         "started_at": ts(120), "heartbeat_at": ts(3), "state": "running"}
    m.update(kw)
    with io.open(os.path.join(run, rid + ".json"), "w", encoding="utf-8") as f:
        json.dump(m, f, ensure_ascii=False, indent=1)
    return m


def by_id(d, rid):
    return next((x for x in d["items"] if x["id"] == rid), None)


# ---------------------------------------------------------------- 1. 空态
print("=== 1. 空态 / 最近一次完成时间 ===")
tmp, sess, run = setup()
write_sess(sess, "REQ-20990101-010000", status="done", updated_at="2026-11-09 10:30")
write_sess(sess, "REQ-20990101-020000", status="待批阅", updated_at="2026-11-09 11:31")
d = serve.read_running()
ok(d["ok"] is True, "接口 ok")
ok(d["summary"]["total"] == 0, "没有执行中任务")
ok(d["last_finished_at"] == "2026-11-09 11:31", "最近一次完成时间取最大 updated_at")
ok(d["items"] == [], "空列表")

# ---------------------------------------------------------------- 2. 会话档案
print("=== 2. 会话档案识别出执行器与阶段 ===")
tmp, sess, run = setup()
write_sess(sess, "REQ-20990101-030000", status="executing", executor="codex")
write_sess(sess, "REQ-20990101-040000", status="self_review", executor="dsh",
           self_review_round=2)
write_sess(sess, "REQ-20990101-050000", status="analyzing", executor="")
d = serve.read_running()
a, b, c = (by_id(d, "REQ-20990101-0" + x) for x in ("30000", "40000", "50000"))
ok(d["summary"]["total"] == 3, "三条执行中")
ok(a["engine"] == "Codex" and a["stage"] == "正在写产出", "Codex 识别")
ok(b["engine"] == "DSH" and b["stage"] == "正在自检", "DSH 识别")
ok(c["engine"] == "未指定" and c["health"] == "starting", "analyzing 算刚启动")
ok(a["health"] == "starting", "刚派发无牌子不算卡住")
ok(d["summary"]["codex"] == 1 and d["summary"]["dsh"] == 1, "按执行器汇总")
ok(d["summary"]["unknown"] == 1, "未指定单列")
ok("已跑" not in a["elapsed_text"] and "分钟" in a["elapsed_text"], "耗时说人话")

# ---------------------------------------------------------------- 3. 牌子/心跳
print("=== 3. 运行台账：正常 / 卡住 / 阶段刷新 ===")
tmp, sess, run = setup()
write_sess(sess, "REQ-20990101-060000", status="executing", executor="codex")
write_sess(sess, "REQ-20990101-070000", status="self_review", executor="dsh",
           self_review_round=2)
write_marker(run, "REQ-20990101-060000", heartbeat_at=ts(2))
write_marker(run, "REQ-20990101-070000", heartbeat_at=ts(200),
             stage="正在自检（第 2 轮）", executor="dsh")
d = serve.read_running()
a, b = (by_id(d, "REQ-20990101-0" + x) for x in ("60000", "70000"))
ok(a["health"] == "running" and a["alive"] is True, "心跳新鲜=正常运行")
ok(b["health"] == "stalled" and "可能卡住" in b["health_text"], "心跳过期=可能卡住")
ok("第 2 轮" in b["stage"], "牌子上的自检轮次覆盖会话阶段")
ok(b["pid"] == 4242 and b["has_marker"] is True, "进程号带出")
ok(d["summary"]["stalled"] == 1, "卡住数进汇总")
ok(d["items"][0]["health"] == "stalled", "卡住的排最前")

# ---------------------------------------------------------------- 4. 老任务无牌子
print("=== 4. 没有运行程序且跑太久 -> 提示中断 ===")
tmp, sess, run = setup()
write_sess(sess, "REQ-20990101-080000", status="executing",
           updated_at=ts(1800, False), created_at=ts(2400, False))
d = serve.read_running()
a = by_id(d, "REQ-20990101-080000")
ok(a["health"] == "stalled" and "没查到运行程序" in a["health_text"], "僵尸会话告警")

# ---------------------------------------------------------------- 5. 重做卡
print("=== 5. 重做卡：从待阅队列消失后在这里露面 ===")
tmp, sess, run = setup(pending=[{
    "id": "REQ-20990101-090000", "kind": "approval", "status": "redoing",
    "title": "制造业案例文章", "redo_started_at": "2026-11-09 11:20",
    "created_at": "2026-11-09 10:00", "redo_note": "数字要补出处",
}])
d = serve.read_running()
a = by_id(d, "REQ-20990101-090000")
ok(a is not None, "重做卡进执行中页卡")
ok("按你的批阅意见重做" in a["stage"], "阶段说人话")
ok(a["redo_note"] == "数字要补出处", "带出重做意见")
ok(a["started_at"] == "2026-11-09 11:20", "开始时间取点重做的时刻")
ok(a["health"] == "stalled", "重做卡没有程序在跑要提示")

# ---------------------------------------------------------------- 6. 执行器回退
print("=== 6. CLI 挂了回退内置模型，显示真正在干活的 ===")
tmp, sess, run = setup()
write_sess(sess, "REQ-20990101-100000", status="executing", executor="codex",
           workbuddy_fallback=True)
d = serve.read_running()
a = by_id(d, "REQ-20990101-100000")
ok(a["engine_key"] == "workbuddy" and "内置 AI" in a["engine"], "回退后显示内置 AI")
ok(d["summary"]["workbuddy"] == 1, "汇总归到内置 AI")

# ---------------------------------------------------------------- 7. 牌子自愈 / 补出稿
print("=== 7. 残留牌子自愈、补出稿只靠牌子也能显示 ===")
tmp, sess, run = setup()
write_sess(sess, "REQ-20990101-110000", status="done", updated_at=ts(60, False))
write_marker(run, "REQ-20990101-110000", heartbeat_at=ts(600))
write_marker(run, "REQ-20990101-120000", heartbeat_at=ts(2),
             executor="workbuddy", mode="regen", stage="正在补出稿（内置 AI）",
             title="补出稿任务")
write_marker(run, "REQ-20990101-130000", heartbeat_at=ts(600),
             stage="正在自检（第 1 轮）")   # 连会话档案都没有的孤儿牌
d = serve.read_running()
ok(by_id(d, "REQ-20990101-110000") is None, "终态+心跳停=残留牌子不展示")
ok(not os.path.exists(os.path.join(run, "REQ-20990101-110000.json")), "残留牌子已删除")
ok(by_id(d, "REQ-20990101-130000") is None, "无会话档案的孤儿牌不展示")
ok(not os.path.exists(os.path.join(run, "REQ-20990101-130000.json")), "孤儿牌已删除")
b = by_id(d, "REQ-20990101-120000")
ok(b is not None and b["health"] == "running", "补出稿靠新鲜牌子显示")
ok(b["engine"] == "内置 AI（WorkBuddy）" and b["mode"] == "regen", "补出稿执行器/模式")

# ---------------------------------------------------------------- 8. 时间工具
print("=== 8. 时间解析与耗时文案 ===")
ok(serve._parse_dt("2026-11-09 11:20:30") is not None, "秒级时间")
ok(serve._parse_dt("2026-11-09 11:20") is not None, "分钟级时间")
ok(serve._parse_dt("2026/11/09 11:20") is not None, "斜杠时间")
ok(serve._parse_dt("2026-11-09T11:20:30") is not None, "ISO 时间")
ok(serve._parse_dt("") is None and serve._parse_dt("瞎写") is None, "脏时间不炸")
ok(serve._elapsed_text(5) == "5 秒", "秒")
ok(serve._elapsed_text(185) == "3 分钟", "分钟")
ok(serve._elapsed_text(7500) == "2 小时 5 分", "小时")

# ---------------------------------------------------------------- 9. worker 牌子生命周期
print("=== 9. demand_agent 立牌 / 报平安 / 撤牌 ===")
tmp, sess, run = setup()
write_sess(sess, "REQ-20990101-130000", status="executing", executor="dsh")
p = da.run_marker_start("REQ-20990101-130000", mode="exec", stage="正在写产出")
m = json.load(io.open(p, encoding="utf-8"))
ok(m["executor"] == "dsh" and m["pid"] == os.getpid(), "立牌带执行器和进程号")
ok(m["title"].startswith("测试需求"), "立牌带标题")
da.run_marker_touch("REQ-20990101-130000", stage="正在自检（第 1 轮）")
m = json.load(io.open(p, encoding="utf-8"))
ok(m["stage"] == "正在自检（第 1 轮）" and m["state"] == "running", "报平安更新阶段")
da.run_marker_finish("REQ-20990101-130000")
ok(not os.path.exists(p), "收工撤牌")
# 回归：self_review 在单测/手工调用里也会 touch，早期版本会造出假牌子，
# 测试跑完没人撤，页卡上就多出几个永远卡住的假任务。
da.run_marker_touch("REQ-20990101-130000", stage="正在自检（第 1 轮）")
ok(not os.path.exists(p), "没立过牌时 touch 绝不造假牌")

# ---------------------------------------------------------------- 10. 前后端契约
print("=== 10. 前后端契约 ===")
s_py = io.open(os.path.join(WORKBENCH, "serve.py"), encoding="utf-8").read()
h = io.open(os.path.join(WORKBENCH, "dashboard.html"), encoding="utf-8").read()
w_py = io.open(os.path.join(BASE, "exec_worker.py"), encoding="utf-8").read()
ok('p == "/api/running"' in s_py, "GET 路由已注册")
ok("read_running()" in s_py, "路由调 read_running")
ok('data-tab="running"' in h, "页卡按钮在位")
ok('id="runningPanel"' in h and 'id="tabRunningCount"' in h, "面板与徽标在位")
ok("running:{title:" in h, "TAB_META 注册 running")
ok("async function loadRunning" in h and "function renderRunning" in h, "加载与渲染函数")
ok("loadRunning();\n  }catch(e)" in h or "loadRunning();" in h, "轮询里自动更新")
ok('id="runningRefresh"' in h and 'closest("#runningRefresh")' in h, "手动刷新按钮")
ok(".run-card" in h and "run-tech" in h, "卡片与技术信息折叠样式")
ok("word-break:break-word" in h and "minmax(min(" in h, "遵守无横向滚动规则")
ok("run_marker_start" in w_py and "run_marker_finish" in w_py, "worker 接入立牌/撤牌")
ok("run_marker_heartbeat" in w_py, "worker 有心跳线程")
ok("run_marker_start" in s_py, "补出稿也立牌")
ok("run_marker_touch" in io.open(os.path.join(BASE, "demand_agent.py"),
                                encoding="utf-8").read(), "自批阅刷新阶段")

# ---------------------------------------------------------------- 清理
for d in (tmp,):
    shutil.rmtree(d, ignore_errors=True)
print("ALL PASS:", PASS[0], "项")
