# -*- coding: utf-8 -*-
"""同一批素材自动归拢规则（2026-11-07，需求方需求）

背景：需求方一次发来的「聊天记录 + 批复截图 + PDF」会因为文件名不同被拆成
多条独立需求，写纪要的那条拿不到批复正文，AI 只能瞎猜。
本模块只做三件事：判定同批、把同批原文合并成一份、把后到的素材挂回已有需求。

三条硬原则（需求方 2026-11-07 明确）：
  1. 不瞎猜：没有可核对的证据就不自动合并，只提示「疑似同批」让人决定。
  2. 不吞原文：合并后所有文件正文逐条全量保留，绝不只留标题/摘要。
  3. 不毁流程：已经开工/完工的需求，只把新素材归档，不打回状态、不偷偷重跑。

规则分层（强→弱）：
  L1 主题证据：两份素材的文件名（或正文里的附件占位符名）有 >=3 字
     非通用公共词块，如「中关村华戎」「知青长城杯」「志愿军研究会」。
  L2 直接引用：一份素材的正文里出现另一份素材的完整主名。
  L3 结构证据：同一项目、落盘相邻 <= window_minutes、且一份是主文档
     （聊天记录/转写/纪要）、一份是附件（图片/PDF/OCR/批复截图）。
  仅「时间接近」不构成同批，不自动合并。

自动归拢条件：同一项目 + 时间相邻 + (L1 或 L2 或 L3)；
会话挂靠额外接受「已有需求存在素材缺口 + L3」（后补原件场景）。
"""
import os
from identity import R  # 身份文案脱敏层
import re
import json
import time
import difflib
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
SESSION_DIR = os.path.join(BASE, "需求会话")
BATCH_LOG = os.path.join(BASE, "素材归拢.jsonl")
CFG_PATH = os.path.join(BASE, "config.json")

DEFAULT_CFG = {
    "enabled": True,
    "window_minutes": 20,      # 相邻素材落盘间隔上限
    "max_span_minutes": 60,    # 一个批次从首份到末份的最大跨度
    "attach_hours": 12,        # 已建需求可挂靠的时间窗
    "max_batch_files": 12,     # 单批最多文件数，超过不合并
    "topic_min_len": 3,        # 公共词块最短长度
    "_说明": "同一批素材自动归拢规则。改完最多5分钟下一轮心跳生效，不用重启脚本。",
}

# 文件名里的通用词块：这些词撞上了不算「同一件事」的证据
COMMON_BLOCKS = {
    "有限公司", "项目", "需求", "批复", "附件", "资料", "文件", "汇报", "工作",
    "会议", "内容", "整理", "电子", "版本", "聊天", "记录", "聊天记录", "录音",
    "转写", "录音转写", "截图", "图片", "扫描", "文档", "基金", "基金会",
    "研究", "说明", "补充", "材料", "汇总", "计划", "报告", "原件", "全文",
    "扫描件", "整理版", "原文", "原始", "同批", "归拢", "行业", "选项",
    "微信", "文件", "电子版", "完整版", "最终", "初稿", "定稿", "模板",
}

MAIN_HINT = ("聊天记录", "转写", "纪要", "会议", "原文", "对话", "沟通记录",
             "群聊", "聊天", "记录")
ATTACH_EXT = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff",
              ".gif", ".pdf", ".doc", ".docx", ".pic", ".xls", ".xlsx")
ATTACH_HINT = ("批复", "截图", "附件", "扫描", "图片", "函", "证书", "合同",
               "报价", "行业选项", "批文", "扫描件")
ATTACH_RE = re.compile(r"\[(图片|文件|视频|语音|附件)\]\s*([^\r\n]+)")
READ_MARK = "【附件正文·已读取】"

# 挂靠目标：已开工的也能挂（只归档），但已完工/已合并/已终止的不打扰
ATTACHABLE_STATUS = {"analyzing", "asking", "ready", "approved", "executing",
                     "self_review", "待批阅"}
# 只有这些状态挂靠后才允许重跑分析（否则会把执行中的活儿打回）
RERUNNABLE_STATUS = {"analyzing", "asking", "ready"}


def load_cfg():
    try:
        with open(CFG_PATH, encoding="utf-8") as f:
            user = json.load(f).get("material_batch", {}) or {}
    except Exception:
        user = {}
    cfg = dict(DEFAULT_CFG)
    cfg.update({k: v for k, v in user.items() if not k.startswith("_")})
    return cfg


def clean_stem(name):
    """文件名 → 可比对的干净主名：去扩展名、日期前缀、常见后缀词"""
    stem = os.path.splitext(os.path.basename(name or ""))[0]
    # 入库后的素材统一叫 claw_<项目>_xxx，这个前缀所有文件都有，
    # 不剥掉会让「同一项目」被误判成「同一件事」（全是假证据）
    stem = re.sub(r"^claw_[^_]+_", "", stem)
    stem = re.sub(r"^\d{4}-\d{2}-\d{2}[_\s]*(\d{6}[_\s]*)?", "", stem)
    stem = re.sub(r"(聊天记录原文|聊天记录|_整理版|_原始包|_OCR全文|_OCR)$",
                  "", stem).strip("_- ")
    return stem


def _sig(text):
    """只留中文/英文/数字，用于算公共词块"""
    return re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", text or "")


GENERIC_EDGE = ("会", "批复", "项目", "基金", "资料", "文件", "报告", "说明",
                "材料", "记录", "整理", "内容", "研究", "选项", "行业")
RE_BATCH_MARK = "【同批归拢补充素材】"


def created_ts(s, fallback=0.0):
    """会话的「素材到达时刻」用 created_at，不能用文件 mtime——
    状态更新会把 mtime 改成今天，同批素材会被活活拆开（11-06 实测踩过）。"""
    try:
        return datetime.strptime(s.get("created_at", ""), "%Y-%m-%d %H:%M").timestamp()
    except Exception:
        return fallback or time.time()


def common_block(a, b, min_len=3):
    """两份名称里最长的公共连续词块；通用词块/跨词碎片/太短一律不算证据"""
    x, y = _sig(clean_stem(a)), _sig(clean_stem(b))
    if len(x) < min_len or len(y) < min_len:
        return ""
    m = difflib.SequenceMatcher(None, x, y).find_longest_match(0, len(x), 0, len(y))
    blk = x[m.a:m.a + m.size]
    if len(blk) < min_len or blk in COMMON_BLOCKS:
        return ""
    # 「基金会批复」×「研究会批复」会撞出「会批复」这种跨词碎片，
    # 不是主题词，不能当同批证据（否则不相干的两份批复会被硬并）
    if len(blk) <= 5 and (any(blk.startswith(g) for g in GENERIC_EDGE)
                          or any(blk.endswith(g) for g in GENERIC_EDGE)):
        return ""
    return blk


def kind_of(name):
    low = (name or "").lower()
    if low.endswith(ATTACH_EXT):
        return "attach"
    if any(h in name for h in MAIN_HINT):
        return "main"
    # claw 把图片 OCR / PDF 抽文落成 .md/.txt，文件名仍带「批复/截图/合同」，
    # 内容其实是附件本体，得算 attach 才能和聊天记录里的占位符对账
    if low.endswith((".md", ".txt")) and any(h in name for h in ATTACH_HINT):
        return "attach"
    return "other"


def placeholder_names(text):
    """素材正文里提到的附件占位符名（微信导出常只有 [图片] xx.pic）"""
    return [m.group(2).strip() for m in ATTACH_RE.finditer(text or "")]


def _names_of(item):
    n = [item.get("name", "")]
    n.extend(placeholder_names(item.get("text", ""))[:20])
    return [x for x in n if x]


def evidence(a, b, cfg=None):
    """返回 (score, reasons)。score>=3 可单独成立；score==2 需配合缺口场景。"""
    cfg = cfg or load_cfg()
    min_len = int(cfg.get("topic_min_len", 3))
    reasons, score = [], 0
    if a.get("project") and a.get("project") != b.get("project"):
        return 0, ["不同项目，不归拢"]

    best, best_pair = "", ("", "")
    for na in _names_of(a):
        for nb in _names_of(b):
            blk = common_block(na, nb, min_len)
            if len(blk) > len(best):
                best, best_pair = blk, (na, nb)
    if best:
        score += 3
        reasons.append(f"L1 共享主题词「{best}」（{best_pair[0]} ↔ {best_pair[1]}）")

    sa, sb = clean_stem(a.get("name", "")), clean_stem(b.get("name", ""))
    if len(sa) >= 6 and sa in _sig(b.get("text", "")):
        score += 2
        reasons.append(f"L2 正文直接引用「{sa}」")
    elif len(sb) >= 6 and sb in _sig(a.get("text", "")):
        score += 2
        reasons.append(f"L2 正文直接引用「{sb}」")

    ka, kb = kind_of(a.get("name", "")), kind_of(b.get("name", ""))
    gap_min = abs(float(a.get("mtime", 0)) - float(b.get("mtime", 0))) / 60.0
    if gap_min <= float(cfg.get("window_minutes", 20)) and {ka, kb} == {"main", "attach"}:
        # 主文档正文里本来就在喊「[文件] xx.pdf / [图片] xx.pic」，
        # 同批又到了附件实体 —— 这才算补原件；否则只给弱分，不单独成立。
        has_ph = bool(placeholder_names(a.get("text", "")) or
                      placeholder_names(b.get("text", "")))
        score += 3 if has_ph else 2
        reasons.append(f"L3 主文档+附件搭配，落盘相隔 {gap_min:.0f} 分钟"
                       + ("，主文档含附件占位符（补原件）" if has_ph else "（弱证据）"))
    return score, reasons


def group_batches(items, cfg=None):
    """把一组待入库素材按「同批」切成若干批。

    items: [{name, text, mtime, project, paths, ...}]
    返回: [[item, ...], ...]，单份素材也各自成批（调用方按 len>1 决定是否合并）。
    """
    cfg = cfg or load_cfg()
    if not cfg.get("enabled", True):
        return [[x] for x in items]
    n = len(items)
    if n <= 1:
        return [[x] for x in items] if items else []
    order = sorted(range(n), key=lambda i: float(items[i].get("mtime", 0)))
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i, j):
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[rj] = ri

    max_files = int(cfg.get("max_batch_files", 12))
    window = float(cfg.get("window_minutes", 20))
    # 窗口内两两比对，而不是只比相邻两份：一批素材常常是
    # 「聊天记录 + 三张附件」，中间夹着互相无关的附件，只比相邻会漏连。
    for k, i in enumerate(order):
        for j in order[k + 1:]:
            gap = abs(float(items[j].get("mtime", 0)) - float(items[i].get("mtime", 0))) / 60.0
            if gap > window:
                break
            sc, _ = evidence(items[i], items[j], cfg)
            if sc >= 3:
                union(i, j)
    buckets = {}
    for i in range(n):
        buckets.setdefault(find(i), []).append(items[i])
    out = []
    for group in buckets.values():
        group.sort(key=lambda x: float(x.get("mtime", 0)))
        span = (float(group[-1].get("mtime", 0)) - float(group[0].get("mtime", 0))) / 60.0
        # 一批素材通常只有一份主文档（聊天记录/转写）。出现两份以上主文档
        # 多半是需求方同时发了两件不相干的事，宁可拆开也不混成一条需求。
        n_main = sum(1 for x in group if kind_of(x.get("name", "")) == "main")
        if len(group) > max_files or span > float(cfg.get("max_span_minutes", 60)) or n_main >= 2:
            out.extend([[x] for x in group])   # 太散/太大/多主文档，宁可不合并
        else:
            out.append(group)
    return sorted(out, key=lambda g: float(g[0].get("mtime", 0)))


def pair_placeholders(items, cfg=None, context_text=""):
    """占位符 ↔ 实体附件正文对账。

    context_text 是主需求已有原文（聊天记录里的 [文件]/[图片] 占位符在这里），
    合并时不重复输出，但必须参与对账，否则配对全落空、缺口销不掉。
    只按可核对的主题词配对；纯序号占位符（微信图片_2026..._1.pic）不硬配，
    宁可留缺口也不能替需求方认定哪张图是哪个文件。
    返回 (pairs, unpaired_placeholders, unpaired_attachments)
      pairs: [{placeholder, item, block}]
    """
    cfg = cfg or load_cfg()
    min_len = int(cfg.get("topic_min_len", 3))
    phs, used, pairs = [], set(), []
    attaches = []
    for p in placeholder_names(context_text):
        phs.append(p)
    for idx, it in enumerate(items):
        for p in placeholder_names(it.get("text", "")):
            phs.append(p)
        if kind_of(it.get("name", "")) == "attach":
            attaches.append((idx, it))
    phs = list(dict.fromkeys(phs))
    for ph in phs:
        best = None
        for idx, it in attaches:
            if idx in used:
                continue
            blk = common_block(ph, it.get("name", ""), min_len)
            if blk and (best is None or len(blk) > len(best[2])):
                best = (idx, it, blk)
        if best:
            used.add(best[0])
            pairs.append({"placeholder": ph, "item": best[1], "block": best[2]})
    return (pairs,
            [p for p in phs if p not in {x["placeholder"] for x in pairs}],
            [it for idx, it in attaches if idx not in used])


def build_merged_material(items, batch_id, reasons, cfg=None, context_text=""):
    """把一批素材拼成一份逐条全文，保留出处、配对依据和未确认项。

    对上号的附件会在段首写 【附件正文·已读取】<占位符名>，
    demand_agent.scan_attachments 据此把素材缺口销账。
    """
    cfg = cfg or load_cfg()
    pairs, unpaired_ph, unpaired_at = pair_placeholders(items, cfg, context_text)
    paired_by_name = {}
    for p in pairs:
        paired_by_name.setdefault(p["item"].get("name", ""), []).append(p)

    head = [f"# 同一批素材（批次 {batch_id}）", "",
            f"归拢时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}　｜　共 {len(items)} 份　｜　"
            f"判定依据：{'；'.join(reasons[:4]) or '人工指定'}", "",
            "> 以下为各文件**逐条全文、未经改写**。分析和执行时必须逐条读完，"
            "不得只凭文件名、标题或摘述推断；每一条事实都要能指回这里的出处。", ""]
    if pairs:
        head += ["**同批对账（可核对）**"] + [
            f"- 聊天里的「{p['placeholder']}」↔ 实体「{p['item'].get('name','')}」，"
            f"依据共享词「{p['block']}」" for p in pairs] + [""]
    if unpaired_ph:
        head += ["**未对上号的附件占位符（仍算缺口，不得推断内容）**："
                 + "、".join(unpaired_ph[:10]), "",
                 "> 同批虽附有下述附件正文，但系统无法确认它们各自对应哪个占位符，"
                 "不做自动配对；请按正文内容人工核对。", ""]

    blocks = []
    for i, it in enumerate(items, 1):
        name = it.get("name", f"素材{i}")
        k = {"main": "主文档", "attach": "附件正文", "other": "其他素材"}[kind_of(name)]
        marks = ""
        for p in paired_by_name.get(name, []):
            marks += f"{READ_MARK}{p['placeholder']}\n"
            marks += (f"【同批对账】本段正文来自「{name}」，与聊天记录里的附件占位符"
                      f"「{p['placeholder']}」按共享词「{p['block']}」配对；如不符请人工核对。\n")
        if name in {x.get("name", "") for x in unpaired_at}:
            marks += f"{READ_MARK}{name}\n"
            marks += R("【同批附件·对应关系未确认】正文已附上，但不替[[owner]]认定它对应哪个占位符。\n")
        blocks.append(f"## 素材 {i}/{len(items)}｜{k}｜{name}\n\n{marks}\n"
                      + (it.get("text", "") or "").strip() + "\n")
    return "\n".join(head) + "\n---\n\n" + "\n\n---\n\n".join(blocks), {
        "paired": len(pairs), "unpaired_placeholders": len(unpaired_ph),
        "unpaired_attachments": len(unpaired_at),
    }


def log_batch(record):
    """归拢动作 append-only 落盘，可回溯、可人工拆开"""
    rec = {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), **record}
    try:
        with open(BATCH_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass
    try:
        import watcher
        watcher.log(f"[归拢] {record.get('action')} {record.get('batch_id')}｜"
                    f"{record.get('target', '')}｜{record.get('files', '')}")
    except Exception:
        pass
    return rec


def new_batch_id(seed=""):
    return "BATCH-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + (
        str(abs(hash(seed + str(time.time()))))[-4:].zfill(4))


def _sessions():
    out = []
    if not os.path.isdir(SESSION_DIR):
        return out
    for fn in sorted(os.listdir(SESSION_DIR)):
        if not fn.endswith(".json"):
            continue
        p = os.path.join(SESSION_DIR, fn)
        try:
            with open(p, encoding="utf-8") as f:
                s = json.load(f)
        except Exception:
            continue
        out.append((p, s))
    return out


def find_attachable_session(name, text, cfg=None):
    """后到的素材要不要挂回已有需求？返回 (session, score, reasons) 或 None。

    在「同一项目 + 时间窗内」的会话里找证据最强的一条。
    会话有素材缺口时，L3（主文档+附件搭配）也足以挂靠——这正是补原件的场景。
    """
    cfg = cfg or load_cfg()
    if not cfg.get("enabled", True):
        return None
    m_project = re.match(r"claw_([^_]+)_", name or "")
    project = m_project.group(1) if m_project else ""
    now = time.time()
    hours = float(cfg.get("attach_hours", 12))
    cur = {"name": name, "text": text or "", "mtime": now, "project": project}
    best = None
    for path, s in _sessions():
        if s.get("status") not in ATTACHABLE_STATUS:
            continue
        # 用 created_at 判断「是不是最近的需求」，不能用文件 mtime：
        # 状态更新会把 mtime 刷成今天，昨天的需求会被误当成刚建的而收下新素材。
        born = created_ts(s, os.path.getmtime(path))
        if (now - born) / 3600.0 > hours:
            continue
        src = s.get("source_file", "") or ""
        m2 = re.match(r"claw_([^_]+)_", src)
        if project and m2 and m2.group(1) != project:
            continue
        old = {"name": src, "text": (s.get("material") or "")[:4000],
               "mtime": born, "project": m2.group(1) if m2 else project}
        sc, why = evidence(old, cur, cfg)
        # 时间窗外的 L3 不成立（evidence 里已按 mtime 判过），这里补缺口加成
        has_gap = bool(s.get("material_gap"))
        if has_gap and kind_of(name) == "attach" and any("L3" in w for w in why):
            sc += 1
            why.append("L4 该需求存在素材缺口，本份是后补原件")
        if sc >= 3 and (best is None or sc > best[1]):
            best = (s, sc, why)
    return best


def merge_sessions(primary_id, other_ids, rerun=False, dry_run=False, why="人工指定"):
    """手动合并：把 other 的素材全文并进 primary，other 标 merged 并关工作台条目。

    只动素材和状态标注，不删除任何会话文件。rerun=True 且 primary 未开工时重跑分析。
    """
    import demand_agent
    primary = demand_agent._load(primary_id)
    if primary.get("status") in {"done", "rejected", "manual", "merged"}:
        raise ValueError(f"主需求 {primary_id} 已是 {primary['status']} 状态，"
                         f"不自动归拢；如确需纳入请重新提需求")
    merged, parts = [], []
    for rid in other_ids:
        if rid == primary_id:
            continue
        try:
            o = demand_agent._load(rid)
        except Exception as e:
            merged.append({"id": rid, "ok": False, "why": str(e)})
            continue
        if o.get("status") in {"done", "rejected", "manual", "merged"}:
            merged.append({"id": rid, "ok": False,
                           "why": f"已 {o.get('status')}，终态会话不动"})
            continue
        parts.append({"name": o.get("source_file", rid), "text": o.get("material", ""),
                      "mtime": created_ts(o), "project": ""})
        merged.append({"id": rid, "ok": True, "title": o.get("title", ""),
                       "status": o.get("status")})
    batch_id = new_batch_id(primary_id + "|" + "|".join(other_ids))
    body, report = build_merged_material(
        parts, batch_id, [why], context_text=primary.get("material", ""))
    result = {"batch_id": batch_id, "primary": primary_id, "merged": merged,
              "report": report, "dry_run": bool(dry_run),
              "old_gap": primary.get("material_gap", ""),
              "new_status": primary.get("status")}
    if dry_run:
        result["new_gap_preview"] = demand_agent.material_gap(
            primary.get("material", "") + "\n" + body)
        return result
    primary["material"] = (primary.get("material", "") + "\n\n---\n\n" + body).strip()
    primary["material_gap"] = demand_agent.material_gap(primary["material"])
    primary["attachments"] = demand_agent.scan_attachments(primary["material"])
    primary.setdefault("merged_sources", []).append({
        "batch_id": batch_id, "at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "ids": other_ids, "why": why})
    primary["batch_id"] = primary.get("batch_id") or batch_id
    if primary.get("status") not in RERUNNABLE_STATUS:
        primary["pending_material"] = True   # 已开工：新素材已归档但未纳入本次产出
    demand_agent._save(primary)
    for m in merged:
        if not m.get("ok"):
            continue
        o = demand_agent._load(m["id"])
        o["status"] = "merged"
        o["merged_into"] = primary_id
        o["merged_batch"] = batch_id
        demand_agent._save(o)
        try:
            demand_agent._close_workbench(o, "已合并到 " + primary_id)
        except Exception:
            pass
    result["new_gap"] = primary.get("material_gap", "")
    log_batch({"action": "手动合并会话", "batch_id": batch_id,
               "target": primary_id, "files": "、".join(other_ids),
               "reasons": [why], "report": report})
    try:
        import watcher
        watcher.feishu_push(
            f"已把 {len(other_ids)} 条需求的原始素材归拢到 {primary_id}"
            f"（批次 {batch_id}）：配对销账 {report['paired']} 处，"
            f"仍有 {report['unpaired_placeholders']} 个附件占位符无法确认对应关系。\n"
            + (f"当前缺口：{primary.get('material_gap') or '无'}" if primary.get("material_gap")
               else "素材缺口已全部销账。")
            + ("\n主需求未开工，已用完整原文重跑分析。" if rerun and
               primary.get("status") in RERUNNABLE_STATUS else
               "\n主需求已开工/待批阅，新素材已归档但不改动本次产出；如需重做请发批阅意见。"))
    except Exception:
        pass
    if rerun and primary.get("status") in RERUNNABLE_STATUS:
        primary["status"] = "analyzing"
        demand_agent._save(primary)
        demand_agent._run_round(primary)
        result["rerun"] = True
    return result
