#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""更新已有事项的「当前进度 / 状态 / 终止原因」，并自动追加带时间戳的进度记录。

按标题关键词匹配（支持模糊匹配，不区分大小写）。

用法:
  python update_task.py "湖沁" --progress "已看 3 个场地，待比价"
  python update_task.py "湖沁" --status 已完成
  python update_task.py "湖沁" --status 已终止 --reason 市场因素
  python update_task.py "湖沁" --progress "业主涨价，暂停" --status 已终止 --reason 市场因素

参数:
  --progress 新的当前进度（与旧值不同才追加日志）
  --status   待处理 / 进行中 / 已完成 / 已终止 / 挂起
  --reason   终止原因（status=已终止 时生效）
  --due      顺带修改计划截止日期 YYYY-MM-DD
  --exact    标题完全匹配（默认模糊包含）
无参数时仅打印匹配到的事项与现有进度记录。
"""
import argparse
import json
import os
import sys
from datetime import date, datetime

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data.json")
TASK_STATUS = ["待处理", "进行中", "已完成", "已终止", "挂起"]
CLOSED = ["已完成", "已终止"]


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


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("keyword")
    ap.add_argument("--progress", default="")
    ap.add_argument("--status", default="")
    ap.add_argument("--reason", default="")
    ap.add_argument("--due", default="")
    ap.add_argument("--exact", action="store_true")
    a = ap.parse_args()

    if a.status and a.status not in TASK_STATUS:
        print("状态必须是以下之一：" + " / ".join(TASK_STATUS))
        sys.exit(1)

    d = load()
    kw = a.keyword.strip().lower()
    if a.exact:
        hits = [t for t in d["tasks"] if t.get("title", "") == a.keyword]
    else:
        hits = [t for t in d["tasks"] if kw in t.get("title", "").lower()]

    if not hits:
        print(f"未匹配到标题包含「{a.keyword}」的事项。")
        sys.exit(1)
    if len(hits) > 1:
        print(f"匹配到 {len(hits)} 条，请用更精确的关键词或加 --exact：")
        for t in hits:
            print("  -", t["title"], "〔", t.get("status", ""), "〕")
        sys.exit(1)

    t = hits[0]
    if not (a.progress or a.status or a.reason or a.due):
        print(f"【{t['title']}】状态：{t.get('status','')} ｜ 当前进度：{t.get('progress','') or '（空）'}")
        for e in t.get("progress_log", []):
            print(f"  {e.get('at','')}  {e.get('text','')}")
        return

    log = list(t.get("progress_log") or [])
    if a.progress and a.progress != (t.get("progress") or ""):
        log.append({"at": now_str(), "text": a.progress})
        t["progress"] = a.progress
    if a.status and a.status != (t.get("status") or ""):
        txt = f"状态：{t.get('status') or '未设'} → {a.status}"
        if a.status == "已终止" and a.reason:
            txt += f"（原因：{a.reason}）"
        log.append({"at": now_str(), "text": txt})
        t["status"] = a.status
        t["closed_at"] = date.today().isoformat() if a.status in CLOSED else ""
        if a.status != "已终止":
            t["terminate_reason"] = ""
    if a.reason and t.get("status") == "已终止":
        t["terminate_reason"] = a.reason
    if a.due:
        t["due"] = a.due
    t["progress_log"] = log

    save(d)
    print(f"已更新【{t['title']}】：状态={t.get('status','')} 进度={t.get('progress','') or '（空）'}")
    if t.get("terminate_reason"):
        print(f"  终止原因：{t['terminate_reason']}")
    print("看板将在 10 秒内自动刷新。")


if __name__ == "__main__":
    main()
