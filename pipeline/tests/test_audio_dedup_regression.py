# -*- coding: utf-8 -*-
"""2026-12-02 重复录音事故回归：时间戳副本 / 改名副本 / ASR 微调都要认成同一份。

隔离临时目录，不碰真实台账与音频。
"""
import os
import sys
import json
import shutil
import tempfile
from pathlib import Path

# 生产目录直接跑 / 仓库快照在 tests/ 子目录下跑，两种布局都能找到模块
HERE = os.path.dirname(os.path.abspath(__file__))
PARENT = os.path.dirname(HERE)
sys.path.insert(0, PARENT if os.path.isfile(os.path.join(PARENT, "audio_dedup.py")) else HERE)

import audio_dedup as ad

TMP = tempfile.mkdtemp(prefix="audio_dedup_reg_")
ad.LEDGER = os.path.join(TMP, "录音台账.json")
ad.AUDIT = os.path.join(TMP, "录音重发.jsonl")
ad.CACHE_DIR = os.path.join(TMP, "_转写缓存")
ad.DONE_DIR = os.path.join(TMP, "inbox", "已处理")
ad.OUT_DIR = os.path.join(TMP, "分析版")
ad.SESSION_DIR = os.path.join(TMP, "需求会话")
ad.WORKBENCH = os.path.join(TMP, "workbench")
ad.CONFIG = os.path.join(TMP, "config.json")
for d in (ad.CACHE_DIR, ad.DONE_DIR, ad.OUT_DIR, ad.SESSION_DIR, ad.WORKBENCH):
    os.makedirs(d, exist_ok=True)
with open(ad.CONFIG, "w", encoding="utf-8") as f:
    json.dump({"audio_resend": dict(ad.DEFAULT_CFG)}, f, ensure_ascii=False)

PASS = [0]


def ok(cond, label):
    assert cond, "FAIL: " + label
    PASS[0] += 1
    print("  PASS", label)


def make_audio(name, payload=b"RECORD\x01\x02"):
    os.makedirs(ad.DONE_DIR, exist_ok=True)
    p = os.path.join(ad.DONE_DIR, name)
    with open(p, "wb") as f:
        f.write(payload * 500)
    return p


def make_cache(stem, text):
    with open(os.path.join(ad.CACHE_DIR, stem + ".md"), "w", encoding="utf-8") as f:
        f.write(text)


print("=== 1. 时间戳副本后缀 ===")
ok(ad.stem_key("1201 证券部需求_185001.m4a") == ad.stem_key("1201 证券部需求.m4a"),
   "HHMMSS 时间戳副本与原件归一化后同名")
ok(ad.stem_key("飞书录音_1.m4a") != ad.stem_key("飞书录音_2.m4a"),
   "同批 _1 / _2 不被误合并")

print("=== 2. ASR 微调后的正文相似度 ===")
parts = [
    "我根据我们通过 AI 给出的方案先出一版，证券板块哪些工作可以用 AI，我先出一个东西我们再讨论",
    "董事会和股东会要开，审计委员会和专业委员会的会议运作也要有人跟",
    "信息披露是重点，披露口径要统一，时间节点不能错",
    "投资者关系管理包括走出去请进来，机构到公司调研要接待",
    "电话接听长期要有座机，这个岗位不能离人",
    "证券部就两三个人，事情却不少，先把需求采集表发过来",
    "财务那边凭证录入重复率最高，一部分用 RPA 解决了",
    "付款类凭证从 OA 推过来还要改摘要，再生成对应凭证",
]
base = "。".join(f"第{i + 1}点，{p}" for i, p in enumerate(parts)) + "。"
# 只改少数几处，模拟 ASR 重跑时的垫字/断句漂移（不是整篇改写）
variant = base[:40] + "嗯，" + base[40:120] + "对，" + base[120:]
ok(ad.similarity(base, variant) > 0.85,
   f"ASR 改分段/垫字后仍判为同一稿（{ad.similarity(base, variant):.3f}）")
ok(ad.similarity(base, "完全不同的一件采购预算事情" * 20) < 0.5,
   "无关稿相似度低")

print("=== 3. 建会话时回填音频指纹 ===")
p_orig = make_audio("1201 证券部需求.m4a")
make_cache("1201 证券部需求", base)
ad.link_session("1201 证券部需求.m4a", base, "REQ-TEST-1")
recs = list(ad.load_ledger()["records"].values())
ok(len(recs) == 1 and len(recs[0].get("audio_fps") or []) == 1,
   "台账不再只有文本指纹，音频指纹已写入")

print("=== 4. 改名副本凭音频指纹被拦住 ===")
p_copy = make_audio("1201 证券部需求_185001.m4a")
out = ad.check(p_copy, variant)
ok(out["match_by"] == "音频原件指纹", "时间戳副本靠音频指纹认出原件")
ok(out["action"] == "attach" and out["req_id"] == "REQ-TEST-1",
   "未评审但已有活需求 → 挂回，不重复建第二条")

print("=== 5. 改名重发复用历史转写稿，不重复调 ASR ===")
ad.rebuild()
reuse = ad.cached_transcript(p_copy)
ok(reuse is not None and reuse[0] == base, "命中历史转写稿，不再计费转写")

print("=== 6. watcher 不许已知音频绕过指纹库 ===")
src = Path(ad.BASE, "watcher.py").read_text(encoding="utf-8")
ok("audio_known = any(" in src and "and not audio_known)" in src,
   "bypass_hash 加了「音频已认识就不绕开」保险")

shutil.rmtree(TMP, ignore_errors=True)
print(f"\n全部通过：{PASS[0]} 项")
