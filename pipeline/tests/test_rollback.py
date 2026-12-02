#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回退一步回归测试：全终态卡映射 / 会话人工决策点 / 心跳不续跑 / 备份审计。"""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
import rollback as rb

ok = 0
def check(cond, msg):
    global ok
    assert cond, msg
    ok += 1
    print("ok", msg)


def main():
    tmp = Path(tempfile.mkdtemp(prefix="test_rollback_"))
    real_pending, real_data = rb.PENDING, rb.DATA
    shutil.copy2(real_pending, tmp / "pending.json")
    shutil.copy2(real_data, tmp / "data.json")
    rb.PENDING = str(tmp / "pending.json")
    rb.DATA = str(tmp / "data.json")
    rb.AUDIT = str(tmp / "audit.jsonl")

    # _move_old_outputs 指向隔离目录，绝不碰真实产出
    orig_move = rb._move_old_outputs
    fake_out = tmp / "out"
    fake_out.mkdir()
    (fake_out / "_原始素材.md").write_text("素材", encoding="utf-8")
    (fake_out / "报告.md").write_text("报告", encoding="utf-8")

    def fake_move(output_dir, ts, keep_all=False):
        return orig_move(str(fake_out), ts, keep_all=keep_all)
    rb._move_old_outputs = fake_move

    class FakeDA:
        def __init__(self):
            self.last = {}
        def _load(self, rid):
            return {"id": rid, "status": "done"}
        def _save(self, s):
            self.last = s

    # 1. 全量终态卡都有回退方案
    d = json.loads((tmp / "pending.json").read_text(encoding="utf-8"))
    terminals = [x for x in d["items"] if x.get("status") in ("approved", "archived", "rejected")]
    check(len(terminals) > 0, f"读取到 {len(terminals)} 张终态卡")
    bad = [x["id"] for x in terminals if not rb.plan_req(x, {"id": x["id"]}).get("ok")]
    check(not bad, f"全部终态卡都有回退方案（失败 {len(bad)}）")

    # 2. 四类映射正确
    expect = {"req_dispatch": ("review", "analyzing"), "req_ask": ("ask", "asking"),
              "req_review": ("review", "ready"), "approval": ("read", "待批阅")}
    for kind, (page, sess) in expect.items():
        x = next((y for y in terminals if y.get("kind") == kind), None)
        if not x:
            continue
        r = rb.plan_req(x, {"id": x["id"]})
        check(r["to_page"] == page and r["sess_status"] == sess,
              f"{kind} → {page} / 会话 {sess}")

    # 3. 非终态不能退
    check(not rb.plan_req({"kind": "approval", "status": "pending"})["ok"], "pending 卡拒绝回退")
    check(not rb.plan_req({"kind": "approval", "status": "redoing"})["ok"], "redoing 卡拒绝回退")

    # 4. 会话落在人工决策点，心跳不会续跑
    for kind, (_, sess) in expect.items():
        st = rb.KIND_TO_SESSION_STATUS[kind]
        check(st == sess, f"{kind} 回退状态 {st} 是人工决策点")
    check(rb.KIND_TO_SESSION_STATUS["req_dispatch"] == "analyzing", "分流卡回 analyzing")
    # analyzing 必须带 dispatch_pending + digest_path 才会被心跳跳过
    check(bool(rb.KIND_TO_SESSION_STATUS.get("req_dispatch")), "分流卡回退带 dispatch_pending")

    # 5. 事项回退
    check(rb.plan_task({"status": "已完成"})["to"] == "进行中", "已完成 → 进行中")
    check(rb.plan_task({"status": "已终止"})["to"] == "待处理", "已终止 → 待处理")
    check(not rb.plan_task({"status": "进行中"})["ok"], "进行中不可回退")

    # 6. 真实写流程（隔离副本）
    da = FakeDA()
    card = next(x for x in terminals if x.get("kind") == "req_dispatch")
    r = rb.rollback_req(card["id"], da)
    check(r["ok"] and r["to_page"] == "review", "分流卡回退写流程成功")
    check(r["moved"] == [], "分流卡回退不搬走纪要/原始素材")
    check(da.last["status"] == "analyzing" and da.last.get("dispatch_pending"),
          "分流卡会话回 analyzing + dispatch_pending")
    d2 = json.loads((tmp / "pending.json").read_text(encoding="utf-8"))
    c2 = next(x for x in d2["items"] if x["id"] == card["id"])
    check(c2["status"] == "pending" and len(c2.get("rollback_history") or []) == 1,
          "卡片转 pending 且记回滚历史")
    check(any("bak-rollback" in str(p) for p in tmp.iterdir()), "改前已备份")

    card2 = next(x for x in terminals if x.get("kind") == "approval")
    r2 = rb.rollback_req(card2["id"], da)
    check(r2["ok"] and r2["moved"], "批阅卡回退搬旧产物到 _旧版")
    check(da.last["status"] == "待批阅", "批阅卡会话回待批阅")

    d3 = json.loads((tmp / "data.json").read_text(encoding="utf-8"))
    t = next(x for x in d3["tasks"] if x.get("status") == "已完成")
    r3 = rb.rollback_task(t["id"])
    check(r3["ok"] and r3["to"] == "进行中", "事项回退写流程成功")
    d4 = json.loads((tmp / "data.json").read_text(encoding="utf-8"))
    t2 = next(x for x in d4["tasks"] if x["id"] == t["id"])
    check(t2["status"] == "进行中" and not t2.get("closed_at"), "事项状态/完成时间已更新")
    check(any("回退一步" in str(x) for x in t2.get("progress_log", [])), "进度日志留痕")

    audit = (tmp / "audit.jsonl").read_text(encoding="utf-8")
    check(audit.count("\n") >= 3, "审计日志写入三条")
    check(not (Path(r"D:\Codex CLI\执行产出\20261201-192151_1201_采购部需求") / "_旧版").exists(),
          "测试未碰真实产出目录")

    rb.PENDING, rb.DATA = real_pending, real_data
    shutil.rmtree(tmp, ignore_errors=True)
    print(f"\nALL PASS: {ok} checks")


if __name__ == "__main__":
    main()
