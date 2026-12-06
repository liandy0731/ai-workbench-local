# -*- coding: utf-8 -*-
"""产出目录命名回归单测（2026-11-08 需求方：纯 REQ 编号看不出内容，翻目录全靠猜）。

覆盖：① 标题洗成合法目录名 ② 命名＝时间_中文需求名 ③ 三级兜底不丢老产物
      ④ 迁移脚本幂等（已新命名的跳过） ⑤ 改名后工作台仍按 id 找得到产出
隔离临时目录，不碰真实台账 / 执行产出。用法：python test_output_dir.py
"""
import json
from identity import R  # 身份文案脱敏层（真名从本地 config.json 读）
import os
import shutil
import sys
import tempfile

BASE = os.path.dirname(os.path.abspath(__file__))
WORKBENCH_DIR = r"D:\WorkBuddy\个人工作台\workbench"
sys.path.insert(0, BASE)
sys.path.insert(0, WORKBENCH_DIR)

import watcher  # noqa: E402

watcher.feishu_push = lambda t: None
watcher.log = lambda t: None

import demand_agent as da  # noqa: E402

passed = failed = 0


def ok(cond, msg):
    global passed, failed
    if cond:
        passed += 1
        print(f"  ok  {msg}")
    else:
        failed += 1
        print(f"  FAIL {msg}")


TMP = tempfile.mkdtemp(prefix="outdir_test_")
da.OUTPUT_DIR = TMP          # 全部落到临时目录，不碰真实产出

print("=== 1. safe_dir_name：非法字符 / 空白 / 超长 / 空标题 ===")
ok(da.safe_dir_name(R("[[product]]需求整理")) == R("[[product]]需求整理"), "正常中文名原样保留")
ok(da.safe_dir_name('a/b\\c:d*e?f"g<h>i|j') == "abcdefghij", "非法字符全部剔除")
ok(da.safe_dir_name("公司 AI 工作台") == "公司_AI_工作台", "空格压成下划线（路径不裂）")
ok(da.safe_dir_name("  会议纪要  ") == "会议纪要", "首尾空白不要")
ok(da.safe_dir_name("") == "未命名需求", "空标题兜底")
ok(da.safe_dir_name(None) == "未命名需求", "None 兜底")
long_name = da.safe_dir_name("需求" * 40)
ok(len(long_name) == da.MAX_DIR_TITLE, f"超长截到 {da.MAX_DIR_TITLE} 字（防风路径超限）")
ok(not long_name.endswith("_") and not long_name.endswith("."), "截断后不以 _ 和 . 结尾")

print("=== 2. output_dir_name：时间在前，中文名在后 ===")
s1 = {"id": "REQ-20261108-101530", "title": "GEOFlow 项目评估补充"}
name1 = da.output_dir_name(s1)
ok(name1 == "20261108-101530_GEOFlow_项目评估补充", f"命名格式正确（{name1}）")
ok(name1.startswith("20261108-101530_"), "时间戳取自需求编号，可当排序键")
ok(da.output_dir_name({"id": "REQ-20261108-101530", "title": ""})
   .endswith("_未命名需求"), "没标题也不炸")
stamp_only = da.output_dir_name({"title": "无编号"})
ok(len(stamp_only.split("_")[0]) == 15 and "_" in stamp_only, "无 id 时用当前时间兜底")

print("=== 3. output_dir_for：三级兜底，老产物不丢 ===")
os.makedirs(TMP, exist_ok=True)
# ① 档案里记的路径优先
p1 = os.path.join(TMP, "手工指定目录")
os.makedirs(p1)
ok(da.output_dir_for({"id": "REQ-20261108-1", "title": "x", "output_dir": p1}) == p1,
   "档案记录的 output_dir 优先")
# ② 新命名目录已存在 → 用它
s2 = {"id": "REQ-20261108-101530", "title": "GEOFlow 项目评估补充"}
p2 = os.path.join(TMP, da.output_dir_name(s2))
os.makedirs(p2)
ok(da.output_dir_for(s2) == p2, "新命名目录已存在就复用（不产生重复目录）")
# ③ 迁移前的纯编号目录 → 还能找到
s3 = {"id": "REQ-20261108-202020", "title": "老单子"}
p3 = os.path.join(TMP, "REQ-20261108-202020")
os.makedirs(p3)
ok(da.output_dir_for(s3) == p3, "老编号目录仍能找到（迁移前建的单子不断链）")
# ④ 都没有 → 给新命名（还没创建）
s4 = {"id": "REQ-20261108-303030", "title": "全新单子"}
got4 = da.output_dir_for(s4)
ok(got4 == os.path.join(TMP, "20261108-303030_全新单子"), "全新单子给新命名")
ok(not os.path.isdir(got4), "解析阶段不建目录（由 dispatch 建）")

print("=== 4. 汇总清单/自检按新目录读得到 ===")
os.makedirs(p2, exist_ok=True)
with open(os.path.join(p2, "交付物.md"), "w", encoding="utf-8") as f:
    f.write("正文")
ok(os.path.isfile(os.path.join(da.output_dir_for(s2), "交付物.md")),
   "目录改名后按 id 仍能定位到交付物")

print("=== 5. 迁移脚本：已新命名的跳过（幂等） ===")
import migrate_output_dirs as mg  # noqa: E402
real_output, real_session = da.OUTPUT_DIR, da.SESSION_DIR
# 迁移脚本读全局常量，这里临时搭一套假台账
fake_root = os.path.join(TMP, "mig")
os.makedirs(os.path.join(fake_root, "out"), exist_ok=True)
os.makedirs(os.path.join(fake_root, "sess"), exist_ok=True)
da.OUTPUT_DIR = os.path.join(fake_root, "out")
da.SESSION_DIR = os.path.join(fake_root, "sess")
old_dir = os.path.join(da.OUTPUT_DIR, "REQ-20261108-404040")
os.makedirs(old_dir)
with open(os.path.join(old_dir, "交付物.md"), "w", encoding="utf-8") as f:
    f.write("内容")
with open(os.path.join(da.SESSION_DIR, "REQ-20261108-404040.json"), "w", encoding="utf-8") as f:
    json.dump({"id": "REQ-20261108-404040", "title": "待迁移的需求",
               "output_dir": old_dir}, f, ensure_ascii=False)

sys.argv = ["migrate_output_dirs.py", "--apply"]
mg.main()
new_dir = os.path.join(da.OUTPUT_DIR, "20261108-404040_待迁移的需求")
ok(os.path.isdir(new_dir), "老目录已改名成新命名")
ok(not os.path.isdir(old_dir), "旧编号目录不残留")
ok(os.path.isfile(os.path.join(new_dir, "交付物.md")), "目录内容原样搬过去")
with open(os.path.join(da.SESSION_DIR, "REQ-20261108-404040.json"), encoding="utf-8") as f:
    sess = json.load(f)
ok(sess["output_dir"] == new_dir, "会话档案 output_dir 已同步新路径")
ok(os.path.isdir(os.path.join(da.SESSION_DIR, "_备份_改名")), "迁移前自动备份会话档案")
mg.main()   # 再跑一遍：应全部跳过，不报错
ok(os.path.isdir(new_dir), "二次执行幂等，目录还在")

da.OUTPUT_DIR, da.SESSION_DIR = real_output, real_session
shutil.rmtree(TMP, ignore_errors=True)
print(f"\n通过 {passed}，失败 {failed}")
sys.exit(1 if failed else 0)
