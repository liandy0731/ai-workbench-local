"""把执行产出目录从「纯 REQ 编号」改名成「时间_中文需求名」，并同步会话档案。

用法：
  python migrate_output_dirs.py            # 预演，只打印会怎么改
  python migrate_output_dirs.py --apply    # 真改（先自动备份会话 JSON 到 需求会话/_备份_改名/）

改名只动目录名和 JSON 里的 output_dir，目录内容一个字节都不改。
老黄 2026-11-08：纯编号看不出这单是干什么的，翻目录全靠猜。
"""
import glob
import json
import os
import shutil
import sys

import demand_agent as da

def main():
    apply_changes = "--apply" in sys.argv
    backup_dir = os.path.join(da.SESSION_DIR, "_备份_改名")
    plans, skipped = [], []
    for path in sorted(glob.glob(os.path.join(da.SESSION_DIR, "REQ-*.json"))):
        with open(path, encoding="utf-8") as f:
            s = json.load(f)
        rid = s.get("id") or os.path.splitext(os.path.basename(path))[0]
        cur = str(s.get("output_dir") or "").strip()
        # 档案没记路径的，按编号找找老目录（分析完没派发的单本来就没有产出目录）
        if not cur or not os.path.isdir(cur):
            legacy = os.path.join(da.OUTPUT_DIR, rid)
            if os.path.isdir(legacy):
                cur = legacy
            else:
                skipped.append((rid, "无产出目录"))
                continue
        base = os.path.basename(cur.rstrip("\\/"))
        stamp = rid[4:] if rid.startswith("REQ-") else ""
        if stamp and base.startswith(stamp + "_"):
            skipped.append((rid, "已是新命名"))
            continue
        new_base = da.output_dir_name(dict(s, id=rid))
        new_path = os.path.join(da.OUTPUT_DIR, new_base)
        if os.path.abspath(new_path).lower() == os.path.abspath(cur).lower():
            skipped.append((rid, "名字相同"))
            continue
        if os.path.exists(new_path):
            skipped.append((rid, f"目标已存在 {new_base}"))
            continue
        plans.append((rid, cur, new_path, new_base))

    print(f"{'【预演】' if not apply_changes else '【执行】'}待改名 {len(plans)} 个，跳过 {len(skipped)} 个\n")
    for rid, cur, new_path, new_base in plans:
        print(f"  {rid}\n    {os.path.basename(cur)}\n  → {new_base}")

    if not apply_changes:
        print("\n加 --apply 真正执行。")
        return

    if not plans:
        return
    os.makedirs(backup_dir, exist_ok=True)
    ok = fail = 0
    for rid, cur, new_path, new_base in plans:
        try:
            src_json = os.path.join(da.SESSION_DIR, rid + ".json")
            shutil.copy2(src_json, os.path.join(backup_dir, rid + ".json"))
            os.rename(cur, new_path)
            with open(src_json, encoding="utf-8") as f:
                s = json.load(f)
            s["output_dir"] = new_path
            s["dir_renamed_at"] = da._now()
            with open(src_json, "w", encoding="utf-8") as f:
                json.dump(s, f, ensure_ascii=False, indent=2)
            ok += 1
            print(f"  ✓ {new_base}")
        except Exception as e:
            fail += 1
            print(f"  ✗ {rid}：{e}")
    print(f"\n完成：成功 {ok}，失败 {fail}。会话档案备份在 {backup_dir}")


if __name__ == "__main__":
    main()
