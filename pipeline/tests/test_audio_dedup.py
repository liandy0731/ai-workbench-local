# -*- coding: utf-8 -*-
"""录音重发去重回归单测（隔离临时目录，不碰真实台账）"""
import os
from identity import R  # 身份文案脱敏层（真名从本地 config.json 读）
import json
import shutil
import tempfile

import audio_dedup as ad

TMP = tempfile.mkdtemp(prefix="audio_dedup_test_")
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


def make_audio(name, payload, d=None):
    target = d or ad.DONE_DIR
    os.makedirs(target, exist_ok=True)
    p = os.path.join(target, name)
    with open(p, "wb") as f:
        f.write(payload * 400)
    return p


def make_cache(stem, text):
    with open(os.path.join(ad.CACHE_DIR, stem + ".md"), "w", encoding="utf-8") as f:
        f.write(text)


LONG = (R("[[leader]]在会上说，公司 AI 工作台下一步要把企业微信深度打通，"
        "会议录音要能自动转写、自动总结，再把要点同步到云知识库。"
        "[[owner]]负责把这套流程做成可复制的方案，先跑通一个部门再推广。")) * 6

print("=== 1. 文本归一化与指纹 ===")
a = "说话人1: 你好 \n 说话人2： 明天开会 [01:23] 确认一下"
b = "说话人9：你好说话人4：明天开会确认一下"
ok(ad.norm_text(a) == ad.norm_text(b), "忽略空白/说话人编号/时间戳后一致")
ok(ad.text_fp(a) == ad.text_fp(b), "同内容不同格式指纹一致")
ok(ad.text_fp(a) != ad.text_fp(a + "补充一句"), "内容变了指纹跟着变")
ok(ad.similarity(LONG, LONG) > 0.99, "相同正文相似度为 1")
ok(ad.similarity(LONG, "完全不同的另外一件事情" * 20) < 0.2, "无关正文相似度低")

print("=== 2. 音频指纹与文件名归一化 ===")
FPDIR = os.path.join(TMP, "fp_test")
p1 = make_audio("2026年11月02日 14点18分.m4a", b"AAA\x01\x02", FPDIR)
p1b = make_audio("转发_2026年11月02日 14点18分.m4a", b"AAA\x01\x02", FPDIR)
p2 = make_audio("2026年11月05日 09点07分.m4a", b"BBB\x03\x04", FPDIR)
ok(ad.audio_fp(p1) == ad.audio_fp(p1b), "同一音频改名后指纹不变")
ok(ad.audio_fp(p1) != ad.audio_fp(p2), "不同音频指纹不同")
ok(ad.stem_key("2026-11-07_150000_周一周会.m4a") == ad.stem_key("周一周会.m4a"),
   "claw 时间戳前缀被剥掉")
ok(ad.stem_key("飞书录音_1.m4a") != ad.stem_key("飞书录音_2.m4a"),
   "同批 _1 / _2 不被误当同一份")

print("=== 3. 构造历史资料并回溯建台账 ===")
make_cache("2026年11月02日 14点18分", LONG + "【A 已通过】" * 30)
make_cache("2026年11月05日 09点07分", LONG + "【B 没评审】" * 30)
make_cache("2026年11月05日 10点01分", LONG + "【C 有活需求】" * 30)
make_cache("2026年11月05日 10点43分", LONG + "【D 无记录】" * 30)
pA = make_audio("2026年11月02日 14点18分.m4a", b"AAA\x01\x02")
pB = make_audio("2026年11月05日 09点07分.m4a", b"BBB\x03\x04")
p3 = make_audio("2026年11月05日 10点01分.m4a", b"CCC\x05\x06")
p4 = make_audio("2026年11月05日 10点43分.m4a", b"DDD\x07\x08")
pA2 = make_audio("2026-11-07_150000_微信转发的录音.m4a", b"AAA\x01\x02")  # A 改名重发

wb = {"items": [
    {"id": "prA", "source_file": "2026年11月02日 14点18分.m4a", "status": "approved",
     "review": {"action": "approved", "at": "2026-11-05 15:59"}, "created_at": "2026-11-05 13:55"},
    {"id": "prB", "source_file": "2026年11月05日 09点07分.m4a", "status": "archived",
     "created_at": "2026-11-05 14:02"},
    {"id": "prD", "source_file": "2026年11月05日 10点43分.m4a", "status": "pending",
     "created_at": "2026-11-05 14:05"},
]}
with open(os.path.join(ad.WORKBENCH, "pending_review.json.bak-test"), "w", encoding="utf-8") as f:
    json.dump(wb, f, ensure_ascii=False)

sess = {"id": "REQ-TEST-LIVE", "status": "analyzing", "source_file": "2026年11月05日 10点01分.m4a",
        "title": "测试活需求", "created_at": "2026-11-07 10:00", "material": LONG[:600],
        "history": []}
with open(os.path.join(ad.SESSION_DIR, "REQ-TEST-LIVE.json"), "w", encoding="utf-8") as f:
    json.dump(sess, f, ensure_ascii=False)

led = ad.rebuild()
ok(len(led["records"]) == 4, "4 份录音各建一条台账（同内容改名已合并）")
rows = {r["name"]: r for r in ad.list_records()}
by_state = {}
for r in rows.values():
    by_state.setdefault(r["state"], []).append(r)
ok(len(by_state.get("reviewed", [])) == 1, "A 判为已评审")
ok(len(by_state.get("unreviewed", [])) >= 2, "B / C / D 判为没评审过")
ok("点过「通过」" in [r["verdict"] for r in by_state["reviewed"]][0], "评审证据写清了结论与时间")

print("=== 4. 重发分流：skip / attach / new ===")
textA = ad._read(os.path.join(ad.CACHE_DIR, "2026年11月02日 14点18分.md"))
outA = ad.check(p1, textA)
ok(outA["action"] == "skip", "已评审 → 跳过")
ok("已评审" in outA["reason"] or "评审过" in outA["reason"], "跳过理由说清是人话")
renamed = make_audio("2026-11-07_150500_微信转发录音.m4a", b"AAA\x01\x02")
outA2 = ad.check(renamed, textA)
ok(outA2["action"] == "skip" and "音频原件指纹" in outA2["match_by"],
   "改名重发也能靠音频指纹认出来并跳过")

textC = ad._read(os.path.join(ad.CACHE_DIR, "2026年11月05日 10点01分.md"))
outC = ad.check(p3, textC)
ok(outC["action"] == "attach" and outC["req_id"] == "REQ-TEST-LIVE",
   "没评审但已有活需求 → 挂回，不重复建")

textD = ad._read(os.path.join(ad.CACHE_DIR, "2026年11月05日 10点43分.md"))
outD = ad.check(p4, textD)
ok(outD["action"] == "new", "没评审且无活需求 → 按新录音加进来")
outNew = ad.check(make_audio("全新的一份录音.m4a", b"NEW\x09\x09"), "这是一份全新录音的正文" * 30)
ok(outNew["action"] == "new" and outNew["state"] == "unknown", "查不到记录 → 按新录音，不误吞")

print("=== 5. 复用转写稿、会话回写、人工纠正 ===")
reuse = ad.cached_transcript(renamed)
ok(reuse is not None and reuse[0] == textA, "改名重发直接复用历史转写稿，不重复转写")
ok(ad.cached_transcript(make_audio("全新第二份.m4a", b"ZZZ")) is None, "全新录音不误复用")

new_name = "2026-11-07_151000_新录音.m4a"
new_text = R("[[leader]]新派了一个活，要做一份会议纪要，把本周讨论的三件事写清楚。") * 20
p_new = make_audio(new_name, b"NEW\x0a\x0b")
ad.link_session(new_name, new_text, "REQ-TEST-NEW")
rows2 = {r["name"]: r for r in ad.list_records()}
ok(any("REQ-TEST-NEW" in str(x.get("req_id")) for r in rows2.values() for x in r["sources"]),
   "新建需求回写台账关联")

# 会话状态变成 done 后，重发应自动变成跳过
sess2 = dict(sess, id="REQ-TEST-NEW", status="done", source_file=new_name, material=new_text)
with open(os.path.join(ad.SESSION_DIR, "REQ-TEST-NEW.json"), "w", encoding="utf-8") as f:
    json.dump(sess2, f, ensure_ascii=False)
ok(ad.check(p_new, new_text)["action"] == "skip",
   "会话后来评审完成，重发判定实时跟着变（不读旧状态）")

n = ad.mark("2026年11月05日 10点43分", "reviewed")
ok(n >= 1 and ad.check(p4, textD)["action"] == "skip", "人工标记已评审优先于自动判定")
ad.mark("2026年11月05日 10点43分", "auto")
ok(ad.check(p4, textD)["action"] == "new", "清除人工标记后回到自动判定")

print("=== 6. 审计日志 ===")
ok(os.path.isfile(ad.AUDIT) and len(open(ad.AUDIT, encoding="utf-8").read().strip().splitlines()) >= 6,
   "每次判定都留了审计记录")

shutil.rmtree(TMP, ignore_errors=True)
print(f"\n全部通过：{PASS[0]} 项")
