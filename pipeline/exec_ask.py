# -*- coding: utf-8 -*-
"""执行追问：AI 在执行过程中卡住了，可以举手问一句，而不是瞎猜或硬写「未核实」。

2026-11-11 需求方拍板的两类追问：
  需求追问（原有） 问「到底要什么」，发生在需求分析阶段，回答后重新分析；
  执行追问（本模块）问「这份数据用哪版 / 附件没到要不要继续 / 按谁说的口径」，
                    发生在执行阶段，回答后从中断处继续产出，**不回到需求分析**。

第一版边界（需求方同意的稳妥做法）：
- 只做**内置出稿（workbuddy）的真暂停**：模型输出约定标记 → 写 `_执行追问.md`
  → 推卡 + 飞书 → 等回答 → 带着回答重跑内置出稿。
- 外部 codex/dsh 是黑盒进程，没法中途举手，暂时保持原样（标「未核实」），
  不假装能暂停。
- 每单最多 2 轮；超过 30 分钟没答，按最保守假设继续并把未核实项写进产出，
  绝不把单子永远挂着。

三个硬约束：
1. 约定文件放在产出目录，以 `_` 开头，交付清单/自检收集/格式校验都会跳过；
2. 飞书答复格式与需求回答分开（`REQ-xxx 执行回答：…`），避免答案喂回需求分析
   （之前出过「批阅两字被喂给无关需求」的事故）；
3. 追问带上下文快照（标题、项目、来源需求、产出目录、轮次），回答回来时对得上是哪一版。
"""
import os
from identity import R  # 身份文案脱敏层
import re
import json
from datetime import datetime, timedelta

ASK_FILE = "_执行追问.md"
ANSWER_FILE = "_执行追问回答.md"
LOG_FILE = "_执行追问台账.json"
MAX_EXEC_ASKS = 2
TIMEOUT_MIN = 30

ASK_TAG = "【执行追问】"
ASK_TAG_END = "【/执行追问】"
_ASK_RE = re.compile(re.escape(ASK_TAG) + r"(.*?)" + re.escape(ASK_TAG_END), re.S)

# 飞书：明确写「执行回答」才认，普通「回答」仍然走需求分析
FEISHU_EXEC_RE = re.compile(r"^\s*执行(?:追问)?(?:的)?回答\s*[:：,，]?\s*", re.I)

SYSTEM_SUFFIX = (
    R("\n\n【执行追问·只在你真的卡住时才用】\n"
    "如果原文里有必须澄清才能继续、且你绝不能替[[owner]]假设的冲突"
    "（例如同一份数据出现两个版本、口径互相矛盾、关键附件正文没到、"
    "做与不做完全取决于一句没说清的话），就不要猜、也不要硬写成「未核实」了事：\n"
    "整个回复只输出下面这一段，不要写正文、不要写代码：\n")
    + ASK_TAG + R("\n用一两句说清楚：卡在哪、需要[[owner]]在 A 和 B 之间选哪个、"
    "各自的后果是什么。只问最关键的 1 个问题。\n") + ASK_TAG_END + R("\n"
    "如果没有这种卡点，就正常输出完整正文，一个标记都不要写。"
    "这是最后手段，不许用它来拖延或把普通任务推回给[[owner]]。\n"))


def _path(out_dir, name):
    return os.path.join(out_dir or "", name)


def extract_question(text):
    """从模型输出里认追问标记。返回 (问题文本 or '', 剩余正文)。"""
    t = str(text or "")
    m = _ASK_RE.search(t)
    if not m:
        return "", t
    q = re.sub(r"\s+", " ", m.group(1)).strip()[:600]
    rest = _ASK_RE.sub("", t).strip()
    return (q or ""), rest


def context_snapshot(s, round_no=1):
    return {
        "req_id": (s or {}).get("id", ""),
        "title": (s or {}).get("title", ""),
        "project": (s or {}).get("project", ""),
        "source_file": (s or {}).get("source_file", ""),
        "output_dir": (s or {}).get("output_dir", ""),
        "round": int(round_no or 1),
        "at": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }


def write_question(out_dir, question, snap):
    os.makedirs(out_dir, exist_ok=True)
    body = (f"# 执行追问（第 {snap.get('round', 1)} 轮）\n\n"
            f"> {snap.get('at', '')}｜需求：{snap.get('req_id', '')}\n"
            f"> 标题：{snap.get('title', '')}｜项目：{snap.get('project', '') or '未归属'}\n"
            f"> 来源：{snap.get('source_file', '')}\n\n"
            f"{question}\n\n---\n"
            f"回答方式：工作台【追问队列】点这张卡，或飞书群回 "
            f"「{snap.get('req_id', '')} 执行回答：…」\n")
    with open(_path(out_dir, ASK_FILE), "w", encoding="utf-8") as f:
        f.write(body)
    log = read_log(out_dir)
    log.append({"at": snap.get("at", ""), "round": snap.get("round", 1),
                "question": question, "snapshot": snap})
    with open(_path(out_dir, LOG_FILE), "w", encoding="utf-8") as f:
        json.dump(log, f, ensure_ascii=False, indent=2)
    return _path(out_dir, ASK_FILE)


def read_question(out_dir):
    p = _path(out_dir, ASK_FILE)
    if not os.path.isfile(p):
        return ""
    try:
        t = open(p, encoding="utf-8").read()
    except OSError:
        return ""
    m = re.search(r"\n---\n", t)
    head = t[:m.start()] if m else t
    lines = [l for l in head.splitlines()
             if l.strip() and not l.startswith("#") and not l.startswith(">")]
    return " ".join(x.strip() for x in lines).strip()[:600]


def read_log(out_dir):
    p = _path(out_dir, LOG_FILE)
    if not os.path.isfile(p):
        return []
    try:
        d = json.load(open(p, encoding="utf-8"))
        return d if isinstance(d, list) else []
    except Exception:
        return []


def save_answer(out_dir, text):
    with open(_path(out_dir, ANSWER_FILE), "w", encoding="utf-8") as f:
        f.write(str(text or "").strip() + "\n")
    return _path(out_dir, ANSWER_FILE)


def consume_answer(out_dir):
    """取走回答并清掉约定文件（原子：先读再删）。"""
    p = _path(out_dir, ANSWER_FILE)
    if not os.path.isfile(p):
        return ""
    try:
        t = open(p, encoding="utf-8").read().strip()
    except OSError:
        t = ""
    for name in (ANSWER_FILE, ASK_FILE):
        q = _path(out_dir, name)
        try:
            if os.path.isfile(q):
                os.remove(q)
        except OSError:
            pass
    return t


def pending(out_dir):
    return bool(read_question(out_dir))


def round_no(s):
    return int((s or {}).get("exec_ask_round") or 0) + 1


def at_limit(s):
    return int((s or {}).get("exec_ask_round") or 0) >= MAX_EXEC_ASKS


def parse_feishu(text):
    """飞书答复分流：执行回答 → 'exec'；其余 → ''（交回原链路）。"""
    t = str(text or "")
    if FEISHU_EXEC_RE.match(t):
        return "exec", FEISHU_EXEC_RE.sub("", t).strip()
    return "", t


def is_stale(s, now=None):
    """超时兜底：等待超过 TIMEOUT_MIN 分钟就按最保守假设继续。"""
    at = str((s or {}).get("exec_ask_at") or "")
    if not at:
        return False
    try:
        born = datetime.strptime(at[:16], "%Y-%m-%d %H:%M")
    except ValueError:
        return False
    return ((now or datetime.now()) - born) > timedelta(minutes=TIMEOUT_MIN)


def timeout_note(s):
    q = read_question((s or {}).get("output_dir") or "")
    return (R("[[owner]]未在 30 分钟内回答执行追问，请按最保守假设继续完成产出："
            "凡是依赖该回答的内容一律标「未核实（执行追问未获答复）」，"
            "并在正文里单列一节写清哪些结论因此未定。\n"
            f"当时的追问：{q[:200]}"))


def ask_source_label(source):
    return {"exec": "执行追问", "task": "事项追问", "req": "需求追问"}.get(
        str(source or "req"), "需求追问")
