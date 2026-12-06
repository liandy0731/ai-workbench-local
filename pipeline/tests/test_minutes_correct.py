#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""纪要纠错回归测试（2026-11-21）：错词→正确写法，同步纪要/转写/Q卡片 + 备份退回。
   全部在临时目录跑，不碰真实 pending_review.json / 产出目录。
"""
import json
import os
import shutil
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
# 生产版测试与 serve.py 同目录；仓库快照里本测试在 pipeline/tests/，serve.py 在 workbench/
for _cand in (HERE, os.path.join(HERE, "..", "..", "workbench")):
    if os.path.isfile(os.path.join(_cand, "serve.py")):
        sys.path.insert(0, os.path.abspath(_cand))
        break
import serve

RID = "REQ-TEST-000000-000000"
MIN = "# 测试纪要\n\n丹总处有 300 万融资款，邵丽集团项目预期 100 万。申通证券立项。\n"
TRA = "# 原始素材\n\n[00:01] 丹总那个三百万，邵丽那个项目。申通证券那边。\n"


def _fake_pipeline(out, session, holder):
    mod = types.SimpleNamespace(
        _load=lambda rid: dict(session),
        _save=lambda s: holder.update(s),
        OUTPUT_JUNK_DIRS=set(),
    )
    return mod


def run():
    tmp = tempfile.mkdtemp(prefix="correct-test-")
    old_pending, old_base = serve.PENDING, serve.BASE
    try:
        out = os.path.join(tmp, "output")
        os.makedirs(os.path.join(out, "_纠错备份"), exist_ok=True)
        min_p = os.path.join(out, "测试_会议纪要.md")
        tra_p = os.path.join(out, "_原始素材.md")
        open(min_p, "w", encoding="utf-8").write(MIN)
        open(tra_p, "w", encoding="utf-8").write(TRA)

        card = {
            "id": RID, "kind": "req_dispatch", "status": "pending",
            "title": "聊几笔资金",
            "output_dir": out,
            "dispatch": {"doc_kind": "minutes", "file": "测试_会议纪要.md",
                         "items": [
                             {"no": "Q1", "title": "邵丽项目签约", "route": "task",
                              "quote": "丹总处有 300 万融资款，邵丽集团项目预期 100 万。",
                              "context": "申通证券立项", "todos": ["跟丹总落实打款"]},
                             {"no": "Q2", "title": "预算立项", "route": "archive",
                              "quote": "5 亿预算", "context": "", "todos": []},
                         ]},
            "material_brief": {"read_points": [{"point": "邵丽那个项目", "quote": "三百万", "at": "00:01"}]},
        }
        other = {"id": "REQ-OTHER", "status": "done", "title": "不能被动到的卡"}
        pending = {"items": [card, other]}
        serve.PENDING = os.path.join(tmp, "pending_review.json")
        with open(serve.PENDING, "w", encoding="utf-8") as f:
            json.dump(pending, f, ensure_ascii=False, indent=2)

        session = {"id": RID, "output_dir": out, "status": "dispatch_pending",
                   "dispatch": json.loads(json.dumps(card["dispatch"]))}
        holder = {}
        serve._pipeline = lambda: _fake_pipeline(out, session, holder)

        pairs = [("邵丽", "邵莉"), ("300 万", "500 万"), ("申通证券", "申万证券")]
        targets = {"minutes": True, "transcript": True, "cards": True}

        # 1) 预览只读：不改文件
        pv = serve.correct_preview(RID, pairs, targets)
        assert pv["ok"], pv
        assert pv["stats"] == {"minutes": 3, "transcript": 2, "cards": 5}, pv["stats"]
        assert open(min_p, encoding="utf-8").read() == MIN, "预览动了纪要文件"
        assert open(serve.PENDING, encoding="utf-8").read().find("邵莉") < 0, "预览动了卡片"
        print("PASS 预览命中 纪要3/转写2/卡片5，且零写入")

        # 2) 执行替换：三处同步，结构性字段（no/route/id）不动
        ap = serve.correct_apply(RID, pairs, targets)
        assert ap["ok"] and ap["total"] == 10, ap
        mtxt = open(min_p, encoding="utf-8").read()
        assert "邵莉集团" in mtxt and "500 万" in mtxt and "申万证券" in mtxt
        ttxt = open(tra_p, encoding="utf-8").read()
        assert "邵莉那个项目" in ttxt, ttxt
        p2 = json.load(open(serve.PENDING, encoding="utf-8"))
        c2 = p2["items"][0]
        assert c2["dispatch"]["items"][0]["title"] == "邵莉项目签约"
        assert "500 万" in c2["dispatch"]["items"][0]["quote"]
        assert c2["dispatch"]["items"][0]["no"] == "Q1"
        assert c2["dispatch"]["items"][0]["route"] == "task"
        assert c2["dispatch"]["items"][1]["quote"] == "5 亿预算"
        assert c2["material_brief"]["read_points"][0]["point"] == "邵莉那个项目"
        assert c2["material_brief"]["read_points"][0]["at"] == "00:01", "时间戳被误改"
        assert p2["items"][1] == other, "别的需求的卡被改了"
        bdir = os.path.join(out, "_纠错备份", ap["backup"])
        assert os.path.isfile(os.path.join(bdir, "minutes.md"))
        assert os.path.isfile(os.path.join(bdir, "transcript.md"))
        assert os.path.isfile(os.path.join(bdir, "card.json"))
        print("PASS 执行替换：纪要/转写/卡片同步，no/route/时间戳/其他卡未动，备份齐全")

        # 3) 历史可读
        hist = []
        base = os.path.join(out, "_纠错备份")
        for d in sorted(os.listdir(base), reverse=True):
            mf = os.path.join(base, d, "meta.json")
            if os.path.isfile(mf):
                hist.append(json.load(open(mf, encoding="utf-8")))
        assert hist and hist[0]["id"] == RID and len(hist[0]["pairs"]) == 3
        print("PASS 备份元数据可读，含每组替换词")

        # 4) 一键退回：三处还原，其他卡仍不受影响
        ud = serve.correct_undo(RID, ap["backup"])
        assert ud["ok"] and set(ud["restored"]) == {"minutes", "transcript", "cards", "会话分流"}, ud
        assert open(min_p, encoding="utf-8").read() == MIN
        assert open(tra_p, encoding="utf-8").read() == TRA
        p3 = json.load(open(serve.PENDING, encoding="utf-8"))
        assert p3["items"][0] == card, "卡片没还原到替换前"
        assert p3["items"][1] == other
        assert holder.get("dispatch") == card["dispatch"], "会话 dispatch 没还原"
        print("PASS 一键退回：纪要/转写/卡片/会话全部还原，其他卡不动")

        # 5) 空规则 / 相同词被拒
        try:
            serve._correct_pairs({"pairs": [{"from": "", "to": "x"}]})
            raise AssertionError("空旧词应被拒")
        except ValueError:
            pass
        try:
            serve._correct_pairs({"pairs": [{"from": "甲", "to": "甲"}]})
            raise AssertionError("同词替换应被拒")
        except ValueError:
            pass
        print("PASS 非法规则被拒")

        run_ob_sync()

        print("\nALL PASS")
    finally:
        serve.PENDING, serve.BASE = old_pending, old_base
        shutil.rmtree(tmp, ignore_errors=True)


def run_ob_sync():
    """2026-12-06 需求方选 A：纠错同步回写 OB 录音转写存档。
    覆盖三种情况：同版整份同步、异版只按词替换、OB 缺文件跳过；外加退回还原。"""
    tmp = tempfile.mkdtemp(prefix="ob-sync-test-")
    old_pending, old_ob = serve.PENDING, serve.OB_TRANSCRIPT_DIR
    try:
        out = os.path.join(tmp, "output")
        ob_dir = os.path.join(tmp, "ob")
        os.makedirs(out)
        os.makedirs(ob_dir)
        rid = "REQ-TEST-OB-000000"
        tra_p = os.path.join(out, "_原始素材.md")
        tra = ("# REQ-TEST 原始素材（逐条全文，未经改写）\n\n来源：测试录音.m4a\n\n---\n\n"
               "[00:01] 说话人1：峰哥说预算五个亿，S平台先上。\n")
        open(tra_p, "w", encoding="utf-8").write(tra)
        min_p = os.path.join(out, "测试_会议纪要.md")
        open(min_p, "w", encoding="utf-8").write("# 纪要\n\n峰哥说预算五个亿。\n")
        ob_p = os.path.join(ob_dir, "测试录音.md")
        ob0 = ("---\ndate: 2026-12-01 10:00\nsource: 测试录音.m4a\ntype: 录音转写\n---\n\n"
               "[00:01] 说话人1：峰哥说预算五个亿，S平台先上。\n")
        open(ob_p, "w", encoding="utf-8").write(ob0)

        session = {"id": rid, "output_dir": out, "status": "dispatch_pending"}
        serve._pipeline = lambda: types.SimpleNamespace(
            _load=lambda r: dict(session), _save=lambda s: None, OUTPUT_JUNK_DIRS=set())
        serve.PENDING = os.path.join(tmp, "pending.json")
        with open(serve.PENDING, "w", encoding="utf-8") as f:
            json.dump({"items": []}, f)
        serve.OB_TRANSCRIPT_DIR = ob_dir

        # 1) 同版：弄错版式就得整份同步，与工作台看到的一字不差
        ap = serve.correct_apply(rid, [("峰哥", "丰哥"), ("S平台", "MES 平台")],
                                 {"minutes": True, "transcript": True, "cards": False})
        assert ap["ok"], ap
        assert ap["ob"].get("mode") == "整份同步", ap["ob"]
        obt = open(ob_p, encoding="utf-8").read()
        assert obt.startswith("---\n"), "frontmatter 没保住"
        assert "date: 2026-12-01 10:00" in obt and "type: 录音转写" in obt
        assert "corrected_req: " + rid in obt, "没留修正痕迹"
        assert "丰哥说预算五个亿" in obt and "MES 平台先上" in obt, obt
        assert "峰哥" not in obt, "OB 里还留着错词"
        print("PASS OB 同版：正文整份同步，frontmatter 保留并留修正记录")

        # 2) 退回：OB 一并还原
        ud = serve.correct_undo(rid, ap["backup"])
        assert "OB 转写" in ud["restored"], ud
        assert open(ob_p, encoding="utf-8").read() == ob0, "OB 没还原"
        print("PASS 退回：OB 转写与纪要/转写一起还原")

        # 3) 异版（早期旧引擎稿）：只按词替换，不能整份覆盖把细粒度稿降级
        open(tra_p, "w", encoding="utf-8").write(tra)
        ob2 = ("---\ndate: 2026-12-01 10:00\nsource: 测试录音.m4a\n---\n\n"
               "[00:01] 说话人0：峰哥说预算五个亿。\n[00:03] 说话人1：S平台先上。\n"
               "[00:05] 说话人0：先做预算表。\n[00:07] 说话人1：好。\n[00:09] 说话人0：下周过会。\n")
        open(ob_p, "w", encoding="utf-8").write(ob2)
        ap2 = serve.correct_apply(rid, [("峰哥", "丰哥")],
                                  {"minutes": False, "transcript": True, "cards": False})
        assert ap2["ob"].get("mode") == "按词替换", ap2["ob"]
        t2 = open(ob_p, encoding="utf-8").read()
        assert "说话人0" in t2 and "先做预算表" in t2, "异版被整份覆盖了"
        assert "丰哥说预算五个亿" in t2 and "峰哥" not in t2
        print("PASS OB 异版：只按词替换，原稿版式没被降级")

        # 4) OB 里没有同名稿：跳过同步，主流程照常
        serve.OB_TRANSCRIPT_DIR = os.path.join(tmp, "ob_empty")
        os.makedirs(serve.OB_TRANSCRIPT_DIR)
        ap3 = serve.correct_apply(rid, [("丰哥", "峰哥")],
                                  {"minutes": False, "transcript": True, "cards": False})
        assert ap3["ok"] and ap3["ob"].get("skipped"), ap3.get("ob")
        assert "OB 未同步" in ap3["msg"], ap3["msg"]
        assert "峰哥" in open(tra_p, encoding="utf-8").read()
        print("PASS OB 缺文件：跳过同步并提示，转写照常改完")
    finally:
        serve.PENDING, serve.OB_TRANSCRIPT_DIR = old_pending, old_ob
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    run()
