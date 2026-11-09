#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
待审队列命令行 —— 给 agent（电脑端 / 手机端 WorkBuddy 会话）直接调用

用法：
  python review_cli.py                      列出全部待审
  python review_cli.py list --json          机器可读输出
  python review_cli.py show <id>            看单条详情
  python review_cli.py approve <id> [--title ..] [--project ..] [--iu ..] [--due ..]
  python review_cli.py reject <id> --reason "不是需求"
  python review_cli.py reasons              汇总历史驳回原因（用来调 AI 判定规则）
  python review_cli.py stats                队列统计

说明：
  - 全部操作走本地服务 127.0.0.1:8765，与看板页面同一套逻辑，不重复实现
  - approve 会自动登记到看板（调 add_task.py），reject 只留档不登记
  - 服务没开时直接报错退出，不会静默失败
"""

import argparse
import json
import sys
import urllib.error
import urllib.request
from collections import Counter

BASE = "http://127.0.0.1:8765"


def call(path, payload=None, timeout=90):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        BASE + path, data=data,
        headers={"Content-Type": "application/json"},
        method="POST" if data else "GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        try:
            return json.loads(body)
        except Exception:
            sys.exit(f"HTTP {e.code}: {body[:300]}")
    except urllib.error.URLError as e:
        sys.exit(f"连不上工作台服务（{BASE}）：{e}\n请先启动 serve.py，或确认端口是否被占用。")


def get_items():
    return call("/api/pending").get("items", [])


def fmt_list(items):
    pend = [x for x in items if x.get("status") == "pending"]
    if not pend:
        print("待审队列为空。")
        return
    print(f"待审 {len(pend)} 条：")
    for i, it in enumerate(pend, 1):
        d = it.get("draft") or {}
        print(f"\n{i}. [{it.get('id')}] {d.get('title') or '（无标题）'}")
        print(f"   项目：{d.get('project') or '未判定'} ｜ 紧急度：{d.get('iu') or '—'} ｜ 截止：{d.get('due') or '—'}")
        req = (d.get("requirement") or "").strip()
        if req:
            print(f"   需求：{req[:120]}")
        if d.get("deliverable"):
            print(f"   交付物：{d['deliverable']}")
        qs = [q for q in (d.get("questions") or []) if q]
        if qs:
            print(f"   待确认：{'；'.join(qs)}")
        if it.get("source_file"):
            print(f"   来源：{it['source_file']}")


def cmd_list(args):
    items = get_items()
    if args.json:
        print(json.dumps([x for x in items if x.get("status") == "pending"], ensure_ascii=False, indent=1))
    else:
        fmt_list(items)


def cmd_show(args):
    it = next((x for x in get_items() if x.get("id") == args.id), None)
    if not it:
        sys.exit(f"找不到条目 {args.id}")
    print(json.dumps(it, ensure_ascii=False, indent=1))


def cmd_approve(args):
    payload = {}
    for k in ("title", "project", "iu", "due"):
        v = getattr(args, k, None)
        if v is not None:
            payload[k] = v
    r = call("/api/review", {"id": args.id, "action": "approve", "payload": payload})
    if not r.get("ok"):
        sys.exit(f"通过失败：{r.get('error') or r}")
    print(f"已通过并登记到看板：{args.id}")


def cmd_reject(args):
    r = call("/api/review", {"id": args.id, "action": "reject", "payload": {"reason": args.reason}})
    if not r.get("ok"):
        sys.exit(f"驳回失败：{r.get('error') or r}")
    print(f"已驳回：{args.id}（原因：{args.reason}）")


def cmd_reasons(args):
    items = get_items()
    rej = [x for x in items if x.get("status") == "rejected"]
    if not rej:
        print("还没有驳回记录。")
        return
    c = Counter(((x.get("review") or {}).get("reason") or "未填原因").strip() for x in rej)
    print(f"累计驳回 {len(rej)} 条，原因分布：")
    for reason, n in c.most_common():
        print(f"  {n:>2} × {reason}")
    print("\n最近 5 条驳回明细：")
    for x in rej[-5:]:
        d = x.get("draft") or {}
        print(f"  - {d.get('title')} ｜ {(x.get('review') or {}).get('reason')}")


def cmd_stats(args):
    items = get_items()
    c = Counter(x.get("status") for x in items)
    print(f"总计 {len(items)} 条 ｜ 待审 {c.get('pending',0)} ｜ 已通过 {c.get('approved',0)} ｜ 已驳回 {c.get('rejected',0)}")


def main():
    p = argparse.ArgumentParser(description="工作台待审队列命令行")
    sub = p.add_subparsers(dest="cmd")

    pl = sub.add_parser("list", help="列出待审")
    pl.add_argument("--json", action="store_true", help="输出 JSON")
    pl.set_defaults(func=cmd_list)

    ps = sub.add_parser("show", help="查看单条详情")
    ps.add_argument("id")
    ps.set_defaults(func=cmd_show)

    pa = sub.add_parser("approve", help="通过并登记到看板")
    pa.add_argument("id")
    pa.add_argument("--title")
    pa.add_argument("--project")
    pa.add_argument("--iu")
    pa.add_argument("--due")
    pa.set_defaults(func=cmd_approve)

    pr = sub.add_parser("reject", help="驳回")
    pr.add_argument("id")
    pr.add_argument("--reason", required=True)
    pr.set_defaults(func=cmd_reject)

    sub.add_parser("reasons", help="汇总驳回原因").set_defaults(func=cmd_reasons)
    sub.add_parser("stats", help="队列统计").set_defaults(func=cmd_stats)

    args = p.parse_args()
    if not args.cmd:
        args = p.parse_args(["list"])
    args.func(args)


if __name__ == "__main__":
    main()
