# -*- coding: utf-8 -*-
"""WorkBuddy 内置转写优先队列（方案2，2026-11-12 需求方拍板）。

流程：新音频入队（_内置转写队列/<stem>.json）→ WorkBuddy 定时自动化用内置
转写工具（AudioTranscribe）转写 → 回填 _转写缓存/<stem>.md、json 移 _done/。
watcher 侧：入队后安静等待；排队超时（timeout_minutes）或出现 <stem>.fail
立即走豆包/百炼 API 兜底，不吞件（需求方拍板：WorkBuddy 一定开着才收得到录音，
但转写坏了不能堵住流水线）。

自动化侧约定（automation prompt 同步这份约定，两边必须一致）：
- 只处理 _内置转写队列/*.json（_done/ 子目录下的不动）；
- 动手前先看 _转写缓存/<stem>.md，已存在 → 直接把 json 移 _done/，不重复转写；
- 成功：转写文本写 _转写缓存/<stem>.md（纯文本，不要加标题/元数据），
  json 移 _done/ 并在 json 里补 "engine": "builtin"；
- 失败：写 _内置转写队列/<stem>.fail（内容=失败原因），
  json 移 _done/ 并补 "engine": "failed"——watcher 见 fail 立即 API 兜底。
"""
import json
import os
import shutil
from datetime import datetime, timedelta

BASE = os.path.dirname(os.path.abspath(__file__))
QUEUE_DIR = os.path.join(BASE, "_内置转写队列")
DONE_DIR = os.path.join(QUEUE_DIR, "_done")
CACHE_DIR = os.path.join(BASE, "_转写缓存")


def load_cfg():
    try:
        with open(os.path.join(BASE, "config.json"), encoding="utf-8") as f:
            return json.load(f).get("builtin_asr") or {}
    except Exception:
        return {}


def enabled():
    return bool(load_cfg().get("enabled", False))


def timeout_minutes():
    try:
        return float(load_cfg().get("timeout_minutes", 30))
    except Exception:
        return 30.0


def _stem(path):
    return os.path.splitext(os.path.basename(path))[0]


def _cache_path(path):
    return os.path.join(CACHE_DIR, _stem(path) + ".md")


def enqueue(path):
    """新音频入队，返回条目路径。已入队不重复入。"""
    os.makedirs(QUEUE_DIR, exist_ok=True)
    os.makedirs(DONE_DIR, exist_ok=True)
    entry = os.path.join(QUEUE_DIR, _stem(path) + ".json")
    if not os.path.exists(entry):
        with open(entry, "w", encoding="utf-8") as f:
            json.dump({
                "name": os.path.basename(path),
                "path": os.path.abspath(path),
                "queued_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            }, f, ensure_ascii=False, indent=2)
    return entry


def state(path):
    """done=缓存已有 / failed=自动化报失败 / pending=排队中 / None=新音频该入队"""
    if os.path.exists(_cache_path(path)):
        return "done"
    stem = _stem(path)
    fail = os.path.join(QUEUE_DIR, stem + ".fail")
    if os.path.exists(fail):
        return "failed"
    entry = os.path.join(QUEUE_DIR, stem + ".json")
    if os.path.exists(entry):
        return "pending"
    done_entry = os.path.join(DONE_DIR, stem + ".json")
    if os.path.exists(done_entry):
        # 自动化处理过但既没缓存也没 fail：按失败兜底，绝不吞件
        return "failed"
    return None


def is_timeout(path):
    entry = os.path.join(QUEUE_DIR, _stem(path) + ".json")
    try:
        with open(entry, encoding="utf-8") as f:
            queued = datetime.strptime(json.load(f).get("queued_at", ""),
                                       "%Y-%m-%d %H:%M:%S")
    except Exception:
        return True  # 读不出入队时间就当超时，走兜底不干等
    return datetime.now() - queued > timedelta(minutes=timeout_minutes())


def fail_reason(path):
    try:
        with open(os.path.join(QUEUE_DIR, _stem(path) + ".fail"), encoding="utf-8") as f:
            return f.read().strip()[:120] or "原因未知"
    except OSError:
        return "原因未知"


def mark_settled(path):
    """API 兜底转写完成后收尾：队列 json 移 _done/，清 fail，留档引擎来源。"""
    stem = _stem(path)
    os.makedirs(DONE_DIR, exist_ok=True)
    entry = os.path.join(QUEUE_DIR, stem + ".json")
    if os.path.exists(entry):
        try:
            with open(entry, encoding="utf-8") as f:
                data = json.load(f)
            data["engine"] = "api-fallback"
            data["settled_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            with open(os.path.join(DONE_DIR, stem + ".json"), "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.remove(entry)
        except Exception:
            pass
    for p in (os.path.join(QUEUE_DIR, stem + ".fail"),):
        try:
            if os.path.exists(p):
                os.remove(p)
        except OSError:
            pass


def engine_label(path):
    """转写稿留档头部标注用：这份稿实际是谁转的。"""
    stem = _stem(path)
    done_entry = os.path.join(DONE_DIR, stem + ".json")
    try:
        with open(done_entry, encoding="utf-8") as f:
            engine = json.load(f).get("engine", "")
        if engine == "builtin":
            return "WorkBuddy 内置转写（AudioTranscribe）"
        if engine == "api-fallback":
            return "API 兜底（内置超时/失败）"
    except Exception:
        pass
    try:
        import watcher
        if watcher.load_asr_provider() == "volcengine":
            return "火山 Seed-ASR 2.0"
        return "百炼 " + watcher.ASR_MODEL
    except Exception:
        return "未知引擎"
