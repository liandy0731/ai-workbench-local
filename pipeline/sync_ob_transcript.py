#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把工作台历史上已做过的「纪要纠错」补同步回 Obsidian 录音转写存档（2026-12-06）。

背景：workbench/serve.py 的纪要纠错原先只改 执行产出/<REQ>/ 下的纪要、_原始素材.md 和卡片，
Obsidian 权威存档（.../[[leader]]需求/录音转写/）不会跟着改。serve.py 现在已支持纠错时同步，
本脚本负责把启用该能力之前、已经改过的历史补回来。

做法：扫 执行产出/*/_纠错备份/*/meta.json 取每个需求的替换规则，用 serve.py 同一套逻辑回放：
  - OB 稿与纠正前的转写稿同版（相似度≥0.90）→ 用当前（已纠正）转写正文整份覆盖，保证两边一致；
  - 不是同一版（早期旧引擎稿）→ 只按「旧词→新词」替换，不整份覆盖，避免把细粒度稿降级；
  - 错词一条都没命中 → 跳过并列入报告，交人工判断。
每次写前把 OB 原文件备份到该需求的 _纠错备份/<时间戳>/ob_transcript.md，
并补写 meta.json 的 files.ob_transcript，使工作台「退回上次」也能还原 OB。

用法：
  python pipeline/sync_ob_transcript.py            # 只预览，不写任何文件
  python pipeline/sync_ob_transcript.py --apply    # 真正执行
"""
import glob
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_ROOT = r"D:\Codex CLI\执行产出"
# 复用 serve.py 的同步逻辑，避免两套实现漂移；同级目录找不到时按本机默认位置兜底
WB_DIR = os.path.normpath(os.path.join(HERE, "..", "workbench"))
if not os.path.isdir(WB_DIR):
    WB_DIR = os.path.join(os.path.expanduser("~"), "WorkBuddy", "workbench")

if not os.path.isdir(WB_DIR):
    sys.exit("找不到工作台目录：" + WB_DIR)
sys.path.insert(0, WB_DIR)
import serve  # noqa: E402


def collect():
    """按需求单汇总历史纠错记录：规则并集 + 最新一次的备份目录。"""
    by_req = {}
    for mf in sorted(glob.glob(os.path.join(OUT_ROOT, "*", "_纠错备份", "*", "meta.json"))):
        try:
            with open(mf, encoding="utf-8") as f:
                meta = json.load(f)
        except (OSError, ValueError):
            continue
        rid = meta.get("id") or os.path.basename(os.path.dirname(os.path.dirname(os.path.dirname(mf))))
        req_dir = os.path.dirname(os.path.dirname(os.path.dirname(mf)))
        rec = by_req.setdefault(rid, {"dir": req_dir, "pairs": [], "bdir": "", "time": ""})
        for p in meta.get("pairs") or []:
            a, b = str(p.get("from") or ""), str(p.get("to") or "")
            if a and a != b and (a, b) not in rec["pairs"]:
                rec["pairs"].append((a, b))
        ts = os.path.dirname(mf)
        if ts >= rec["bdir"]:                      # 目录名就是时间戳，取最新一次
            rec["bdir"], rec["time"] = ts, meta.get("time") or ""
    return by_req


def main(apply=False):
    recs = collect()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    rows = []
    for rid, rec in sorted(recs.items()):
        tr = os.path.join(rec["dir"], "_原始素材.md")
        if not os.path.isfile(tr):
            rows.append((rid, "跳过", "没有 _原始素材.md", ""))
            continue
        info = serve._ob_sync_transcript(rid, tr, rec["pairs"], rec["bdir"], dry=not apply)
        if info.get("skipped"):
            rows.append((rid, "跳过", info["skipped"], ""))
            continue
        ob_name = os.path.basename(info["path"])
        rows.append((rid, info["mode"], f"{ob_name}（{info['hits']} 处，相似度 {info['similarity']}）", info))
        if apply:
            mf = os.path.join(rec["bdir"], "meta.json")
            try:
                with open(mf, encoding="utf-8") as f:
                    meta = json.load(f)
            except (OSError, ValueError):
                meta = {}
            meta.setdefault("files", {})["ob_transcript"] = {
                "path": info["path"], "backup": info["backup"]}
            meta.setdefault("ob_sync", []).append({
                "time": time.strftime("%Y-%m-%d %H:%M"), "mode": info["mode"],
                "hits": info["hits"], "similarity": info["similarity"]})
            with open(mf, "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False, indent=2)

    ok = [r for r in rows if r[1] in ("整份同步", "按词替换")]
    skip = [r for r in rows if r[1] == "跳过"]
    print(f"{'执行' if apply else '预览'}：{len(rows)} 个需求单，可同步 {len(ok)}，跳过 {len(skip)}")
    for rid, mode, note, _ in rows:
        print(f"  [{mode}] {rid}  {note}")

    report = os.path.join(HERE, f"OB转写同步报告_{stamp}.md")
    with open(report, "w", encoding="utf-8") as f:
        f.write(f"# OB 转写历史补同步报告\n\n- 时间：{time.strftime('%Y-%m-%d %H:%M')}\n"
                f"- 模式：{'已执行' if apply else '仅预览，未写文件'}\n"
                f"- 结论：{len(rows)} 个需求单，可同步 {len(ok)}，跳过 {len(skip)}\n"
                "- 备份：各需求单 _纠错备份/<时间戳>/ob_transcript.md（工作台「退回上次」可一并还原）\n\n"
                "| 需求编号 | 结果 | 说明 |\n| --- | --- | --- |\n")
        for rid, mode, note, _ in rows:
            f.write(f"| {rid} | {mode} | {note} |\n")
    print("报告：" + report)
    if apply and ok:
        print("OB 文件备份在各自需求的 _纠错备份/<时间戳>/ob_transcript.md")


if __name__ == "__main__":
    main(apply="--apply" in sys.argv[1:])
