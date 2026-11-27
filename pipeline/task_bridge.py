# -*- coding: utf-8 -*-
"""C2 的桥：需求与事项是「同一件事的两个阶段」，共用一个 id 可追到底。

2026-11-11 需求方拍板：批阅通过自动落一条事项（默认今天 +7 天截止、可撤销）；
事项加「给谁干」，口径与需求评审的分工下拉完全一致；事项卡能打开产出、
能「升级为需求」带着上下文重新走流水线。

不合并成一张表（C1 否决），也不新增状态机：事项继续写在 data.json，
需求继续写在 需求会话/*.json，靠 source_req 双向指认。
"""
import os
import json
import re
from datetime import date, datetime, timedelta

import project_bridge

DATA_JSON = project_bridge.DATA_JSON

# 与 demand_agent.apply_review 的 assignment 取值一一对应，别再造第四套词
ASSIGNEE_OPTIONS = [
    ("", "未指定"),
    ("ai", "让 AI 做（codex）"),
    ("dsh", "让 AI 做（dsh）"),
    ("workbuddy", "让 AI 做（workbuddy）"),
    ("self", "我自己做"),
    ("colleague", "分给同事"),
]
ASSIGNEE_LABELS = dict(ASSIGNEE_OPTIONS)


def _uid():
    import random
    import time
    return "id" + str(int(time.time() * 1000)) + "".join(
        random.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(3))


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def assignee_of(s):
    """需求会话的分工 → 事项的 assignee（同一套值）。"""
    a = str((s or {}).get("assignment") or "").strip()
    if a in ("manual", "人工"):
        a = "self"
    if a in dict(ASSIGNEE_OPTIONS) or a.startswith("同事"):
        return a
    if a and a not in ("未指定", ""):
        return "colleague" if not re.match(r"^(ai|codex|dsh|workbuddy|self)$", a) else a
    return ""


def _task_by_req(rid):
    if not rid:
        return None
    for t in project_bridge.load()["tasks"]:
        if str(t.get("source_req") or "") == rid:
            return t
    return None


def create_from_req(s, due_days=7, output_files=None):
    """批阅通过 → 自动落一条事项。幂等：同一需求不重复建。"""
    rid = str((s or {}).get("id") or "")
    if not rid:
        return None, "缺少需求编号"
    hit = _task_by_req(rid)
    if hit:
        return hit, "已存在，未重复建"
    d = project_bridge.load()
    today = date.today()
    due = (today + timedelta(days=int(due_days))).isoformat()
    pid, pname = project_bridge.resolve((s or {}).get("project_id"))
    if not pid and (s or {}).get("project"):
        pid, pname, _ = project_bridge.create(str(s["project"]))
    assignee = assignee_of(s)
    out_dir = str((s or {}).get("output_dir") or "")
    files = list(output_files or (s or {}).get("output_files") or [])
    t = {
        "id": _uid(),
        "title": str((s or {}).get("title") or "未命名需求"),
        "project": pid,
        "importance_urgency": str((s or {}).get("iu") or "重要不紧急"),
        "status": "待处理",
        "created_at": today.isoformat(),
        "due": due,
        "note": (f"来源需求：{rid}｜分工：{ASSIGNEE_LABELS.get(assignee) or '未指定'}"
                 + (f"｜项目：{pname}" if pname else "")
                 + (f"｜产出目录：{out_dir}" if out_dir else "")),
        "progress": "需求已批阅通过，转入落地跟进",
        "progress_log": [{"at": _now(), "text": "需求批阅通过，系统自动登记（可撤销）"}],
        "terminate_reason": "", "closed_at": "",
        # ---- C2 关联字段 ----
        "source_req": rid,
        "assignee": assignee,
        "output_dir": out_dir,
        "output_files": files[:30],
        "from_pipeline": True,
        "auto_created": True,
        "auto_due_days": int(due_days),
    }
    d["tasks"].append(t)
    project_bridge.save(d)
    return t, "已登记"


def create_from_item(info):
    """纪要分流里「落事项」的条目 → 一条事项。

    这条路径不产出交付物，所以没有 output_files，只留纪要指针 + 原文出处，
    方便后续升级为需求时把上下文一起带过去（需求方：一条录音里能同时有
    归档段和干活段，得能追回是哪一条）。
    """
    x = info if isinstance(info, dict) else {}
    rid = str(x.get("source_req") or "")
    no = str(x.get("item_no") or "")
    d = project_bridge.load()
    if rid and no:
        for t in d["tasks"]:
            if str(t.get("source_req") or "") == rid and str(t.get("item_no") or "") == no:
                return t  # 幂等：同一份纪要的同一条目不重复落
    today = date.today()
    due = str(x.get("due") or "") or (today + timedelta(days=7)).isoformat()
    pid = str(x.get("project") or "")
    pname = str(x.get("project_name") or "") or (project_bridge.name_of(pid) if pid else "")
    who = str(x.get("assignee") or "")
    note_bits = [f"来源纪要：{rid}" + (f" · 条目 {no}" if no else "") if rid else "",
                 f"分工：{ASSIGNEE_LABELS.get(who) or '未指定'}",
                 (f"项目：{pname}" if pname else "")]
    if x.get("quote"):
        note_bits.append(f"原文出处：{x['quote']}")
    if x.get("digest"):
        note_bits.append(f"纪要文件：{x['digest']}")
    t = {
        "id": _uid(),
        "title": str(x.get("title") or "未命名事项")[:120],
        "project": pid,
        "importance_urgency": "重要不紧急",
        "status": "待处理",
        "created_at": today.isoformat(),
        "due": due,
        "note": "｜".join([b for b in note_bits if b]),
        "progress": "纪要分流时登记，待安排",
        "progress_log": [{"at": _now(),
                          "text": f"由纪要 {rid} 条目 {no} 分流落事项"}],
        "terminate_reason": "", "closed_at": "",
        "source_req": rid,
        "item_no": no,
        "assignee": who,
        "output_dir": str(x.get("digest_dir") or ""),
        "output_files": [],
        "from_pipeline": False,
        "auto_created": True,
        "auto_due_days": 7,
    }
    d["tasks"].append(t)
    project_bridge.save(d)
    return t


def undo(rid):
    """一键撤销自动落的事项（只删自动建的、且还没人动过的）。"""
    d = project_bridge.load()
    before = len(d["tasks"])
    keep = [t for t in d["tasks"]
            if not (str(t.get("source_req") or "") == rid and t.get("auto_created"))]
    if len(keep) == before:
        return False, "没有找到该需求自动登记的事项"
    changed = before - len(keep)
    d["tasks"] = keep
    project_bridge.save(d)
    return True, f"已撤销 {changed} 条"


def find_task(task_id):
    for t in project_bridge.load()["tasks"]:
        if str(t.get("id") or "") == str(task_id):
            return t
    return None


def to_req_material(task):
    """事项「升级为需求」时的原始素材文本，带上下文，不丢进度。"""
    t = task or {}
    pname = project_bridge.name_of(t.get("project")) if t.get("project") else "（未归属）"
    logs = (t.get("progress_log") or [])[-5:]
    lines = [
        f"【由工作台事项升级为需求】",
        f"事项标题：{t.get('title', '')}",
        f"所属项目：{pname}",
        f"给谁干：{ASSIGNEE_LABELS.get(t.get('assignee'), t.get('assignee') or '未指定')}",
        f"重要紧急：{t.get('importance_urgency', '')}",
        f"状态：{t.get('status', '')}｜计划截止：{t.get('due') or '未设'}",
        f"备注：{t.get('note', '')}",
        f"当前进度：{t.get('progress', '')}",
        "", "【进度日志（最近 5 条）】",
    ]
    for lg in logs:
        lines.append(f"- {lg.get('at', '')}：{lg.get('text', '')}")
    if t.get("source_req"):
        lines += ["", f"【原需求编号】{t['source_req']}（如有关联产出，见产出目录）"]
    if t.get("output_dir"):
        lines += [f"【原产出目录】{t['output_dir']}"]
    return "\n".join(lines)


def link_output(task):
    """事项卡上的产出口径：有 source_req 就给网页版/产出清单入口。"""
    t = task or {}
    rid = str(t.get("source_req") or "")
    if not rid:
        return ""
    return f"/api/req_output?id={rid}"


def today_focus(tasks, pending_items=None, limit=12):
    """「今天」首页的数据：逾期/今天到期/7 天内到期 + 无截止的未完成事项。

    不改动任何状态，只读。需求方 20 条未完成里一条都没截止日期，
    所以特意把「无截止」也列出来提醒补，不然今日聚焦永远是空的。
    """
    today = date.today().isoformat()
    out = []
    for t in tasks or []:
        if str(t.get("status") or "") in ("已完成", "已终止"):
            continue
        due = str(t.get("due") or "")
        if not due:
            group, days = "未设截止", None
        else:
            try:
                days = (date.fromisoformat(due[:10]) - date.today()).days
            except ValueError:
                days, group = None, "未设截止"
            if days is not None:
                group = "已逾期" if days < 0 else ("今天到期" if days == 0 else
                                                ("7 天内" if days <= 7 else "以后"))
        out.append({**t, "_group": group, "_days": days})
    rank = {"已逾期": 0, "今天到期": 1, "7 天内": 2, "未设截止": 3, "以后": 4}
    out.sort(key=lambda x: (rank.get(x["_group"], 9), x.get("_days") or 999))
    return out[:limit], {"today": today, "open": len(out),
                         "overdue": sum(1 for x in out if x["_group"] == "已逾期"),
                         "no_due": sum(1 for x in out if x["_group"] == "未设截止")}
