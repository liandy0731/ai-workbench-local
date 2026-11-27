# -*- coding: utf-8 -*-
"""转写词表：把「纪要纠错」沉淀成后处理规则，新转写回填后自动纠一遍。

2026-11-24 需求方拍板第 2 步。模型权重不在本机，纠错记录无法回流训练，
改为「词表 + 自动替换 + 留痕」闭环，效果接近且今天就能跑。

数据流：
  _纠错备份/*/meta.json 的 pairs → collect_candidates() 抽候选（护栏分级）
  → 需求方在设置面板逐条确认 → status=active
  → watcher.transcribe_audio() 拿到文本后 apply_and_log() 替换再出纪要
  → 留痕 _转写词表_留痕.jsonl；缓存原稿不动，停用规则即可退回

护栏（不自动生效，需人工判断）：
  - 含金额/数字/日期
  - 整句（超过 12 字，通常是上下文纠错，如「从阿里迁移至华为 → 从移动迁移至阿里」）
  - 含否定词（不/没/无/未/别/勿）
  - 单字规则（误伤率高）
  - 同一个「旧词」对应多个「新词」（同音不同人/一词多解）

所有函数都支持 base= 参数注入目录，便于隔离测试。
"""
import datetime
from identity import R  # 身份文案脱敏层
import json
import os
import re
import tempfile

LEX_FILE = "_转写词表.json"
LOG_FILE = "_转写词表_留痕.jsonl"
DEFAULT_SCAN_ROOT = r"D:\Codex CLI\执行产出"

_NUM_RE = re.compile(r"[0-9０-９零一二三四五六七八九十百千万亿两]|[$¥￥€]|%|％")
_NEG_RE = re.compile(r"[不没无未别勿非莫]")
_MAX_LEN = 12          # 超过按整句处理
_MIN_LEN = 2           # 单字不自动生效


def _now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _base_path(base):
    return base or os.path.dirname(os.path.abspath(__file__))


def _lex_path(base=None):
    return os.path.join(_base_path(base), LEX_FILE)


def _log_path(base=None):
    return os.path.join(_base_path(base), LOG_FILE)


def default_doc():
    return {
        "_说明": ("纠错记录沉淀的转写词表。只有 status=active 的规则会在新转写出纪要前替换。"
                  "缓存原稿不改动，停用规则即可退回。改完心跳下一轮生效（watcher 每次现读）。"),
        "version": 1,
        "enabled": True,
        "scan_root": DEFAULT_SCAN_ROOT,
        "rules": [],
    }


def load(base=None):
    p = _lex_path(base)
    if not os.path.exists(p):
        return default_doc()
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict):
            raise ValueError("词表格式不对")
        d.setdefault("rules", [])
        d.setdefault("enabled", True)
        d.setdefault("scan_root", DEFAULT_SCAN_ROOT)
        return d
    except Exception:
        return default_doc()


def save(d, base=None):
    p = _lex_path(base)
    d["_saved_at"] = _now()
    fd, tmp = tempfile.mkstemp(prefix=".lex-", suffix=".json", dir=os.path.dirname(p))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return p


def classify(old, new):
    """返回 (auto_ok, reason)。auto_ok=False 表示只能人工确认，不自动升 active。"""
    old = (old or "").strip()
    new = (new or "").strip()
    if not old or not new or old == new:
        return False, "空规则或旧新相同"
    if _NUM_RE.search(old) or _NUM_RE.search(new):
        return False, "含金额/数字/日期，可能是上下文纠错"
    if len(old) > _MAX_LEN or len(new) > _MAX_LEN:
        return False, "整句规则，通常是上下文纠错"
    if _NEG_RE.search(old) or _NEG_RE.search(new):
        return False, "含否定词，全局替换有风险"
    if len(old) < _MIN_LEN:
        return False, "单字规则，误伤率高"
    return True, "人名/公司名/术语，可人工确认"


def _rule_id(old, new):
    import hashlib
    return "r" + hashlib.md5((old + "=>" + new).encode("utf-8")).hexdigest()[:10]


def _new_rule(old, new, source, source_time, hits, auto_ok, reason):
    return {
        "id": _rule_id(old, new),
        "from": old, "to": new,
        "status": "candidate",       # candidate / active / disabled
        "auto_ok": bool(auto_ok),
        "reason": reason,
        "source": source,
        "source_time": source_time,
        "hits_in_backup": int(hits),
        "confirmed_at": "",
        "hits_applied": 0,
        "last_applied_at": "",
    }


def collect_candidates(base=None, scan_root=None):
    """扫所有产出目录的 _纠错备份/*/meta.json，合并进词表候选。幂等，不动已有状态。"""
    d = load(base)
    root = scan_root or d.get("scan_root") or DEFAULT_SCAN_ROOT
    found = 0
    meta_files = 0
    if root and os.path.isdir(root):
        import glob
        # 结构：产出根 / 需求目录 / _纠错备份 / 时间戳 / meta.json
        pattern = os.path.join(root, "*", "_纠错备份", "*", "meta.json")
        for mp in sorted(glob.glob(pattern)):
            cur = os.path.dirname(mp)
            meta_files += 1
            try:
                with open(mp, encoding="utf-8") as f:
                    meta = json.load(f)
            except Exception:
                continue
            rid = str(meta.get("id") or "")
            mtime = str(meta.get("time") or "")
            # 用备份的逐字稿数这条规则命中几次（meta.stats 是所有规则合计，不能逐条用）
            sample = ""
            tp = os.path.join(cur, "transcript.md")
            if os.path.exists(tp):
                try:
                    sample = open(tp, encoding="utf-8", errors="replace").read()
                except OSError:
                    sample = ""
            for pair in (meta.get("pairs") or []):
                if not isinstance(pair, dict):
                    continue
                old = str(pair.get("from") or "").strip()
                new = str(pair.get("to") or "").strip()
                if not old or not new or old == new:
                    continue
                found += 1
                hits = sample.count(old) if sample else 1
                auto_ok, reason = classify(old, new)
                rid_rule = _rule_id(old, new)
                hit = next((r for r in d["rules"] if r["id"] == rid_rule), None)
                if not hit:
                    d["rules"].append(_new_rule(old, new, rid, mtime, hits, auto_ok, reason))
                else:
                    hit["hits_in_backup"] = max(int(hit.get("hits_in_backup") or 0), hits)
                    if not hit.get("source"):
                        hit["source"] = rid
                        hit["source_time"] = mtime
                    # 分类结论只补空，不覆盖需求方改过的判定
                    if not hit.get("reason"):
                        hit["auto_ok"] = auto_ok
                        hit["reason"] = reason
    save(d, base)
    return {"ok": True, "meta_files": meta_files, "rules_seen": found,
            "rules_total": len(d["rules"]), "scan_root": root}


def conflicts(d=None, base=None):
    """同一个旧词对应多个启用规则 → 全部拦截，避免一词多解乱替。"""
    d = d or load(base)
    by_old = {}
    for r in d["rules"]:
        if r.get("status") == "active":
            by_old.setdefault(r.get("from"), []).append(r)
    return {k: v for k, v in by_old.items() if len(v) > 1}


def apply(text, base=None, _d=None):
    """只替换 active 规则；长的旧词先替换，避免短词抢先把长词拆掉。返回 (文本, 命中明细)。"""
    if not text:
        return text, []
    d = _d or load(base)
    if not d.get("enabled", True):
        return text, []
    cf = conflicts(d)
    rules = [r for r in d["rules"]
             if r.get("status") == "active"
             and r.get("from") not in cf
             and r.get("from") and r.get("to")]
    # 先用占位符占住所有命中，最后统一还原，避免「长词替换出的新词又被短词二次替换」
    # 例：海关关平台→网关平台，同时有 网关→网关平台；直接顺序替换会变成「网关平台平台」
    marks = {}
    for i, r in enumerate(sorted(rules, key=lambda x: -len(x["from"]))):
        n = text.count(r["from"])
        if not n:
            continue
        mark = "\x00LEXMARK%d\x00" % i
        text = text.replace(r["from"], mark)
        marks[mark] = (r, n)
    hits = []
    for mark, (r, n) in marks.items():
        text = text.replace(mark, r["to"])
        hits.append({"id": r["id"], "from": r["from"], "to": r["to"], "count": n})
    return text, hits


def detect_candidates(text, base=None):
    """转写后检测「候选规则」命中：只报告，不改文本。

    返回 [{"id","from","to","count","auto_ok","reason","evidence"}]。
    active 规则由 apply() 直接替换，不在这里重复报；
    auto_ok=False 的（护栏拦下）也报出来，但确认必须走 confirm_force()。
    evidence 是命中处前后各 20 字的原文片段，给需求方判断是不是同一个词。
    """
    if not text:
        return []
    d = load(base)
    out = []
    for r in d.get("rules", []):
        if r.get("status") != "candidate":
            continue
        old = r.get("from") or ""
        if not old or old not in text:
            continue
        i = text.index(old)
        lo, hi = max(0, i - 20), min(len(text), i + len(old) + 20)
        out.append({
            "id": r.get("id", ""),
            "from": old,
            "to": r.get("to", ""),
            "count": text.count(old),
            "auto_ok": bool(r.get("auto_ok")),
            "reason": r.get("reason", ""),
            "evidence": ("…" if lo else "") + text[lo:hi].replace("\n", " ") + ("…" if hi < len(text) else ""),
        })
    return out


def _read_log(base=None):
    p = _log_path(base)
    if not os.path.exists(p):
        return []
    out = []
    try:
        with open(p, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except Exception:
                    continue
    except OSError:
        pass
    return out


def _write_log(entries, base=None):
    p = _log_path(base)
    with open(p, "a", encoding="utf-8") as f:
        for e in entries:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")


def apply_and_log(text, source, base=None):
    """转写链路调用：替换 + 留痕。同来源短时间重复调用不重复记账（重试幂等）。"""
    d = load(base)
    new, hits = apply(text, base, d)
    if not hits:
        return new, []
    recent = {}
    cutoff = datetime.datetime.now() - datetime.timedelta(minutes=10)
    for e in _read_log(base)[-300:]:
        if e.get("source") != source:
            continue
        try:
            t = datetime.datetime.strptime(e.get("time", ""), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        if t >= cutoff:
            recent[(e.get("id"), e.get("from"), e.get("count"))] = True
    fresh = []
    for h in hits:
        key = (h["id"], h["from"], h["count"])
        if key in recent:
            continue
        fresh.append({"time": _now(), "source": source, **h})
    if fresh:
        _write_log(fresh, base)
        for h in fresh:
            for r in d["rules"]:
                if r["id"] == h["id"]:
                    r["hits_applied"] = int(r.get("hits_applied") or 0) + h["count"]
                    r["last_applied_at"] = h["time"]
        save(d, base)
    return new, hits


def set_status(rule_id, status, base=None, note=""):
    if status not in ("active", "candidate", "disabled"):
        return {"ok": False, "error": "状态只能是 active / candidate / disabled"}
    d = load(base)
    r = next((x for x in d["rules"] if x.get("id") == rule_id), None)
    if not r:
        return {"ok": False, "error": "规则不存在"}
    if status == "active":
        if not r.get("auto_ok"):
            return {"ok": False,
                    "error": "这条被护栏拦下（%s）。确实要用就得你明确确认，"
                             "进口令：confirm_force" % r.get("reason", "")}
        # 同一旧词只留一条 active
        for other in d["rules"]:
            if other.get("from") == r.get("from") and other["id"] != rule_id:
                other["status"] = "candidate"
                other["confirmed_at"] = ""
    r["status"] = status
    r["confirmed_at"] = _now() if status == "active" else ""
    save(d, base)
    return {"ok": True, "id": rule_id, "status": status, "note": note}


def confirm_force(rule_id, base=None):
    """人工确认护栏拦下的规则。必须显式走这个入口，避免误点。"""
    d = load(base)
    r = next((x for x in d["rules"] if x.get("id") == rule_id), None)
    if not r:
        return {"ok": False, "error": "规则不存在"}
    for other in d["rules"]:
        if other.get("from") == r.get("from") and other["id"] != rule_id:
            other["status"] = "candidate"
            other["confirmed_at"] = ""
    r["status"] = "active"
    r["auto_ok"] = True
    r["reason"] = R("[[owner]]人工确认（原判定：%s）") % r.get("reason", "")
    r["confirmed_at"] = _now()
    save(d, base)
    return {"ok": True, "id": rule_id, "status": "active", "forced": True}


def delete_rule(rule_id, base=None):
    d = load(base)
    n = len(d["rules"])
    d["rules"] = [x for x in d["rules"] if x.get("id") != rule_id]
    if len(d["rules"]) == n:
        return {"ok": False, "error": "规则不存在"}
    save(d, base)
    return {"ok": True, "deleted": rule_id}


def add_rule(old, new, base=None, force=False):
    d = load(base)
    old, new = str(old or "").strip(), str(new or "").strip()
    auto_ok, reason = classify(old, new)
    if not auto_ok and not force:
        return {"ok": False, "error": "护栏拦下：%s。确认要用请走强制确认。" % reason}
    r = _new_rule(old, new, "手动添加", _now(), 0, True if force else auto_ok,
                  R("[[owner]]手动添加") if force else reason)
    exist = next((x for x in d["rules"] if x["id"] == r["id"]), None)
    if exist:
        return {"ok": False, "error": "这条规则已存在", "id": r["id"]}
    if force:
        r["status"] = "active"
        r["confirmed_at"] = _now()
        r["reason"] = R("[[owner]]手动强制添加（原判定：%s）") % reason
    d["rules"].append(r)
    save(d, base)
    return {"ok": True, "id": r["id"], "status": r["status"]}


def set_enabled(on, base=None):
    d = load(base)
    d["enabled"] = bool(on)
    save(d, base)
    return {"ok": True, "enabled": d["enabled"]}


def view(base=None, log_limit=60):
    d = load(base)
    cf = conflicts(d)
    rules = sorted(d["rules"],
                   key=lambda r: (r.get("status") != "active",
                                  not r.get("auto_ok"),
                                  -(r.get("hits_in_backup") or 0)))
    for r in rules:
        r["conflict"] = r.get("from") in cf
    logs = _read_log(base)
    return {
        "ok": True, "enabled": d.get("enabled", True),
        "rules": rules, "scan_root": d.get("scan_root", DEFAULT_SCAN_ROOT),
        "active_count": sum(1 for r in rules if r["status"] == "active"),
        "candidate_count": sum(1 for r in rules if r["status"] == "candidate"),
        "log": logs[-log_limit:][::-1], "log_total": len(logs),
        "conflicts": list(cf.keys()),
    }
