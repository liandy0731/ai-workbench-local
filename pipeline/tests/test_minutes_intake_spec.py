# -*- coding: utf-8 -*-
"""回归：出纪要阶段的会议纪要规格不能被通用整理稿规则压掉（2026-12-02）。"""
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parent if HERE.name == "tests" else HERE
sys.path.insert(0, str(BASE))
import demand_agent as da
import intake_router as ir

n = 0


def ok(cond, msg):
    global n
    n += 1
    print(("OK  " if cond else "FAIL") + "  " + msg)
    if not cond:
        raise AssertionError(msg)


s = ir.digest_system("minutes", with_dispatch=True)
ok("正文不挂 [mm:ss]" in s, "纪要 system 提示写明正文不挂时间戳")
ok("每条要点都要标出处（录音给时间戳" not in s, "纪要 system 不再要求正文逐条挂时间戳")
ok("## ① 核心结论" in s and "## ④ 未决事项与风险" in s, "纪要 system 带四块骨架")
ok("⑤ 附：原文索引" in s, "回听定位降级到⑤附录")

o = ir.digest_system("summary", with_dispatch=True)
ok("每条要点都要标出处（录音给时间戳" in o, "非纪要整理稿仍要求逐条标出处")

ok(da.is_minutes_session({"route": "digest", "doc_kind": "minutes"}), "新流程 doc_kind 判定为纪要")
ok(da.is_minutes_session({"route": "minutes"}), "老单 route 判定为纪要")
ok(da.is_minutes_session({"minutes_spec": "minutes-v2-20261108"}), "带标记老单判定为纪要")
ok(not da.is_minutes_session({"route": "digest", "doc_kind": "summary"}), "普通整理稿不误判为纪要")

src = (BASE / "demand_agent.py").read_text(encoding="utf-8")
ok('if doc_kind == "minutes":\n        s["minutes_spec"] = meeting_minutes.SPEC_VERSION' in src,
   "auto_digest 补写 minutes_spec 标记")
ok(len(re.findall(r"(?:if |is_minutes = )is_minutes_session\(s\)", src)) == 4,
   "执行/预览/自批阅四处判定统一")
ok("纪要出稿自检不达标" in src, "出纪要阶段跑结构硬检并记日志")

print(f"全部通过：{n} 项")
