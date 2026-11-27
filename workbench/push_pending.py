#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 AI 分析草稿推进「待审队列」，等需求方在工作台 /review 页面处理。

用法：
  python push_pending.py --draft-file draft.json --source "负责人群聊_公司项目申报.md"
  python push_pending.py --draft-file draft.json --source xxx.md --context ctx.json

draft.json 结构（就是 watcher 现在 ask_llm 返回的那份 JSON）：
  {"title","project","iu","due","requirement","background","questions","deliverable"}
ctx.json 可选，检索到的历史片段：
  [{"title":"...","snippet":"..."}]

watcher 改造后，把原本「直接 register_task + 落盘」的那段，改成调用本脚本。
"""
import argparse
import json
import os
import random
import sys
import time

# 2026-11-05 修复：子进程管道 GBK 编码打印特殊字符会炸，统一 utf-8 输出
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

BASE = os.path.dirname(os.path.abspath(__file__))
PENDING = os.path.join(BASE, "pending_review.json")


def new_id():
    return "pr" + time.strftime("%Y%m%d%H%M%S") + "".join(
        random.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(3)
    )


def load():
    if not os.path.exists(PENDING):
        return {"items": []}
    with open(PENDING, encoding="utf-8") as f:
        d = json.load(f)
    d.setdefault("items", [])
    return d


def save(d):
    tmp = PENDING + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
    os.replace(tmp, PENDING)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--draft-file", required=True, help="AI 分析结果 JSON 文件")
    ap.add_argument("--source", required=True, help="来源文件名")
    ap.add_argument("--origin", default="inbox", help="来源通道：inbox/claw/ob")
    ap.add_argument("--context", default="", help="召回的历史片段 JSON 文件（可选）")
    a = ap.parse_args()

    with open(a.draft_file, encoding="utf-8") as f:
        draft = json.load(f)
    if not isinstance(draft, dict) or not draft.get("title"):
        raise SystemExit("draft 文件必须是含 title 的 JSON 对象")

    context = []
    if a.context and os.path.exists(a.context):
        with open(a.context, encoding="utf-8") as f:
            context = json.load(f) or []

    d = load()
    dup = [x for x in d["items"]
           if x.get("source_file") == a.source and x.get("status") == "pending"]
    if dup:
        print(f"该来源已在待审队列中，跳过：{a.source}")
        return

    item = {
        "id": new_id(),
        "created_at": time.strftime("%Y-%m-%d %H:%M"),
        "status": "pending",
        "source_file": a.source,
        "origin": a.origin,
        "draft": draft,
        "retrieved_context": context[:5],
        "review": None,
    }
    d["items"].append(item)
    save(d)
    print(f"已加入待审队列：{item['id']}｜{draft.get('title')}")


if __name__ == "__main__":
    main()
