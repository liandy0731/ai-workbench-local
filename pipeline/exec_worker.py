# -*- coding: utf-8 -*-
"""独立执行 worker：跑 CLI 产出 → 落执行日志 → 自批阅。

与心跳 / 工作台进程完全解耦：由 demand_agent.dispatch 以独立进程拉起，
父进程重启或退出都不会带走它（2026-11-07 修复线程随进程被杀的问题）。

用法：python exec_worker.py <REQ-ID> [exec|review|redo]
  exec   = 跑 CLI 产出后做自批阅（默认）
  review = 产出已在，只补做自批阅
  redo   = 按需求方的批阅意见重做（意见存在会话档案 redo_opinion）
  execask= 执行追问超时未答，按最保守口径继续出稿（2026-11-11）
"""
import os
import sys
import threading

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

import demand_agent  # noqa: E402

# 2026-11-09 需求方要「执行中」页卡：worker 开工立牌、跑的时候报平安、收工撤牌。
# 牌子让工作台能看出是哪个执行器在跑哪一单，也能发现进程被杀后卡死的僵尸任务。
_STAGE = {"exec": "正在写产出", "review": "正在自检", "redo": "正在按批阅意见重做",
          "execask": "执行追问超时，按最保守口径继续"}


def main():
    if len(sys.argv) < 2:
        return 1
    req_id = sys.argv[1]
    mode = sys.argv[2] if len(sys.argv) > 2 else "exec"
    stop = threading.Event()
    try:
        demand_agent.run_marker_start(req_id, mode=mode,
                                      stage=_STAGE.get(mode, "正在执行"))
        threading.Thread(target=demand_agent.run_marker_heartbeat,
                         args=(req_id, stop), daemon=True).start()
    except Exception:
        pass  # 台账写不了不能耽误正事，/api/running 会退回只看会话档案
    try:
        s = demand_agent._load(req_id)
        if mode == "review":
            demand_agent.self_review(s)
        elif mode == "redo":
            demand_agent._redo_sync(req_id, s.get("redo_opinion") or "")
        elif mode == "execask":
            import exec_ask
            note = exec_ask.timeout_note(s)
            demand_agent.apply_exec_answer(req_id, note, source="timeout")
        else:
            demand_agent._dispatch_sync(req_id)
    except Exception as e:
        try:
            import watcher
            watcher.log(f"{req_id} worker 异常（{mode}）：{e}")
        except Exception:
            pass
        return 2
    finally:
        stop.set()
        try:
            demand_agent.run_marker_finish(req_id)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
