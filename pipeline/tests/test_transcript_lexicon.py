# -*- coding: utf-8 -*-
"""转写词表回归测试：全部在临时目录跑，不碰真实词表/留痕/产出。

用法：python test_transcript_lexicon.py
"""
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
# 生产目录源码与测试同级；仓库快照里源码在 tests/ 的上一级，两边都能跑
SRC_DIR = HERE
for _d in (HERE, os.path.dirname(HERE)):
    if os.path.isfile(os.path.join(_d, "transcript_lexicon.py")):
        SRC_DIR = _d
        sys.path.insert(0, _d)
        break
import transcript_lexicon as lex

TMP = tempfile.mkdtemp(prefix="lex-test-")
PASS = [0]


def ok(cond, msg):
    assert cond, msg
    PASS[0] += 1
    print("PASS", msg)


def mk_backup(root, req, stamp, pairs, transcript):
    d = os.path.join(root, req, "_纠错备份", stamp)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "meta.json"), "w", encoding="utf-8") as f:
        json.dump({"id": req, "time": "2026-11-24 09:00", "pairs": pairs},
                  f, ensure_ascii=False)
    with open(os.path.join(d, "transcript.md"), "w", encoding="utf-8") as f:
        f.write(transcript)
    return d


def main():
    print("=== 1. 护栏分级 ===")
    ok(lex.classify("邵丽", "韶力")[0], "人名可确认")
    ok(lex.classify("北京信源", "北信源")[0], "公司名可确认")
    ok(not lex.classify("计划将算力从阿里迁移至华为", "计划将算力从移动迁移至阿里")[0],
       "整句方向逆转被拦")
    ok(not lex.classify("300 万", "500 万")[0], "金额被拦")
    ok(not lex.classify("没有", "有")[0], "否定句被拦")
    ok(not lex.classify("毛", "罗")[0], "单字被拦")
    ok(not lex.classify("甲", "甲")[0], "同字被拦")

    print("=== 2. 抽取与幂等 ===")
    src = os.path.join(TMP, "产出")
    pairs = [
        {"from": "邵丽", "to": "韶力"},
        {"from": "计划将算力从阿里迁移至华为", "to": "计划将算力从移动迁移至阿里"},
    ]
    mk_backup(src, "REQ-A", "20261124-090000", pairs, "邵丽说，邵丽又在。计划将算力从阿里迁移至华为。")
    r = lex.collect_candidates(base=TMP, scan_root=src)
    ok(r["meta_files"] == 1 and r["rules_total"] == 2, "从备份抽出两条候选")
    v = lex.view(TMP)
    a = next(x for x in v["rules"] if x["from"] == "邵丽")
    b = next(x for x in v["rules"] if x["from"].startswith("计划将"))
    ok(a["hits_in_backup"] == 2 and a["auto_ok"], "人名命中按逐字稿计数且可确认")
    ok(not b["auto_ok"], "整句候选带护栏标记")
    ok(v["active_count"] == 0, "候选默认不启用")
    lex.collect_candidates(base=TMP, scan_root=src)
    ok(len(lex.view(TMP)["rules"]) == 2, "重复扫描不重复加规则")

    print("=== 3. 启用 / 护栏拦截 / 强制确认 ===")
    ok(not lex.set_status(b["id"], "active", TMP)["ok"], "护栏规则不能直接启用")
    ok(lex.confirm_force(b["id"], TMP)["ok"], "强制确认可启用护栏规则")
    ok(lex.set_status(a["id"], "active", TMP)["ok"], "人名规则可启用")
    ok(lex.view(TMP)["active_count"] == 2, "两条都启用")

    print("=== 4. 替换：只动启用规则，长词优先 ===")
    txt = "邵丽和计划将算力从阿里迁移至华为，袁建新没来。"
    new, hits = lex.apply(txt, TMP)
    ok("韶力" in new and "从移动迁移至阿里" in new, "启用规则都替换了")
    ok("袁建新" in new, "非启用规则不动")
    ok(len(hits) == 2, "命中明细两条")
    lex.set_enabled(False, TMP)
    new2, hits2 = lex.apply(txt, TMP)
    ok(new2 == txt and not hits2, "总开关关闭时不替换")
    lex.set_enabled(True, TMP)

    print("=== 5. 长词优先（短词不抢跑） ===")
    t = os.path.join(TMP, "base2")
    os.makedirs(t, exist_ok=True)
    lex.add_rule("网关", "网关平台", t)
    longid = lex.add_rule("海关关平台", "网关平台", t)["id"]
    lex.set_status(longid, "active", t)
    sid = next(x for x in lex.view(t)["rules"] if x["from"] == "网关")["id"]
    lex.set_status(sid, "active", t)
    out, _ = lex.apply("海关关平台上线", t)
    ok(out == "网关平台上线", "长词先替换，没被短词拆坏")

    print("=== 6. 冲突保护 ===")
    t3 = os.path.join(TMP, "base3")
    os.makedirs(t3, exist_ok=True)
    lex.add_rule("邵丽", "韶力", t3)
    lex.add_rule("邵丽", "邵莉", t3)
    for x in lex.view(t3)["rules"]:
        lex.set_status(x["id"], "active", t3)
    v3 = lex.view(t3)
    ok(sum(1 for x in v3["rules"] if x["status"] == "active") == 1,
       "同旧词启用一条后另一条自动降级")
    out3, h3 = lex.apply("邵丽来了", t3)
    ok(out3 != "邵丽来了" and len(h3) == 1, "正常情况下只按启用的一条替换")
    # 手工改坏词表（两条都 active）时，兜底防御要拦住
    bad = lex.load(t3)
    for r in bad["rules"]:
        r["status"] = "active"
    lex.save(bad, t3)
    v3b = lex.view(t3)
    ok(len(v3b["conflicts"]) == 1 and all(x["conflict"] for x in v3b["rules"]),
       "词表被手工改坏时识别出冲突")
    out3b, h3b = lex.apply("邵丽来了", t3)
    ok(out3b == "邵丽来了" and not h3b, "冲突组全部暂停替换")

    print("=== 7. 留痕与幂等 ===")
    t4 = os.path.join(TMP, "base4")
    os.makedirs(t4, exist_ok=True)
    rid = lex.add_rule("邵丽", "韶力", t4)["id"]
    lex.set_status(rid, "active", t4)
    text = "邵丽讲话，邵丽记录。"
    n1, hh1 = lex.apply_and_log(text, "录音A.m4a", t4)
    n2, hh2 = lex.apply_and_log(text, "录音A.m4a", t4)
    ok(len(hh1) == 1 and hh1[0]["count"] == 2, "留痕记录命中数")
    ok(len(lex.view(t4)["log"]) == 1, "同来源十分钟内重试不重复留痕")
    ok(lex.view(t4)["rules"][0]["hits_applied"] == 2, "应用次数只记一次")
    lex.apply_and_log(text, "录音B.m4a", t4)
    ok(lex.view(t4)["log_total"] == 2, "不同来源各自留痕")

    print("=== 8. 退回 ===")
    lex.set_status(rid, "disabled", t4)
    n3, hh3 = lex.apply("邵丽讲话", t4)
    ok(n3 == "邵丽讲话" and not hh3, "停用规则即退回，不再替换")

    print("=== 8.5 候选命中检测（只报告不改稿） ===")
    tb = os.path.join(TMP, "detect")
    os.makedirs(tb, exist_ok=True)
    src_lex = os.path.join(HERE, "_转写词表.json")
    dst_lex = os.path.join(tb, lex.LEX_FILE)
    if os.path.isfile(src_lex):
        shutil.copy2(src_lex, dst_lex)
    else:
        # 仓库快照不含业务数据文件（.gitignore），用最小结构代替
        json.dump({"rules": [], "log": [], "log_total": 0},
                  open(dst_lex, "w", encoding="utf-8"), ensure_ascii=False)
    d0 = json.load(open(dst_lex, encoding="utf-8"))
    d0["rules"] = [
        {"id": "ca", "from": "邵丽", "to": "韶力", "status": "candidate",
         "auto_ok": True, "reason": "人名"},
        {"id": "cb", "from": "网关平台", "to": "关网平台", "status": "candidate",
         "auto_ok": False, "reason": "整句"},
        {"id": "ac", "from": "丹总", "to": "班总", "status": "active",
         "auto_ok": True, "reason": "人名"},
    ]
    json.dump(d0, open(os.path.join(tb, lex.LEX_FILE), "w", encoding="utf-8"),
              ensure_ascii=False)
    txt = "前面提到邵丽和丹总，后面是网关平台，邵丽又说了一遍。"
    got = lex.detect_candidates(txt, base=tb)
    ok(len(got) == 2, "只报候选，active 规则不重复报")
    ok({x["id"] for x in got} == {"ca", "cb"}, "报出人名候选与护栏候选")
    ca = next(x for x in got if x["id"] == "ca")
    ok(ca["count"] == 2 and "邵丽" in ca["evidence"], "命中次数与原文片段正确")
    cb = next(x for x in got if x["id"] == "cb")
    ok(not cb["auto_ok"] and cb["reason"] == "整句", "护栏规则标记出来")
    applied = lex.apply(txt, base=tb)[0]
    ok("邵丽" in applied and "网关平台" in applied and "班总" in applied,
       "只替换 active 规则，候选规则保持原样")

    print("=== 9. 应用链路与接口挂载（静态） ===")
    w = open(os.path.join(SRC_DIR, "watcher.py"), encoding="utf-8").read()
    ok(w.count("return _lexicon_text(text, name)") == 3,
       "转写三条返回路径（缓存/复用/新转写）都接了词表")
    serve_candidates = [
        os.path.join(os.path.dirname(os.path.dirname(HERE)), "个人工作台",
                     "workbench", "serve.py"),
        os.path.join(os.path.dirname(SRC_DIR), "workbench", "serve.py"),
    ]
    serve_path = next((p for p in serve_candidates if os.path.isfile(p)), "")
    s = open(serve_path, encoding="utf-8").read() if serve_path else ""
    # 2026-11-24 需求方改口径：词表不在工作台设置页管理（文件层维护），
    # 只在转写命中候选时推确认卡，点确认才落 active。
    ok('/api/lexicon' not in s, "词表管理 UI 接口已下线")
    ok('/api/lex_confirm' in s and '/api/lex_dismiss' in s,
       "看板挂载转写词表确认/忽略接口")
    ok('def detect_candidates(' in open(os.path.join(SRC_DIR, "transcript_lexicon.py"),
                                        encoding="utf-8").read(),
       "词表模块提供候选命中检测")
    ok('push_lex_confirm(name, cands)' in w, "转写命中候选时推确认卡")

    print("\n全部通过：%d 项" % PASS[0])


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
