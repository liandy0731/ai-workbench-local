# -*- coding: utf-8 -*-
"""独立分析 worker：跑一轮需求分析（苏格拉底追问 / 出需求稿）。

2026-11-07：需求方一次投 16 份录音，原来 new_session 同步调 LLM，
一轮心跳被最慢的那次模型调用堵住十几分钟，飞书指令和状态推进全没人接。
现在分析走独立进程，心跳只建档案+归档就返回；父进程重启也不会带走它。

并发说明：分析专用模型（config.json 的 analysis_model）实测 3 秒返回结构化
JSON，一轮最多十几条，不需要额外排队。早期用「槽位文件」限并发，但进程被
强杀时槽位不会释放，会留下僵尸槽位把后续 worker 全部卡死 15 分钟，已移除。

用法：python analysis_worker.py <REQ-ID>
"""
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

import demand_agent  # noqa: E402


def main():
    if len(sys.argv) < 2:
        return 1
    req_id = sys.argv[1]
    try:
        s = demand_agent._load(req_id)
        # 已经被别处推进过（例如需求方已回答/评审）就别再覆盖状态
        if s.get("status") not in ("analyzing",):
            return 0
        # 兜底「重试出纪要」确认卡等人点，不抢跑
        if s.get("intake_pending"):
            return 0
        # 2026-11-12 进门免判定：dispatch_pending = 出纪要中或等分流。
        # 没纪要就补出纪要（new_session 直出纪要走的就是这条）；
        # 已有纪要就等需求方在分流卡拍板，绝不能跑需求分析绕过分流。
        if s.get("dispatch_pending"):
            if not s.get("digest_path"):
                demand_agent.auto_digest(req_id, source="auto")
            return 0
        demand_agent._run_round(s)
        return 0
    except Exception as e:
        try:
            import watcher
            watcher.log(f"{req_id} 分析 worker 异常：{e}")
        except Exception:
            pass
        return 2


if __name__ == "__main__":
    sys.exit(main())
