# -*- coding: utf-8 -*-
"""录音重发去重（2026-11-07 需求方要求）

背景：需求方要把本月的录音重新发一遍，希望——
  · 已经让他评审过的 → 自动跳过，别再往工作台塞一遍
  · 没评审过的       → 照常加进来，按正常流程走

原来的 processed_hashes.json 是「内容处理过就一律跳过」，不区分有没有评审，
会把没评审过的录音一起吞掉。本模块把音频的重复判定升级为按「评审状态」分流。

判定证据（全部落台账，可追溯，不靠猜）：
  1. 需求会话 status：approved / executing / self_review / 待批阅 / done /
     manual / rejected / merged = 需求方做过决定；analyzing / asking / ready = 还没定
  2. 工作台 pending_review.json（含历史归档备份）的 status / review.action
  3. 会话 history 里的批阅意见、评审补充

护栏：
  · 只对音频生效，文本素材沿用原有指纹去重
  · 证据不足、匹配不确定 → 一律按「新录音」处理（宁可多进，不误吞）
  · 每次判定写 录音重发.jsonl，跳过的理由同步推飞书群
  · 人工可用 录音重发.py mark 纠正，优先级高于自动判定
"""
import os
from identity import R  # 身份文案脱敏层
import re
import difflib
import json
import glob
import time
import hashlib
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
LEDGER = os.path.join(BASE, "录音台账.json")
AUDIT = os.path.join(BASE, "录音重发.jsonl")
CACHE_DIR = os.path.join(BASE, "_转写缓存")
DONE_DIR = os.path.join(BASE, "inbox", "已处理")
OUT_DIR = os.path.join(BASE, "分析版")
SESSION_DIR = os.path.join(BASE, "需求会话")
WORKBENCH = r"D:\WorkBuddy\个人工作台\workbench"
CONFIG = os.path.join(BASE, "config.json")

AUDIO_EXT = (".mp3", ".m4a", ".wav", ".amr", ".3gp", ".aac",
             ".flac", ".ogg", ".opus", ".wma", ".mp4", ".mov", ".webm")

# 需求方做过决定 = 已评审（驳回也算评审过，他看过并否了）
REVIEWED_STATUS = {"approved", "rejected", "executing", "self_review",
                   "待批阅", "done", "manual", "merged"}
# 需求稿出来了但需求方还没拍板
UNREVIEWED_STATUS = {"analyzing", "asking", "ready"}
# 会话 history 里出现这些字样，说明需求方确实动过手
REVIEW_MARKS = ("批阅意见", "评审补充", "工作台评审", "评审通过", "评审驳回", "批阅可以")

DEFAULT_CFG = {
    "enabled": True,
    "fuzzy_threshold": 0.85,
    "skip_when_reviewed": True,
    "reuse_transcript": True,
}


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def load_cfg():
    try:
        with open(CONFIG, encoding="utf-8") as f:
            cfg = json.load(f).get("audio_resend") or {}
    except Exception:
        cfg = {}
    out = dict(DEFAULT_CFG)
    out.update(cfg)
    return out


# ---------- 指纹 ----------

def norm_text(text):
    """归一化：忽略空白、说话人编号（ASR 重跑编号会变）、时间戳"""
    t = text or ""
    t = re.sub(r"说话人\s*\d+\s*[:：]", "说话人：", t)
    t = re.sub(r"[\[\(]?\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d+)?[\]\)]?", "", t)
    return "".join(t.split())


def text_fp(text):
    n = norm_text(text)
    return hashlib.md5(n.encode("utf-8")).hexdigest() if n else ""


def audio_fp(path):
    """音频指纹 = 文件大小 + 头尾各 256KB 的 md5。

    不整文件算，是因为有 85MB 的长录音；头尾+大小足以区分，
    重新导出/换文件名都能认出来，真改了编码才认不出（那时靠转写文本兜底）。
    """
    try:
        size = os.path.getsize(path)
        h = hashlib.md5(str(size).encode())
        with open(path, "rb") as f:
            h.update(f.read(262144))
            if size > 524288:
                f.seek(-262144, 2)
                h.update(f.read(262144))
        return h.hexdigest()
    except OSError:
        return ""


def stem_key(name):
    """文件名归一化：去扩展名、去 claw 加的日期时间戳前缀、去副本后缀"""
    s = os.path.splitext(os.path.basename(name or ""))[0]
    s = re.sub(r"^\d{4}-\d{2}-\d{2}[_\s-]*(\d{6}[_\s-]*)?", "", s)
    s = re.sub(r"^(claw_[^_]+_)", "", s)
    s = re.sub(r"[_\s-]?(副本|copy|复件)\d*$", "", s, flags=re.I)
    # 转发端（微信/飞书/录音 App）常在原名后加 HHMMSS 时间戳另存一份，
    # 如「1201 证券部需求_185001.m4a」——剥掉后缀才能和原件认成同一份
    s = re.sub(r"[_\s-]\d{6}$", "", s)
    s = re.sub(r"[\s_\-]+", "", s)
    return s.lower()


def shingles(text, k=12, step=29, cap=4000):
    n = norm_text(text)
    if len(n) <= k:
        return {n} if n else set()
    return {n[i:i + k] for i in range(0, min(len(n) - k + 1, cap * step), step)}


def similarity(a, b):
    """正文相似度。

    ASR 每次重跑会改分段/垫字，固定位置 shingle 会整段错位——实测同一份
    录音两稿 only 0.02–0.19，远低于 0.85 阈值。改用 difflib 全序列比对：
    quick_ratio 先 O(n) 排掉无关稿，再用 ratio 精算。
    长度差一倍以上（material 片段 vs 转写全文）只比长文开头等长段。
    """
    na, nb = norm_text(a), norm_text(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    la, lb = len(na), len(nb)
    if min(la, lb) * 2 < max(la, lb):
        if la < lb:
            nb = nb[:la]
        else:
            na = na[:lb]
    sm = difflib.SequenceMatcher(None, na, nb, autojunk=False)
    if sm.quick_ratio() < 0.7:
        return 0.0
    return sm.ratio()


# ---------- 台账 ----------

def _empty_ledger():
    return {"version": 1, "updated_at": _now(), "records": {}, "overrides": {}}


def load_ledger():
    try:
        with open(LEDGER, encoding="utf-8") as f:
            d = json.load(f)
        d.setdefault("records", {})
        d.setdefault("overrides", {})
        return d
    except Exception:
        return _empty_ledger()


def save_ledger(d):
    d["updated_at"] = _now()
    tmp = LEDGER + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, LEDGER)


def _read(p):
    try:
        with open(p, encoding="utf-8") as f:
            return f.read()
    except Exception:
        try:
            with open(p, encoding="gbk", errors="ignore") as f:
                return f.read()
        except Exception:
            return ""


def _rec_key(rec):
    return rec.get("text_fp") or ("a:" + (rec.get("audio_fps") or [""])[0])


def _new_rec():
    return {"text_fp": "", "audio_fps": [], "names": [], "stems": [],
            "cache": None, "text_len": 0, "sources": [], "created_at": _now()}


def _add(rec, field, value):
    if value and value not in rec[field]:
        rec[field].append(value)


def _workbench_records():
    """读工作台当前 + 所有历史归档备份的评审记录"""
    rows = []
    for p in sorted(glob.glob(os.path.join(WORKBENCH, "pending_review.json*"))):
        try:
            d = json.load(open(p, encoding="utf-8"))
        except Exception:
            continue
        for x in d.get("items", []):
            rows.append({
                "type": "workbench",
                "id": x.get("id") or "",
                "source_file": x.get("source_file") or x.get("source") or "",
                "status": x.get("status") or "",
                "action": ((x.get("review") or {}).get("action") or ""),
                "at": ((x.get("review") or {}).get("at") or x.get("created_at") or ""),
                "title": x.get("title") or "",
                "file": os.path.basename(p),
            })
    return rows


def _session_rows():
    rows = []
    for p in sorted(glob.glob(os.path.join(SESSION_DIR, "*.json"))):
        try:
            s = json.load(open(p, encoding="utf-8"))
        except Exception:
            continue
        rows.append({
            "type": "session",
            "req_id": s.get("id") or "",
            "source_file": s.get("source_file") or "",
            "status": s.get("status") or "",
            "title": s.get("title") or "",
            "at": s.get("created_at") or "",
            "material": s.get("material") or "",
            "history": s.get("history") or [],
        })
    return rows


def rebuild():
    """从现有落盘资料回溯建台账：转写缓存 + 已归档音频 + 工作台评审 + 需求会话"""
    led = _empty_ledger()
    recs = []
    by_stem = {}

    def get(stem):
        k = stem_key(stem)
        if k not in by_stem:
            r = _new_rec()
            by_stem[k] = r
            recs.append(r)
        return by_stem[k]

    # 1. 转写缓存
    for p in sorted(glob.glob(os.path.join(CACHE_DIR, "*.md"))):
        text = _read(p)
        if not text.strip():
            continue
        stem = os.path.splitext(os.path.basename(p))[0]
        rec = get(stem)
        rec["text_fp"] = text_fp(text)
        rec["text_len"] = len(norm_text(text))
        rec["cache"] = os.path.basename(p)
        _add(rec, "names", stem)
        _add(rec, "stems", stem_key(stem))

    # 2. 分析版里的转写稿（补缓存缺失的）
    for p in sorted(glob.glob(os.path.join(OUT_DIR, "转写稿_*.md"))):
        stem = os.path.splitext(os.path.basename(p))[0].replace("转写稿_", "", 1)
        if stem_key(stem) in by_stem:
            continue
        text = _read(p)
        if not text.strip():
            continue
        rec = get(stem)
        rec["text_fp"] = text_fp(text)
        rec["text_len"] = len(norm_text(text))
        _add(rec, "names", stem)
        _add(rec, "stems", stem_key(stem))

    # 3. 已归档音频原件
    for p in sorted(glob.glob(os.path.join(DONE_DIR, "*"))):
        if not p.lower().endswith(AUDIO_EXT):
            continue
        name = os.path.basename(p)
        rec = get(os.path.splitext(name)[0])
        _add(rec, "audio_fps", audio_fp(p))
        _add(rec, "names", name)
        _add(rec, "stems", stem_key(name))

    # 4. 同一份录音的多个马甲合成一条：音频指纹优先（改名也能认），再看转写指纹
    merged = {}
    audio_index = {}
    for r in recs:
        afps = [x for x in r.get("audio_fps", []) if x]
        key = next((audio_index[a] for a in afps if a in audio_index), None)
        if key is None and r.get("text_fp") and r["text_fp"] in merged:
            key = r["text_fp"]
        if key is None:
            key = _rec_key(r)
        if key in merged:
            m = merged[key]
            for f in ("audio_fps", "names", "stems", "sources"):
                for v in r.get(f, []):
                    if v not in m[f]:
                        m[f].append(v)
            m["text_len"] = max(m.get("text_len", 0), r.get("text_len", 0))
            m["cache"] = m.get("cache") or r.get("cache")
            if not m.get("text_fp"):
                m["text_fp"] = r.get("text_fp") or ""
        else:
            merged[key] = r
        for a in afps:
            audio_index[a] = key
    led["records"] = merged
    all_recs = list(merged.values())

    def find_by_stem(src):
        k = stem_key(src)
        hits = [r for r in all_recs if k in r.get("stems", [])]
        return hits[0] if len(hits) == 1 else None

    # 5. 关联工作台评审记录（当前 + 历史归档备份）
    for w in _workbench_records():
        src = w["source_file"]
        if not src or not src.lower().endswith(AUDIO_EXT):
            continue
        rec = find_by_stem(src)
        if rec is None:
            continue
        row = {x: w[x] for x in ("type", "id", "status", "action", "at", "title", "file", "source_file")}
        if row not in rec["sources"]:
            rec["sources"].append(row)

    # 6. 关联需求会话：先按来源文件名，再按素材正文前段兜底
    for s in _session_rows():
        hit = find_by_stem(s["source_file"])
        if hit is None and s["material"]:
            head = s["material"][:600]
            for rec in all_recs:
                if not rec.get("cache"):
                    continue
                cached = _read(os.path.join(CACHE_DIR, rec["cache"]))
                if cached and similarity(head, cached) >= 0.55:
                    hit = rec
                    break
        if hit is None:
            continue
        src = {"type": "session", "req_id": s["req_id"], "status": s["status"],
               "at": s["at"], "title": s["title"]}
        if src not in hit["sources"]:
            hit["sources"].append(src)

    save_ledger(led)
    return led


# ---------- 评审状态判定 ----------

def session_live_status(req_id):
    try:
        s = json.load(open(os.path.join(SESSION_DIR, req_id + ".json"), encoding="utf-8"))
        return s.get("status") or ""
    except Exception:
        return ""


def judge(rec):
    """实时判定：返回 (state, verdict, active_req_id)

    state: reviewed（需求方评审过，跳过） / unreviewed（没评审，加进来） / unknown（无证据）
    会话状态每次现读，避免台账里的旧状态骗人。
    """
    key = _rec_key(rec)
    led = load_ledger()
    override = (led.get("overrides") or {}).get(key)
    if override in ("reviewed", "unreviewed"):
        return override, R(f"[[owner]]手动标记为{'已评审' if override == 'reviewed' else '未评审'}"), ""

    active = ""
    for src in rec.get("sources", []):
        if src.get("type") == "session":
            rid = src.get("req_id") or ""
            st = session_live_status(rid) or src.get("status") or ""
            if st in UNREVIEWED_STATUS:
                active = rid
            if st in REVIEWED_STATUS:
                return "reviewed", f"需求 {rid} 已评审（状态：{st}）", ""
    # 会话 history 里的批阅痕迹
    for src in rec.get("sources", []):
        if src.get("type") != "session":
            continue
        try:
            s = json.load(open(os.path.join(SESSION_DIR, src["req_id"] + ".json"), encoding="utf-8"))
            if any(m in str(h) for h in s.get("history", []) for m in REVIEW_MARKS):
                return "reviewed", R(f"需求 {src['req_id']} 有[[owner]]的批阅/评审记录"), ""
        except Exception:
            pass

    wb = [x for x in rec.get("sources", []) if x.get("type") == "workbench"]
    # 先扫一遍找「确实点过」的证据，别被同一条录音的另一条 pending 记录带偏
    for src in wb:
        st = src.get("status") or ""
        act = src.get("action") or ""
        at = (src.get("at") or "")[:16]
        if st in ("approved", "rejected") or act in ("approved", "rejected"):
            zh = "通过" if "approved" in (st + act) else "驳回"
            return "reviewed", f"你 {at} 在待审队列点过「{zh}」", ""
    for src in wb:
        st = src.get("status") or ""
        if st in ("pending", "archived"):
            return "unreviewed", f"进过待审队列（{st}），但你没点过评审结论", active

    if active:
        return "unreviewed", f"已建需求 {active}，需求稿还没评审", active
    if rec.get("sources"):
        return "unreviewed", "有处理记录但没有评审结论", ""
    return "unknown", "查不到任何历史记录", ""


def _match(path, text, led, cfg, allow_stem_only=False):
    """返回 (rec, match_by, score)；证据优先级：音频指纹 > 转写全文指纹 > 文件名 > 模糊文本"""
    afp = audio_fp(path) if path and os.path.isfile(path) else ""
    tfp = text_fp(text) if text else ""
    k = stem_key(os.path.basename(path or "") or "")
    recs = list((led.get("records") or {}).values())
    if not recs:
        return None, "none", 0.0

    if afp:
        for r in recs:
            if afp in r.get("audio_fps", []):
                return r, "音频原件指纹", 1.0
    if tfp:
        for r in recs:
            if r.get("text_fp") == tfp:
                return r, "转写全文指纹", 1.0
    if k:
        cands = [r for r in recs if k in r.get("stems", [])]
        if len(cands) == 1:
            r = cands[0]
            # 只找转写稿复用时，文件名唯一命中就够（音频指纹已在上面先试过）
            if allow_stem_only and r.get("cache"):
                return r, "文件名一致（沿用历史转写稿）", 0.9
            # 光靠同名有点虚：若两边都有正文，长度差超过 25% 就不认
            if r.get("text_len") and tfp:
                cur_len = len(norm_text(text))
                if abs(cur_len - r["text_len"]) / float(max(cur_len, r["text_len"], 1)) <= 0.25:
                    return r, "文件名一致 + 转写长度吻合", 0.95
            elif not r.get("text_len"):
                return r, "文件名一致（该录音没有历史转写稿）", 0.8
    if tfp:
        best, score = None, 0.0
        th = float(cfg.get("fuzzy_threshold", 0.85))
        for r in recs:
            if not r.get("cache"):
                continue
            cached = _read(os.path.join(CACHE_DIR, r["cache"]))
            if not cached:
                continue
            sc = similarity(text, cached)
            if sc > score:
                best, score = r, sc
        if best is not None and score >= th:
            return best, f"转写正文相似度 {score:.0%}", score
    return None, "none", 0.0


def check(path, text, cfg=None):
    """重发录音判定入口，返回可执行的动作。

    action: skip（已评审，跳过）/ attach（未评审但已有活需求，挂回）/ new（按新录音正常入库）
    """
    cfg = cfg or load_cfg()
    name = os.path.basename(path or "") or ""
    if not cfg.get("enabled", True):
        return {"action": "new", "state": "unknown", "verdict": "去重开关已关闭",
                "match_by": "未启用", "req_id": "", "reason": "按新录音正常处理", "record": None}
    led = load_ledger()
    rec, by, score = _match(path, text, led, cfg)
    if rec is None:
        state, verdict, active = "unknown", "查不到历史录音记录", ""
    else:
        state, verdict, active = judge(rec)

    if state == "reviewed" and cfg.get("skip_when_reviewed", True):
        action = "skip"
        reason = f"这份录音你已经评审过（{verdict}），重发的不新建需求、不再推待审"
    elif state == "unreviewed" and active:
        action = "attach"
        reason = f"这份录音还没评审，已有需求 {active} 在跑，把转写全文挂回去，不重复建第二条"
    else:
        action = "new"
        reason = ("这份录音没查到评审结论" if rec else "这是一份新录音") + "，按正常流程加进来重新分析"

    out = {"action": action, "state": state, "verdict": verdict,
           "match_by": by, "score": score, "req_id": active, "reason": reason,
           "record": rec, "name": name}
    _audit(out)
    return out


def _audit(out):
    row = {"at": _now(), "name": out.get("name", ""), "action": out.get("action"),
           "state": out.get("state"), "match_by": out.get("match_by"),
           "score": round(float(out.get("score") or 0), 3),
           "req_id": out.get("req_id", ""), "verdict": out.get("verdict", "")}
    try:
        with open(AUDIT, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


def cached_transcript(path, cfg=None):
    """重发同一个音频但改了文件名时，直接复用历史转写稿，不重复调 ASR 计费"""
    cfg = cfg or load_cfg()
    if not cfg.get("reuse_transcript", True):
        return None
    led = load_ledger()
    rec, by, _ = _match(path, "", led, cfg, allow_stem_only=True)
    if rec and rec.get("cache"):
        text = _read(os.path.join(CACHE_DIR, rec["cache"]))
        if text.strip():
            return text, by
    return None


def _find_audio(name):
    """按来源文件名找音频原件，给台账回填音频指纹（改名副本只能靠它认）"""
    base = os.path.basename(name or "")
    if not base.lower().endswith(AUDIO_EXT):
        return ""
    for d in (DONE_DIR, os.path.join(BASE, "inbox"),
              os.path.join(BASE, "inbox", "_待人工")):
        p = os.path.join(d, base)
        if os.path.isfile(p):
            return p
    return ""


def link_session(name, text, req_id):
    """新会话建立后回写关联：下次同一份录音重发，就能实时查到它的评审状态。

    只登记录音（音频原件 / 录音转写稿），普通聊天记录不进录音台账。
    """
    if not (str(name or "").lower().endswith(AUDIO_EXT) or "录音转写" in str(name or "")):
        return
    if not (text or "").strip():
        return
    try:
        led = load_ledger()
        rec, _, _ = _match("", text, led, {"fuzzy_threshold": 0.85})
        if rec is None:
            k = stem_key(name)
            for r in led["records"].values():
                if k in r.get("stems", []):
                    rec = r
                    break
        if rec is None:
            rec = _new_rec()
            rec["text_fp"] = text_fp(text)
            rec["text_len"] = len(norm_text(text))
            _add(rec, "names", name)
            _add(rec, "stems", stem_key(name))
            led["records"][_rec_key(rec)] = rec
        else:
            _add(rec, "names", name)
            _add(rec, "stems", stem_key(name))
            if not rec.get("text_fp") and text:
                rec["text_fp"] = text_fp(text)
                rec["text_len"] = len(norm_text(text))
        # 2026-12-02 修：以前只写文本指纹，音频指纹库一直是空的，
        # 同一录音换个文件名/加时间戳重发时三道匹配全落空 → 重复建单+重复计费
        ap = _find_audio(name)
        if ap:
            afp = audio_fp(ap)
            if afp:
                _add(rec, "audio_fps", afp)
        src = {"type": "session", "req_id": req_id, "status": "analyzing",
               "at": _now(), "title": ""}
        if src not in rec["sources"]:
            rec["sources"].append(src)
        save_ledger(led)
    except Exception:
        pass  # 台账只是辅助，绝不能拖垮主流程


def list_records():
    """给命令行 scan 用：列出每条已知录音及重发后的动作"""
    led = load_ledger()
    rows = []
    for key, rec in (led.get("records") or {}).items():
        state, verdict, active = judge(rec)
        action = ("skip" if state == "reviewed"
                  else "attach" if (state == "unreviewed" and active) else "new")
        rows.append({"key": key, "name": (rec.get("names") or [""])[0],
                     "names": rec.get("names", []), "text_len": rec.get("text_len", 0),
                     "state": state, "verdict": verdict, "action": action,
                     "req_id": active, "sources": rec.get("sources", [])})
    return sorted(rows, key=lambda x: x["name"])


def mark(name, state):
    """人工纠正：reviewed / unreviewed / auto（清除）"""
    led = load_ledger()
    k = stem_key(name)
    hit = []
    for key, rec in (led.get("records") or {}).items():
        if k in rec.get("stems", []) or any(k == stem_key(n) for n in rec.get("names", [])):
            hit.append((key, rec))
    if not hit:
        return 0
    for key, _ in hit:
        if state == "auto":
            led["overrides"].pop(key, None)
        else:
            led["overrides"][key] = state
    save_ledger(led)
    return len(hit)
