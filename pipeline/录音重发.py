# -*- coding: utf-8 -*-
"""录音重发 · 命令行工具（2026-11-07）

  python 录音重发.py scan                 看每份历史录音重发后会怎样
  python 录音重发.py check <录音文件>      单份预演（不改动任何文件）
  python 录音重发.py rebuild              从落盘资料重建台账
  python 录音重发.py mark <名字> reviewed|unreviewed|auto   人工纠正判定
  python 录音重发.py log [条数]           看重发判定审计日志
  python 录音重发.py replay [--go]        把「没评审过的」录音重新投进录音投递
                                          （默认只预演，加 --go 才真投）
"""
import os
import sys
import glob
import json
import shutil

import audio_dedup as ad

ZH_ACTION = {"skip": "跳过（已评审）", "attach": "挂回已有需求", "new": "加进来（新需求）"}
ZH_STATE = {"reviewed": "已评审", "unreviewed": "没评审过", "unknown": "查不到记录"}


def cmd_scan():
    rows = ad.list_records()
    cfg = ad.load_cfg()
    print(f"录音台账：共 {len(rows)} 份｜去重开关：{'开' if cfg.get('enabled') else '关'}"
          f"｜模糊阈值：{cfg.get('fuzzy_threshold')}\n")
    for act in ("skip", "attach", "new"):
        group = [r for r in rows if r["action"] == act]
        print(f"===== {ZH_ACTION[act]}：{len(group)} 份 =====")
        for r in group:
            names = " / ".join(r["names"][:2])
            extra = f"，关联需求 {r['req_id']}" if r["req_id"] else ""
            print(f"  · {names}")
            print(f"      {ZH_STATE.get(r['state'], r['state'])}｜{r['verdict']}{extra}"
                  f"｜转写 {r['text_len']} 字")
        print()
    print("依据：需求会话状态 + 工作台待审队列（含历史归档备份）+ 批阅/评审记录。")
    print("拿不准的一律按「加进来」处理，不会误吞。每次判定写 录音重发.jsonl。")
    print("人工纠正：python 录音重发.py mark <录音名> reviewed|unreviewed|auto")


def _resolve(name):
    if os.path.isfile(name):
        return name
    hits = glob.glob(os.path.join(ad.DONE_DIR, name))
    if hits:
        return hits[0]
    hits = [p for p in glob.glob(os.path.join(ad.DONE_DIR, "*"))
            if ad.stem_key(p) == ad.stem_key(name)]
    return hits[0] if len(hits) == 1 else None


def cmd_check(name):
    p = _resolve(name)
    if not p:
        print(f"找不到录音：{name}")
        return
    text = ""
    rec, _, _ = ad._match(p, "", ad.load_ledger(), ad.load_cfg())
    if rec and rec.get("cache"):
        text = ad._read(os.path.join(ad.CACHE_DIR, rec["cache"]))
    out = ad.check(p, text)
    print(f"文件：{os.path.basename(p)}")
    print(f"认出是同一份的依据：{out['match_by']}（相似度 {out['score']:.0%}）")
    print(f"评审状态：{ZH_STATE.get(out['state'], out['state'])}｜{out['verdict']}")
    print(f"重发后动作：{ZH_ACTION.get(out['action'], out['action'])}")
    print(f"理由：{out['reason']}")
    if out["req_id"]:
        print(f"关联需求：{out['req_id']}")


def cmd_rebuild():
    led = ad.rebuild()
    print(f"台账已重建：{len(led['records'])} 份录音 → {ad.LEDGER}")
    cmd_scan()


def cmd_mark(name, state):
    if state not in ("reviewed", "unreviewed", "auto"):
        print("状态只接受 reviewed / unreviewed / auto")
        return
    n = ad.mark(name, state)
    print(f"已把 {n} 条记录标记为 {state}（auto = 清除人工标记）" if n else "没找到对应录音")


def cmd_log(n=20):
    if not os.path.isfile(ad.AUDIT):
        print("还没有重发判定记录")
        return
    lines = open(ad.AUDIT, encoding="utf-8").read().strip().splitlines()[-n:]
    for ln in lines:
        try:
            r = json.loads(ln)
            print(f"{r['at']}｜{ZH_ACTION.get(r['action'], r['action']):8s}｜"
                  f"{r['name'][:32]}｜{r['match_by']}｜{r['verdict'][:40]}")
        except Exception:
            print(ln)


def cmd_replay(go=False):
    """把没评审过的录音重新投进「录音投递」，省得手机上一个个发。

    只复制、不删除原件；已评审过的不投。默认只预演。
    """
    cfg = ad.load_cfg()
    todo, skipped = [], []
    for p in sorted(glob.glob(os.path.join(ad.DONE_DIR, "*"))):
        if not p.lower().endswith(ad.AUDIO_EXT):
            continue
        text = ""
        rec, _, _ = ad._match(p, "", ad.load_ledger(), cfg)
        if rec and rec.get("cache"):
            text = ad._read(os.path.join(ad.CACHE_DIR, rec["cache"]))
        out = ad.check(p, text)
        (skipped if out["action"] == "skip" else todo).append((p, out))
    print(f"预演：{len(todo)} 份会投进录音投递，{len(skipped)} 份已评审会跳过")
    for p, out in todo:
        print(f"  + {os.path.basename(p)}｜{out['verdict']}")
    for p, out in skipped:
        print(f"  - {os.path.basename(p)}｜{out['verdict']}")
    if not go:
        print("\n这是预演，没有动任何文件。确认后加 --go 真正投递。")
        return
    os.makedirs(os.path.join(ad.BASE, "录音投递"), exist_ok=True)
    done = 0
    for p, _ in todo:
        dst = os.path.join(ad.BASE, "录音投递", os.path.basename(p))
        if os.path.exists(dst):
            continue
        try:
            shutil.copy2(p, dst)
            done += 1
        except OSError as e:
            print(f"复制失败 {os.path.basename(p)}：{e}")
    print(f"\n已投递 {done} 份到 录音投递\\，下一轮心跳（最多 5 分钟）自动接走。")


def main():
    args = sys.argv[1:]
    cmd = args[0] if args else "scan"
    if cmd == "scan":
        cmd_scan()
    elif cmd == "check":
        cmd_check(" ".join(args[1:]) if len(args) > 1 else "")
    elif cmd == "rebuild":
        cmd_rebuild()
    elif cmd == "mark" and len(args) >= 3:
        cmd_mark(" ".join(args[1:-1]), args[-1])
    elif cmd == "log":
        cmd_log(int(args[1]) if len(args) > 1 else 20)
    elif cmd == "replay":
        cmd_replay("--go" in args)
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
