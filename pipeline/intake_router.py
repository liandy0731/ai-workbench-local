# -*- coding: utf-8 -*-
"""进门分流：素材进门先出一份纪要，再逐条分流「归档 / 落事项 / 转需求」。

2026-11-11 17:1x 需求方拍板的铁律（覆盖当天上午的四选一）：
  **不管什么内容，进门一律先出一份纪要**（会议纪要 / 内容汇总 / 内容总结），
  再由需求方看着纪要逐条定去向（req_dispatch 分流卡）：
    只归档 → 留在纪要里，不派活、不建事项
    落事项 → 进事项管理，不走出稿流水线
    转需求 → 生成子需求，独立追问 → 评审 → 派活 → 批阅
  唯一例外：≤300 字一句话派活（suggest_intake 判 extract）自动短路，
  不为出纪要绕路——「整份转需求 / 整份归档 / 按段处置」三条旁路全部取消，
  validate_decision 会把它们强制并回 digest，分流卡上仍有
  「全部只归档 / 全部落事项 / 全部转需求」批量按钮，能力不丢。
  REQ-20261107-154627（整份判错整单返工）就是旁路的代价，别再开回去。

设计约束：
- 不额外调 LLM。建议用规则给，需求方在进门卡上改一下即可（判定权本来就在他，
  ANALYST_SYSTEM 里「不替需求方判类型」那条硬规则继续有效，我们没有推翻它）。
- 主素材一条记录不拆散，保留原始全文；条目去向只记在分流结果里。
- 归档条目不进 _run_round / 不进待审队列 / 不派执行器。
"""
import os
from identity import R  # 身份文案脱敏层（真名从本地 config.json 读）
import re
import json
from datetime import datetime

ROUTE_LABELS = {
    "digest": "先出纪要，再逐条分流",
    # 以下三条 2026-11-11 17:1x 起已取消，只为旧会话历史展示保留文案
    "archived": "整份归档（已取消，改走先出纪要）",
    "extract": "整份转需求（已取消，一句话派活自动短路除外）",
    "mixed": "整份按段处置（已取消，改走纪要分流）",
}

# 2026-11-11 需求方定的顺序：先把素材整理成一份纪要，再由他看着纪要
# 逐条决定「哪些直接归档 / 哪些落事项 / 哪些升级为需求」。
# 之前是「先判处置再出稿」，等于让他看转写原文猜结论，判错就整单返工。
ITEM_ROUTE_LABELS = {
    "archive": "只归档（留在纪要里）",
    "task": "落事项（要人干，不走出稿流水线）",
    "req": "转需求（要产出/要方案，走完整流水线）",
}
ITEM_ROUTE_ORDER = ("archive", "task", "req")

DISPATCH_BEGIN = "<!--DISPATCH"
DISPATCH_END = "DISPATCH-->"

DOC_KIND_LABELS = {
    "minutes": "会议纪要",
    "chat_digest": "微信聊天 · 内容汇总与精髓提炼",
    "summary": "内容总结",
    "essence": "精髓提炼",
}

ROUTE_ORDER = ("digest", "archived", "extract", "mixed")
DOC_ORDER = ("minutes", "chat_digest", "summary", "essence")

_AUDIO_EXT = (".m4a", ".mp3", ".wav", ".aac", ".flac", ".ogg", ".wma",
              ".amr", ".mp4", ".mov", ".mkv", ".m4v", ".webm", ".avi")
_CHAT_NAME = re.compile(r"聊天记录|群聊|微信|会话记录|chat", re.I)
_CHAT_LINE = re.compile(r"\d{1,2}:\d{2}(?::\d{2})?\s+\S{1,12}\s*[：:]")
_ACTION_RE = re.compile(
    r"(要做|需要做|得做|安排一下|安排|落实|推进|上线|开发|做一个|做一份|出一份?方案|"
    r"下周前|本周内|月底前|负责|跟进|交付|排期|立项|落地|改一下|补一下|输出一份|"
    r"给我一份|搭一个|建一个|整理一份|对接|确认一下谁|谁来做)")


def source_kind(source_file, material=""):
    """录音 / 微信聊天 / 普通文档。只用于给出稿模板选默认，不替需求方判处置。"""
    low = str(source_file or "").lower()
    if low.endswith(_AUDIO_EXT):
        return "recording"
    if _CHAT_NAME.search(str(source_file or "")) or _CHAT_LINE.search(str(material or "")[:4000]):
        return "chat"
    return "doc"


def default_doc_kind(source_file, material=""):
    k = source_kind(source_file, material)
    return {"recording": "minutes", "chat": "chat_digest", "doc": "summary"}[k]


def _short(text, n=46):
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    return t[:n] + ("…" if len(t) > n else "")


def split_segments(material, source_file="", max_segs=6):
    """把一段素材切成可勾选的片段，每段带定位信息和建议处置。

    录音按时间戳分桶，聊天/文档按行分桶。不做语义切分（那要调模型），
    只给需求方一个「哪几分钟/哪一段」的抓手，最终由他勾。
    """
    try:
        import material_brief
        lines = material_brief.split_lines(material)
    except Exception:
        lines = [{"at": "", "text": l, "raw": l}
                 for l in str(material or "").splitlines() if l.strip()]
    lines = [x for x in lines if str(x.get("text") or "").strip()]
    if not lines:
        return []
    # 按行均分，但每段至少 2 行：短素材（例如 5 行录音）也要能切出
    # 「这段只归档 / 那段要干活」，否则混合处置会退化成只有一段可选。
    bucket = max(2, (len(lines) + max_segs - 1) // max_segs)
    out = []
    for i in range(0, len(lines), bucket):
        chunk = lines[i:i + bucket]
        body = " ".join(str(x.get("text") or "") for x in chunk)
        act = bool(_ACTION_RE.search(body))
        a = str(chunk[0].get("at") or "")
        b = str(chunk[-1].get("at") or "")
        span = f"{a}–{b}" if a and b and a != b else (a or f"第 {i + 1}–{i + len(chunk)} 行")
        out.append({
            "idx": len(out) + 1,
            "span": span,
            "line_start": i + 1,
            "line_end": i + len(chunk),
            "summary": _short(body, 52),
            "suggest": "extract" if act else "archived",
            "lines": [str(x.get("raw") or x.get("text") or "") for x in chunk],
        })
        if len(out) >= max_segs:
            break
    return out


def suggest_intake(source_file, material, brief=None):
    """进门卡的**建议**（不是判定）。需求方可一键改成别的。

    2026-11-11 改口径：**默认建议先出纪要**。理由是判定该建立在「整理想清楚的
    事实」上，而不是建立在转写原文上——录音/聊天里议题和派活混在一起，
    没纪要先判处置，判错就是整单返工（REQ-20261107-154627 就是这么错的）。
    只有「一句话派活」这种极短、无多议题的文本才建议直接转需求。
    """
    k = source_kind(source_file, material)
    doc_kind = default_doc_kind(source_file, material)
    segs = split_segments(material, source_file)
    text = str(material or "")
    has_action = bool(_ACTION_RE.search(text[:20000]))
    action_segs = sum(1 for x in segs if x["suggest"] == "extract")
    short_pure_task = (k == "doc" and has_action and len(text) <= 300
                       and action_segs == len(segs) and len(segs) <= 2)
    if short_pure_task:
        route = "extract"
        reason = "这份素材很短、只有一件明确要干的事，没必要先出纪要，建议直接转需求"
    else:
        route = "digest"
        if k == "recording":
            reason = "录音里通常议题、结论、待办混在一起，先出会议纪要再逐条分流最稳"
        elif k == "chat":
            reason = "聊天记录信息密但杂，先出「汇总+精髓」再逐条决定归档/落事项/转需求"
        elif has_action:
            reason = "原文既有信息也有派活，先出内容纪要让事实落定，再逐条分流，避免判错整单返工"
        else:
            reason = "原文以信息同步为主，先出内容纪要留档，看有没有值得落地的条目"
    return {
        "route": route,
        "route_label": ROUTE_LABELS[route],
        "doc_kind": doc_kind,
        "doc_kind_label": DOC_KIND_LABELS[doc_kind],
        "source_kind": k,
        "reason": reason,
        "segments": segs,
        "at": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }


def validate_decision(decision):
    """需求方在进门卡上提交的处置，做严格校验，别让前端乱传把状态机搞坏。

    2026-11-11 17:1x 铁律：进门唯一处置就是「先出纪要」。老口径的
    archived / extract / mixed 一律并回 digest（分流卡上可整批转需求/归档），
    不 raise，避免老前端/飞书简码把卡挂死。
    """
    d = decision if isinstance(decision, dict) else {}
    route = str(d.get("route") or "").strip()
    if route not in ROUTE_ORDER:
        raise ValueError("请选择这份素材怎么处理")
    if route != "digest":
        # 旁路已取消：整份归档/整份转需求/按段处置 → 一律先出纪要
        route = "digest"
    doc_kind = str(d.get("doc_kind") or "").strip()
    if doc_kind not in DOC_ORDER:
        # 2026-12-08：没传/传错形态就留空，交给 auto_digest 按素材来源自己定
        # （录音→会议纪要）。原先在这里兜底 summary，前端一漏传录音就被重出成
        # 「内容总结」，正文格式变了、时间戳也全带回来了。
        doc_kind = ""
    picks = d.get("segments") or []
    if not isinstance(picks, list):
        picks = []
    clean = []
    for p in picks:
        if not isinstance(p, dict):
            continue
        idx = p.get("idx")
        r = str(p.get("route") or "").strip()
        if r not in ("archived", "extract"):
            continue
        try:
            clean.append({"idx": int(idx), "route": r})
        except (TypeError, ValueError):
            continue
    return {"route": route, "doc_kind": doc_kind, "segments": clean,
            "doc_kind_explicit": bool(d.get("doc_kind_explicit")),
            "note": str(d.get("note") or "").strip()[:500]}


def segment_text(seg, material=""):
    """取出某一段的原文（优先用切片时存下的行，没有则按行号回捞）。"""
    lines = seg.get("lines")
    if lines:
        return "\n".join(str(x) for x in lines)
    try:
        import material_brief
        all_lines = [str(x.get("raw") or "") for x in material_brief.split_lines(material)]
        return "\n".join(all_lines[int(seg.get("line_start", 1)) - 1:
                                  int(seg.get("line_end", 1))])
    except Exception:
        return ""


def deliverable_spec(doc_kind):
    """归档留存出稿的三要素。不进需求流水线，所以不需要「给谁做/验收打分」。"""
    if doc_kind == "minutes":
        try:
            import meeting_minutes
            return (meeting_minutes.task_spec(),
                    meeting_minutes.deliverable_spec(),
                    meeting_minutes.acceptance_spec())
        except Exception:
            pass
        return ("按逐条原文整理会议纪要，保留结论、议题、待办与分歧。",
                "一份会议纪要（核心结论／议题与结论／待办表／未决与风险）",
                "每条内容都能回溯到原文（带时间戳/出处）；存疑处标「未核实」。")
    if doc_kind == "chat_digest":
        return ("按原文话题整理聊天记录：内容汇总 + 精髓提炼，"
                "分「要点 / 结论 / 待确认 / 原话摘录」四块，文末附「素材范围」，"
                "不添加原文没有的信息，条目内不逐条挂时间。",
                "一份内容汇总与精髓提炼（要点 / 结论 / 待确认 / 原话摘录 / 素材范围）",
                "每条要点能回溯到原文原话，但不带逐条时间戳；人名、数字、时间以原文为准，"
                "整份素材的时间跨度统一写在文末「素材范围」；存疑处标「未核实」并给出原文位置；"
                "不得推断未读到的附件内容。")
    if doc_kind == "essence":
        return ("提炼原素材的精髓：核心观点、关键判断、可执行结论，"
                "每条附原文出处，不铺陈过程。",
                "一份精髓提炼（核心观点 / 关键判断 / 可执行结论 / 原话出处）",
                "每条结论有原文出处；不编造、不推断；存疑处标「未核实」。")
    return ("按逐条原文整理，保留结论、讨论点、待办与分歧；不添加原文没有的信息。",
            "一份内容总结",
            "每条内容都能回溯到原文；存疑处明确标注，不擅自推断。")


def default_digest(doc_kind):
    """代码里的默认出稿提示词（工作台「设置 · 提示词」的恢复默认就回到这里）。

    2026-12-09：正文抽出来单独成函数，供 prompts.py 做默认值；
    实际调用走 digest_system()，它优先读设置里的可编辑版本。
    """
    label = DOC_KIND_LABELS.get(doc_kind, "内容总结")
    # 2026-12-02：会议纪要的出处口径跟别的整理稿相反——时间戳只进⑤附录和分流清单，
    # 正文一条都不许挂。原先所有 doc_kind 共用「每条要点标时间戳」这条，把
    # meeting_minutes 的「正文不挂时间戳」规格压死，11-11 起纪要正文全是时间戳。
    if doc_kind == "minutes":
        rule2 = ("2. 出处只放在 ⑤ 附：原文索引（回听定位）和分流清单 quote 里；"
                 "①②③④ 正文不挂 [mm:ss] 时间戳、不写「说话人N」；\n")
        extra_minutes = R(
            "\n【会议纪要硬规格·正文】只输出四块，顺序不变："
            "## ① 核心结论、## ② 议题、## ③ 待办、## ④ 未决事项与风险；"
            "## ⑤ 附：原文索引可选。议题按主题归并（最多 8 个），结论标"
            "「已定／倾向／未定」，待办四列（事项／负责人／截止时间／来源议题）。"
            "正文写能直接转发的结论，不逐句挂时间戳、不出现说话人编号。\n")
    elif doc_kind == "chat_digest":
        # 2026-12-12 需求方拍板方案A：聊天稿也按会议纪要口径来——正文读起来干净，
        # 条目后面不再挂「（出处：某人，2026-12-12 17:03）」这种尾巴，
        # 时间只留一处：文末「素材范围」写清谁在什么时间段说的。
        # 旧规则（12-02 之前）是「每条要点都要标出处，聊天给说话人和时间」，
        # 一条 26 项要点就挂 20 个时点 + 23 个日期，跟纪要正文禁止时间戳的口径打架。
        rule2 = ("2. 条目内不挂时间：不写「（出处：某人，某日某时）」「（核对时间）」「[mm:ss]」"
                 "这类尾巴；出处一律收进文末「## 素材范围」一节，"
                 "写清谁在什么时间段说的、素材从哪来；\n")
        extra_minutes = R(
            "\n【聊天稿硬规格·正文】四块顺序不变："
            "## 要点、## 结论、## 待确认、## 原话摘录；"
            "文末另起一节「## 素材范围」，一行写清参与人、消息时间跨度"
            "（如 2026-12-12 17:03—18:50）、附件与外部核对来源。"
            "正文条目里一条时间都不许挂，人名只留在「原话摘录」和必要的主语里；"
            "回溯靠文末这一节，不靠每条挂尾巴。\n")
    else:
        rule2 = ("2. 每条要点都要标出处（录音给时间戳、聊天给说话人和时间、文档给原文位置）；\n")
        extra_minutes = ""
    base = (R(f"你是[[owner]]的素材整理助手。请把下面的【逐条原文】整理成「{label}」。\n"
            "硬规则：\n"
            "1. 只写原文里有的内容，不许补、不许推测、不许『合理补全』；\n")
            + rule2 + R(
            "3. 转写不清、存疑、附件正文没读到，一律标「未核实（附件正文未收到）」，"
            "不许凭文件名猜内容，不许写免责声明式的话把能力缺失合理化成任务边界；\n"
            "4. 这是归档留存稿，不是需求稿：不要写『建议下一步』『待办拆解』『验收标准』，"
            "也不要生成任何代码或方案；\n"
            "5. 直接输出完整 Markdown 正文，不要包在代码块里，不要写开场白。")
            + extra_minutes)
    return base


def digest_system(doc_kind, with_dispatch=False):
    """实际出稿用的系统提示：设置里改过就用改过的，没改就用 default_digest。"""
    base = ""
    try:
        import prompts
        base = prompts.prompt_of(f"digest.{doc_kind}") or ""
    except Exception:
        base = ""
    if not base.strip():
        base = default_digest(doc_kind)
    if not with_dispatch:
        return base
    return base + R("\n\n6. 正文写完后，另起一段，**原样**输出分流清单（前端会隐藏掉，[[owner]]靠它拍板）：\n") \
        + dispatch_block_spec()


# 「按事拆」清单规则（2026-11-11 需求方纠正：一件事务拆成十条）。
# 纪要出稿顺手拆条、以及事后重拆（rebuild_dispatch_items）共用这一份口径。
def default_dispatch_block_spec():
    return (
        f"{DISPATCH_BEGIN}\n"
        '[{"no":"Q1","title":"这一件事要交付什么/要解决什么（不超过 30 字）",'
        '"route":"archive","who":"","due":"","quote":"支撑这条的原文一句（带时间戳/说话人）",'
        '"context":"这件事的口径/数字/背景要点，分号隔开（转需求时带进需求背景）",'
        '"todos":["这件事名下的过程待办（原文有时间的写上时间）"]}]\n'
        f"{DISPATCH_END}\n"
        "清单规则（**按「事」拆，不按话头拆**）：\n"
        "· 先判断这份素材整体讲了「几件事」：「事」= 一个要交付的东西或一个独立话题，"
        "不是一句话、不是一个步骤；\n"
        "· 一件事只出一条主条目，title 写清「要交付什么 / 要解决什么」；"
        "它的步骤、要求、时间点都算这件事的一部分，**不许拆成平行条目**；\n"
        "· 过程待办（要人跑腿/开会/检索/发东西的具体动作）放进 todos 挂在主条目名下，"
        "不单独成条；\n"
        "· 口径、数字、背景结论放进 context，不单独成条；\n"
        "· 只有真正互不相干的第二件事才另起一条；条目数不设下限，一件事就出 1 条；\n"
        "· route 三选一：archive=只是信息留档，不需要人动手；"
        "task=要人干但不需要出方案/交付物；req=要产出、要方案、要改系统，值得走完整流程；\n"
        "· who 只在 route=task/req 时给：ai/dsh/workbuddy/self/colleague，拿不准就留空；\n"
        "· due 只在原文明确说了时间时填（如 11-20 / 月底），没说就留空，不许自己编；\n"
        "· quote 必须是原文里真实存在的一句，不许改写、不许概括；\n"
        "· 严格合法 JSON，不要注释、不要尾逗号，不要用中文引号。")


def dispatch_block_spec():
    """实际用的清单规则：设置里改过就用改过的，没改就用默认那份。"""
    try:
        import prompts
        t = prompts.prompt_of("dispatch.rule") or ""
    except Exception:
        t = ""
    return t if t.strip() else default_dispatch_block_spec()


def rebuild_system():
    """事后重拆清单的系统提示：纪要正文不动，只按「按事拆」重出分流清单。"""
    return (R("你是[[owner]]的素材整理助手。下面给你一份已经整理好的纪要正文，"
            "请只按「按事拆」规则拆出分流清单，**不要改动、不要扩写纪要正文**，"
            "直接输出机器可读块：\n") + dispatch_block_spec())


def dispatch_block(items):
    """把条目清单写成机器可读块（Markdown 注释，渲染时自动隐藏）。"""
    payload = json.dumps(items, ensure_ascii=False, indent=1)
    return f"\n\n{DISPATCH_BEGIN}\n{payload}\n{DISPATCH_END}\n"


def parse_dispatch(text):
    """从出稿正文里拆出分流清单 → (干净正文, 条目列表)。

    模型偶尔会把块写坏（中文引号、尾逗号、忘了闭合），一律降级处理：
    先修常见错误再解析；还失败就按正文里的待办/决定条目兜底生成，
    绝不让「清单没解析出来」把整份纪要废掉。
    """
    raw = str(text or "")
    begin = raw.find(DISPATCH_BEGIN)
    if begin < 0:
        # 模型有时直接甩 JSON 数组不带注释标记（重拆时尤其常见），先整段试解析
        cand = re.sub(r"^```[A-Za-z]*\s*", "", raw.strip())
        cand = re.sub(r"\s*```$", "", cand).strip()
        for c in (cand, _fix_json(cand)):
            try:
                data = json.loads(c)
            except Exception:
                continue
            if isinstance(data, dict):
                data = data.get("items") or data.get("list") or []
            if isinstance(data, list):
                got = _clean_items(data)
                if got:
                    return "", got
        return raw.strip(), fallback_items(raw)
    end = raw.find(DISPATCH_END, begin)
    if end < 0:
        body, tail = raw[:begin].rstrip(), raw[begin + len(DISPATCH_BEGIN):]
        clean = body
        js = tail
    else:
        clean = (raw[:begin] + raw[end + len(DISPATCH_END):]).strip()
        js = raw[begin + len(DISPATCH_BEGIN):end]
    js = js.strip()
    # 去掉可能的 ```json 包裹
    js = re.sub(r"^```[A-Za-z]*\s*", "", js)
    js = re.sub(r"\s*```$", "", js).strip()
    items = []
    for cand in (js, _fix_json(js)):
        try:
            data = json.loads(cand)
        except Exception:
            continue
        if isinstance(data, dict):
            data = data.get("items") or data.get("list") or []
        if isinstance(data, list):
            items = _clean_items(data)
            break
    if not items:
        items = fallback_items(clean)
    return clean, items


def _fix_json(js):
    """模型常见的 JSON 坏味道：中文引号、尾逗号、单引号、未转义换行。"""
    s = str(js or "")
    s = s.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")
    s = re.sub(r",\s*([\]}])", r"\1", s)
    s = re.sub(r"//[^\n]*", "", s)
    if "'" in s and '"' not in s:
        s = s.replace("'", '"')
    return s.strip()


def _clean_items(data):
    out = []
    for i, x in enumerate(data or [], 1):
        if not isinstance(x, dict):
            continue
        title = re.sub(r"\s+", " ", str(x.get("title") or "")).strip()
        if not title:
            continue
        route = str(x.get("route") or "").strip().lower()
        if route not in ITEM_ROUTE_ORDER:
            route = "archive"
        who = str(x.get("who") or "").strip().lower()
        if who not in ("ai", "dsh", "workbuddy", "self", "colleague"):
            who = ""
        # 按事拆新字段：context=口径/背景（转需求带进背景），todos=名下过程待办
        ctx = re.sub(r"\s+", " ", str(x.get("context") or "")).strip()[:600]
        todos_raw = x.get("todos") or []
        if isinstance(todos_raw, str):
            todos_raw = [todos_raw]
        todos = []
        for t in list(todos_raw)[:12]:
            t = re.sub(r"\s+", " ", str(t or "")).strip()[:120]
            if t:
                todos.append(t)
        out.append({"no": str(x.get("no") or f"Q{len(out) + 1}").strip()[:12],
                    "title": title[:120],
                    "route": route,
                    "who": who if route != "archive" else "",
                    "due": str(x.get("due") or "").strip()[:16] if route != "archive" else "",
                    "quote": re.sub(r"\s+", " ", str(x.get("quote") or "")).strip()[:300],
                    "context": ctx,
                    "todos": todos})
    return out


_PENDING_HEAD = re.compile(r"^#{1,6}\s*.*(待办|行动|决定|结论|待确认|下一步|分工)")
_BULLET = re.compile(r"^\s*(?:[-*+]|\d{1,3}[.、)]|\(\d{1,3}\))\s+(.+\S)\s*$")


def fallback_items(text):
    """清单块没解析出来时的兜底：从「待办/决定」小节里的条目生成。"""
    lines = str(text or "").splitlines()
    in_sec, picked = False, []
    for ln in lines:
        if re.match(r"^#{1,6}\s", ln):
            in_sec = bool(_PENDING_HEAD.match(ln))
            continue
        if not in_sec:
            continue
        m = _BULLET.match(ln)
        if m:
            picked.append(m.group(1))
    if not picked:
        for ln in lines:
            m = _BULLET.match(ln)
            if m and _ACTION_RE.search(m.group(1)):
                picked.append(m.group(1))
    out = []
    for i, t in enumerate(picked[:15], 1):
        t = re.sub(r"[*_`]", "", t).strip()
        act = bool(_ACTION_RE.search(t))
        out.append({"no": f"Q{i}", "title": t[:120],
                    "route": "task" if act else "archive",
                    "who": "", "due": "", "quote": t[:300],
                    "context": "", "todos": []})
    return out


def validate_dispatch(picks):
    """需求方在分流卡上提交的逐条去向，严格校验后返回干净结构。"""
    if not isinstance(picks, list) or not picks:
        raise ValueError("请至少给一条指定去向")
    out = []
    for p in picks:
        if not isinstance(p, dict):
            continue
        no = str(p.get("no") or "").strip()
        r = str(p.get("route") or "").strip().lower()
        if not no or r not in ITEM_ROUTE_ORDER:
            continue
        who = str(p.get("who") or "").strip().lower()
        if who not in ("ai", "dsh", "workbuddy", "self", "colleague"):
            who = ""
        out.append({"no": no[:12], "route": r,
                    "who": who if r != "archive" else "",
                    "title": re.sub(r"\s+", " ", str(p.get("title") or "")).strip()[:120],
                    "quote": str(p.get("quote") or "").strip()[:300]})
    if not out:
        raise ValueError("每条都要选一个去向（只归档 / 落事项 / 转需求）")
    return out


def archive_filename(doc_kind, source_file=""):
    stem = os.path.splitext(os.path.basename(str(source_file or "")))[0]
    stem = re.sub(r'[\\/:*?"<>|\r\n\t]', "", stem)[:36] or "素材"
    return {"minutes": f"{stem}_会议纪要.md",
            "chat_digest": f"{stem}_内容汇总与精髓提炼.md",
            "essence": f"{stem}_精髓提炼.md",
            "summary": f"{stem}_内容总结.md"}.get(doc_kind, f"{stem}_整理稿.md")


def write_archive_doc(out_dir, filename, title, body, doc_kind, source_file,
                      req_id="", segment_note=""):
    """归档稿落盘。文件名冲突自动加序号，绝不覆盖已有产出。"""
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, filename)
    if os.path.exists(path):
        stem, ext = os.path.splitext(filename)
        n = 2
        while os.path.exists(os.path.join(out_dir, f"{stem}_{n}{ext}")):
            n += 1
        path = os.path.join(out_dir, f"{stem}_{n}{ext}")
    head = (f"# {title}\n\n"
            f"> 归档留存 · {DOC_KIND_LABELS.get(doc_kind, '整理稿')}\n"
            f"> 来源：{source_file}\n"
            f"> 需求编号：{req_id}｜生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}\n"
            + (f"> 范围：{segment_note}\n" if segment_note else "")
            + "\n---\n\n")
    with open(path, "w", encoding="utf-8") as f:
        f.write(head + str(body or "").strip() + "\n")
    return path


def intake_card_fields(suggest):
    """给 _sync_workbench 写进门卡用。"""
    return {"intake_suggest": suggest,
            "intake_route_labels": ROUTE_LABELS,
            "intake_doc_labels": DOC_KIND_LABELS}
