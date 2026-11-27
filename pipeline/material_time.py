# -*- coding: utf-8 -*-
"""素材时间信息：卡头一眼看到「录音时间 + 时长（分钟）」或「收到需求的时间」。

2026-11-08 需求方定的显示规则：
- 录音素材 → 显示录音的具体日期 + 时长（单位：分钟）
- 微信转发等其它素材 → 显示收到需求的具体日期和时间
- 所有日期一律 年月日 + 几点几分（YYYY-MM-DD HH:MM），不许截掉年份
"""
from __future__ import annotations

import os
import re
import subprocess
from datetime import datetime, timedelta

AUDIO_EXT = (".m4a", ".mp3", ".aac", ".amr", ".wav", ".mp4", ".mov", ".3gp")
BASE = os.path.dirname(os.path.abspath(__file__))
SEARCH_DIRS = ("inbox/已处理", "inbox", "录音投递")
WEEK_MAP = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}


def is_audio(source_file):
    return str(source_file or "").lower().endswith(AUDIO_EXT)


def find_source_file(source_file):
    """在投递箱 / 已处理 / 录音投递里找原始素材文件；找不到返回 ""。"""
    name = os.path.basename(str(source_file or "").strip())
    if not name:
        return ""
    for d in SEARCH_DIRS:
        p = os.path.join(BASE, d, name)
        if os.path.isfile(p):
            return p
    return ""


def _mtime(path):
    try:
        return datetime.fromtimestamp(os.path.getmtime(path))
    except Exception:
        return None


def _to_minute(v):
    """统一到 YYYY-MM-DD HH:MM（截掉秒，年份必须保留）。"""
    s = str(v or "").strip()
    return s[:16] if len(s) >= 16 else s


def parse_rec_time(source_file, file_path=""):
    """解析录音时间 → "YYYY-MM-DD HH:MM"；解析不到返回 ""。

    文件名认得这几种（都是实际出现过的）：
      2026年11月06日 17点18分.m4a / 2026年11月05日 16点52分(1).m4a
      2026-11-05_1730_飞书录音_2.m4a / 2026-11-05_173033_xxx.m4a
      负责人(13807311003)_20261031095841.mp3 / 微信录音 负责人_20261023195933.aac
      周一 09点05分周例会.m4a（只有星期+时间 → 拿文件 mtime 的日期拼）
      2026-11-05_会议纪要（只有日期 → 日期 + mtime 的时分）
    """
    name = os.path.basename(str(source_file or ""))
    if not name:
        return ""
    # 1) 2026年11月06日 17点18分
    m = re.search(
        r"(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*(\d{1,2})\s*[点时]\s*(\d{1,2})\s*分?",
        name)
    if m:
        y, mo, d, h, mi = map(int, m.groups())
        return f"{y:04d}-{mo:02d}-{d:02d} {h:02d}:{mi:02d}"
    # 2) 20261031095841（微信导出 14 位；前后断言边界，防误粘电话号）
    m = re.search(r"(?<!\d)(20\d{2})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})(?!\d)", name)
    if m:
        y, mo, d, h, mi, _s = map(int, m.groups())
        return f"{y:04d}-{mo:02d}-{d:02d} {h:02d}:{mi:02d}"
    # 3) 2026-11-05_1730 / 2026-11-05 17:30 / 2026-11-05_173033
    m = re.search(r"(20\d{2})-(\d{2})-(\d{2})[_\s-]?(\d{2})[:_.]?(\d{2})", name)
    if m:
        y, mo, d, h, mi = map(int, m.groups())
        return f"{y:04d}-{mo:02d}-{d:02d} {h:02d}:{mi:02d}"
    mt = _mtime(file_path) if file_path else None
    # 4) 周一 09点05分 → 文件 mtime 的日期（按星期回退对齐）+ 文件名时间
    m = re.search(r"周([一二三四五六日天])\s*(\d{1,2})\s*[点时]\s*(\d{1,2})\s*分?", name)
    if m:
        wk = WEEK_MAP.get(m.group(1))
        h, mi = int(m.group(2)), int(m.group(3))
        if mt is not None and wk is not None:
            day = (mt - timedelta(days=(mt.weekday() - wk) % 7)).date()
            return f"{day.year:04d}-{day.month:02d}-{day.day:02d} {h:02d}:{mi:02d}"
        return mt.strftime("%Y-%m-%d %H:%M") if mt else ""
    # 5) 2026-11-05_会议纪要（只有日期）→ 日期 + mtime 的时分；mtime 也没有就只给日期
    m = re.search(r"(20\d{2})-(\d{2})-(\d{2})", name)
    if m:
        y, mo, d = map(int, m.groups())
        if mt is not None:
            return f"{y:04d}-{mo:02d}-{d:02d} {mt.hour:02d}:{mt.minute:02d}"
        return f"{y:04d}-{mo:02d}-{d:02d}"
    # 6) 什么都没解析到 → 文件 mtime 兜底
    return mt.strftime("%Y-%m-%d %H:%M") if mt else ""


def _ffprobe_sec(path):
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=15)
        if out.returncode == 0 and out.stdout.strip():
            return float(out.stdout.strip())
    except Exception:
        pass
    return None


def _ts_sec(ts):
    """'40:12' / '1:02:03' → 秒"""
    sec = 0
    for p in str(ts).split(":"):
        sec = sec * 60 + int(p)
    return sec


def _min_of(sec):
    """秒 → 分钟（1 位小数；整数不带 .0）"""
    m = round(sec / 60.0, 1)
    return int(m) if m == int(m) else m


def audio_duration_min(file_path, span=""):
    """录音时长（分钟）：ffprobe 实测优先，转写时间跨度兜底。"""
    if file_path and os.path.isfile(file_path):
        sec = _ffprobe_sec(file_path)
        if sec and sec > 0:
            return _min_of(sec)
    m = re.search(r"(\d{1,2}(?::\d{2}){1,2})\s*$", str(span or "").strip())
    if m:
        sec = _ts_sec(m.group(1))
        if sec > 0:
            return _min_of(sec)
    return None


def received_time(source_file, fallback=""):
    """收到需求时间：claw 批次文件名里的 BATCH-YYYYMMDD-HHMMSS 最准，否则用会话建档时间。"""
    m = re.search(r"BATCH-(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})",
                  str(source_file or ""))
    if m:
        y, mo, d, h, mi = map(int, m.groups())
        return f"{y:04d}-{mo:02d}-{d:02d} {h:02d}:{mi:02d}"
    return _to_minute(fallback)


def time_meta(source_file, received_at="", span=""):
    """卡头时间信息：录音 → 录音时间 + 时长(分钟)；其它 → 收到需求时间。"""
    src = str(source_file or "")
    if is_audio(src):
        fp = find_source_file(src)
        at = parse_rec_time(src, fp) or received_time(src, received_at)
        return {"type": "audio", "label": "录音", "happened_at": at,
                "duration_min": audio_duration_min(fp, span),
                "source_file": src}
    return {"type": "text", "label": "收到", "happened_at": received_time(src, received_at),
            "duration_min": None, "source_file": src}
