# -*- coding: utf-8 -*-
"""项目主数据：C2 的「项目主轴」唯一真相源 = 工作台 data.json 的 projects。

2026-11-11 需求方拍板：
- 项目主数据只认 `D:\\WorkBuddy\\个人工作台\\workbench\\data.json` 里那 7 个；
- `pipeline_config.json` 的 project_rules 降级成「知识库放哪个文件夹」的归档规则，
  不再当项目清单用；
- 需求/事项一律存 `project_id`，不存项目名，以后改名不断链；
- 需求评审页可现场新建项目，同名直接选中不重复建；挂着需求/事项的项目不删只归档。

并发：serve.py 与 add_task.py 也会写 data.json，统一走 tmp + os.replace 原子替换。
"""
import os
import json
import re
from datetime import datetime

DATA_JSON = r"D:\WorkBuddy\个人工作台\workbench\data.json"


def _uid(prefix="pr"):
    import random
    import time
    return prefix + str(int(time.time() * 1000)) + "".join(
        random.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(3))


def load():
    if not os.path.isfile(DATA_JSON):
        return {"projects": [], "tasks": []}
    with open(DATA_JSON, encoding="utf-8") as f:
        d = json.load(f)
    d.setdefault("projects", [])
    d.setdefault("tasks", [])
    return d


def save(d):
    tmp = DATA_JSON + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
    os.replace(tmp, DATA_JSON)


def projects(include_archived=False):
    out = []
    for p in load()["projects"]:
        if not include_archived and str(p.get("status") or "") in ("已归档", "archived"):
            continue
        out.append(p)
    return out


def name_of(pid):
    if not pid:
        return ""
    for p in load()["projects"]:
        if p.get("id") == pid:
            return str(p.get("name") or "")
    return ""


def resolve(value):
    """输入可能是 id 或名字，返回 (project_id, project_name)。找不到返回 ('', '')。"""
    v = str(value or "").strip()
    if not v:
        return "", ""
    d = load()
    for p in d["projects"]:
        if p.get("id") == v or str(p.get("name") or "") == v:
            return str(p.get("id") or ""), str(p.get("name") or "")
    return "", ""


def create(name, due="", note=""):
    """新建项目。同名（忽略大小写/空白）直接返回已有的，不重复建。"""
    n = re.sub(r"\s+", " ", str(name or "")).strip()[:40]
    if not n:
        raise ValueError("项目名不能为空")
    d = load()
    for p in d["projects"]:
        if str(p.get("name") or "").strip().lower() == n.lower():
            return str(p.get("id") or ""), str(p.get("name") or ""), False
    pid = _uid()
    d["projects"].append({
        "id": pid, "name": n, "status": "进行中",
        "importance_urgency": "重要不紧急", "goal": "", "next_step": "",
        "owner": "", "created_at": datetime.now().strftime("%Y-%m-%d"),
        "due": str(due or ""), "note": str(note or "")[:200],
    })
    save(d)
    return pid, n, True


def is_in_use(pid):
    """挂着需求/事项的项目不能删，只能归档。"""
    if not pid:
        return False
    d = load()
    if any(str(t.get("project") or "") == pid and
           str(t.get("status") or "") not in ("已完成", "已终止")
           for t in d["tasks"]):
        return True
    try:
        pending = r"D:\WorkBuddy\个人工作台\workbench\pending_review.json"
        if os.path.isfile(pending):
            with open(pending, encoding="utf-8") as f:
                items = json.load(f).get("items") or []
            if any(str(x.get("project_id") or "") == pid and
                   str(x.get("status") or "") == "pending" for x in items):
                return True
    except Exception:
        pass
    return False


def archive(pid):
    d = load()
    for p in d["projects"]:
        if p.get("id") == pid:
            p["status"] = "已归档"
            p["archived_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
            save(d)
            return True
    return False


def assign_session(s, value):
    """评审拍板后把项目写进会话（id 为准，名字只作展示冗余）。"""
    pid, pname = resolve(value)
    if pid:
        s["project_id"] = pid
        s["project"] = pname
    else:
        # 需求方在群里报了个不存在的名字：不擅自建项目，留空回工作台一键补
        s["project_id"] = ""
        s["project"] = str(value or "").strip()[:40]
    return pid, pname


def display(s, pending_item=None):
    """卡片上显示的项目名：优先会话 project_id，其次卡片，最后退回旧常量。"""
    pid = (s or {}).get("project_id") or ""
    if pid:
        return name_of(pid) or ((s or {}).get("project") or "")
    if (s or {}).get("project"):
        return str(s["project"])
    return (pending_item or {}).get("project") or ""


def from_feishu(text):
    """从「通过，让AI做，归 GEO」这类话里读出项目名。只认明确写法，不猜。"""
    t = str(text or "")
    m = re.search(r"(?:归(?:到|属|入|进)?|项目[:：]?|属于)\s*([^\s，,。；;、]{2,20})", t)
    if not m:
        return ""
    name = m.group(1).strip()
    # 别把执行器名/分工词当项目名
    if re.search(r"AI|ai|codex|dsh|workbuddy|自己|同事|不用|通过", name, re.I):
        return ""
    return name
