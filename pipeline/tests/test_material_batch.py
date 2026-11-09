# -*- coding: utf-8 -*-
"""同一批素材归拢规则 · 回归单测（python test_material_batch.py）"""
import os
import sys
import json
import time
import tempfile

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import material_batch as mb          # noqa: E402
import demand_agent as da           # noqa: E402
import watcher                      # noqa: E402

# 单测绝不能真往飞书群发消息
watcher.feishu_push = lambda *a, **k: None
watcher.log = lambda *a, **k: None
mb.BATCH_LOG = os.path.join(tempfile.gettempdir(), "wb_test_batch_log.jsonl")
if os.path.exists(mb.BATCH_LOG):
    os.remove(mb.BATCH_LOG)

PASS = [0, 0]


def ck(cond, label):
    if cond:
        PASS[0] += 1
        print("PASS", label)
    else:
        PASS[1] += 1
        print("FAIL", label)


now = time.time()
chat = ("·[聊天记录]\n    ·向泳霏 2026年11月06日 12:03\n"
        "    [文件] 中关村华戎军民融合批复.pdf\n"
        "    [文件] 志愿军研究会批复（8）.pdf\n"
        "    [图片] 微信图片_202611061239_1.pic\n"
        "    [图片] 微信图片_202611061239_2.pic\n"
        "    [图片] 微信图片_202611061239_3.pic\n")
ocr1 = "中关村华戎军民融合 装备新技术发展基金会 中军装基函字[2026]26号 原则同意作为联合主办单位"
ocr2 = "志愿军研究会 志愿军研复〔2026〕005号 关于同意担任指导单位的批复"
ocr3 = "《知青长城杯》人工智能创业大赛--行业选项 十、生物制药物理模型"

# 1. 名称清洗与主题证据
ck(mb.clean_stem("claw_待归属_知青长城杯基金会资金线.md") == "知青长城杯基金会资金线",
   "clean_stem 剥掉 claw_<项目>_ 前缀")
ck(mb.common_block("中关村华戎军民融合批复.pdf",
                   "2026-11-06_中关村华戎基金会批复_知青长城杯_26号.jpg") == "中关村华戎",
   "L1 识别共享主题词「中关村华戎」")
ck(mb.common_block("中关村华戎基金会批复_26号",
                   "志愿军研究会批复_005号") == "",
   "「会批复」跨词碎片不算主题证据")
ck(mb.common_block("项目说明", "项目报告") == "",
   "通用词块不构成同批证据")
ck(mb.kind_of("2026-11-06_xxx_聊天记录.txt") == "main", "聊天记录判为主文档")
ck(mb.kind_of("2026-11-06_批复_26号.jpg") == "attach", "图片判为附件")
ck(mb.kind_of("claw_待归属_中关村华戎基金会批复_26号.md") == "attach",
   "OCR 落盘的 .md 附件正文也判为附件")

# 2. evidence / group_batches
a = {"name": "claw_待归属_知青长城杯基金会资金线.md", "text": chat,
     "mtime": now, "project": "待归属"}
b = {"name": "claw_待归属_中关村华戎基金会批复_知青长城杯_26号.md", "text": ocr1,
     "mtime": now + 60, "project": "待归属"}
c = {"name": "claw_待归属_志愿军研究会批复_耀灵感项目_005号.md", "text": ocr2,
     "mtime": now + 120, "project": "待归属"}
d = {"name": "claw_待归属_知青长城杯_行业选项_生物制药物理模型.md", "text": ocr3,
     "mtime": now + 180, "project": "待归属"}
sc, why = mb.evidence(a, b)
ck(sc >= 3 and any("L1" in w for w in why), "聊天记录↔批复 OCR 判定同批")
sc2, why2 = mb.evidence(a, c)
ck(sc2 >= 3 and any("志愿军研究会批复" in w for w in why2),
   "占位符名↔附件实体按主题词配对")
ck(mb.evidence(a, {**b, "project": "别的线"})[0] == 0, "不同项目一律不归拢")
x = {"name": "2026-11-06_A话题_聊天记录.txt", "text": "无附件", "mtime": now,
     "project": "待归属"}
y = {"name": "2026-11-06_B话题_聊天记录.txt", "text": "无附件", "mtime": now + 60,
     "project": "待归属"}
ck(mb.evidence(x, y)[0] < 3, "只有时间接近 + 两份主文档 = 不合并")
batches = mb.group_batches([a, b, c, d])
ck(len(batches) == 1 and len(batches[0]) == 4, "四条历史素材归为一个批次")
ck(len(mb.group_batches([x, y])) == 2, "两份无关主文档拆开")
far = {**d, "mtime": now + 7200}
ck(len(mb.group_batches([a, b, far])) >= 2, "超时间窗的素材不并入")

# 3. 合并正文：保真 + 配对 + 不硬猜
body, rep = mb.build_merged_material([b, c, d], "BATCH-TEST", ["单测"],
                                     context_text=chat)
ck(rep["paired"] == 2, "两份批复占位符自动配对销账")
ck(rep["unpaired_placeholders"] == 3, "三个纯序号 .pic 不硬配、保留缺口")
ck(mb.READ_MARK + "中关村华戎军民融合批复.pdf" in body, "写入【附件正文·已读取】标记")
ck("中军装基函字[2026]26号" in body and "志愿军研复〔2026〕005号" in body
   and "生物制药物理模型" in body, "三份附件正文逐条全文保留")
ck("未对上号的附件占位符" in body and "【同批附件·对应关系未确认】" in body,
   "未确认项显式标注，不包装成已核实")

# 4. 缺口销账
merged_material = chat + "\n" + body
gap = da.material_gap(merged_material)
ck("中关村华戎军民融合批复.pdf" not in gap, "已配对附件从缺口清单销账")
ck("微信图片_202611061239_1.pic" in gap, "未配对占位符仍报缺口")
ck("同批已附上若干附件正文" in gap, "缺口文案说明同批正文已附上、需人工核对")
ck(da.material_gap(chat) and "5 个附件" in da.material_gap(chat),
   "归拢前原缺口如实报 5 个附件")

# 5. 状态护栏（临时会话，测完删除）
tmp_id = "REQ-TEST-BATCH-0001"
tmp_path = os.path.join(mb.SESSION_DIR, tmp_id + ".json")
def mk(status):
    s = {"id": tmp_id, "title": "单测临时", "source_file": "单测.txt",
         "material": chat, "material_gap": da.material_gap(chat),
         "status": status, "created_at": "2026-11-07 11:00",
         "updated_at": "2026-11-07 11:00", "history": [], "draft": {}}
    da._save(s)
    return s
try:
    mk("done")
    ck(da.attach_material(tmp_id, "补件.txt", ocr1, ["单测"]) is None,
       "done 状态拒绝挂靠，不改动已归档需求")
    mk("approved")
    s = da.attach_material(tmp_id, "补件.txt", ocr1, ["单测"])
    ck(s.get("status") == "approved", "已开工需求挂靠后状态不变（不打回）")
    ck(s.get("pending_material") is True, "已开工需求标记新素材未纳入本次产出")
    ck(ocr1 in s["material"], "挂靠素材全文写进会话")
    ck(da.attach_material(tmp_id, "补件.txt", ocr1, ["单测"]) is None,
       "同一份素材不重复挂靠")
    mk("done")
    try:
        mb.merge_sessions(tmp_id, ["REQ-20261106-124345"], dry_run=True)
        ck(False, "done 主需求应拒绝合并")
    except ValueError:
        ck(True, "done 主需求拒绝合并")
finally:
    if os.path.exists(tmp_path):
        os.remove(tmp_path)
    if os.path.exists(mb.BATCH_LOG):
        os.remove(mb.BATCH_LOG)

# 6. 端到端：隔离目录模拟 Claw 落盘，跑真实 watcher.pull_from_extra
import shutil
tmp_root = tempfile.mkdtemp(prefix="wb_batch_e2e_")
try:
    raw = os.path.join(tmp_root, "待归属", "_原始")
    tmp_inbox = os.path.join(tmp_root, "inbox")
    os.makedirs(raw)
    os.makedirs(tmp_inbox)
    with open(os.path.join(raw, "2026-11-07_知青长城杯基金会资金线_聊天记录.txt"),
              "w", encoding="utf-8") as f:
        f.write(chat)
    with open(os.path.join(raw, "2026-11-07_中关村华戎基金会批复_知青长城杯_26号.md"),
              "w", encoding="utf-8") as f:
        f.write(ocr1)
    for i, n in enumerate(sorted(os.listdir(raw))):
        os.utime(os.path.join(raw, n), (now + i * 30, now + i * 30))
    old = (watcher.INBOX, watcher.EXTRA_INBOXES, watcher.feishu_push,
           watcher.notify, watcher.log, mb.BATCH_LOG)
    watcher.INBOX = tmp_inbox
    watcher.EXTRA_INBOXES = [tmp_root]
    watcher.feishu_push = watcher.notify = watcher.log = lambda *a, **k: None
    mb.BATCH_LOG = os.path.join(tmp_root, "batch.jsonl")
    watcher.pull_from_extra()
    made = os.listdir(tmp_inbox)
    ck(any("同批" in f for f in made), "端到端：同批素材合并成一个 INBOX 文件")
    if made:
        txt = open(os.path.join(tmp_inbox, made[0]), encoding="utf-8").read()
        ck("中军装基函字[2026]26号" in txt and "·[聊天记录]" in txt,
           "端到端：聊天记录与批复正文都在同一份素材里")
        ck("【附件正文·已读取】" in txt, "端到端：附件正文标记已写入")
    ck(not os.listdir(raw) or all(
        n.startswith("_") for n in os.listdir(raw)), "端到端：原始素材已归档，不重复入库")
    (watcher.INBOX, watcher.EXTRA_INBOXES, watcher.feishu_push,
     watcher.notify, watcher.log, mb.BATCH_LOG) = old
finally:
    shutil.rmtree(tmp_root, ignore_errors=True)

# 7. 配置
cfg = mb.load_cfg()
ck(cfg.get("enabled") is True and cfg.get("window_minutes") == 20,
   "config.json 的 material_batch 段可读取")
ck(cfg.get("attach_hours") == 12, "挂靠时间窗配置生效")

print(f"\n结果：{PASS[0]} 通过 / {PASS[1]} 失败")
sys.exit(1 if PASS[1] else 0)
