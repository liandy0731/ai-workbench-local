# -*- coding: utf-8 -*-
"""素材速览：让需求方在回答追问前，先看清「AI 到底从原件里读到了什么」。

需求方 2026-11-07 定的规矩（别理解反了）：
- 不是让 AI 少问、直接出纪要；**拿不准的都要问出来**，
  由需求方判定这份素材是「提取需求 / 出会议纪要 / 直接归档 / 其它」。
- 所以速览的作用只是帮他快速回忆「这条对应哪份原件」，好判类型、好答问题。
- 2026-11-07 17:37 需求方追加：不要把原文整段摘出来，**分几个部分、每部分几个小点**
  给一份概要即可；原文全文仍保留，折叠在卡片底部按需展开核对。
- 需求方补充回答后，概要要跟着更新，把他新增/确认的要点单列一块。
- 概要里的归纳必须配能在逐条原文里核对的连续引句；对不上号的一律标「引句未核对」，
  整份都核对不上就退回纯规则层，绝不把 AI 的推测包装成读过的内容。

本模块纯规则层零成本、绝不失真；分析模型给的归纳属于增强项，
只有引句在原文中校验通过才会展示。
"""
from __future__ import annotations
from identity import R  # 身份文案脱敏层

import json
import os
import re
from datetime import datetime

AUDIO_EXT = (".m4a", ".mp3", ".aac", ".amr", ".wav", ".mp4", ".mov")

# [00:10] 说话人0：xxx   /   [01:23:45] xxx
TS_RE = re.compile(
    r"^\s*\[(\d{1,2}:\d{2}(?::\d{2})?)\]\s*(?:说话人\s*\S{0,4}\s*[：:])?\s*(.*)$"
)
SPEAKER_RE = re.compile(r"说话人\s*(\d+|[A-Za-z]+)")

# 判断一行「有没有信息量」的信号词（只用于挑选展示哪些原句，不用于生成结论）
SIGNAL_WORDS = (
    "要", "需要", "做", "搞", "安排", "下周", "本周", "明天", "今天", "交付", "出", "给",
    "发", "整理", "汇总", "纪要", "总结", "方案", "报告", "需求", "系统", "平台", "功能",
    "项目", "客户", "部门", "会议", "讨论", "决定", "定", "确认", "上线", "对接", "评审",
    "立项", "数据", "资料", "网站", "展示", "汇报", "领导", R("[[leader]]"), R("[[owner]]"), "工作",
    "问题", "先", "再", "别", "不", "必须", "可以", "能不能", "什么时候", "多少",
)
STOP_SUB = (
    "什么", "哪些", "如何", "怎么", "需要", "具体", "我们", "是否", "可以", "这个", "那个",
    "一下", "还有", "以及", "或者", "关于", "请明", "请说", "请你", "到底", "指的",
    "是哪", "有哪", "为了", "目前", "现有", "应该", "可能", "能否", "说明", "明确",
    "给出", "提供", "补充", "哪一块", "什么样", "有没有", "真正", "其中",
)
NOISE_RE = re.compile(r"^[\s\W\d_a-zA-Z]{0,8}$")


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _flat(text):
    """去所有空白，用于引句核对（转写稿换行/空格常有差异）"""
    return re.sub(r"\s+", "", str(text or ""))


def validate_quote(quote, material, min_len=6):
    """引句必须是原文里真实存在的连续片段，否则不展示。"""
    q, m = _flat(quote), _flat(material)
    return len(q) >= min_len and q in m


def detect_kind(source_file, material):
    """只按可核对的外部特征判类型，不猜内容意图。"""
    name = str(source_file or "")
    head = str(material or "")[:1500]
    lines = split_lines(material)
    ts = sum(1 for x in lines if x["at"])
    if name.lower().endswith(AUDIO_EXT) or ts >= 5:
        return "会议录音"
    # 先认「主文档 + 多个附件占位符」这种结构，别被占位符里的文件名带偏
    phs = re.findall(r"\[(?:文件|图片|视频|语音|附件)\]", head)
    if len(phs) >= 2 or re.search(r"【附件正文|【同批附件", head):
        return "附件包"
    if re.search(r"批复|函字|红头|盖章|通知|请示|合同|协议", name + head):
        return "文件/批复"
    if phs:
        return "附件包"
    if re.search(r"聊天记录|群聊|微信|【消息】|\d{1,2}:\d{2}\s+\S{1,8}[：:]", head):
        return "聊天记录"
    return "文字素材"


def suggest_deliverable(kind):
    """只作参考提示，最终类型由需求方判定，AI 不替他定。"""
    return {
        "会议录音": "一份会议纪要（核心结论／议题与结论／待办表／未决与风险）",
        "文件/批复": "一份批复要点摘要（含未核实项）",
        "附件包": "一份素材要点清单（逐件标注读到/没读到）",
        "聊天记录": "一份内容总结（按话题，不添加原文没有的信息）",
        "文字素材": "一份内容总结或要点清单",
    }.get(kind, "一份内容总结")


def split_lines(material):
    """把逐条原文拆成可定位的行；转写稿保留时间戳，普通文本按行/句拆。"""
    out = []
    for raw in str(material or "").splitlines():
        raw = raw.rstrip()
        if not raw.strip():
            continue
        m = TS_RE.match(raw)
        if m:
            out.append({"at": m.group(1), "text": m.group(2).strip(), "raw": raw.strip()})
        else:
            # 非时间轴文本：按句号/分号切成可引用的短句，避免一整段塞进卡片
            parts = [p.strip() for p in re.split(r"(?<=[。！？；])", raw) if p.strip()]
            for p in (parts or [raw.strip()]):
                out.append({"at": "", "text": p, "raw": p})
    return out


# ---- 追问文本归一化（2026-11-07 17:00 需求方截图反馈：第二轮问题显示 [object Object]） ----
# 分析模型把「每问附依据原文」理解成把依据塞进 questions，返回了
# [{"问题": "...", "依据原文": "..."}]，而全链路一直按字符串数组用。
# 这里在数据入口一次性拍平，证据不丢，转成 brief.拿不准 的标准结构。
Q_KEYS = ("问题", "question", "q", "text", "内容")
EV_KEYS = ("依据原文", "原文", "quote", "依据", "evidence", "出处")


def question_text(q):
    """把任意形态的追问统一成纯文本；对象绝不会变成 [object Object]。"""
    if q is None:
        return ""
    if isinstance(q, str):
        return q.strip()
    if isinstance(q, dict):
        for k in Q_KEYS:
            v = q.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip()
        for v in q.values():
            if isinstance(v, str) and v.strip():
                return v.strip()
        return ""
    return str(q).strip()


def question_evidence(q):
    """dict 型追问里顺带塞的「依据原文」，抽出来交给 _llm_reasons 核对。"""
    if not isinstance(q, dict):
        return ""
    for k in EV_KEYS:
        v = q.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def normalize_questions(raw):
    """返回 (问题文本列表, 与之一一对应的依据原文列表)，等长、顺序一致。"""
    texts, evidences = [], []
    for q in (raw or []):
        t = question_text(q)
        if t:
            texts.append(t)
            evidences.append(question_evidence(q))
    return texts, evidences


def _score_line(text):
    """挑「值得先看」的原句：只用于排序展示，不改写内容。"""
    if len(text) < 10 or NOISE_RE.match(text):
        return 0
    score = sum(1 for w in SIGNAL_WORDS if w in text)
    if re.search(r"\d", text):
        score += 1
    if len(text) > 18:
        score += 1
    if len(text) > 90:
        score -= 1
    if re.search(r"^[a-zA-Z\s\W]+$", text):
        score -= 3
    return score


def pick_evidence_lines(lines, max_n=6):
    """按时间轴均匀取 N 段、每段挑信息量最高的一句，覆盖全文前中后。

    需求方要的是「快速回忆这个点对应哪段内容」，所以宁可原文直出、按位置铺开，
    也不要 AI 重新写一段摘要（那会丢掉可核对性）。
    """
    usable = [x for x in lines if x["text"] and len(x["text"]) >= 8]
    if not usable:
        return []
    n = min(max_n, len(usable))
    buckets = [[] for _ in range(n)]
    for i, x in enumerate(usable):
        buckets[min(n - 1, i * n // len(usable))].append(x)
    picked = []
    for b in buckets:
        if not b:
            continue
        best = max(b, key=lambda x: _score_line(x["text"]))
        if _score_line(best["text"]) <= 0:
            # 整段都没信号词也照给一句原文，不能凭空不展示
            best = max(b, key=lambda x: len(x["text"]))
        txt = best["text"]
        picked.append({
            "point": txt if len(txt) <= 52 else txt[:52] + "…",
            "quote": txt if len(txt) <= 160 else txt[:160] + "…",
            "at": best["at"],
            "checked": True,
            "src": "原文直出",
        })
    return picked


# ---- 分部分内容概要（需求方 2026-11-07 17:37：不用把原文都摘出来，给概要即可） ----
# 需求方原话：「直接列一个你根据原文读取到的内容总结，分为几个部分，几个小点，
# 我根据概要基本就能判断出来是哪个了」。原文全文仍保留，折叠在卡片底部按需展开。
OUTLINE_MAX_PARTS = 4
OUTLINE_MAX_POINTS = 3
PART_TITLES = (
    "① 开头在聊什么 / 背景",
    "② 主要讨论的内容",
    "③ 已经定下来的事和后续安排",
    "④ 其它提到、还没展开的",
)
DECIDE_WORDS = ("决定", "定了", "确认", "安排", "下周", "明天", "交付", "负责人", "截止")
OPEN_WORDS = ("问题", "风险", "不确定", "再说", "待定", "可能", "是不是")
FILLER_RE = re.compile(
    r"^(?:嗯+|啊+|哎+|哦+|额+|呃+|那个|这个|就是|然后|对|好|来|咱|这边)[\s，,、:：]*")


def _de_noise(text):
    """只去掉机器转写的口头填充词，不改写、不补信息；原句仍留作核对引句。"""
    t = str(text or "").strip()
    for _ in range(3):
        n = FILLER_RE.sub("", t)
        if n == t:
            break
        t = n
    return t.strip()


def _short_point(text, limit=48):
    """把一句原话压成一条短要点：尽量在句读处收尾，不新增任何信息。"""
    t = re.sub(r"\s+", " ", _de_noise(text)).strip()
    if len(t) <= limit:
        return t
    cut = t[:limit]
    for p in ("；", "，", "、", "。", "："):
        i = cut.rfind(p)
        if i >= limit * 0.55:
            return cut[:i + 1].rstrip("，、：") + "…"
    return cut + "…"


def outline_from_rules(lines, max_parts=OUTLINE_MAX_PARTS,
                       max_points=OUTLINE_MAX_POINTS):
    """纯规则层概要：按原文位置铺开成几部分，每部分挑几句信息量最高的压成小点。

    零成本、绝不失真：展示的是短句，但每条都带能核对的连续原句；
    历史追问卡没有模型归纳时也能立刻有概要，不必重跑模型。
    """
    usable = [(i, x) for i, x in enumerate(lines)
              if x.get("text") and len(x["text"]) >= 8]
    if not usable:
        return []
    n = min(max_parts, max(1, -(-len(usable) // max_points)))
    out = []
    for k in range(n):
        seg = usable[k * len(usable) // n:(k + 1) * len(usable) // n]
        if not seg:
            continue
        ranked = sorted(seg, key=lambda p: -_score_line(p[1]["text"]))[:max_points]
        ranked.sort(key=lambda p: p[0])  # 仍按原文先后展示，方便对上是哪一段
        title = PART_TITLES[min(k, len(PART_TITLES) - 1)]
        pts = [{
            "text": _short_point(x["text"]),
            "quote": x["text"][:160],
            "at": x.get("at", ""),
            "checked": True,
            "src": "原文直出·压缩成要点",
        } for _, x in ranked]
        out.append({"part": title, "points": pts, "mode": "rule"})
        if len(out) >= max_parts:
            break
    return out


def _llm_outline(brief, material, max_parts=OUTLINE_MAX_PARTS,
                 max_points=OUTLINE_MAX_POINTS):
    """模型归纳的概要：分部分、每部分几个小点；每条附可核对的连续引句。

    引句对不上原文时该条标「引句未核对」而不是伪装成读过；若整份都核对不上，
    则退回纯规则层概要（build_brief 里判定），避免拿推测当事实。
    """
    out, checked_any = [], 0
    for part in ((brief or {}).get("内容概要") or []):
        if not isinstance(part, dict):
            continue
        pts = []
        for p in (part.get("点") or [])[:max_points]:
            if not isinstance(p, dict):
                continue
            text = str(p.get("点") or p.get("text") or "").strip()
            quote = str(p.get("原文") or p.get("引句") or "").strip()
            if not text:
                continue
            ok = validate_quote(quote, material)
            checked_any += 1 if ok else 0
            pts.append({"text": text[:70], "quote": quote[:160] if ok else "",
                        "at": "", "checked": bool(ok),
                        "src": "AI 归纳·已核对原文" if ok else "AI 归纳·引句未核对"})
        if pts:
            out.append({"part": str(part.get("部分") or "")[:24]
                        or f"第 {len(out) + 1} 部分", "points": pts, "mode": "llm"})
        if len(out) >= max_parts:
            break
    return (out if checked_any else []), checked_any


def answer_updates(ask_history, limit=8, per_round=3):
    """把需求方历轮补充回答里「新增/确认的要点」抽出来，作为概要的更新部分。

    需求方 17:37 第 3 条：补充追问后，要把已读到的要点按补充内容更新再列出来。
    """
    out = []
    for h in (ask_history or []):
        if not isinstance(h, dict):
            continue
        ans = str(h.get("answer") or "").strip()
        if not ans:
            continue
        rnd = int(h.get("round") or 0)
        at = str(h.get("answer_at") or h.get("at") or "")
        # 按序号 / 换行 / 分号切成短条，去掉「1. 」这类编号前缀
        chunks = re.split(r"\n+|(?:\d+\s*[\.、\)）]\s*)", ans)
        got = 0
        for c in chunks:
            c = _short_point(c, 60)
            if len(c) < 6 or c in ("判定", "回答"):
                continue
            out.append({"round": rnd, "text": c, "at": at,
                        "route": str(h.get("route") or "")})
            got += 1
            if got >= per_round:
                break
        if len(out) >= limit:
            break
    return out[:limit]


def _grams(question, n=3):
    """把追问切成 3 字片段，用来回原文里找触发它的那句话。"""
    q = str(question or "")
    grams = []
    # 引号里的专名优先（'获客系统'、"DP1" 这类）
    for t in re.findall(r"[‘'\"「『]([^’'\"」』]{2,24})[’'\"」』]", q):
        grams.append(t.lower())
    for t in re.findall(r"[\u4e00-\u9fa5]{2,}|[A-Za-z][A-Za-z0-9]{1,}", q):
        if re.match(r"^[A-Za-z]", t):
            if len(t) >= 2:
                grams.append(t.lower())
            continue
        if len(t) <= n:
            grams.append(t)
        else:
            grams.extend(t[i:i + n] for i in range(len(t) - n + 1))
    return [g for g in grams if len(g) >= 2 and not any(sw in g for sw in STOP_SUB)]


def match_question(question, lines, min_hits=2):
    """给一个追问找原文依据；找不到就明说，让需求方判断这问是不是 AI 自己推的。"""
    grams = set(_grams(question))
    best, best_hit = None, 0
    for x in lines:
        t = (x["text"] or "").lower()
        if len(t) < 8:
            continue
        hit = sum(1 for g in grams if g in t)
        if hit > best_hit:
            best, best_hit = x, hit
    checked = best is not None and best_hit >= min_hits
    return {
        "question": str(question or ""),
        "quote": (best["text"][:160] + "…" if best and len(best["text"]) > 160
                  else (best["text"] if best else "")),
        "at": best["at"] if best else "",
        "hits": best_hit,
        "checked": bool(checked),
    }


def _llm_points(brief, material, limit=5):
    """模型给的归纳：只有引句在原文中核对通过才收，否则丢掉。"""
    out = []
    for p in (brief or {}).get("读到了什么", []) or []:
        if not isinstance(p, dict):
            continue
        point = str(p.get("点") or "").strip()
        quote = str(p.get("原文") or p.get("引句") or "").strip()
        if not point or not validate_quote(quote, material):
            continue
        out.append({"point": point[:80], "quote": quote[:160],
                    "at": "", "checked": True, "src": "AI 归纳·已核对原文"})
        if len(out) >= limit:
            break
    return out


def _llm_reasons(brief, material, questions):
    """模型给的「为什么问」按问题文本对齐，同样要过原文校验。"""
    table = {}
    for r in (brief or {}).get("拿不准", []) or []:
        if not isinstance(r, dict):
            continue
        q = str(r.get("问题") or "").strip()
        quote = str(r.get("依据原文") or r.get("原文") or "").strip()
        if not q or not validate_quote(quote, material):
            continue
        table[q[:24]] = {"quote": quote[:160], "checked": True, "src": "AI 给出的依据"}
    out = []
    for q in questions or []:
        base = match_question(q, split_lines(material))
        hit = table.get(str(q)[:24])
        if hit:
            base.update(hit)
            base["at"] = base.get("at") or ""
        out.append(base)
    return out


def build_brief(material, source_file="", questions=None, llm=None,
                ask_history=None):
    """生成一张追问卡的「素材速览」。

    llm：分析模型顺带输出的结构化 brief（可为空）；为空时纯规则层也完整可用，
         用来给历史追问卡回填，不必重跑模型。
    ask_history：历轮「问了什么 / 需求方答了什么」，用来把概要更新到最新一轮补充。
    """
    material = str(material or "")
    questions = [t for t in (question_text(q) for q in (questions or [])) if t]
    lines = split_lines(material)
    kind = detect_kind(source_file, material)
    ats = [x["at"] for x in lines if x["at"]]
    speakers = sorted({m.group(1) for raw in material.splitlines()
                       for m in [SPEAKER_RE.search(raw)] if m})
    model_points = _llm_points(llm, material)
    model_outline, checked = _llm_outline(llm, material)
    outline = model_outline or outline_from_rules(lines)
    updates = answer_updates(ask_history)
    updated_round = max((int(u.get("round") or 0) for u in updates), default=0)
    if updates:
        outline = outline + [{
            "part": f"⌁ 你补充后新增 / 确认的要点（截至第 {updated_round} 轮）",
            "points": [{"text": u["text"], "quote": "", "at": u.get("at", ""),
                        "checked": True, "src": R(f"[[owner]]第 {u['round']} 轮回答")}
                       for u in updates[:3]],
            "mode": "answers", "from_answers": True,
        }]
    return {
        "kind": kind,
        "source_file": str(source_file or ""),
        "material_len": len(material),
        "line_count": len(lines),
        "span": (ats[0] + "–" + ats[-1]) if ats else "",
        "speakers": len(speakers),
        "suggest_deliverable": suggest_deliverable(kind),
        # 分部分概要：需求方 17:37 要的「几个部分、几个小点」，原文不再默认铺开
        "outline": outline,
        "outline_mode": "llm" if model_outline else "rule",
        "outline_checked": checked,
        "updates": updates,
        "outline_updated_round": updated_round,
        # 原文直出仍保留：折叠在卡片底部，需要核对具体某句时展开
        "read_points": pick_evidence_lines(lines),
        "ai_points": model_points,
        "ask_evidence": _llm_reasons(llm, material, questions) if llm
                        else [match_question(q, lines) for q in questions],
        "mode": "hybrid" if model_points else "rule",
        "generated_at": _now(),
        "note": R("概要按原文分部分归纳，每条点开可看对应原句；"
                "「引句未核对」的条目与「没找到直接出处」的追问，"
                "是 AI 自己推的，[[owner]]可直接判定不合理。"),
    }


def brief_for_session(s, llm=None):
    """从需求会话档案生成速览（供 _run_round / 回填脚本调用）。"""
    return build_brief(s.get("material", ""), s.get("source_file", ""),
                       s.get("questions") or [], llm,
                       s.get("ask_history") or [])


# ---- 需求方判定的处理类型：只认明确表达，拿不准就退回普通回答 ----

ROUTE_LABELS = {
    "extract": "提取成待办需求",
    "minutes": "直接出会议纪要",
    "summary": "直接出内容总结",
    "archive": "直接归档，不用做",
    "other": "其它（我在下面写明）",
}
ROUTE_PATTERNS = {
    "archive": [r"直接归档", r"不用(做|管|处理)了", r"只(是|做)(同步|备份|留档)",
                r"归档(吧|了|就行)?$", r"不用(提取|出)(需求|纪要|总结)"],
    "minutes": [r"(只要|只需|直接出|就出|出一份|整理成|做成).{0,10}(会议纪要|纪要)",
                r"会议纪要直接出", r"按纪要(处理|来)"],
    "summary": [r"(只要|只需|直接出|就出|出一份|整理成|做成).{0,10}(内容总结|要点摘要|摘要|总结)",
                r"内容总结直接出"],
    "extract": [r"提取(成)?(待办)?需求", r"按需求(稿)?(处理|来)", r"这个(要|得)做需求"],
}
NEG_BEFORE = re.compile(r"(不要|不用|不是|别|并非|不需要|不用做).{0,6}$")


def detect_route_from_text(text):
    """飞书群里用自然语言判类型时的兜底识别（工作台用结构化选择，不靠猜）。

    只有整句短、且明确表达处理意向才返回；带否定前缀的一律不认，
    免得把「不用出纪要，要提取需求」误判成出纪要。
    """
    t = str(text or "").strip()
    if not t or len(t) > 80:
        return ""
    for route in ("archive", "minutes", "summary", "extract"):
        for pat in ROUTE_PATTERNS[route]:
            m = re.search(pat, t)
            if m and not NEG_BEFORE.search(t[:m.start()]):
                return route
    return ""
