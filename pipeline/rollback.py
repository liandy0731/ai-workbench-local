#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回退一步：把已完成的卡/会话退回上一个人力决策点。

设计要点（2026-12-02 [[owner]] 拍板）：
- 回退目标一律是「人工决策点」，不退回 analyzing/executing 这类自动环节，
  否则心跳 10 分钟后会自动续跑，违反「回退后停下等人推」。
- 旧产物另存到 output_dir/_旧版/<时间戳>/，卡上打「有旧版」角标，不删文件。
- 派生事项/子需求不撤销，只在确认框提示。
- 每一步改文件前先备份，全程写审计日志，可回滚。
"""

import datetime
import json
import os
import shutil
from pathlib import Path

BASE = os.path.dirname(os.path.abspath(__file__))
WORKBENCH = os.path.normpath(os.path.join(BASE, "..", "..", "个人工作台", "workbench"))
PENDING = os.path.join(WORKBENCH, "pending_review.json")
DATA = os.path.join(WORKBENCH, "data.json")
AUDIT = os.path.join(WORKBENCH, "rollback_log.jsonl")

# 各类卡回退后，会话要落到的「人工决策点」状态。
# 没有会话的老单（kind 为空 / lex_confirm）不必写会话，只改卡。
KIND_TO_SESSION_STATUS = {
    "req_dispatch": "analyzing",   # 纪要分流卡：回待分流（带 dispatch_pending，心跳跳过）
    "req_ask": "asking",           # 追问卡：回追问
    "req_review": "ready",         # 需求评审卡：回待评审
    "approval": "待批阅",          # 批阅卡：回待批阅
}

TARGET_PAGE = {
    "req_dispatch": "review",      # 待审队列
    "req_ask": "ask",              # 追问队列
    "req_review": "review",        # 待审队列
    "approval": "read",            # 待阅队列
    "lex_confirm": "ask",          # 词表确认卡回追问队列（跟 tabOf 一致）
}

PAGE_LABEL = {"ask": "追问队列", "review": "待审队列", "read": "待阅队列", "tasks": "事项看板"}

# 事项状态回退映射（事项看板任务卡）
TASK_STATUS_BACK = {"已完成": "进行中", "已终止": "待处理"}


def _ts():
    return datetime.datetime.now().strftime("%Y%m%d-%H%M%S")


def _now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M")


def _audit(rec):
    try:
        with open(AUDIT, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _backup(path, ts):
    if not os.path.isfile(path):
        return ""
    dst = f"{path}.bak-rollback-{ts}"
    shutil.copy2(path, dst)
    return dst


def _move_old_outputs(output_dir, ts, keep_all=False):
    """把执行产出另存到 _旧版/<时间戳>/。

    keep_all=True（纪要分流卡回退）：纪要 + 原始素材是回退后继续分流/回听的依据，
    一律留原处，一件不搬；否则搬走就自废武功。只给真正重出稿的场景留旧版。
    """
    if not output_dir or not os.path.isdir(output_dir) or keep_all:
        return {"moved": [], "dir": ""}
    root = Path(output_dir)
    old_root = root / "_旧版" / ts
    moved = []
    try:
        for p in sorted(root.iterdir()):
            if p.name.startswith("_旧版") or p.name.startswith("."):
                continue
            old_root.mkdir(parents=True, exist_ok=True)
            shutil.move(str(p), str(old_root / p.name))
            moved.append(p.name)
    except Exception:
        pass
    return {"moved": moved, "dir": str(old_root) if moved else ""}


def plan_req(item, session=None):
    """算一张已完成需求卡的回退方案，不改任何文件。"""
    kind = item.get("kind") or ""
    status = item.get("status") or ""
    if status not in ("approved", "archived", "rejected"):
        return {"ok": False, "error": f"卡片当前状态「{status}」不是终态，不用回退"}
    if kind not in KIND_TO_SESSION_STATUS and kind != "lex_confirm":
        # 老单（kind 空）：退回待审队列即可，没有会话
        pass
    target_status = KIND_TO_SESSION_STATUS.get(kind)
    page = TARGET_PAGE.get(kind, "review")
    sess_status = target_status
    if kind == "req_dispatch":
        # 纪要已存在 → dispatch_pending=True 会让心跳跳过自动续跑
        extra = {"dispatch_pending": True}
    else:
        extra = {}
    has_session = bool((session or {}).get("id"))
    return {
        "ok": True,
        "kind": kind,
        "from_status": status,
        "to_status": "pending",
        "to_page": page,
        "to_page_label": PAGE_LABEL[page],
        "sess_status": sess_status,
        "sess_extra": extra,
        "has_session": has_session,
        "note": f"退回{PAGE_LABEL[page]}，状态回到人工决策点；已出的稿留在 _旧版，不自动重跑",
        "warn": _derived_warn(item),
    }


def _derived_warn(item):
    parts = []
    if item.get("child_reqs"):
        parts.append(f"派生子需求 {len(item['child_reqs'])} 条（不会撤销）")
    if item.get("task_ids"):
        parts.append(f"派生事项 {len(item['task_ids'])} 条（不会撤销）")
    if item.get("auto_task_id"):
        parts.append("批阅通过时自动登记的事项（不会撤销）")
    return "；".join(parts)


def rollback_req(req_id, da):
    """把一张已完成需求卡退回上一人工决策点。da 为 demand_agent 模块。"""
    ts = _ts()
    session = None
    try:
        session = da._load(req_id)
    except Exception:
        session = None

    d = json.load(open(PENDING, encoding="utf-8"))
    item = next((x for x in d.get("items", []) if x.get("id") == req_id), None)
    if not item:
        return {"ok": False, "error": "找不到这张卡"}
    plan = plan_req(item, session)
    if not plan.get("ok"):
        return plan

    backups = [_backup(PENDING, ts)]
    # 纪要分流卡回退后还要靠纪要 + 原始素材继续分流，产出一件都不搬；
    # 只有批阅通过这类「重出稿」场景才把旧执行产物另存 _旧版。
    old = _move_old_outputs(item.get("output_dir"), ts,
                            keep_all=(item.get("kind") == "req_dispatch"))

    # 会话退回人工决策点：只改状态和必要标志，不碰其余字段
    if plan["has_session"] and plan.get("sess_status"):
        try:
            backups.append(_backup(
                os.path.join(BASE, "需求会话", f"{req_id}.json"), ts))
            session["status"] = plan["sess_status"]
            for k, v in plan["sess_extra"].items():
                session[k] = v
            da._save(session)
        except Exception as e:
            return {"ok": False, "error": f"会话回退失败：{e}"}

    # 卡片回到待处理队列
    item["status"] = "pending"
    item["kind"] = item.get("kind") or "req_dispatch"
    item["prev_stage"] = plan["from_status"]
    item.setdefault("rollback_history", []).append({
        "at": _now(), "from": plan["from_status"], "to": "pending",
        "sess_status": plan.get("sess_status"), "old_version_dir": old["dir"] or "",
    })
    if old["moved"]:
        item["has_old_version"] = True
    item["rollback_note"] = plan["note"]
    item.pop("review", None)
    json_tmp = PENDING + ".tmp"
    with open(json_tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(json_tmp, PENDING)

    _audit({"at": _now(), "scope": "req", "id": req_id,
            "from": plan["from_status"], "to": "pending",
            "page": plan["to_page"], "sess_status": plan.get("sess_status"),
            "old_version_dir": old["dir"], "backups": [b for b in backups if b]})
    return {"ok": True, "id": req_id, "to_page": plan["to_page"],
            "to_page_label": plan["to_page_label"], "note": plan["note"],
            "warn": plan["warn"], "old_version_dir": old["dir"],
            "moved": old["moved"], "backup": backups[0] if backups and backups[0] else ""}


def plan_task(task):
    status = task.get("status") or ""
    target = TASK_STATUS_BACK.get(status)
    if not target:
        return {"ok": False, "error": f"事项状态「{status}」不支持回退"}
    return {"ok": True, "from": status, "to": target,
            "note": f"事项状态从「{status}」退回「{target}」，进度日志保留"}


def rollback_task(task_id):
    ts = _ts()
    d = json.load(open(DATA, encoding="utf-8"))
    task = next((x for x in d.get("tasks", []) if x.get("id") == task_id), None)
    if not task:
        return {"ok": False, "error": "找不到这条事项"}
    plan = plan_task(task)
    if not plan.get("ok"):
        return plan
    backup = _backup(DATA, ts)
    task.setdefault("progress_log", []).append({
        "at": _now(), "text": f"回退一步：{plan['from']} → {plan['to']}（旧进度保留）"})
    task["status"] = plan["to"]
    task.pop("closed_at", None)
    task.pop("terminate_reason", None)
    task["prev_stage"] = plan["from"]
    json_tmp = DATA + ".tmp"
    with open(json_tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(json_tmp, DATA)
    _audit({"at": _now(), "scope": "task", "id": task_id,
            "from": plan["from"], "to": plan["to"], "backup": backup})
    return {"ok": True, "id": task_id, "to": plan["to"], "note": plan["note"],
            "backup": backup}
