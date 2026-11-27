# -*- coding: utf-8 -*-
"""同一批素材归拢 · 人工干预工具（2026-11-07）

用法（在 D:\\WorkBuddy\\需求方专享\\负责人需求\\ 下执行）：
  python 归拢.py scan                      看看哪些已有需求疑似同一批（只报告，不改任何东西）
  python 归拢.py preview A B C            预演合并，A 为主需求，B/C 并进去（不落盘）
  python 归拢.py merge A B C              真的合并（B/C 标 merged，素材全文并进 A）
  python 归拢.py merge A B C --rerun      合并后若 A 未开工，用完整原文重跑需求分析
  python 归拢.py log                      看最近的归拢记录

飞书群里也可以直接发：「合并 REQ-A REQ-B REQ-C」（第一个为主需求）。
"""
import os
from identity import R  # 身份文案脱敏层
import sys
import json

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import material_batch as mb  # noqa: E402


def cmd_scan():
    cfg = mb.load_cfg()
    cfg["window_minutes"] = 60       # 人工排查放宽时间窗，只作提示
    cfg["max_span_minutes"] = 240
    cfg["max_batch_files"] = 20
    items = []
    for path, s in mb._sessions():
        src = s.get("source_file", "") or ""
        items.append({
            "name": src, "text": (s.get("material") or "")[:4000],
            "mtime": mb.created_ts(s, os.path.getmtime(path)), "project": "",
            "id": s.get("id"), "status": s.get("status"),
            "title": s.get("title", ""), "gap": bool(s.get("material_gap")),
        })
    batches = mb.group_batches(items, cfg)
    found = 0
    for b in batches:
        if len(b) < 2:
            continue
        found += 1
        print(f"\n=== 疑似同批 {found}（{len(b)} 条）===")
        for it in b:
            print(f"  {it['id']}  [{it['status']}]  {it['title'][:34]}  "
                  f"{'有素材缺口' if it['gap'] else ''}")
        for i in range(len(b)):
            for j in range(i + 1, len(b)):
                sc, why = mb.evidence(b[i], b[j], cfg)
                if sc >= 3:
                    print(f"    证据 {sc}：{'；'.join(why[:2])}")
        print(f"  合并命令：python 归拢.py merge {b[0]['id']} "
              + " ".join(x["id"] for x in b[1:]))
        terminal = [x["id"] for x in b if x["status"] in
                    ("done", "rejected", "manual", "merged")]
        if terminal:
            print(f"  ⚠️ 含终态会话（{'、'.join(terminal)}），规则禁止改动已归档需求；"
                  f"这组只作提示，不要执行合并。")
    if not found:
        print("没发现疑似同批的需求。")
    print(f"\n（共扫描 {len(items)} 条会话，只报告、未改动任何文件）")


def cmd_merge(ids, rerun=False, dry=False):
    ids = [x.strip() for x in ids if x.strip()]
    if len(ids) < 2:
        print("至少给两个 REQ 编号：第一个是主需求，其余并进去")
        return 2
    r = mb.merge_sessions(ids[0], ids[1:], rerun=rerun, dry_run=dry,
                          why=R("[[owner]]手动指定合并") if not dry else "预演")
    print(json.dumps(r, ensure_ascii=False, indent=2))
    return 0


def cmd_log(limit=20):
    if not os.path.exists(mb.BATCH_LOG):
        print("尚无归拢记录")
        return 0
    with open(mb.BATCH_LOG, encoding="utf-8") as f:
        lines = f.readlines()[-limit:]
    for line in lines:
        try:
            r = json.loads(line)
        except Exception:
            continue
        print(f"{r.get('ts')}  {r.get('action')}  {r.get('batch_id')}  "
              f"→ {r.get('target')}  {r.get('files', '')[:110]}")
    return 0


def main():
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    cmd = args[0]
    if cmd == "scan":
        return cmd_scan() or 0
    if cmd == "log":
        return cmd_log()
    if cmd in ("merge", "preview"):
        rerun = "--rerun" in args
        ids = [x for x in args[1:] if x.startswith("REQ-")]
        return cmd_merge(ids, rerun=rerun, dry=(cmd == "preview"))
    print("不认识的命令：" + cmd)
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
