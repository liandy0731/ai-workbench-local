#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
智能工作台 - 提醒内容生成脚本（WorkBuddy 客户端提醒）
读取 data.json（含 projects / tasks），按 morning/afternoon 模式
生成 markdown 提醒文本，由 WorkBuddy 自动化在客户端展示。

用法: python send_reminder.py [morning|afternoon]
依赖: 仅 Python 标准库（无需 pip install）
"""
import json
from identity import R  # 身份文案脱敏层（真名从本地 config.json 读）
import sys
import os
from datetime import datetime, date

BASE = os.path.dirname(os.path.abspath(__file__))
PROJ_FILE = os.path.join(BASE, "projects.json")
TASK_FILE = os.path.join(BASE, "tasks.json")
LEGACY = os.path.join(BASE, "data.json")
LEGACY_BAK = os.path.join(BASE, "data.json.corrupt.bak")


def _load_json(path):
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def load():
    # 优先使用 data.json（看板实际数据源，serve.py / add_task.py / update_task.py 均读写此文件）
    data = _load_json(LEGACY)
    if data is not None and ("projects" in data or "tasks" in data):
        return data
    # 兜底：旧版拆分文件 projects.json + tasks.json
    projs = _load_json(PROJ_FILE)
    tasks = _load_json(TASK_FILE)
    if projs is not None or tasks is not None:
        return {
            "projects": (projs.get("projects", []) if isinstance(projs, dict) else (projs or [])),
            "tasks": (tasks.get("tasks", []) if isinstance(tasks, dict) else (tasks or [])),
        }
    # 最后兜底：损坏备份
    bak = _load_json(LEGACY_BAK)
    if bak:
        return bak
    return {"projects": [], "tasks": []}


def parse_due(s):
    if not s:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except Exception:
        return None


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "morning"
    state = load()
    projs = state.get("projects", [])
    tasks = state.get("tasks", [])
    cfg_path = os.path.join(BASE, "config.json")
    user = R("[[owner]]")
    if os.path.exists(cfg_path):
        with open(cfg_path, encoding="utf-8") as f:
            user = json.load(f).get("user_name", R("[[owner]]"))

    today = date.today()

    DONE_SET = ("完成", "已关闭", "done", "已完成", "已终止")
    overdue, due_today, due_soon, critical = [], [], [], []
    for t in tasks:
        if t.get("status") in DONE_SET:
            continue
        d = parse_due(t.get("due", ""))
        if t.get("importance_urgency") == "重要且紧急" or t.get("priority") == "高":
            critical.append(t)
        if d is None:
            continue
        delta = (d - today).days
        if delta < 0:
            overdue.append((t, -delta))
        elif delta == 0:
            due_today.append(t)
        elif delta <= 3:
            due_soon.append((t, delta))

    lines = []
    if mode == "morning":
        lines.append(f"# 📅 早间规划 · {today.strftime('%Y-%m-%d')} 09:30")
        lines.append(f"> {user}，新的一天，先看今天要拿下什么。\n")
        lines.append("## 🎯 重要且紧急（优先处理）")
        if critical:
            for t in critical:
                lines.append(f"- **{t['title']}** 〔{t.get('project', '') or '无项目'}〕")
                if t.get("progress"):
                    lines.append(f"  - 当前进度：{t['progress']}")
        else:
            lines.append("- 暂无重要且紧急事项，安排些推进型任务")
        lines.append("\n## ⏰ 今日到期")
        lines.append("\n".join(f"- {t['title']}" for t in due_today) if due_today else "- 无")
        lines.append("\n## 📂 项目进展")
        for p in projs:
            lines.append(f"- **{p['name']}** 〔{p.get('status', '')}〕→ 下一步：{p.get('next_step', '')}")
    else:
        lines.append(f"# 🔔 下午跟进 · {today.strftime('%Y-%m-%d')} 14:00")
        lines.append(f"> {user}，中午过半，确认一下进度。\n")
        lines.append("## 📌 剩余今日待办")
        open_tasks = [t for t in tasks if t.get("status") not in DONE_SET]
        if open_tasks:
            for t in open_tasks:
                prog = f" → {t['progress']}" if t.get("progress") else ""
                lines.append(f"- {t['title']} 〔{t.get('importance_urgency', '')}〕{prog}")
        else:
            lines.append("- 全部清空，漂亮")
        lines.append("\n## ⚠️ 逾期预警")
        if overdue:
            lines.append("\n".join(f"- ❗ {t['title']} 已逾期 {days} 天" for t, days in overdue))
        else:
            lines.append("- 无逾期，保持住")

    if due_soon:
        lines.append("\n## 🔜 3日内到期")
        lines.append("\n".join(f"- {t['title']}（{d}天后，{t.get('due', '')}）" for t, d in due_soon))

    print("\n".join(lines))


if __name__ == "__main__":
    main()
