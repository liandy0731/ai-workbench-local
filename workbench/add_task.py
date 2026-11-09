#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""工作台速记：命令行追加一条事项或项目到 data.json（看板会在 10 秒内自动刷新）。

用法:
  python add_task.py "事项标题" --project "项目名" --iu "重要不紧急" --due "2026-09-15" \
      --progress "已完成供应商比价" --note "备注"
  python add_task.py "项目名" --type project --iu "重要且紧急" --due "2026-09-30" --goal "目标" --next "下一步"

参数:
  --type     task(默认) | project
  --iu       重要且紧急 / 重要不紧急 / 紧急不重要 / 不重要不紧急（默认 重要不紧急）
  --status   事项：待处理/进行中/已完成/已终止/挂起（默认 待处理）；项目默认 进行中
  --progress 当前进度文本（会作为首条带时间戳的进度记录写入 progress_log）
  --reason   终止原因（status=已终止 时生效：市场因素/政策或合规变化/客户需求变化/
             资源或预算不足/优先级调整/技术不可行/其他）
  --project  所属项目名，按名称匹配；匹配不到则记为无项目，除非加 --create-project

更新已有事项的进度/状态请用 update_task.py。
"""
import argparse
import json
import os
import random
import sys
import time
from datetime import date, datetime

# 2026-11-05 修复：被 serve.py 子进程调用时 stdout 是 GBK 管道，
# 标题/备注里有 GBK 外字符（如特殊符号）会 UnicodeEncodeError 炸掉登记
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data.json")
IU = ["重要且紧急", "重要不紧急", "紧急不重要", "不重要不紧急"]
TASK_STATUS = ["待处理", "进行中", "已完成", "已终止", "挂起"]
CLOSED = ["已完成", "已终止"]


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def load():
    if not os.path.exists(DATA):
        return {"projects": [], "tasks": []}
    with open(DATA, encoding="utf-8") as f:
        return json.load(f)


def save(d):
    tmp = DATA + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
    os.replace(tmp, DATA)


def uid():
    return "id" + str(int(time.time() * 1000)) + "".join(
        random.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(3)
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("title")
    ap.add_argument("--type", default="task", choices=["task", "project"])
    ap.add_argument("--project", default="")
    ap.add_argument("--iu", default="重要不紧急")
    ap.add_argument("--due", default="")
    ap.add_argument("--note", default="")
    ap.add_argument("--goal", default="")
    ap.add_argument("--next", dest="next_step", default="")
    ap.add_argument("--status", default="")
    ap.add_argument("--progress", default="")
    ap.add_argument("--reason", default="")
    ap.add_argument("--create-project", action="store_true")
    a = ap.parse_args()

    if a.iu not in IU:
        print("重要紧急程度必须是以下之一：" + " / ".join(IU))
        sys.exit(1)
    if a.type == "task" and a.status and a.status not in TASK_STATUS:
        print("事项状态必须是以下之一：" + " / ".join(TASK_STATUS))
        sys.exit(1)

    d = load()
    today = date.today().isoformat()

    if a.type == "project":
        d["projects"].append({
            "id": uid(), "name": a.title, "status": a.status or "进行中",
            "importance_urgency": a.iu, "goal": a.goal, "next_step": a.next_step,
            "owner": "", "created_at": today, "due": a.due,
        })
        print(f"已添加项目：{a.title}")
    else:
        pid = ""
        if a.project:
            matched = [p for p in d["projects"] if p["name"] == a.project]
            if matched:
                pid = matched[0]["id"]
            elif a.create_project:
                newp = {
                    "id": uid(), "name": a.project, "status": "进行中",
                    "importance_urgency": a.iu, "goal": "", "next_step": "",
                    "owner": "", "created_at": today, "due": "",
                }
                d["projects"].append(newp)
                pid = newp["id"]
                print(f"同时新建项目：{a.project}")
            else:
                print(f"未找到项目「{a.project}」，该事项记为无项目（加 --create-project 可自动新建）")
        status = a.status or "待处理"
        d["tasks"].append({
            "id": uid(), "title": a.title, "project": pid,
            "importance_urgency": a.iu, "status": status,
            "created_at": today, "due": a.due, "note": a.note,
            "progress": a.progress,
            "progress_log": [{"at": now_str(), "text": a.progress or "录入事项（暂无进度描述）"}],
            "terminate_reason": a.reason if status == "已终止" else "",
            "closed_at": today if status in CLOSED else "",
        })
        tail = f"〔项目：{a.project}〕" if (a.project and pid) else ""
        print(f"已添加事项：{a.title}{tail}")

    save(d)
    print("已写入 data.json，看板将在 10 秒内自动刷新。")


if __name__ == "__main__":
    main()
