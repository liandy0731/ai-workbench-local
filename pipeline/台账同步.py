#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""台账同步：把 需求会话/*.json 的需求同步到腾讯文档智能表格。

用法：python 台账同步.py          # 同步所有未同步的会话
腾讯文档 add_records 接口 2026-11-06 上午出现 22004 临时故障（删除/读取正常），
接口恢复后运行本脚本即可补录。已同步的记录 ID 会记回会话档案，重复运行不会重复插入。
"""
import json
import os
import subprocess
import sys
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
SESSION_DIR = os.path.join(BASE, "需求会话")
SKILL = r"C:\Users\10011\.workbuddy\plugins\cache\workbuddy-builtin\tencent-docs-plugin\5.9.3-wb.42398134.gd4692421.h480e8d1fee0f\skills\tencent-docs"
FILE_ID = "WWvpkuxzyVEU"   # 需求流水线台账（智能表格）
SHEET = "ttsCk0"           # 需求台账工作表


def call(tool, args):
    r = subprocess.run([sys.executable, "tencentdocs.py", "tdoc_call", "tencent-docs", tool,
                        json.dumps(args, ensure_ascii=False)],
                       capture_output=True, text=True, encoding="utf-8", cwd=SKILL)
    out = r.stdout.strip()
    try:
        return json.loads(json.loads(out)["result"]["content"][0]["text"])
    except Exception:
        print("  原始:", out[:150])
        return None


def T(x):
    return {"text_value": {"items": [{"text": str(x), "type": "text"}]}}


def O(x):
    return {"option_value": {"items": [{"text": str(x)}]}}


def ms(d):
    try:
        return {"string_value": str(int(datetime.strptime(d[:10], "%Y-%m-%d").timestamp() * 1000))}
    except Exception:
        return None


def main():
    # 已有记录按「需求描述前20字」匹配，避免重复插入
    existing = call("smartsheet.list_records", {"file_id": FILE_ID, "sheet_id": SHEET}) or {}
    have = set()
    for rec in existing.get("records", []):
        for fv in rec.get("field_values", []):
            pass
    # 简化：直接用会话档案里的 ledger_record_id 字段判断
    ok = fail = skip = 0
    for fn in sorted(os.listdir(SESSION_DIR)):
        if not fn.endswith(".json"):
            continue
        s = json.load(open(os.path.join(SESSION_DIR, fn), encoding="utf-8"))
        if s.get("ledger_record_id"):
            skip += 1
            continue
        d = s.get("draft") or {}
        qa = "；".join(s.get("questions") or []) or \
            "；".join(h[1][:100] for h in s.get("history", []) if h[0] == "u") or "无"
        fv = [T(s["id"]), T(s["title"]), T(s.get("source_file", "")), O(s["status"]),
              T(s.get("assignment") or "待定"),
              T(d.get("要做的事") or d.get("背景") or ""), T(qa)]
        if d.get("验收标准"):
            fv.append(T("验收：" + d["验收标准"]))
        due = s.get("due")
        if due:
            fv.append(ms(due))
        fv.append(ms(s["created_at"][:10]))
        r = call("smartsheet.add_records", {"file_id": FILE_ID, "sheet_id": SHEET,
                  "records": [{"field_values": fv}]})
        if r:
            rid = None
            try:
                rid = r["records"][0]["record_id"]
            except Exception:
                pass
            s["ledger_record_id"] = rid or "unknown"
            s["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
            json.dump(s, open(os.path.join(SESSION_DIR, fn), "w", encoding="utf-8"),
                      ensure_ascii=False, indent=1)
            ok += 1
            print(f"已同步 {s['id']} {s['title'][:30]}")
        else:
            fail += 1
            print(f"同步失败 {s['id']}（接口仍故障，稍后重跑本脚本）")
    print(f"完成：新增 {ok}，跳过 {skip}，失败 {fail}")


if __name__ == "__main__":
    main()
