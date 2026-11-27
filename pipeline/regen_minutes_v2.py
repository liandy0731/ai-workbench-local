# -*- coding: utf-8 -*-
"""用 v2 规格重出会议纪要（临时脚本，可反复跑）。

需求方 2026-11-08 反馈「这批次产出的所有会议纪要都没法看」——
病根是 v1 规格把「条条可回溯」当最高价值，模型交的是证据台账。
本脚本按新规格重出稿并跑 lint 自检，旧稿备份成 _旧稿_会议纪要v1.md（下划线开头不进产出清单）。
"""
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
sys.path.insert(0, r"D:\WorkBuddy\个人工作台\workbench")

import watcher  # noqa: E402
watcher.log = lambda t: print("  ·", t)

import meeting_minutes as mm  # noqa: E402
import demand_agent as da  # noqa: E402

RIDS = sys.argv[1:] or ["REQ-20261107-155432", "REQ-20261107-154051",
                        "REQ-20261107-153021"]

for rid in RIDS:
    s = da._load(rid)
    out_dir = s["output_dir"]
    main = os.path.join(out_dir, "会议纪要.md")
    print(f"\n=== {rid} | {s.get('source_file', '')} ===")
    if os.path.isfile(main):
        old = open(main, encoding="utf-8").read()
        with open(os.path.join(out_dir, "_旧稿_会议纪要v1.md"), "w",
                  encoding="utf-8") as f:
            f.write(old)
        print(f"  旧稿 {len(old)} 字已备份")
    # 按 v2 规格重建需求稿三要素（旧 draft 里的文案还是 v1 的"三块"说法）
    d = dict(s.get("draft") or {})
    d["交付物"] = mm.deliverable_spec(s.get("review_note") or "")
    d["要做的事"] = mm.task_spec()
    d["验收标准"] = mm.acceptance_spec()
    s["draft"] = d
    s["route"] = "minutes"
    s["minutes_spec"] = mm.SPEC_VERSION
    da.run_workbuddy_exec(s)
    if not os.path.isfile(main):
        print("  !! 没出稿")
        continue
    src_len = 0
    try:
        src = open(os.path.join(out_dir, "_原始素材.md"), encoding="utf-8").read()
        src_len = len("".join(src.split()))
    except OSError:
        pass

    # 走一遍线上的自检闭环：lint 不过就带问题重写，最多 2 轮
    for attempt in range(2):
        text = open(main, encoding="utf-8").read()
        issues = mm.lint(text, src_len=src_len)
        if not issues:
            break
        print(f"  第 {attempt + 1} 稿 lint：" + "；".join(issues))
        da.run_workbuddy_exec(s, redo_note="上一稿结构不达标，必须改：" + "；".join(issues))

    text = open(main, encoding="utf-8").read()
    body = "".join(b for _, b, k in mm.split_sections(text) if k in (1, 2, 3, 4))
    print(f"  终稿 {len(text)} 字 / 正文 {len(''.join(body.split()))} 字（原文 {src_len} 字）")
    issues = mm.lint(text, src_len=src_len)
    print("  lint：" + ("通过 ✓" if not issues else "；".join(issues)))
