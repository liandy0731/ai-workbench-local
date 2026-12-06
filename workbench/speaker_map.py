#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""发言人改名（一次性，不记录）。

为什么每次都要问：
  同一批人在不同录音里，编号经常互换 —— 这次「发言人1」是负责人，下次可能是老夏。
  一旦把映射存下来复用，就会把 A 说的话挂到 B 头上，而且错得毫无提示。
  所以这里刻意不落盘、不留历史：一次录音一次对应，确认完就丢。

用法：
  python speaker_map.py scan "会议.md"
      列出这份稿子里出现哪些发言人，供你去确认

  python speaker_map.py apply "会议.md" --map "1=负责人,2=需求方,3=老夏"
      按本次对应替换（不写任何配置文件）

  python speaker_map.py apply "会议.md" --map "1=负责人,3=老夏" --out "会议_已命名.md"
      输出到新文件，原文件不动

  python speaker_map.py apply "会议.md" --map "1=负责人" --force
      允许部分未对上的保持「发言人N」原样写入（默认会报错要求补全）
"""

import argparse
from identity import R  # 身份文案脱敏层（真名从本地 config.json 读）
import os
import re
import shutil
import sys

PATTERN = re.compile(r"发言人\s*([0-9]{1,2})")
DEFAULT_NAMES = {"1": "发言人1"}  # 仅为类型清晰，无持久化用途


def read_text(path):
    for enc in ("utf-8", "utf-8-sig", "gbk"):
        try:
            with open(path, encoding=enc) as f:
                return f.read()
        except UnicodeDecodeError:
            continue
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def found_speakers(text):
    """按出现顺序去重，返回 ['发言人1', '发言人2']"""
    seen, out = set(), []
    for m in PATTERN.finditer(text):
        key = f"发言人{m.group(1)}"
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out


def parse_map(pairs):
    """把 ['1=负责人', '3=老夏'] 转成 {'发言人1': '负责人', '发言人3': '老夏'}"""
    mapping = {}
    for item in pairs or []:
        for chunk in str(item).replace("，", ",").split(","):
            chunk = chunk.strip()
            if not chunk:
                continue
            if "=" not in chunk:
                sys.exit(f"格式应为 编号=姓名，收到：{chunk}")
            k, v = chunk.split("=", 1)
            k = PATTERN.sub(lambda m: m.group(1), k.strip())
            k = re.sub(r"[^0-9]", "", k)
            if not k:
                sys.exit(f"编号应只含数字，收到：{chunk}")
            mapping[f"发言人{k}"] = v.strip()
    return mapping


def cmd_scan(args):
    text = read_text(args.file)
    spk = found_speakers(text)
    if not spk:
        print("没有检测到「发言人N」标记（这份转写可能本来就不区分发言人）。")
        return
    print(f"共 {len(spk)} 个发言人：{'、'.join(spk)}")
    print("")
    print("这些编号只在本份录音里有效，需要你确认各自是谁。")
    print("确认后这样执行（示例）：")
    example = ",".join(f"{s.replace('发言人', '')}=姓名" for s in spk)
    print(f'  python speaker_map.py apply "{args.file}" --map "{example}"')


def cmd_apply(args):
    text = read_text(args.file)
    mapping = parse_map(args.map)
    if not mapping:
        sys.exit(R("必须用 --map 指定本次对应关系，例如 --map \"1=[[leader]],2=[[owner]]\""))

    spk = found_speakers(text)
    missing = [s for s in spk if s not in mapping]
    if missing and not args.force:
        sys.exit("还有没对上的：" + "、".join(missing) + "；补全 --map，或加 --force 保留原文")

    new = PATTERN.sub(lambda m: mapping.get(f"发言人{m.group(1)}", f"发言人{m.group(1)}"), text)
    out = args.out or args.file
    if out == args.file:
        bak = args.file + ".bak"
        if not os.path.exists(bak):
            shutil.copy2(args.file, bak)
    with open(out, "w", encoding="utf-8") as f:
        f.write(new)
    print(f"已替换并写入：{out}" + ("（原文件已备份 .bak）" if out == args.file else ""))
    print("（本次对应关系未保存，下次录音需重新确认）")


def main():
    p = argparse.ArgumentParser(description="发言人改名（一次性，不记录）")
    sub = p.add_subparsers(dest="cmd")

    s1 = sub.add_parser("scan", help="列出稿子里的发言人编号")
    s1.add_argument("file")
    s1.set_defaults(func=cmd_scan)

    s2 = sub.add_parser("apply", help="按本次确认的对应关系替换姓名")
    s2.add_argument("file")
    s2.add_argument("--map", nargs="+", default=[], help=R('如 "1=[[leader]],3=老夏"'))
    s2.add_argument("--out", default="")
    s2.add_argument("--force", action="store_true")
    s2.set_defaults(func=cmd_apply)

    args = p.parse_args()
    if not args.cmd:
        p.print_help()
        return
    args.func(args)


if __name__ == "__main__":
    main()
