#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""智能工作台本地服务 v2：可编辑看板 + JSON 数据读写 API。

用法: python serve.py            （自动选端口 + 自动开浏览器）
      python serve.py --no-browser（不起浏览器）

v2 改进：
- 端口探测从「能否连上」升级为「连上的是不是本工作台」（避免被其他程序占用的端口误判）
- 端口被占用时自动顺延 8766/8767...，并把实际端口写入 _server_port.txt
- 绑定 127.0.0.1，避免防火墙弹窗
- 服务真正监听成功后才打开浏览器（消除 2 秒竞态）
- 响应头加 no-store，避免浏览器缓存旧页面
"""
import datetime
import difflib
from identity import R  # 身份文案脱敏层（真名从本地 config.json 读）
import html
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data.json")
PENDING = os.path.join(BASE, "pending_review.json")
PORT_FILE = os.path.join(BASE, "_server_port.txt")

# pythonw / 无控制台环境下 sys.stdout 为 None，print 会直接抛错导致服务启动失败。
# 此时把输出重定向到日志文件，既保命又便于排查。
if sys.stdout is None or sys.stderr is None:
    try:
        _log = open(os.path.join(BASE, "_service.log"), "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = _log
        if sys.stderr is None:
            sys.stderr = _log
    except Exception:
        pass

START_PORT = 8765
PORT_TRY = 10
APP_TAG = "workbench-v2"
HOST = "127.0.0.1"
BIND_HOST = HOST


def lan_ip():
    """取本机局域网 IP，供手机访问待审页"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


def load_data():
    if not os.path.exists(DATA):
        return {"projects": [], "tasks": []}
    try:
        with open(DATA, encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict):
            raise ValueError("bad root")
        d.setdefault("projects", [])
        d.setdefault("tasks", [])
        return d
    except Exception:
        # 数据损坏时不覆盖，先备份
        try:
            os.replace(DATA, DATA + ".corrupt.bak")
        except Exception:
            pass
        return {"projects": [], "tasks": []}


def save_data(obj):
    if not isinstance(obj, dict):
        raise ValueError("payload must be object")
    obj.setdefault("projects", [])
    obj.setdefault("tasks", [])
    tmp = DATA + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, DATA)


def now_str():
    return time.strftime("%Y-%m-%d %H:%M")


def load_pending():
    if not os.path.exists(PENDING):
        return {"items": []}
    try:
        with open(PENDING, encoding="utf-8") as f:
            d = json.load(f)
        d.setdefault("items", [])
        # 2026-11-07 需求方要四页卡：产出批阅回到工作台第④页「待阅队列」。
        # 旧的三层屏蔽（数据层/同步层/展示层）全部解除；飞书群全文推送与备用批阅保留。
        return d
    except Exception:
        return {"items": []}


def save_pending(obj):
    tmp = PENDING + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, PENDING)


def register_from_draft(draft, note=""):
    """把审核通过的草稿登记到看板（复用 add_task.py，保持数据写入逻辑唯一）"""
    note_line = f"来源：需求待审队列｜交付物：{draft.get('deliverable') or '未明确'}"
    if note:
        note_line += f"｜审核补充：{note}"
    cmd = [
        sys.executable, os.path.join(BASE, "add_task.py"),
        draft.get("title") or "未命名需求",
        "--project", draft.get("project") or "无项目",
        "--iu", draft.get("iu") or "重要不紧急",
        "--status", "待处理",
        "--progress", "需求待审已通过，等待处理",
        "--note", note_line,
    ]
    if draft.get("due"):
        cmd += ["--due", str(draft["due"])]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=60)
    return r.returncode == 0, (r.stdout or r.stderr or "").strip()



# ===================== 审核通过后的三件套 =====================
# 1) 本地落盘分析版  2) 写 Obsidian 台账与镜像  3) 入 WeKnora 知识库
PIPE_CFG = os.path.join(BASE, "pipeline_config.json")


def load_pipe_cfg():
    try:
        with open(PIPE_CFG, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"enabled": False}


def _guess_folder(cfg, name):
    for kw, folder in cfg.get("project_rules", []):
        if kw in (name or ""):
            return folder
    return "未分类"


def _project_tag(folder):
    """项目A-公司项目申报 -> 公司项目申报；未分类 -> 其他"""
    if folder in ("未分类", "", None):
        return "其他"
    return folder.split("-", 1)[1] if "-" in folder else folder


def _wk_headers(cfg):
    return {"X-API-Key": cfg["weknora_apikey"]}


def _wk_tags(cfg, kb):
    try:
        import requests
        r = requests.get(
            f"{cfg['weknora_url']}/api/v1/knowledge-bases/{kb}/tags?page=1&page_size=100",
            headers=_wk_headers(cfg), timeout=20,
        )
        data = (r.json() or {}).get("data") or {}
        rows = data.get("data") if isinstance(data, dict) else data
        return {t.get("name"): t.get("id") for t in (rows or []) if t.get("name")}
    except Exception:
        return {}


def _wk_upload(cfg, kb, file_path, remote_name, tag_name=None, metadata=None):
    import requests
    form = {"fileName": remote_name}
    if metadata:
        form["metadata"] = json.dumps(metadata, ensure_ascii=False)
    if tag_name:
        tid = _wk_tags(cfg, kb).get(tag_name)
        if tid:
            form["tag_ids"] = tid
    with open(file_path, "rb") as fh:
        r = requests.post(
            f"{cfg['weknora_url']}/api/v1/knowledge-bases/{kb}/knowledge/file",
            headers=_wk_headers(cfg),
            files={"file": (os.path.basename(file_path), fh)},
            data=form, timeout=180,
        )
    if r.status_code == 409:
        return "已存在，跳过"
    body = r.json()
    if not body.get("success"):
        raise RuntimeError(str(body.get("error"))[:120])
    return "入库 " + str(body.get("data", {}).get("id", ""))[:8]


def _render_analysis(item, cfg):
    d = item.get("draft") or {}
    src = item.get("source_file") or "需求"
    stem = os.path.splitext(src)[0]
    out_dir = os.path.join(cfg["pipeline_dir"], "分析版")
    os.makedirs(out_dir, exist_ok=True)
    qs = [q for q in (d.get("questions") or []) if q]
    lines = [
        f"# 需求分析 · {stem}",
        "",
        f"**分析时间**：{item.get('created_at') or ''}　**审核通过**：{now_str()}　**来源**：{src}",
        "",
        R("## [[leader]]要[[owner]]干啥"),
        d.get("requirement") or "（未识别出明确需求）",
        "",
        "## 上下文关联",
        d.get("background") or "（无）",
        "",
        "## 预期交付物",
        d.get("deliverable") or "（未明确）",
        "",
        R("## 需要跟[[leader]]确认的问题"),
    ]
    lines += [f"- {q}" for q in qs] if qs else ["- （无，需求明确）"]
    lines += [
        "",
        "## 工作台登记",
        f"- 标题：{d.get('title', '—')}",
        f"- 项目：{d.get('project', '—')}　重要紧急度：{d.get('iu', '—')}　截止：{d.get('due') or '—'}",
        "- 状态：待处理",
    ]
    note = (item.get("review") or {}).get("note") or ""
    if note:
        lines += ["", R("## 审核补充（[[owner]]确认）"), note]
    path = os.path.join(out_dir, f"{time.strftime('%Y-%m-%d_%H%M')}_{stem}.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return path


def _mirror_ob(cfg, item, report_path):
    ob = cfg.get("ob_root")
    if not ob:
        raise RuntimeError("未配置 ob_root")
    raw_dir = os.path.join(ob, "原始素材")
    rep_dir = os.path.join(ob, "分析报告")
    ledger = os.path.join(ob, "台账.md")
    os.makedirs(raw_dir, exist_ok=True)
    os.makedirs(rep_dir, exist_ok=True)
    src_name = item.get("source_file") or "需求"
    base = f"{time.strftime('%Y-%m-%d_%H%M')}_{os.path.splitext(src_name)[0]}"

    src_path = os.path.join(cfg["pipeline_dir"], "inbox", "已处理", src_name)
    if os.path.exists(src_path):
        with open(src_path, encoding="utf-8", errors="replace") as f:
            body = f.read()
        with open(os.path.join(raw_dir, base + ".md"), "w", encoding="utf-8") as f:
            f.write(R(f"---\ndate: {now_str()}\nsource: {src_name}\ntype: [[leader]]需求-原始素材\n---\n\n{body}"))

    shutil.copy2(report_path, os.path.join(rep_dir, base + ".md"))

    d = item.get("draft") or {}
    if not os.path.exists(ledger):
        with open(ledger, "w", encoding="utf-8") as f:
            f.write(R("# [[leader]]需求台账\n\n> 流水线自动追加，勿手改结构；详情见「分析报告」「原始素材」\n\n"))
    with open(ledger, "a", encoding="utf-8") as f:
        f.write(
            f"- {now_str()}｜[[{base}]]｜{d.get('title', '')}｜{d.get('project', '')}"
            f"｜{d.get('deliverable', '')}｜截止 {d.get('due') or '—'}｜已通过待处理\n"
        )
    return base


def _ingest(cfg, item, report_path):
    src_name = item.get("source_file") or ""
    folder = _guess_folder(cfg, src_name)
    tag = _project_tag(folder)
    notes = []
    src_path = os.path.join(cfg["pipeline_dir"], "inbox", "已处理", src_name)
    meta_base = {"project": folder, "origin": item.get("origin", "inbox")}
    if os.path.exists(src_path):
        notes.append("原始库：" + _wk_upload(
            cfg, cfg["kb_raw"], src_path, f"{folder}/{src_name}", tag,
            dict(meta_base, stage="原始")))
    else:
        notes.append("原始库：源文件未找到，跳过")
    notes.append("分析库：" + _wk_upload(
        cfg, cfg["kb_analysis"], report_path, f"{folder}/{os.path.basename(report_path)}", tag,
        dict(meta_base, stage="分析")))
    return notes


def finalize_rejected(item):
    """驳回之后的两件事（2026-11-05 需求方要求补的闭环）：
    1. 反例写回流水线 context.md——watcher 分析时带最近上下文，下次同类内容不再误登记
    2. OB 台账留痕——驳回原因可查，原始素材/录音转写本就在 OB，不删不丢
    任一步失败不影响驳回本身。"""
    notes = []
    d = item.get("draft") or {}
    reason = (item.get("review") or {}).get("reason") or "未填原因"
    src = item.get("source_file") or "需求"
    cfg = load_pipe_cfg()
    try:
        ctx = os.path.join(cfg["pipeline_dir"], "context.md")
        with open(ctx, "a", encoding="utf-8") as f:
            f.write(f"- {now_str()}｜驳回反例｜{d.get('title', '')}｜原因：{reason}（来源：{src}）\n")
        notes.append("反例已写回流水线上下文")
    except Exception as e:
        notes.append("反例写回失败：" + str(e)[:80])
    try:
        ob = cfg.get("ob_root")
        if ob:
            ledger = os.path.join(ob, "台账.md")
            if not os.path.exists(ledger):
                with open(ledger, "w", encoding="utf-8") as f:
                    f.write(R("# [[leader]]需求台账\n\n> 流水线自动追加，勿手改结构；详情见「分析报告」「原始素材」\n\n"))
            with open(ledger, "a", encoding="utf-8") as f:
                f.write(f"- {now_str()}｜{d.get('title', '')}｜已驳回｜原因：{reason}｜来源：{src}\n")
            notes.append("OB 台账已留痕")
    except Exception as e:
        notes.append("OB 台账留痕失败：" + str(e)[:80])
    return notes


def finalize_approved(item):
    """通过之后：落盘分析版 → 写 OB 台账 → 入知识库。任一步失败不影响已登记。"""
    cfg = load_pipe_cfg()
    if not cfg.get("enabled"):
        return ["未启用（pipeline_config.json 关闭或缺失）"]
    notes = []
    try:
        report = _render_analysis(item, cfg)
        notes.append("分析版：" + os.path.basename(report))
    except Exception as e:
        notes.append("分析版写入失败：" + str(e)[:80])
        return notes
    try:
        notes.append("OB：" + _mirror_ob(cfg, item, report) + " 已入台账")
    except Exception as e:
        notes.append("OB 失败：" + str(e)[:80])
    try:
        notes += _ingest(cfg, item, report)
    except Exception as e:
        notes.append("入库失败：" + str(e)[:80])
    return notes


PIPELINE_DIR = R(r"D:\WorkBuddy\[[owner]]专享\[[leader]]需求")

# OB 录音转写权威存档（与流水线 watcher.py 的 OB_TRANSCRIPT 同一路径）。
# 2026-12-06 需求方选 A：工作台「纪要纠错」改转写时，同步回写这里，两边不再各走各的。
OB_TRANSCRIPT_DIR = R(r"D:\BaiduSyncdisk\ObsidianVaults\MyVault\项目\企业AI落地\[[leader]]需求\录音转写")

# ---------- 后台设置：流水线模型/密钥在线配置（2026-11-13 需求方：随时换 key 和模型） ----------
# 读的是流水线的 config.json（model_router 每轮心跳重读，改完即生效，不用重启）。
# 密钥只回显「是否已配置 + 尾 4 位」，完整值永不返回前端；保存时留空 = 不改。
PIPE_CFG = os.path.join(PIPELINE_DIR, "config.json")
PIPE_KEY_FIELDS = ("api_key", "deepseek_api_key", "kimi_api_key",
                   "volcengine_asr_key", "volcengine_asr_access_key",
                   "bailian_api_key", "custom_api_key", "feishu_app_secret")
PIPE_URL_FIELDS = ("api_url", "kimi_api_url", "custom_api_url")
PIPE_ROLES = ("analyst", "reviewer", "writer", "verifier")
PIPE_PLATFORMS = {"deepseek": "DeepSeek 官方", "moonshot": "Moonshot 开放平台",
                  "bailian": "阿里云百炼", "zhipu": "智谱官方",
                  "custom": "自定义/OpenAI兼容（ccSwitch）"}
PIPE_ASR = {"volcengine": "火山豆包 Seed-ASR 2.0", "bailian": "阿里云百炼"}


def read_pipeline_config():
    with open(PIPE_CFG, encoding="utf-8") as f:
        return json.load(f)


def save_pipeline_config(cfg):
    """原子写 + 写前备份，写坏概率为零；未知字段原样保留。"""
    bak = PIPE_CFG + ".bak-后台设置"
    try:
        if os.path.exists(PIPE_CFG):
            shutil.copyfile(PIPE_CFG, bak)
    except Exception:
        pass
    tmp = PIPE_CFG + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, PIPE_CFG)


def pipeline_inboxes_view(cfg):
    """素材入口（2026-12-05 需求方：同机解耦，另挂一个微信转发记录入口）。

    口径与 watcher.extra_inboxes() 一致：config 里没配过就回显默认 Claw；
    配过就严格按配置回显（停用的也显示出来，否则页面上关掉就再也看不见了）。
    exists 只做提示，不阻止保存——常见做法是先填路径、再让工作台去建目录。
    """
    raw = cfg.get("extra_inboxes")
    if raw is None:
        raw = [{"path": r"D:\WorkBuddy\Claw\inbox", "label": "claw",
                "enabled": True}]
    out = []
    for it in (raw if isinstance(raw, list) else []):
        if isinstance(it, str):
            it = {"path": it}
        if not isinstance(it, dict):
            continue
        p = str(it.get("path") or "").strip()
        if not p:
            continue
        out.append({"path": p,
                    "label": str(it.get("label") or "外部入口") or "外部入口",
                    "enabled": bool(it.get("enabled", True)),
                    "exists": os.path.isdir(p)})
    return out


def pipeline_config_view(cfg):
    """给前端的安全视图：key 打码，端点与角色明文。"""
    keys = {}
    for k in PIPE_KEY_FIELDS:
        v = str(cfg.get(k) or "").strip()
        keys[k] = {"set": bool(v), "tail": v[-4:] if v else ""}
    return {
        "model_roles": {r: {"platform": (cfg.get("model_roles", {}).get(r, {}) or {}).get("platform", ""),
                            "model": (cfg.get("model_roles", {}).get(r, {}) or {}).get("model", "")}
                        for r in PIPE_ROLES},
        "asr_provider": cfg.get("asr_provider", ""),
        "asr_model": cfg.get("asr_model", ""),
        "urls": {u: cfg.get(u, "") for u in PIPE_URL_FIELDS},
        "keys": keys,
        "platforms": PIPE_PLATFORMS,
        "asr_options": PIPE_ASR,
        "inboxes": pipeline_inboxes_view(cfg),
    }


# ---------- 执行中页卡（2026-11-09 需求方：看不到后台有多少任务在跑，是 Codex 还是 DSH） ----------
# 三路数据合起来才准：
#   ① 需求会话档案 —— 哪一单状态还在「执行中 / 自检中」，以及当初派给了哪个执行器；
#   ② 工作台批阅台账 —— 点过「批阅意见重做」的卡（它已从待阅队列消失，别让人以为丢了）；
#   ③ 运行台账/<REQ>.json —— 独立 worker 每 5 秒报一次平安，用来区分「真在跑」和「卡死了」。
# 会话状态本身看不出程序死活（服务重启杀掉 worker 时状态会永远卡在 executing），
# 所以③是判断「可能卡住了」的关键，页面要直接说人话告警。
RUNNING_STATUS = {
    "analyzing":   "正在理解需求",
    "executing":   "正在写产出",
    "self_review": "正在自检",
}
ENGINE_NAME = {
    "codex":     "Codex",
    "dsh":       "DSH",
    "workbuddy": "内置 AI（WorkBuddy）",
}
RUN_STALE_SEC = 90       # 心跳超过 90 秒没更新 → 疑似卡住
RUN_START_GRACE = 300    # 刚派发 5 分钟内没牌子属正常（worker 还没来得及立牌）


def _parse_dt(v):
    t = str(v or "").strip().replace("/", "-")
    if not t:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
                "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(t, fmt)
        except ValueError:
            continue
    return None


def _elapsed_text(sec):
    sec = max(0, int(sec or 0))
    if sec < 60:
        return f"{sec} 秒"
    if sec < 3600:
        return f"{sec // 60} 分钟"
    return f"{sec // 3600} 小时 {(sec % 3600) // 60} 分"


def read_running():
    """给「执行中」页卡用：现在有哪些任务在后台跑、谁在跑、跑了多久、有没有卡住。"""
    now = datetime.datetime.now()
    sess_dir = os.path.join(PIPELINE_DIR, "需求会话")
    run_dir = os.path.join(PIPELINE_DIR, "运行台账")
    items = {}

    def slot(rid):
        return items.setdefault(rid, {
            "id": rid, "title": "", "engine_key": "", "engine": "未指定",
            "stage": "", "status": "", "started_at": "", "started_ts": 0,
            "round": 0, "redo_note": "", "output_dir": "",
            "heartbeat_at": "", "alive": False, "has_marker": False,
            "pid": None, "mode": "", "source": [],
        })

    # ① 会话档案：还在执行中的单子
    last_finished = ""
    if os.path.isdir(sess_dir):
        for fn in sorted(os.listdir(sess_dir)):
            if not fn.endswith(".json"):
                continue
            try:
                with open(os.path.join(sess_dir, fn), encoding="utf-8") as f:
                    s = json.load(f)
            except Exception:
                continue
            st = s.get("status")
            u = str(s.get("updated_at") or "")
            if st not in RUNNING_STATUS:
                if u > last_finished:
                    last_finished = u
                continue
            rid = str(s.get("id") or fn[:-5])
            it = slot(rid)
            it["title"] = s.get("title") or rid
            it["stage"] = RUNNING_STATUS[st]
            it["status"] = st
            it["round"] = int(s.get("self_review_round") or 0)
            it["output_dir"] = s.get("output_dir") or ""
            it["redo_note"] = str(s.get("redo_opinion") or "")[:120]
            # CLI 挂了回退到内置模型时，台账上要显示真正在干活的那个
            ek = "workbuddy" if s.get("workbuddy_fallback") else (s.get("executor") or "")
            it["engine_key"] = ek
            it["engine"] = ENGINE_NAME.get(ek, ek.upper() if ek else "未指定")
            for k in ("redo_at", "updated_at", "created_at"):
                dt = _parse_dt(s.get(k))
                if dt:
                    it["started_at"] = str(s.get(k))
                    it["started_ts"] = dt.timestamp()
                    break
            it["source"].append("会话档案")

    # ② 工作台台账：点过重做、卡已从待阅队列退出的单子
    pend = load_pending().get("items", [])
    for x in pend:
        if x.get("status") != "redoing":
            continue
        rid = str(x.get("id") or "")
        if not rid:
            continue
        it = slot(rid)
        it["title"] = x.get("title") or it["title"] or rid
        it["stage"] = "正在按你的批阅意见重做"
        it["source"].append("重做卡")
        raw = x.get("redo_started_at") or x.get("created_at")
        dt = _parse_dt(raw)
        if dt and (not it["started_ts"] or dt.timestamp() < it["started_ts"]):
            it["started_at"], it["started_ts"] = str(raw), dt.timestamp()
        if not it["redo_note"]:
            it["redo_note"] = str(x.get("redo_note") or "")[:120]
        # 2026-11-09：重做时按批阅意见换的执行器，执行中页卡也要看得见
        if x.get("redo_executor_note"):
            it["redo_note"] = ((it.get("redo_note") or "") + " ｜ "
                               + str(x["redo_executor_note"]))[:240]

    # ③ 运行台账：worker 的心跳牌子
    if os.path.isdir(run_dir):
        for fn in sorted(os.listdir(run_dir)):
            if not fn.endswith(".json") or fn.endswith(".tmp"):
                continue
            path = os.path.join(run_dir, fn)
            try:
                with open(path, encoding="utf-8") as f:
                    m = json.load(f)
            except Exception:
                continue
            rid = str(m.get("req_id") or fn[:-5])
            hb = _parse_dt(m.get("heartbeat_at"))
            fresh = bool(hb and (now - hb).total_seconds() <= RUN_STALE_SEC)
            # 心跳还新鲜就一律算在跑（补出稿这类活不改会话状态，只靠牌子证明）。
            # 心跳停了、会话档案又不在执行中（或压根找不到档案）→ 残留牌子，自愈清掉。
            # 会话仍是 executing 的会留下来，那条正是要告警的「可能卡住了」。
            if not fresh and rid not in items:
                try:
                    os.remove(path)
                except OSError:
                    pass
                continue
            it = slot(rid)
            it["has_marker"] = True
            it["pid"] = m.get("pid")
            it["mode"] = m.get("mode") or ""
            it["title"] = it["title"] or m.get("title") or rid
            it["output_dir"] = it["output_dir"] or m.get("output_dir") or ""
            if not it["engine_key"] and m.get("executor"):
                ek = str(m["executor"])
                it["engine_key"] = ek
                it["engine"] = ENGINE_NAME.get(ek, ek.upper())
            if m.get("stage"):
                it["stage"] = str(m["stage"])
            it["heartbeat_at"] = str(m.get("heartbeat_at") or "")
            it["alive"] = fresh
            sdt = _parse_dt(m.get("started_at"))
            if sdt:
                it["started_at"] = str(m.get("started_at"))
                it["started_ts"] = sdt.timestamp()
            it["source"].append("运行台账")

    # 汇总成人话
    out = []
    for it in items.values():
        age = max(0, now.timestamp() - it["started_ts"]) if it["started_ts"] else 0
        it["elapsed_sec"] = int(age)
        it["elapsed_text"] = _elapsed_text(age) if age else "刚开始"
        if it["alive"]:
            it["health"] = "running"
            it["health_text"] = "正常运行"
        elif it["has_marker"]:
            it["health"] = "stalled"
            it["health_text"] = f"超过 {RUN_STALE_SEC} 秒没动静，可能卡住了"
        elif it["status"] == "analyzing" or age < RUN_START_GRACE:
            it["health"] = "starting"
            it["health_text"] = "刚派发，正在启动"
        else:
            it["health"] = "stalled"
            it["health_text"] = "没查到运行程序，可能已中断"
        it["source_text"] = "、".join(it["source"]) or "未知"
        out.append(it)
    # 卡住的排最前面，其余按开始时间倒序
    out.sort(key=lambda x: (0 if x["health"] == "stalled" else 1,
                            -x["started_ts"]))
    summary = {"total": len(out), "codex": 0, "dsh": 0, "workbuddy": 0,
               "unknown": 0, "stalled": 0}
    for it in out:
        k = it["engine_key"] if it["engine_key"] in ("codex", "dsh", "workbuddy") else "unknown"
        summary[k] += 1
        if it["health"] == "stalled":
            summary["stalled"] += 1
    return {"ok": True, "checked_at": now.strftime("%Y-%m-%d %H:%M:%S"),
            "items": out, "summary": summary,
            "last_finished_at": last_finished, "stale_sec": RUN_STALE_SEC}


# 2026-11-09 需求方：「我是产品经理，产出物更多是文档，不是代码」。
# 批阅页原来把产出目录里 40 个文件（含 .mjs/.json/.png/测试日志）全平铺成「验收文档」，
# 需求方根本不知道该读哪份。这里按「人读文档 / 备查文档 / 技术附件」三档分类，
# 前端只把人读文档摊开、技术附件默认折叠，并直接给出「唯一必读的那一份」。
_TECH_EXT = (".js", ".mjs", ".cjs", ".ts", ".css", ".html", ".htm", ".json",
             ".tap", ".py", ".cmd", ".bat", ".ps1", ".log", ".png", ".jpg",
             ".jpeg", ".gif", ".lock", ".yml", ".yaml", ".xml", ".sh")
_TECH_DIR = ("工作台参考版", "技术附件", "src", "test", "tests", "tools",
             "node_modules", "配置草案", "scripts", "agents", "lib", "data",
             "offline", "samples", "bin", "dist")
_TECH_NAME = ("test", "check", "audit", "manifest", "results", "package",
              "instance.lock", "执行日志")
# 代码子目录里的 README/AGENTS 是给工程师看的，别把它挑成「唯一必读」
_TECH_README = ("readme.md", "agents.md", "current_progress.md")
_DOC_DIR = ("报告", "调研工具", "证据", "交付", "docs")
# 2026-11-18 需求方：「我实际上只需要看这个文档就行了」——那份评估报告本身。
# 病根：旧 _MUST_HINT 把「★先看我_一页纸验收导读.md」摆在第一位，导读抢了必读位，
# 真报告反被塞进「其它文档」。导读/总表/核对结果都是**派生件**（摘要），只配当附注。
# 拆分口径：派生件关键词换成「导读类」，正文档另立「正文关键词」，两边不混。
_GUIDE_HINT = ("先看我", "一页纸", "导读", "阅读指引", "决策摘要", "验收总表",
               "核对结果", "结构检查", "验收清单", "速览")
# 正文档词：文件名带这些的更像主交付（刻意不认「总结/结论」，那多半是派生摘要）
_MAIN_HINT = ("评估", "可行性", "方案", "报告", "分析", "调研", "论证", "结题",
              "提案", "说明书", "规划", "汇报", "白皮书", "手册")
_MAIN_DIR = ("报告/", "交付/", "正文/", "docs/", "输出/")


def _is_guide(rel):
    """派生摘要件（导读/总表/核对结果）：需求方要看的是正文，不是别人替他写的一页纸。"""
    b = rel.rsplit("/", 1)[-1].lower()
    return any(k.lower() in b for k in _GUIDE_HINT)


def _output_bucket(rel, ext, spec_format=""):
    """read=给人看的文档；ref=备查文档；tech=代码/证据/配置，产品经理不用看。

    2026-11-24 需求方：需求可指定交付形态为 HTML 应用（spec_override.format=html），
    这时那份 HTML 就是「给人看的主交付」，不能再按 .html 后缀一律扔进技术附件。
    spec_format 由 read_req_output 从需求档案带进来，只影响「作为交付物的 HTML」，
    其余 HTML（网页参考版等）仍按老规矩归 tech。
    """
    low = rel.lower()
    parts = rel.split("/")
    top = parts[0] if len(parts) > 1 else ""
    # 交付形态声明为 HTML：根目录的主 HTML 视为正文（子目录/技术附件里的仍归 tech）
    if (str(spec_format).lower() in ("html", "htm")
            and ext in (".html", ".htm") and "/" not in rel
            and not rel.startswith("_")):
        return "read"
    if ext in _TECH_EXT or any(k in low for k in _TECH_NAME):
        return "tech"
    if top in _TECH_DIR:
        return "tech"
    if len(parts) > 1 and parts[-1].lower() in _TECH_README and top not in _DOC_DIR:
        return "tech"
    if top in ("证据", "evidence") and ext == ".md":
        return "ref"
    if rel in ("CURRENT_PROGRESS.md", "README.md"):
        return "ref"
    if ext in (".md", ".txt", ".csv", ".docx", ".pdf"):
        return "read"
    # 2026-11-10 需求方：交付物可能就是一份 Excel，它属于「给人看的正文」，
    # 不能塞进技术附件里（否则「唯一必读」永远挑不到它）。
    if ext in (".xlsx", ".xlsm", ".xls"):
        return "read"
    return "tech"


def _pick_must_read(names, spec_format=""):
    """挑出「唯一必读」那份**正文**。

    2026-11-18 改口径：先剔掉导读类派生件，再按
    「交付目录里的正文（可网页预览的 .md 优先，同名 docx 次之）→ 文件名带正文档词
    → 旧交付包最长 md → 只有表格时用表格 → 兜底」挑一份。
    整批只剩导读时退回导读（总比挑空强），但不主动往那儿指。

    2026-11-24 追加：交付形态是 HTML 应用时，根目录那份主 HTML 就是唯一必读，
    优先于任何 md（否则第一版 Word 转的 md 又会抢回必读位）。
    """
    pool = [n for n in names if not _is_guide(n)]
    if not pool:
        return names[0] if names else ""
    # ⓪ 交付形态＝HTML：根目录主 HTML 直接当必读（跳过下面所有 md 优先规则）
    if str(spec_format).lower() in ("html", "htm"):
        htmls = [n for n in pool if "/" not in n and n.lower().endswith((".html", ".htm"))
                 and not n.startswith("_")]
        if htmls:
            return sorted(htmls, key=len)[0]
    # ① 交付目录（报告/交付/docs…）里的 .md：能直接出 HTML 审阅版，最省需求方的事
    md_main = [n for n in pool
               if n.lower().startswith(_MAIN_DIR) and n.lower().endswith(".md")]
    if md_main:
        return sorted(md_main, key=len)[0]
    # ② 交付目录里其它正文（docx/pdf/txt）
    any_main = [n for n in pool if n.lower().startswith(_MAIN_DIR)]
    if any_main:
        return sorted(any_main, key=len)[0]
    # ③ 文件名就是正文档（报告压在根目录的旧单子）
    for key in _MAIN_HINT:
        c = [n for n in pool if key in n.rsplit("/", 1)[-1]]
        if c:
            md = [n for n in c if n.lower().endswith(".md")]
            return sorted(md or c, key=len)[0]
    # ④ 老交付包习惯把正文放「交付/」，取篇幅最长的那份当主文档
    deliver = [n for n in pool if n.startswith("交付/") and n.lower().endswith(".md")]
    if deliver:
        return sorted(deliver, key=len, reverse=True)[0]
    # ⑤ 交付物只有一份 Excel 时，它就是必读
    sheets = [n for n in pool if n.lower().endswith((".xlsx", ".xlsm", ".xls"))]
    docs = [n for n in pool if n.lower().endswith((".md", ".txt", ".docx", ".pdf"))]
    if sheets and not docs:
        return sheets[0]
    return pool[0]


def _agent_trace(s, must_read=""):
    """各关口的工作留痕：只报档案里真留下了证据的，没跑过就明说没跑。

    2026-11-22 需求方：「各个位置都有不同的 agent 守门，结果页要能看到自检 agent
    判了什么、依据是什么」。数据全部来自需求会话档案，不新造判定。
    """
    steps = []

    def add(key, name, role, verdict, basis, items=None):
        steps.append({"key": key, "name": name, "role": role,
                      "verdict": str(verdict), "basis": [str(x) for x in basis if x],
                      "items": items or []})

    # ① 出纪要 → 逐条分流
    if s.get("digest_path") or s.get("digest_items"):
        n = len(s.get("digest_items") or [])
        add("digest", "① 出纪要 · 分流", "写手",
            f"已出纪要，拆出 {n} 条待分流",
            [f"分流条目 {n} 条", f"纪要文件：{os.path.basename(str(s.get('digest_path') or ''))}"
             if s.get("digest_path") else ""])

    # ② 需求分析 / 追问
    ah = [x for x in (s.get("ask_history") or []) if isinstance(x, dict)]
    d = s.get("draft") or {}
    if ah or d:
        last = ah[-1] if ah else {}
        basis = []
        if d.get("交付物"):
            basis.append("交付物：" + str(d["交付物"])[:160])
        if d.get("验收标准"):
            basis.append("验收标准：" + str(d["验收标准"])[:240])
        if last.get("answer"):
            basis.append("最后一轮回答：" + str(last["answer"])[:200])
        add("analyst", "② 需求分析 · 追问", "分析员",
            (f"追问 {len(ah)} 轮后出需求稿" if ah else "已出需求稿"), basis)

    # ③ 派活执行
    exec_label = {"codex": "Codex", "dsh": "DSH",
                  "workbuddy": "WorkBuddy 内置"}.get(
                      str(s.get("executor") or ""), str(s.get("executor") or "外部执行器"))
    ebasis = [f"执行器：{exec_label}",
              f"产出文件 {len(s.get('output_files') or [])} 份"]
    if s.get("redo_executor_note"):
        ebasis.append(str(s["redo_executor_note"])[:160])
    if s.get("workbuddy_fallback"):
        ebasis.append("执行器没产出，已切 WorkBuddy 内置补出稿")
    if s.get("exec_failed"):
        ebasis.append("执行未产出，卡上已如实标注")
    add("executor", "③ 派活执行", exec_label,
        "已出稿" if not s.get("exec_failed") else "执行未产出", ebasis)

    # ④ 产出自检（需求方最关心的那一道）
    ar = [x for x in (s.get("artifact_review") or [])
          if isinstance(x, dict) and x.get("name")]
    rnd = int(s.get("self_review_round") or 0)
    if rnd or ar:
        fails = [x for x in ar if not x.get("pass")]
        npass = len(ar) - len(fails)
        if not ar:
            verdict = f"自检第 {rnd} 轮（档案未留逐份判定）"
        elif not fails:
            verdict = f"第 {rnd} 轮逐份通过，自检未发现明显问题，已转人工批阅"
        elif rnd >= 3:
            verdict = f"第 {rnd} 轮仍卡在 {len(fails)} 份未达标，已转人工处理"
        else:
            verdict = f"第 {rnd} 轮判定 {len(fails)} 份未达标，已打回重做"
        basis = [f"逐份判定：通过 {npass} 份 / 未通过 {len(fails)} 份"]
        main = next((x for x in ar if x.get("name") == must_read), None)
        if main:
            issues = [str(x) for x in (main.get("issues") or []) if str(x).strip()]
            basis.append(f"主文档《{main['name']}》："
                         + ("通过" if main.get("pass") else "未通过")
                         + ("；依据：" + "；".join(issues[:3]) if issues else ""))
        hist = [str(x).strip() for x in (s.get("review_issues_log") or [])
                if str(x).strip()]
        if hist:
            basis.append(f"历轮问题留痕 {len(hist)} 条，最近一条：{hist[-1][:160]}")
        items = [{"name": x["name"], "pass": bool(x.get("pass")),
                  "issues": [str(i)[:240] for i in (x.get("issues") or [])[:3]]}
                 for x in ar]
        # 主文档排最前，其次未通过的，方便需求方一眼看到「哪份没过、为什么」
        items.sort(key=lambda x: (x["name"] != must_read, x["pass"], x["name"]))
        add("reviewer", "④ 产出自检", "评审员", verdict, basis, items)

    # ⑤ 批阅中核实（需求方问过「回答我的是哪个 AI」）
    vl = [x for x in (s.get("verify_log") or [])
          if isinstance(x, dict) and x.get("q")]
    if vl:
        v = vl[-1]
        add("verifier", "⑤ 批阅核实", str(v.get("answer_who") or "核实员"),
            f"核实 {len(vl)} 次，卡仍留在待批阅",
            [f"最近一问：{str(v.get('q'))[:160]}",
             f"回答：{str(v.get('a') or '')[:200]}"])
    return steps


def read_req_output(rid):
    """读流水线需求的产出文件内容（文本类直接返回，供工作台批阅页展示）。

    2026-11-08 需求方：交付文档要给「HTML 审阅版」超链接点开看 →
    ① 递归列出子目录（交付/、研究/、验收/），name 用 / 相对路径；
    ② 文本类带 content 供卡片内联速览，.html 标 preview 由前端给预览链接。
    ③ 跳过 node_modules/.git 等垃圾目录、清单封顶 50 条（真单子动辄 2 万文件会把卡撑爆）。
    2026-11-09：每条附 bucket 分档 + guide（唯一必读 / 各档数量），前端据此分层展示。
    """
    da = _pipeline()
    s = da._load(rid)
    out_dir = s.get("output_dir") or ""
    # 2026-11-24 需求方：交付形态在第二次需求里改成了 HTML 应用（spec_override），
    # 但展示层还按老的「md 正文优先」挑必读，结果只看到第一版 Word 方案。
    # 把档案里声明的交付形态带进分档和必读选择；没有声明的单子行为完全不变。
    spec_format = str((s.get("spec_override") or {}).get("format")
                      or s.get("deliver_format") or "")
    # 2026-11-22 需求方截图：必读又指回「一页纸导读」。病根不是 _pick_must_read，
    # 而是「技术附件」先被 os.walk 扫到，47 个附件吃光 50 个名额，正文根本没进清单。
    # 改成先按 read / ref / tech 三档收齐路径，再按「人读优先」取前 50 条，
    # 且只对入选文件读正文（原来给全部文件读内容，白做）。
    candidates = []
    scanned_out = False
    if out_dir and os.path.isdir(out_dir):
        for root, dirs, names in os.walk(out_dir):
            dirs[:] = [d for d in dirs
                       if not d.startswith("_") and d not in da.OUTPUT_JUNK_DIRS]
            for f in sorted(names):
                if f.startswith("_") or f.startswith("~$") or f.startswith("."):
                    continue  # Office 临时锁文件/隐藏文件不是交付物
                if len(candidates) >= 20000:   # 极端目录兜底，不再无限扫
                    scanned_out = True
                    break
                p = os.path.join(root, f)
                rel = os.path.relpath(p, out_dir).replace("\\", "/")
                ext = os.path.splitext(f)[1].lower()
                candidates.append((rel, p, ext, _output_bucket(rel, ext, spec_format)))
            if scanned_out:
                break
    picked = []
    for bucket in ("read", "ref", "tech"):
        room = 50 - len(picked)
        if room <= 0:
            break
        picked += [x for x in candidates if x[3] == bucket][:room]
    truncated = len(candidates) > len(picked)
    files = []
    for rel, p, ext, bucket in picked:
        item = {"name": rel, "path": p, "bucket": bucket,
                "preview": ext in (".md", ".txt", ".csv", ".json", ".html", ".htm",
                                   ".xlsx", ".xlsm", ".xls")}
        if ext in (".xlsx", ".xlsm", ".xls"):
            # 2026-11-10 需求方：「Excel 也可以用 HTML 展示出来吧」。
            # 二进制不往卡片里塞，只给规模摘要；正文由 /api/req_sheet 渲染成网页版。
            item["sheet"] = True
            try:
                if os.path.getsize(p) > 8 * 1024 * 1024:
                    item["content"] = "表格较大（>8MB），点「📊 网页版」查看。"
                else:
                    ns, rows, cols = da.xlsx_summary(p)
                    item["content"] = (f"表格已转成网页版，点「📊 网页版」直接看："
                                       f"{ns} 个 sheet，约 {rows} 行 × {cols} 列。")
            except Exception as e:
                item["content"] = f"（表格解析失败：{e}）"
        elif ext in (".md", ".txt", ".csv", ".json"):
            try:
                item["content"] = open(p, encoding="utf-8", errors="replace").read()[:20000]
            except Exception as e:
                item["content"] = f"（读取失败：{e}）"
        elif ext in (".html", ".htm"):
            item["content"] = None  # 交付页本身就是 HTML，预览走 raw 直出
        else:
            item["content"] = None  # 二进制，只给路径
        files.append(item)
    # 人读文档按「必读优先」排：先看我 > 00_ > 数字序号 > 其它
    def _rank(x):
        n = x["name"].lower()
        b = n.rsplit("/", 1)[-1]          # 只用文件名判优先级，目录名不算
        if "★先看我" in b or "先看我" in b or "一页纸" in b or "导读" in b:
            return (0, n)
        if "00_" in b or "决策摘要" in b or "验收总表" in b:
            return (1, n)
        if "交付验收" in b or "验收总表" in b:
            return (2, n)
        if n.startswith("报告/") or n.startswith("调研工具/") or n.startswith("docs/") or n.startswith("交付/"):
            return (3, n)
        if "交付物" in b or "结论" in b or "总结" in b or "验收" in b:
            return (4, n)
        return (5, n)
    read_files = sorted([x for x in files if x["bucket"] == "read"], key=_rank)
    ref_files = sorted([x for x in files if x["bucket"] == "ref"], key=lambda x: x["name"])
    tech_files = sorted([x for x in files if x["bucket"] == "tech"], key=lambda x: x["name"])
    guides = [x["name"] for x in read_files if _is_guide(x["name"])]
    guide = {
        "total": len(files),
        "read": len(read_files),
        "ref": len(ref_files),
        "tech": len(tech_files),
        "must_read": _pick_must_read([x["name"] for x in read_files], spec_format),
        # 派生导读件单独给前端当「想看速览」小链接，不占必读位
        "guide_file": guides[0] if guides else "",
    }
    return {"ok": True, "id": rid, "status": s.get("status"),
            "files": read_files + ref_files + tech_files,
            "guide": guide, "truncated": truncated,
            # 2026-11-22：各关口留痕（含自检判定与依据），前端结果页直接展示
            "agent_trace": _agent_trace(s, guide["must_read"])}


# ---------------------------------------------------------------------------
# 纪要纠错（2026-11-21 需求方）：登记「错词→正确词」，一次同步改
#   ① 会议纪要 md  ② 逐字转写稿 _原始素材.md  ③ 这条需求的 Q1..Qn 卡片文本
# 写前整份备份到 output_dir/_纠错备份/<时间戳>/，改错可一键退回（只还原本条卡，
# 不回滚其他卡在这期间做的分流/批阅状态）。_ 开头的目录不会混进产出列表。
# ---------------------------------------------------------------------------

_CORRECT_CARD_FIELDS = ("title", "questions", "draft", "dispatch", "material_brief",
                        "retrieved_context", "transition_note", "redo_note")
_CORRECT_SKIP_KEYS = {"id", "no", "route", "status", "kind", "created_at", "generated_at",
                      "path", "file", "output_dir", "source_file", "source_req", "project_id",
                      "project_name", "round", "round_max", "ask_source", "origin", "executor"}


def _correct_pairs(body):
    raw = body.get("pairs") or []
    if not isinstance(raw, list):
        raise ValueError("替换规则格式不对")
    pairs = []
    for x in raw:
        if not isinstance(x, dict):
            continue
        a = str(x.get("from") or "").strip()
        b = str(x.get("to") if x.get("to") is not None else "")
        if a and a != b:
            pairs.append((a, b))
    if not pairs:
        raise ValueError("至少填一条「旧词 → 新词」")
    if len(pairs) > 30:
        raise ValueError("一次最多 30 条替换规则")
    return pairs


def _correct_targets(body):
    t = body.get("targets") if isinstance(body.get("targets"), dict) else {}
    return {"minutes": bool(t.get("minutes", True)),
            "transcript": bool(t.get("transcript", True)),
            "cards": bool(t.get("cards", True))}


def _correct_locate(rid):
    da = _pipeline()
    s = da._load(rid)
    out = s.get("output_dir") or ""
    minutes, transcript = "", ""
    if out and os.path.isdir(out):
        for root, dirs, names in os.walk(out):
            dirs[:] = [d for d in dirs if not d.startswith("_")]   # 跳过 _纠错备份
            for f in names:
                p = os.path.join(root, f)
                low = f.lower()
                if not transcript and ("原始素材" in f or "转写" in f) and low.endswith(".md"):
                    transcript = p
                if not minutes and "会议纪要" in f and low.endswith((".md", ".txt")):
                    minutes = p
        if not minutes:
            d = s.get("dispatch") or {}
            cand = d.get("path") or (os.path.join(out, d["file"]) if d.get("file") else "")
            if cand and os.path.isfile(cand):
                minutes = cand
    data = load_pending()
    card, idx = None, -1
    for i, it in enumerate(data.get("items") or []):
        if it.get("id") == rid:
            card, idx = it, i
            break
    return {"minutes": minutes, "transcript": transcript, "card": card, "idx": idx,
            "pending": data, "out_dir": out, "session": s}


def _replace_str(text, pairs):
    n = 0
    for a, b in pairs:
        c = text.count(a)
        if c:
            text = text.replace(a, b)
            n += c
    return text, n


def _walk_obj(obj, pairs, depth=0):
    """递归替换对象里的字符串；结构性字段（id/no/route/path/file…）跳过。"""
    if depth > 12:
        return obj, 0
    if isinstance(obj, str):
        return _replace_str(obj, pairs)
    if isinstance(obj, list):
        total, out = 0, []
        for v in obj:
            nv, c = _walk_obj(v, pairs, depth + 1)
            out.append(nv)
            total += c
        return out, total
    if isinstance(obj, dict):
        total, out = 0, {}
        for k, v in obj.items():
            if k in _CORRECT_SKIP_KEYS:
                out[k] = v
                continue
            nv, c = _walk_obj(v, pairs, depth + 1)
            out[k] = nv
            total += c
        return out, total
    return obj, 0


def _correct_card(card, pairs):
    total, out = 0, dict(card)
    for f in _CORRECT_CARD_FIELDS:
        if f in out and isinstance(out[f], (str, dict, list)):
            nv, c = _walk_obj(out[f], pairs)
            out[f] = nv
            total += c
    return out, total


def _card_strings(card):
    found = []

    def walk(o, depth=0):
        if depth > 12:
            return
        if isinstance(o, str):
            found.append(o)
        elif isinstance(o, list):
            for v in o:
                walk(v, depth + 1)
        elif isinstance(o, dict):
            for k, v in o.items():
                if k in _CORRECT_SKIP_KEYS:
                    continue
                walk(v, depth + 1)

    for f in _CORRECT_CARD_FIELDS:
        if f in card:
            walk(card[f])
    return found


def _correct_stats(rid, pairs, targets, loc):
    st = {"minutes": 0, "transcript": 0, "cards": 0}
    per = [{"from": a, "to": b, "minutes": 0, "transcript": 0, "cards": 0} for a, b in pairs]
    for key in ("minutes", "transcript"):
        if not targets.get(key) or not loc.get(key):
            continue
        try:
            with open(loc[key], encoding="utf-8", errors="replace") as f:
                text = f.read()
        except Exception:
            continue
        for i, (a, b) in enumerate(pairs):
            c = text.count(a)
            if c:
                text = text.replace(a, b)
                per[i][key] += c
                st[key] += c
    if targets.get("cards") and loc.get("card"):
        strs = _card_strings(loc["card"])
        for i, (a, b) in enumerate(pairs):
            c = sum(s.count(a) for s in strs)
            if c:
                per[i]["cards"] += c
                st["cards"] += c
    return st, per


_OB_SIM_FLOOR = 0.90   # 版本护栏：低于此相似度视为「另一次转写的稿子」，只按词替换、不整份覆盖


def _ob_find_transcript(transcript_path):
    """按 _原始素材.md 首部「来源：xxx.m4a」在 OB 录音转写目录里找同名存档。
    文件名可能被人工改过（Who 写错字那种），先精确匹配，再按去掉空白比对。"""
    if not transcript_path or not os.path.isfile(transcript_path):
        return ""
    if not os.path.isdir(OB_TRANSCRIPT_DIR):
        return ""
    try:
        with open(transcript_path, encoding="utf-8", errors="ignore") as f:
            head = f.read(600)
    except OSError:
        return ""
    m = re.search(r"来源：(.+)", head)
    if not m:
        return ""
    stem = os.path.splitext(m.group(1).strip())[0].strip()
    if not stem:
        return ""
    p = os.path.join(OB_TRANSCRIPT_DIR, stem + ".md")
    if os.path.isfile(p):
        return p
    key = re.sub(r"\s+", "", stem)
    for f in os.listdir(OB_TRANSCRIPT_DIR):
        if f.lower().endswith(".md") and re.sub(r"\s+", "", os.path.splitext(f)[0]) == key:
            return os.path.join(OB_TRANSCRIPT_DIR, f)
    return ""


def _ob_split(text):
    """拆 frontmatter 与正文；无 frontmatter 返回 ("", 原文)。"""
    m = re.match(r"^---\n([\s\S]*?)\n---\n", text)
    if not m:
        return "", text
    return m.group(1), text[m.end():]


def _ob_stamp(fm, rid, hits, mode):
    """frontmatter 留痕：同一组字段只保留最新一次修正，便于回看是哪次纠错改的。"""
    lines = [] if not fm else [
        x for x in fm.splitlines()
        if not x.startswith(("corrected_at:", "corrected_req:", "corrected_mode:"))]
    lines += [f"corrected_at: {now_str()}",
              f"corrected_req: {rid}",
              f"corrected_mode: {mode}（{hits} 处）"]
    return "\n".join(lines)


def _ob_sync_transcript(rid, transcript_path, pairs, bdir, dry=False):
    """把工作台改正后的转写同步回 OB 权威存档（2026-12-06 需求方选 A）。
    - 同一版转写（相似度≥0.90）→ 整份覆盖正文，保证与工作台看到的一字不差；
    - 不同版转写（早期旧引擎稿）→ 只按「旧词→新词」替换，不整份覆盖，避免把细粒度稿降级；
    - 写前备份到本卡 _纠错备份/<时间戳>/ob_transcript.md，退回时一并还原。
    失败只返回 skipped，不影响主流程（纪要/转写/Q 卡照常改完）。"""
    ob = _ob_find_transcript(transcript_path)
    if not ob:
        return {"skipped": "OB 里没有同名转写稿，未同步"}
    try:
        with open(ob, encoding="utf-8", errors="ignore") as f:
            old = f.read()
        with open(transcript_path, encoding="utf-8", errors="ignore") as f:
            src = f.read()
    except OSError as e:
        return {"skipped": f"读取失败：{e}"}
    ofm, obody = _ob_split(old)
    _, sbody = _ob_split(src)
    sbody = re.sub(r"^#\s.*\n", "", sbody, count=1)          # 去掉「# REQ… 原始素材」抬头
    sbody = re.sub(r"^\s*来源：.*\n", "", sbody, count=1)
    sbody = re.sub(r"^\s*-{3,}\s*\n", "", sbody, count=1)    # 抬头下面的分隔线
    sbody = sbody.strip("\n")
    flat = lambda t: re.sub(r"\s+", "", t)
    if flat(obody.strip("\n")) == flat(sbody):
        return {"skipped": "OB 已是最新，无需同步", "path": ob}
    # 版本护栏要拿「纠正前」的转写稿跟 OB 比：纠正后正文已经变了，短稿会把相似度拉低误判
    pre_body = sbody
    pre_p = os.path.join(bdir, "transcript.md")
    if os.path.isfile(pre_p):
        try:
            with open(pre_p, encoding="utf-8", errors="ignore") as f:
                pre_body = _ob_split(f.read())[1]
            pre_body = re.sub(r"^#\s.*\n", "", pre_body, count=1)
            pre_body = re.sub(r"^\s*来源：.*\n", "", pre_body, count=1)
            pre_body = re.sub(r"^\s*-{3,}\s*\n", "", pre_body, count=1).strip("\n")
        except OSError:
            pre_body = sbody
    same = difflib.SequenceMatcher(None, flat(obody.strip("\n")), flat(pre_body)).ratio()
    if same >= _OB_SIM_FLOOR:
        # 同版：整份覆盖；hits 按实际命中的错词次数报，方便回看改了多大范围
        new_body, mode = sbody, "整份同步"
        hits = sum(pre_body.count(a) for a, _ in pairs)
    else:
        new_body, mode, hits = obody.strip("\n"), "按词替换", 0
        for a, b in pairs:
            c = new_body.count(a)
            if c:
                new_body = new_body.replace(a, b)
                hits += c
        if not hits:
            return {"skipped": "OB 稿与执行稿不是同一版，错词也没命中，未同步",
                    "path": ob, "similarity": round(same, 4)}
    if dry:      # 维护脚本预览用：算完结果就返回，不落备份、不写 OB
        return {"path": ob, "mode": mode, "hits": hits,
                "similarity": round(same, 4), "dry": True}
    bak = os.path.join(bdir, "ob_transcript.md")
    with open(bak, "w", encoding="utf-8") as f:
        f.write(old)
    if ofm:
        out = "---\n" + _ob_stamp(ofm, rid, hits, mode) + "\n---\n\n" + new_body + "\n"
    else:
        out = new_body + "\n"
    tmp = ob + ".correct-tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(out)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, ob)
    return {"path": ob, "backup": bak, "mode": mode, "hits": hits,
            "similarity": round(same, 4)}


def correct_preview(rid, pairs, targets):
    loc = _correct_locate(rid)
    st, per = _correct_stats(rid, pairs, targets, loc)
    return {"ok": True, "id": rid, "stats": st, "per": per, "total": sum(st.values()),
            "found": {"minutes": bool(loc["minutes"]), "transcript": bool(loc["transcript"]),
                      "cards": bool(loc["card"])}}


def correct_apply(rid, pairs, targets):
    loc = _correct_locate(rid)
    st, per = _correct_stats(rid, pairs, targets, loc)
    out_dir = loc["out_dir"] or (os.path.dirname(loc["minutes"]) if loc["minutes"] else BASE)
    ts = time.strftime("%Y%m%d-%H%M%S")
    bdir = os.path.join(out_dir, "_纠错备份", ts)
    os.makedirs(bdir, exist_ok=True)
    meta = {"id": rid, "time": now_str(),
            "pairs": [{"from": a, "to": b} for a, b in pairs],
            "targets": targets, "stats": st, "files": {}}

    for key in ("minutes", "transcript"):
        path = loc.get(key)
        if not targets.get(key) or not path or not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8", errors="replace") as f:
            old = f.read()
        bak = os.path.join(bdir, key + ".md")
        with open(bak, "w", encoding="utf-8") as f:
            f.write(old)
        new = old
        for a, b in pairs:
            new = new.replace(a, b)
        tmp = path + ".correct-tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(new)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        meta["files"][key] = {"path": path, "backup": bak}

    # 转写改完紧接着同步 OB 权威存档（2026-12-06 选 A）
    ob_info = {}
    if targets.get("transcript") and loc.get("transcript"):
        ob_info = _ob_sync_transcript(rid, loc["transcript"], pairs, bdir)
        if ob_info.get("path"):
            meta["files"]["ob_transcript"] = {"path": ob_info["path"],
                                              "backup": ob_info.get("backup", "")}
        meta["ob_sync"] = ob_info

    if targets.get("cards") and loc.get("card") and loc["idx"] >= 0:
        card = loc["card"]
        bak = os.path.join(bdir, "card.json")
        with open(bak, "w", encoding="utf-8") as f:
            json.dump(card, f, ensure_ascii=False, indent=2)
        meta["files"]["cards"] = {"backup": bak}
        s_bak = os.path.join(bdir, "session_dispatch.json")
        old_sd = loc["session"].get("dispatch")
        if isinstance(old_sd, dict):
            with open(s_bak, "w", encoding="utf-8") as f:
                json.dump(old_sd, f, ensure_ascii=False, indent=2)
            meta["files"]["session_dispatch"] = {"backup": s_bak}
        newcard, _ = _correct_card(card, pairs)
        loc["pending"]["items"][loc["idx"]] = newcard
        save_pending(loc["pending"])
        if isinstance(old_sd, dict):
            loc["session"]["dispatch"], _ = _walk_obj(old_sd, pairs)
            loc["session"]["correction_note"] = now_str() + " 工作台纠错：" + \
                "；".join(f"{a}→{b}" for a, b in pairs)
            _pipeline()._save(loc["session"])

    with open(os.path.join(bdir, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    msg = f"已改 纪要 {st['minutes']} 处 / 转写 {st['transcript']} 处 / 卡片 {st['cards']} 处"
    if ob_info.get("path"):
        msg += f"／OB 存档{ob_info['mode']} {ob_info['hits']} 处"
    elif ob_info.get("skipped"):
        msg += f"／OB 未同步：{ob_info['skipped']}"
    return {"ok": True, "id": rid, "stats": st, "per": per, "backup": ts,
            "total": sum(st.values()), "ob": ob_info, "msg": msg}


def correct_undo(rid, backup_id=""):
    da = _pipeline()
    out = da._load(rid).get("output_dir") or ""
    base = os.path.join(out, "_纠错备份")
    if backup_id:
        if not re.fullmatch(r"\d{8}-\d{6}", str(backup_id)):
            raise ValueError("备份编号不对")
        bdir = os.path.join(base, str(backup_id))
    else:
        ds = [d for d in os.listdir(base)
              if re.fullmatch(r"\d{8}-\d{6}", d)] if os.path.isdir(base) else []
        if not ds:
            raise ValueError("没有可退回的备份")
        bdir = os.path.join(base, sorted(ds)[-1])
    if not os.path.isdir(bdir):
        raise ValueError("备份不存在：" + os.path.basename(bdir))
    with open(os.path.join(bdir, "meta.json"), encoding="utf-8") as f:
        meta = json.load(f)
    restored = []
    for key, info in (meta.get("files") or {}).items():
        bak = info.get("backup") or ""
        if not os.path.isfile(bak):
            continue
        if key in ("minutes", "transcript"):
            path = info.get("path") or ""
            root = os.path.abspath(out) + os.sep
            if not path or not os.path.abspath(path).startswith(root):
                continue    # 安全：目标必须落在产出目录内
            with open(bak, encoding="utf-8") as f:
                text = f.read()
            tmp = path + ".undo-tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
            restored.append(key)
        elif key == "ob_transcript":
            path = info.get("path") or ""
            root = os.path.abspath(OB_TRANSCRIPT_DIR) + os.sep
            if not path or not os.path.abspath(path).startswith(root):
                continue    # 安全：只允许还原 OB 录音转写目录内的文件
            with open(bak, encoding="utf-8") as f:
                text = f.read()
            tmp = path + ".undo-tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
            restored.append("OB 转写")
        elif key == "cards":
            with open(bak, encoding="utf-8") as f:
                card = json.load(f)
            data = load_pending()
            hit = False
            for i, it in enumerate(data.get("items") or []):
                if it.get("id") == rid:
                    data["items"][i] = card
                    hit = True
                    break
            if hit:
                save_pending(data)
                restored.append("cards")
        elif key == "session_dispatch":
            with open(bak, encoding="utf-8") as f:
                sd = json.load(f)
            s = da._load(rid)
            s["dispatch"] = sd
            s.pop("correction_note", None)
            da._save(s)
            restored.append("会话分流")
    return {"ok": True, "restored": restored, "backup": os.path.basename(bdir),
            "msg": "已退回：" + ("、".join(restored) if restored else "无可还原内容")}


# ---------------------------------------------------------------------------
# 纪要全文下载（2026-11-18 需求方：弹窗里要能直接下载 md / PDF）
# PDF 走本机 Edge 无头打印，不往公用 Python 环境装任何包；中文由浏览器字体渲染。
# ---------------------------------------------------------------------------

_PDF_PAGE_CSS = """
@page{size:A4;margin:16mm 14mm}
body{font-family:"Microsoft YaHei","PingFang SC","SimSun",sans-serif;font-size:12px;
  line-height:1.75;color:#222;word-break:break-word;overflow-wrap:anywhere}
h1,h2,h3,h4{color:#1b4bb8;margin:12px 0 6px}
h1{font-size:20px}h2{font-size:16px}h3{font-size:14px}h4{font-size:13px}
p{margin:0 0 8px}
ul,ol{padding-left:22px;margin:0 0 8px}
table{width:100%;border-collapse:collapse;table-layout:fixed;margin:8px 0}
th,td{border:1px solid #d9dee8;padding:5px 7px;font-size:11px;
  word-break:break-word;overflow-wrap:anywhere}
th{background:#f2f5fb;color:#39445a}
blockquote{border-left:3px solid #9db8ef;background:#f7faff;padding:6px 10px;
  margin:0 0 8px;color:#456}
pre{white-space:pre-wrap;word-break:break-word;overflow-wrap:anywhere;
  background:#f6f7fb;border:1px solid #e3e6ee;border-radius:6px;
  padding:8px 10px;font-size:11px}
code{font-family:Consolas,"Microsoft YaHei",monospace}
hr{border:0;border-top:1px solid #d9dee8;margin:10px 0}
"""


def _md_inline(s):
    s = html.escape(str(s), quote=False)
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    return s


def _md_is_block(line):
    return bool(re.match(r"^(#{1,6}\s|```|\s*\|)", line)
                or re.match(r"^\s*([-*+]\s|\d+[.、)]\s|>)", line))


def md_to_print_html(src, title):
    """轻量 Markdown → 打印用 HTML。只需覆盖纪要常见结构，不引第三方包。"""
    lines = str(src or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out, i = [], 0

    def cells(line):
        return [c.strip() for c in line.strip().strip("|").split("|")]

    def is_sep(line):
        return bool(re.match(r"^\s*\|?(\s*:?-+:?\s*\|)+\s*:?-+:?\s*\|?\s*$", line))

    while i < len(lines):
        line = lines[i]
        if line.startswith("```"):
            buf, i = [], i + 1
            while i < len(lines) and not lines[i].startswith("```"):
                buf.append(lines[i]); i += 1
            i += 1
            out.append("<pre>" + html.escape("\n".join(buf), quote=False) + "</pre>")
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", line)
        if m:
            lv = len(m.group(1))
            out.append(f"<h{lv}>{_md_inline(m.group(2))}</h{lv}>"); i += 1; continue
        if re.match(r"^\s*\|", line) and i + 1 < len(lines) and is_sep(lines[i + 1]):
            head, i = cells(line), i + 2
            rows = []
            while i < len(lines) and re.match(r"^\s*\|", lines[i]) and not is_sep(lines[i]):
                rows.append(cells(lines[i])); i += 1
            out.append("<table><thead><tr>"
                       + "".join(f"<th>{_md_inline(c)}</th>" for c in head)
                       + "</tr></thead><tbody>"
                       + "".join("<tr>" + "".join(f"<td>{_md_inline(r[k] if k < len(r) else '')}</td>"
                                                  for k in range(len(head))) + "</tr>" for r in rows)
                       + "</tbody></table>")
            continue
        if re.match(r"^\s*([-*+]\s|\d+[.、)]\s)", line):
            ordered = bool(re.match(r"^\s*\d+[.、)]\s", line))
            tag = "ol" if ordered else "ul"
            buf = []
            while i < len(lines) and re.match(r"^\s*([-*+]\s|\d+[.、)]\s)", lines[i]):
                buf.append(re.sub(r"^\s*([-*+]|\d+[.、)])\s+", "", lines[i])); i += 1
            out.append(f"<{tag}>" + "".join(f"<li>{_md_inline(x)}</li>" for x in buf) + f"</{tag}>")
            continue
        if line.strip().startswith(">"):
            buf = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                buf.append(lines[i].strip().lstrip(">").strip()); i += 1
            out.append("<blockquote>" + "<br>".join(_md_inline(x) for x in buf) + "</blockquote>")
            continue
        if re.match(r"^(-{3,}|\*{3,}|_{3,})\s*$", line.strip()):
            out.append("<hr>"); i += 1; continue
        if not line.strip():
            i += 1; continue
        buf = [line]; i += 1
        while i < len(lines) and lines[i].strip() and not _md_is_block(lines[i]):
            buf.append(lines[i]); i += 1
        out.append("<p>" + "<br>".join(_md_inline(x) for x in buf) + "</p>")

    return ("<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'><title>"
            + html.escape(str(title or "纪要"), quote=True)
            + "</title><style>" + _PDF_PAGE_CSS + "</style></head><body>"
            + "".join(out) + "</body></html>")


def _edge_exe():
    for p in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if os.path.exists(p):
            return p
    return shutil.which("msedge") or shutil.which("msedge.exe")


def build_minutes_pdf(rid):
    """把某份纪要的 Markdown 渲染成 PDF 字节，返回 (bytes, 原文件名)。"""
    j = read_req_output(rid)
    files = j.get("files") or []
    wanted = ""
    try:
        d = load_pending()
        for x in d.get("items", []):
            if x.get("id") == rid:
                wanted = ((x.get("dispatch") or {}).get("file") or "")
                break
    except Exception:
        pass
    cands = [x for x in files if x.get("path")
             and os.path.splitext(x.get("name") or "")[1].lower() in (".md", ".txt")]
    f = next((x for x in cands if x.get("name") == wanted), None)
    f = f or (cands[0] if cands else None)
    if not f:
        raise RuntimeError("这份纪要没有可下载的 Markdown 原文")
    with open(f["path"], encoding="utf-8", errors="replace") as fh:
        src = fh.read()
    edge = _edge_exe()
    if not edge:
        raise RuntimeError("找不到本机 Edge，无法生成 PDF")
    tmp = tempfile.mkdtemp(prefix="wb_minutes_pdf_")
    try:
        hp = os.path.join(tmp, "minutes.html")
        pp = os.path.join(tmp, "minutes.pdf")
        with open(hp, "w", encoding="utf-8") as fh:
            fh.write(md_to_print_html(src, os.path.basename(f["path"])))
        cmd = [edge, "--headless", "--disable-gpu", "--no-first-run",
               "--no-default-browser-check", "--no-pdf-header-footer",
               "--user-data-dir=" + os.path.join(tmp, "profile"),
               "--print-to-pdf=" + pp, Path(hp).as_uri()]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=90, creationflags=flags)
        if r.returncode != 0 or not os.path.exists(pp) or os.path.getsize(pp) < 100:
            raise RuntimeError("Edge 生成 PDF 失败（返回码 " + str(r.returncode) + "）")
        with open(pp, "rb") as fh:
            return fh.read(), os.path.basename(f["path"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def read_req_file(rid, fname):
    """读单个产出文件全文（HTML 审阅版预览用，不截断）。

    2026-11-08 需求方：交付文档的审阅版统一 HTML，点链接新页打开；
    确定不用改后再转 Word / 飞书文档等格式。fname 支持子目录相对路径，防路径穿越。
    """
    da = _pipeline()
    s = da._load(rid)
    out_dir = s.get("output_dir") or ""
    if not out_dir or not os.path.isdir(out_dir):
        raise ValueError("这条需求没有产出目录")
    base = os.path.normpath(out_dir)
    p = os.path.normpath(os.path.join(out_dir, str(fname).replace("/", os.sep)))
    if not p.lower().startswith(base.lower() + os.sep):
        raise ValueError("文件路径不合法")
    if not os.path.isfile(p):
        raise ValueError("文件不存在：" + str(fname))
    ext = os.path.splitext(p)[1].lower()
    if ext not in (".md", ".txt", ".csv", ".json", ".html", ".htm", ".ps1", ".py", ".js", ".css"):
        raise ValueError("暂不支持预览该类型文件")
    try:
        content = open(p, encoding="utf-8", errors="replace").read()
    except Exception as e:
        raise ValueError(f"读取失败：{e}")
    return {"ok": True, "id": rid, "name": str(fname), "ext": ext, "content": content}


def read_req_sheet(rid, fname):
    """把产出里的 Excel 现渲染成网页版 HTML（需求方 2026-11-10 要求）。

    不用装 Excel、也不用提前导出：任何旧单子的 xlsx 点开就能看表。
    路径校验与 read_req_file 同一套，防穿越。
    """
    da = _pipeline()
    s = da._load(rid)
    out_dir = s.get("output_dir") or ""
    if not out_dir or not os.path.isdir(out_dir):
        raise ValueError("这条需求没有产出目录")
    base = os.path.normpath(out_dir)
    p = os.path.normpath(os.path.join(out_dir, str(fname).replace("/", os.sep)))
    if not p.lower().startswith(base.lower() + os.sep):
        raise ValueError("文件路径不合法")
    if not os.path.isfile(p):
        raise ValueError("文件不存在：" + str(fname))
    if os.path.splitext(p)[1].lower() not in (".xlsx", ".xlsm", ".xls"):
        raise ValueError("这不是表格文件")
    # 磁盘上已有导出过的网页版就直接用（快），没有就现算
    cached = os.path.join(out_dir, "_审阅版",
                          os.path.splitext(os.path.basename(fname))[0] + ".html")
    if os.path.isfile(cached):
        try:
            return open(cached, encoding="utf-8", errors="replace").read()
        except Exception:
            pass
    html = da.xlsx_to_html(p, title=os.path.splitext(os.path.basename(fname))[0],
                           subtitle=f"{rid} · {s.get('title', '')} · 网页版预览")
    if not html:
        raise ValueError("表格解析为空，无法预览")
    return html


def read_req_material(rid):
    """读需求的逐条原文全文 + 素材速览（追问卡上「展开原文」用）。

    2026-11-07 需求方：回答追问前要先看到 AI 从原件里读到了什么，
    好快速回忆这条对应哪段内容、判断这问合不合理。全文按需加载，
    不塞进 pending_review.json，以免台账膨胀。
    """
    da = _pipeline()
    s = da._load(rid)
    b = s.get("material_brief") or da.material_brief.brief_for_session(s)
    return {"ok": True, "id": rid, "status": s.get("status"),
            "source_file": s.get("source_file", ""),
            "material": s.get("material", ""),
            "brief": b, "material_gap": s.get("material_gap") or ""}


def _pipeline():
    """懒加载需求流水线模块（REQ- 条目审核走流水线，2026-11-06 起）"""
    import sys
    if PIPELINE_DIR not in sys.path:
        sys.path.insert(0, PIPELINE_DIR)
    import demand_agent
    return demand_agent


def _lexicon():
    """转写词表模块（确认卡落规则用；不再提供词表管理 UI）"""
    import sys
    if PIPELINE_DIR not in sys.path:
        sys.path.insert(0, PIPELINE_DIR)
    import transcript_lexicon
    return transcript_lexicon


def _regen_worker(rid):
    """workbuddy 补出稿：0 产出的批阅卡重新出稿并刷新台账（后台线程跑）"""
    # 它不改会话状态（避免失败时把单子卡死在 executing），所以在「执行中」
    # 页卡上靠运行台账的牌子证明自己还活着，跟独立 worker 一套机制。
    stop, da = threading.Event(), None
    try:
        da = _pipeline()
        da.run_marker_start(rid, executor="workbuddy", mode="regen",
                            stage="正在补出稿（内置 AI）")
        threading.Thread(target=da.run_marker_heartbeat, args=(rid, stop),
                         daemon=True).start()
    except Exception:
        pass
    try:
        if da is None:
            da = _pipeline()
        s = da._load(rid)
        s["workbuddy_fallback"] = True
        s["exec_failed"] = False
        da.run_workbuddy_exec(s)
        da._save(s)
        out_dir = s.get("output_dir") or ""
        names = da._output_names(out_dir) if out_dir else []
        da._sync_workbench(s, "approval", names)
    except Exception as e:
        try:
            _pipeline().watcher.log(f"{rid} workbuddy 补出稿失败：{e}")
        except Exception:
            pass
    finally:
        stop.set()
        try:
            (da or _pipeline()).run_marker_finish(rid)
        except Exception:
            pass


def handle_answer(req):
    """工作台回答追问（2026-11-07 需求方：追问也上工作台，别在群里断句误发）。

    只负责校验 + 落答案，然后拉独立分析进程，页面立即拿回响应不等模型。
    2026-11-11 17:1x 铁律后追问只收答案，不再选「这份素材怎么处理」——
    处理方式在进门（先出纪要）和分流卡（归档/事项/转需求）已经定过。
    """
    rid = (req.get("id") or "").strip()
    text = (req.get("answer") or "").strip()
    # 17:37 需求方第 7 条：回答里可以直接贴图片 / 上传文件，随回答一起入库
    attachments = req.get("attachments") or []
    if not isinstance(attachments, list):
        raise ValueError("附件格式不对")
    if len(attachments) > 8:
        raise ValueError("一次最多带 8 个附件，请分批发或走飞书群")
    if not rid.startswith("REQ-"):
        raise ValueError("需求编号不对")
    da = _pipeline()
    if not text and not attachments:
        raise ValueError("回答内容不能为空，或点「取消」返回")
    s = da._load(rid)
    # 2026-11-11 两类追问：执行追问发生在「执行中」，状态不是 asking/analyzing，
    # 回答后从中断处继续出稿，绝不回到需求分析。
    if str(s.get("ask_source") or "") == "exec" and s.get("exec_ask_at"):
        out = da.apply_exec_answer(rid, text, source="workbench")
        return {"ok": True, "id": rid, "status": out.get("status"),
                "ask_source": "exec", "route": ""}
    st = s.get("status")
    if st not in ("asking", "analyzing"):
        raise ValueError(f"该需求当前是「{st}」，已不在追问环节，请刷新工作台")
    out = da.apply_answer(rid, text, source="workbench", background=True,
                          route="", attachments=attachments)
    return {"ok": True, "id": rid, "status": out.get("status"), "route": "",
            "attachments": len(attachments)}


def handle_intake(req):
    """确认/重试出纪要（2026-11-12 起进门免判定，本接口只剩失败重试用途）。

    素材进门默认自动出纪要；出稿失败后工作台兜底卡点「重试出纪要」走这里。
    老口径的「归档留存 / 转为需求 / 混合处置」会被 apply_intake 并回「先出纪要」。
    """
    rid = (req.get("id") or "").strip()
    decision = req.get("decision") or {}
    if not rid.startswith("REQ-") or not isinstance(decision, dict):
        raise ValueError("需求编号或处置选择不对")
    da = _pipeline()
    out = da.apply_intake(rid, decision, source="workbench")
    return {"ok": True, "id": rid, "status": out.get("status"),
            "route": out.get("route"), "doc_kind": out.get("doc_kind")}


def handle_dispatch(req):
    """纪要分流：需求方在纪要上逐条拍板「只归档 / 落事项 / 转需求」。

    2026-11-11 改成「先出纪要再分流」：归档不派活、落事项进事项管理、
    转需求才进追问评审流水线，同一份素材可以三种都有。
    """
    rid = (req.get("id") or "").strip()
    picks = req.get("picks") or []
    if not rid.startswith("REQ-") or not isinstance(picks, list):
        raise ValueError("需求编号或分流选择不对")
    da = _pipeline()
    out = da.apply_dispatch(rid, picks, source="workbench")
    rows = out.get("dispatch_result") or []
    return {"ok": True, "id": rid, "status": out.get("status"),
            "counts": {"archive": sum(1 for x in rows if x.get("route") == "archive"),
                       "task": sum(1 for x in rows if x.get("route") == "task"),
                       "req": sum(1 for x in rows if x.get("route") == "req")},
            "tasks": [x.get("ref") for x in rows if x.get("route") == "task"],
            "children": [x.get("ref") for x in rows if x.get("route") == "req"]}


def handle_project_new(req):
    """评审页「＋ 新建项目…」：项目主数据唯一写入口，同名直接选中不重复建。"""
    name = (req.get("name") or "").strip()
    due = (req.get("due") or "").strip()
    if not name:
        raise ValueError("项目名不能为空")
    da = _pipeline()
    pid, pname, created = da.project_bridge.create(name, due)
    return {"ok": True, "id": pid, "name": pname, "created": created}


def handle_task_undo(req):
    """撤销批阅通过时自动登记的那条事项（只撤自动建的）。"""
    rid = (req.get("source_req") or "").strip()
    if not rid.startswith("REQ-"):
        raise ValueError("需求编号不对")
    da = _pipeline()
    ok, msg = da.task_bridge.undo(rid)
    return {"ok": ok, "message": msg}


def handle_rollback(req):
    """回退一步：把已完成的卡/事项退回上一个人力决策点（2026-12-02 需求方定）。

    scope=req  需求卡 → 退回待审/追问/待阅队列，会话落到人工决策点，旧产物另存 _旧版
    scope=task 事项   → 已完成回进行中、已终止回待处理
    全程备份 + 审计日志；不撤销派生子需求/事项，确认框里提示。
    """
    import sys
    if PIPELINE_DIR not in sys.path:
        sys.path.insert(0, PIPELINE_DIR)
    import rollback as rb
    scope = (req.get("scope") or "req").strip()
    rid = (req.get("id") or "").strip()
    if not rid:
        raise ValueError("缺少要回退的编号")
    if scope == "task":
        return rb.rollback_task(rid)
    if scope == "req":
        return rb.rollback_req(rid, _pipeline())
    raise ValueError("回退类型不对")


def handle_task_to_req(req):
    """事项「升级为需求」：带项目、分工、进度日志生成一条正式需求，走完整流水线。

    这里直接建会话（skip_intake），不再问一次「这份素材怎么处理」——
    升级动作本身就说明要干活。
    """
    tid = (req.get("task_id") or "").strip()
    if not tid:
        raise ValueError("事项编号不对")
    da = _pipeline()
    t = da.task_bridge.find_task(tid)
    if not t:
        raise ValueError("找不到这条事项")
    material = da.task_bridge.to_req_material(t)
    s = da.new_session(f"事项升级_{t.get('title', '')[:24]}.md", material,
                       async_round=True, skip_intake=True,
                       project_id=t.get("project") or "")
    # 回写关联，事项卡上能看到升级出来的需求编号
    d = load_data()
    for x in d.get("tasks", []):
        if x.get("id") == tid:
            x["upgraded_req"] = s["id"]
            x.setdefault("progress_log", []).append({
                "at": now_str(), "text": f"已升级为需求 {s['id']}，进入完整流水线"})
            break
    save_data(d)
    return {"ok": True, "id": s["id"], "task_id": tid}


def _sync_minutes_title(rid, title):
    """改标题时同步纪要正文第一行 H1，避免卡片变了、文档里还是旧名字。

    只碰第一行标题，不动正文、来源行、需求编号；找不到纪要文件就静默跳过。
    """
    try:
        s = _pipeline()._load(rid)
    except Exception:
        return False
    p = s.get("digest_path") or ""
    if not p or not os.path.isfile(p):
        return False
    try:
        with open(p, encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
        if not lines or not lines[0].startswith("# "):
            return False
        eol = "\r\n" if lines[0].endswith("\r\n") else ("\n" if lines[0].endswith("\n") else "")
        lines[0] = "# " + title + eol
        with open(p, "w", encoding="utf-8", newline="") as fh:
            fh.writelines(lines)
        s["minutes_title_synced_at"] = now_str()
        _pipeline()._save(s)
        return True
    except Exception:
        return False


def handle_req_title(req):
    """追问卡上就地改标题（需求方 17:37：一条录音生成就立刻改标题，加深记忆）。

    只改标题，不动状态、不重跑模型、不重新生成卡片。
    2026-11-18：分流卡的纪要正文 H1 同步跟着改。
    """
    rid = (req.get("id") or "").strip()
    title = (req.get("title") or "").strip()[:60]
    if not rid or not title:
        raise ValueError("编号或标题不对")
    data = load_pending()
    hit = next((x for x in data["items"] if x.get("id") == rid), None)
    # 2026-11-11 需求方：已完成的卡也要能改标题。历史卡（pr 开头）没有会话文件，
    # 只有台账里的一条展示记录，所以「找得到台账」就算合法，不再强制 REQ- 前缀。
    if hit is None and not rid.startswith("REQ-"):
        raise ValueError("没找到这条记录")
    synced = False
    if rid.startswith("REQ-"):
        da = _pipeline()
        try:
            s = da._load(rid)
        except Exception:
            s = None
        if s is not None:
            s["title"] = title
            s["title_edited_by"] = R("[[owner]]")
            s["title_edited_at"] = now_str()
            da._save(s)
            synced = _sync_minutes_title(rid, title)
    if hit is not None:
        hit["title"] = title
        if isinstance(hit.get("draft"), dict):
            hit["draft"]["title"] = title
        save_pending(data)
    return {"ok": True, "id": rid, "title": title, "minutes_synced": synced}


def handle_verify(req):
    """批阅中「核实一个细节」：只问答、不改状态、卡继续留在④待阅队列。

    2026-11-09 需求方：写文章的产出想先跟 AI 核实细节，不是归档也不是重做。
    核心逻辑在 demand_agent.verify_detail（工作台 / 飞书 / Claw 共用），
    这里只做入口校验，绝不碰 status / review / redo 字段。
    """
    rid = (req.get("id") or "").strip()
    q = (req.get("question") or "").strip()
    if not rid.startswith("REQ-"):
        raise ValueError("只能核实流水线需求的产出")
    item = next((x for x in load_pending().get("items", [])
                 if x.get("id") == rid and x.get("kind") == "approval"
                 and x.get("status") == "pending"), None)
    if item is None:
        raise ValueError("这条产出不在待阅队列里，没法核实")
    rec = _pipeline().verify_detail(rid, q, source="workbench")
    # 身份一起回给页面（2026-11-09 需求方问「这里回答我的到底是哪个 AI」）：
    # 写产出的执行器 ≠ 回答核实的助手，别让他在不知情的情况下以为在问作者。
    return {"ok": True, "q": rec["q"], "answer": rec["a"], "at": rec["at"],
            "answer_who": rec.get("answer_who", ""),
            "executor_label": rec.get("executor_label", ""),
            "same_ai": bool(rec.get("same_ai")),
            # 答复要当场弹给需求方看（2026-11-09 15:36：只写进卡片他找不到），
            # 连「依据哪几份文档」一起回，让他能判断这话可信不可信。
            "files": rec.get("files") or []}


def handle_lex_confirm(req):
    """转写词表确认卡：点「启用」把候选规则落 active，卡片归档。

    auto_ok=False 的护栏规则必须 force=True 才落，避免误点改反转写内容。
    不改转写缓存原稿（可追溯）；本次纪要不动，启用后下一次命中即生效。
    """
    cid = str(req.get("id") or "")
    rule_id = str(req.get("rule_id") or "")
    force = bool(req.get("force"))
    if not cid.startswith("LEX-") or not rule_id:
        raise ValueError("确认卡 id 或规则 id 不合法")
    data = load_pending()
    card = next((x for x in data.get("items", []) if x.get("id") == cid), None)
    if not card or card.get("kind") != "lex_confirm":
        raise ValueError("找不到这张词表确认卡")
    if card.get("status") != "pending":
        raise ValueError("这张卡已经处理过了")
    lex = _lexicon()
    if force:
        res = lex.confirm_force(rule_id)
    else:
        res = lex.set_status(rule_id, "active")
    if not res.get("ok"):
        return res
    card["status"] = "archived"
    card["review"] = {"action": "enabled" if not force else "force_enabled",
                      "at": time.strftime("%Y-%m-%d %H:%M"),
                      "note": f"已启用规则 {rule_id}", "source": "workbench"}
    with open(PENDING, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return {"ok": True, "msg": "规则已启用，下一次转写命中即生效；本次纪要未改动"}


def handle_lex_dismiss(req):
    """忽略词表确认卡：只归档，不改规则。"""
    cid = str(req.get("id") or "")
    if not cid.startswith("LEX-"):
        raise ValueError("确认卡 id 不合法")
    data = load_pending()
    card = next((x for x in data.get("items", []) if x.get("id") == cid), None)
    if not card or card.get("kind") != "lex_confirm":
        raise ValueError("找不到这张词表确认卡")
    card["status"] = "archived"
    card["review"] = {"action": "dismiss", "at": time.strftime("%Y-%m-%d %H:%M"),
                      "note": "忽略，规则保持候选", "source": "workbench"}
    with open(PENDING, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return {"ok": True}


def handle_review(req):
    """通过 / 驳回一条待审草稿"""
    rid = req.get("id")
    action = req.get("action")
    payload = req.get("payload") or {}

    # ---- 流水线条目（REQ- 编号）：直接驱动需求 agent 状态机 ----
    if rid and rid.startswith("REQ-"):
        da = _pipeline()
        s = da._load(rid)
        kind = (req.get("kind") or next(
            (x.get("kind") for x in load_pending().get("items", [])
             if x.get("id") == rid), "")) or "req_review"
        if s.get("status") not in ("ready", "待批阅"):
            raise ValueError(f"该需求当前状态是「{s.get('status')}」，不能审核")
        if kind == "approval":
            # 产出批阅：approve=批阅可以；reject=批阅意见重做
            if action == "approve":
                da.apply_feedback(rid, "", final_ok=True)
                result = "approved"
                note = "批阅通过"
            else:
                # 2026-11-10 需求方：产物多的时候可以「只重做没通过的那几份」，
                # 已经通过的不跟着返工。scope=failed 由前端按钮传进来。
                scope_failed = (payload.get("scope") or "").strip() == "failed"
                da.apply_feedback(rid,
                                  (payload.get("reason") or "").strip() or "工作台批阅：需重做",
                                  only_failed=scope_failed)
                # 2026-11-09 需求方：点「重做」后这条记录应从待阅队列消失。
                # 旧代码特意把 status 留在 pending，卡就一直挂在第④页；
                # 重做完成后 self_review 会重新推一张「新产出」卡，不会丢结果。
                result = "redoing"
                note = ("只重做未通过的产物，已通过的原样保留"
                        if scope_failed else "批阅意见已转 agent 重做")
        else:
            # 需求稿评审：approve 带分工 + 需求方补充信息；reject=驳回
            if action == "approve":
                assign = (payload.get("assign") or "").strip()
                extra = (payload.get("note") or "").strip()
                da.apply_review(rid, "通过", assignment=assign or None, note=extra,
                                project_id=(payload.get("project_id") or "").strip())
            else:
                assign, extra = "", ""
                da.apply_review(rid, "驳回", note=(payload.get("reason") or "").strip())
            result = "approved" if action == "approve" else "rejected"
            note = ((f"分工：{assign}" + (f"；补充：{extra}" if extra else "")) if action == "approve"
                    else (payload.get("reason") or "驳回"))
        # 同步工作台条目状态：重做中标 redoing（退出待阅队列），完成后由流水线推新卡
        data = load_pending()
        for x in data["items"]:
            # agent 层可能已经先把卡标成 redoing，这里仍要补写带用户意见的评审记录
            if x.get("id") == rid and x.get("status") in ("pending", "redoing"):
                x["status"] = result
                if result == "redoing":
                    x["redo_started_at"] = now_str()
                x["review"] = {"action": action, "at": now_str(),
                               "reason": payload.get("reason", "") if action == "reject" else "",
                               "note": note}
        save_pending(data)
        return {"ok": True, "status": result}

    data = load_pending()
    item = next((x for x in data["items"] if x.get("id") == rid), None)
    if item is None:
        raise ValueError("找不到该待审条目")
    if item.get("status") != "pending":
        raise ValueError("该条目已处理过")

    if action == "approve":
        draft = item.setdefault("draft", {})
        for key in ("title", "project", "iu", "due", "requirement"):
            if key in payload:
                draft[key] = payload[key]
        # 审核补充：回答「待确认问题」的答案/备注，随任务登记 + 写进分析报告
        note = (payload.get("note") or "").strip()
        ok, msg = register_from_draft(draft, note)
        if not ok:
            raise RuntimeError(f"登记失败：{msg}")
        item["status"] = "approved"
        item["review"] = {"action": "approve", "at": now_str(), "reason": "",
                          "note": note, "result": msg}
        notes = finalize_approved(item)
        item["review"]["finalize"] = notes
    elif action == "reject":
        item["status"] = "rejected"
        item["review"] = {
            "action": "reject",
            "at": now_str(),
            "reason": (payload.get("reason") or "").strip() or "未填原因",
        }
        item["review"]["finalize"] = finalize_rejected(item)
    else:
        raise ValueError("未知操作")

    save_pending(data)
    return {"ok": True, "status": item["status"]}


# ---------- 跟干活的 agent 当面聊（2026-11-25 需求方） ----------
# 场景：产出不满意时，比起写「批阅意见 → 重做」这封单向信，需求方更想开个真终端
# 跟 Codex / Claude Code 当面勾兑。这里只做两件事：开窗口、把改好的产出收回待阅卡。
# 刻意不碰需求状态机（不销卡、不改 status），避免和 watcher / exec_worker 抢写同一份 JSON。
AGENT_CHAT_CMDS = {
    "codex": r"D:\Codex CLI\codex.ps1",
    "claude": r"D:\ClaudeCode\claude.ps1",
}
AGENT_CHAT_NAMES = {"codex": "Codex CLI", "claude": "Claude Code CLI"}


def _chat_files(outdir):
    """产出目录文件清单（相对路径 / 大小 / 修改时间），跳过隐藏与备份目录。"""
    out = []
    if not os.path.isdir(outdir):
        return out
    skip = {".git", "node_modules", "__pycache__", "_备份", "_纠错备份"}
    for root, dirs, names in os.walk(outdir):
        dirs[:] = sorted(d for d in dirs if d not in skip and not d.startswith("."))
        for n in sorted(names):
            if n.startswith(".") or n.startswith("~$"):
                continue
            full = os.path.join(root, n)
            try:
                st = os.stat(full)
            except OSError:
                continue
            out.append({
                "name": os.path.relpath(full, outdir).replace("\\", "/"),
                "size": st.st_size,
                "mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)),
            })
    return out


def _chat_card(rid):
    """只认待阅队列里的产出批阅卡，别的功能不复用这个入口。"""
    if not str(rid or "").startswith("REQ-"):
        return None
    for x in load_pending().get("items", []):
        if x.get("id") == rid and x.get("kind") == "approval":
            return x
    return None


def _write_chat_brief(rid, card, outdir):
    """点「跟作者聊」时，把这条需求的完整背景落盘到产出目录，让 CLI 一进来就能读。

    2026-11-25 需求方：既然选了跟作者深聊，就默认他要认真改，得让作者在工作空间里
    读到完整背景，而不是靠他手动复制三行摘要。素材沿用需求档案的 build_exec_prompt
    （重做时喂给执行 AI 的同一份口径），另加需求方的追问回答、批阅记录、核实问答、
    逐份验收结果——这些原本只在台账/档案里，CLI 看不到。

    落盘失败绝不阻断开终端：写不了就返回错误说明，让终端照常起，页面能看见原因。
    """
    name = "_聊前背景_自动生成.md"
    path = os.path.join(outdir, name)
    ts = now_str()
    parts = [
        f"# 聊前背景 · {rid}",
        "",
        f"> 本文件由工作台在点「🗣 跟作者聊（能改）」时自动生成于 {ts}，"
        "每次点都会覆盖重写。**它是给你（执行 AI）读的背景，不是交付物，不要改动或删除它**。",
        "> 读完这份再动手。逐条原文全文见同目录 `_原始素材.md`（未经改写，必须逐条读完）。",
        "",
    ]
    errs = []
    s = None
    try:
        s = _pipeline()._load(rid)
    except Exception as e:
        errs.append(f"需求档案读取失败：{e}")
    if s is not None:
        try:
            parts += ["## 一、任务口径（重做时同一份）", "",
                      _pipeline().build_exec_prompt(s).strip(), ""]
        except Exception as e:
            errs.append(f"任务口径生成失败：{e}")
        ah = [x for x in (s.get("ask_history") or []) if isinstance(x, dict)]
        if ah:
            parts += [R("## 二、[[owner]]追问的回答（别再问第二遍）"), ""]
            for h in ah:
                qs = h.get("questions") or []
                parts.append(f"### 第 {h.get('round', '?')} 轮 · {h.get('at', '')}")
                parts.append("")
                for i, q in enumerate(qs, 1):
                    parts.append(f"{i}. 问：{q}")
                    ans = (h.get("answer") or "").strip()
                    if ans:
                        parts.append(f"   答：{ans}")
                parts.append("")
        note = str(s.get("review_note") or "").strip()
        if note:
            parts += [R("## 三、[[owner]]的批阅意见"), "", note, ""]
        issues = [x for x in (s.get("review_issues_log") or []) if isinstance(x, dict)]
        if issues:
            parts += ["### 历轮评审指出的问题", ""]
            for x in issues[-12:]:
                rnd = x.get("round", "?")
                txt = str(x.get("issues") or x.get("note") or x.get("summary") or "").strip()
                if txt:
                    parts.append(f"- 第 {rnd} 轮：{txt}")
            parts.append("")
    # 台账里才有的信息：核实问答、逐份验收、批阅轨迹。档案里没有，单独读。
    try:
        entry = next((x for x in load_pending().get("items", []) if x.get("id") == rid), None)
    except Exception as e:
        entry = None
        errs.append(f"待阅台账读取失败：{e}")
    if entry:
        vl = [x for x in (entry.get("verify_log") or []) if isinstance(x, dict)]
        if vl:
            parts += [R("## 四、[[owner]]核实过的细节（照此口径，别写回旧说法）"), ""]
            for x in vl[-8:]:
                parts.append(f"- 问：{x.get('q', '')}")
                parts.append(f"  答：{str(x.get('a', ''))[:400]}")
            parts.append("")
        ar = [x for x in (entry.get("artifact_review") or []) if isinstance(x, dict) and x.get("name")]
        if ar:
            parts += ["## 五、逐份验收结果（哪些没通过、问题在哪）", ""]
            for x in ar:
                flag = "通过" if x.get("pass") else "未通过"
                parts.append(f"- **{flag}** `{x.get('name')}`")
                for iss in (x.get("issues") or []):
                    parts.append(f"  - {iss}")
            parts.append("")
        rh = [x for x in (entry.get("review_history") or []) if isinstance(x, dict)]
        if rh:
            parts += ["## 六、批阅轨迹", ""]
            for x in rh[-10:]:
                act = x.get("action") or x.get("review") or "?"
                note = str(x.get("note") or "").strip().replace("\n", " ")[:200]
                parts.append(f"- {x.get('at', '')} · {act}" + (f"：{note}" if note else ""))
            parts.append("")
    parts += ["## 七、你现在该做什么", "",
              "1. 先读同目录 `★先看我_一页纸验收导读.md`、`_原始素材.md` 和本报告正文，"
              "对照上面「逐份验收结果」里没通过的项。",
              R("2. [[owner]]会当面告诉你具体要改什么；以他现场说的为准，本文件只是背景。"),
              "3. 改完的文件直接写回本目录；他回工作台点「收新产出」就能看到。",
              ""]
    if errs:
        parts += ["## 读取异常（背景可能不全）", ""] + [f"- {e}" for e in errs] + [""]
    text = "\n".join(parts)
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return {"ok": True, "file": name, "path": path, "chars": len(text), "errors": errs}
    except OSError as e:
        return {"ok": False, "file": name, "path": path,
                "errors": errs + [f"落盘失败：{e}"]}


def agent_chat_info(rid):
    """弹窗初始化：需求信息 + 两个 CLI 的可用状态 + 当前产出清单。"""
    card = _chat_card(rid)
    if not card:
        raise ValueError("待阅队列里找不到这张产出卡，或它不是产出批阅卡")
    outdir = str(card.get("output_dir") or "")
    agents = [{"key": k, "name": AGENT_CHAT_NAMES[k],
               "available": os.path.exists(v), "script": v}
              for k, v in AGENT_CHAT_CMDS.items()]
    log = card.get("chat_log") or []
    return {
        "ok": True,
        "rid": rid,
        "title": card.get("title") or (card.get("draft") or {}).get("title") or "",
        "output_dir": outdir,
        "dir_exists": bool(outdir and os.path.isdir(outdir)),
        "agents": agents,
        "files": _chat_files(outdir),
        "last_chat_at": str(log[-1].get("at") or "") if log else "",
    }


def agent_chat_open(rid, agent):
    """在产出目录里开一个真的交互式终端，需求方自己跟 agent 说。"""
    card = _chat_card(rid)
    if not card:
        raise ValueError("待阅队列里找不到这张产出卡")
    agent = str(agent or "codex").lower()
    script = AGENT_CHAT_CMDS.get(agent)
    if not script:
        raise ValueError("只支持 codex / claude 两种 agent")
    if not os.path.exists(script):
        raise RuntimeError(f"本机没找到 {script}，请先装好 {AGENT_CHAT_NAMES[agent]}")
    outdir = str(card.get("output_dir") or "")
    if not outdir or not os.path.isdir(outdir):
        raise RuntimeError("这张卡的产出目录不存在：" + (outdir or "未记录"))

    cmd = f"& '{script}'"
    wt = shutil.which("wt") or ""
    if not wt:
        _wt = os.path.join(os.environ.get("LOCALAPPDATA") or "",
                           "Microsoft", "WindowsApps", "wt.exe")
        wt = _wt if os.path.exists(_wt) else ""
    # 2026-11-25 需求方实测：LocalMachine 执行策略 RemoteSigned，npm 装的 codex.ps1 /
    # claude.ps1 是本地未签名脚本，被拦成 SecurityError，终端只剩光秃秃的 PS 提示符。
    # 加进程级 Bypass：只对这个新窗口生效，不改系统/用户策略，关掉即失效。
    ps = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-NoExit", "-Command"]
    if wt:
        args = [wt, "-d", outdir] + ps + [cmd]
        subprocess.Popen(args, cwd=outdir, close_fds=True)
        how = "Windows Terminal"
    else:
        # 没装 Windows Terminal 就退到独立 PowerShell 窗口，不能因为终端缺失把功能吞掉
        args = ps + [f"Set-Location -LiteralPath '{outdir}'; {cmd}"]
        subprocess.Popen(args, cwd=outdir, close_fds=True,
                         creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
        how = "独立 PowerShell 窗口"

    # 先把完整背景落盘到产出目录（在快照之前，免得收产出时把自己误报成新文件）
    brief = _write_chat_brief(rid, card, outdir)
    ts = now_str()
    # 开聊前先存一份全量文件快照：output_files 只记必读取样，拿它当基线会把老文件误报成新增
    before = {f["name"]: f["mtime"] for f in _chat_files(outdir)}
    data = load_pending()
    for x in data["items"]:
        if x.get("id") == rid:
            x["chat_files_before"] = before
            x.setdefault("chat_log", []).append(
                {"at": ts, "agent": agent, "action": "open", "how": how,
                 "brief": brief.get("file") if brief.get("ok") else "",
                 "brief_chars": brief.get("chars", 0) if brief.get("ok") else 0})
            break
    save_pending(data)
    return {"ok": True, "how": how, "agent": agent, "dir": outdir, "brief": brief}


def _chat_time_cmp(s):
    s = str(s or "").strip()
    return s + ":00" if len(s) == 16 else s


def agent_chat_submit(rid, note="", agent=""):
    """聊完点这个：重扫产出目录，把新增/改动的文件写回同一张待阅卡。"""
    data = load_pending()
    card = next((x for x in data["items"]
                 if x.get("id") == rid and x.get("kind") == "approval"), None)
    if not card:
        raise ValueError("待阅队列里找不到这张产出卡")
    outdir = str(card.get("output_dir") or "")
    if not outdir or not os.path.isdir(outdir):
        raise RuntimeError("这张卡的产出目录不存在，没法收新产出")

    files = _chat_files(outdir)
    by_name = {f["name"]: f for f in files}
    now = set(by_name)
    before = card.get("chat_files_before") or {}
    if before:
        # 正常路径：跟开终端那一刻的全量快照比，只认这轮真的新增 / 真改过
        added = sorted(n for n in now if n not in before)
        removed = sorted(n for n in before if n not in now)
        changed = sorted(n for n in now if n in before
                         and by_name[n]["mtime"] > _chat_time_cmp(before[n]))
    else:
        # 没点过「开终端」就直接收：只能拿 output_files 当粗基线，不猜改动
        old = set(str(n) for n in (card.get("output_files") or []))
        added = sorted(now - old)
        removed = sorted(old - now)
        changed = []
    note = str(note or "").strip()
    if not added and not changed and not note:
        raise ValueError("产出目录里没发现新文件，也没写说明。先在终端里让 agent 改好再收，或写一句备注。")

    ts = now_str()
    card["output_files"] = sorted(now)
    card["chat_files_before"] = {n: by_name[n]["mtime"] for n in now}
    card["chat_finished_at"] = ts
    card["chat_handoff"] = {
        "at": ts, "note": note, "agent": str(agent or ""),
        "added": added, "changed": changed, "removed": removed,
    }
    card.setdefault("chat_log", []).append(
        {"at": ts, "agent": str(agent or ""), "action": "submit"})
    save_pending(data)
    return {"ok": True, "added": added, "changed": changed,
            "removed": removed, "files": len(files)}


class Handler(SimpleHTTPRequestHandler):
    server_version = "WorkBench/2.0"

    def _send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store, must-revalidate")
        super().end_headers()

    def do_GET(self):
        p = urllib.parse.urlparse(self.path).path
        if p == "/api/ping":
            self._send_json({"ok": True, "app": APP_TAG, "port": self.server.server_address[1]})
            return
        if p == "/api/agent_chat":
            # 2026-11-25 需求方：跟干活的 agent 当面聊——弹窗初始化数据
            try:
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                rid = (q.get("id") or [""])[0]
                self._send_json(agent_chat_info(rid))
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 400)
            return
        if p == "/api/data":
            self._send_json(load_data())
            return
        if p == "/api/pending":
            self._send_json(load_pending())
            return
        if p == "/api/running":
            # 2026-11-09 需求方：「看不到后台到底有多少任务正在执行中，是 Codex 还是 DSH」
            try:
                self._send_json(read_running())
            except Exception as e:
                self._send_json({"ok": False, "error": str(e),
                                 "items": [], "summary": {}}, 500)
            return
        if p == "/api/correct_preview":
            # 2026-11-21 需求方：纠错前先预览「旧词→新词」会在三处各命中几处（只读）
            try:
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                rid = (q.get("id") or [""])[0]
                if not rid.startswith("REQ-"):
                    raise ValueError("需求编号不对")
                pairs_raw = json.loads((q.get("pairs") or ["[]"])[0])
                t = json.loads((q.get("targets") or ["{}"])[0])
                pairs = [(str(x.get("from") or "").strip(),
                          str(x.get("to") if x.get("to") is not None else ""))
                         for x in pairs_raw if isinstance(x, dict)]
                pairs = [(a, b) for a, b in pairs if a and a != b]
                if not pairs:
                    raise ValueError("至少填一条「旧词 → 新词」，且两者不能相同")
                self._send_json(correct_preview(rid, pairs, t))
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 400)
            return
        if p == "/api/correct_history":
            # 退回用：列这条需求最近的纠错备份（含每组替换词）
            try:
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                rid = (q.get("id") or [""])[0]
                if not rid.startswith("REQ-"):
                    raise ValueError("需求编号不对")
                out = _pipeline()._load(rid).get("output_dir") or ""
                base = os.path.join(out, "_纠错备份")
                rows = []
                if os.path.isdir(base):
                    for d in sorted(os.listdir(base), reverse=True):
                        if not re.fullmatch(r"\d{8}-\d{6}", d):
                            continue
                        mf = os.path.join(base, d, "meta.json")
                        if not os.path.isfile(mf):
                            continue
                        with open(mf, encoding="utf-8") as f:
                            m = json.load(f)
                        rows.append({"backup": d, "time": m.get("time", ""),
                                     "pairs": m.get("pairs", []), "stats": m.get("stats", {})})
                self._send_json({"ok": True, "history": rows[:10]})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 400)
            return
        if p == "/api/req_output":
            try:
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                rid = (q.get("id") or [""])[0]
                self._send_json(read_req_output(rid))
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 400)
            return
        if p == "/api/req_output_pdf":
            # 2026-11-18 需求方：全文弹窗里一键下载 PDF（Edge 无头打印，中文不乱码）
            try:
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                rid = (q.get("id") or [""])[0]
                data, fname = build_minutes_pdf(rid)
                base = os.path.splitext(os.path.basename(fname))[0] or "纪要"
                safe = "".join(c for c in base if c not in '\\/:*?"<>|')[:100] or "纪要"
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Content-Disposition",
                                 "attachment; filename=minutes.pdf; filename*=UTF-8''"
                                 + urllib.parse.quote(safe + ".pdf"))
                self.end_headers()
                self.wfile.write(data)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 400)
            return
        if p == "/api/req_file":
            # 2026-11-08 需求方：文档交付物给 HTML 审阅版超链接。
            # raw=1 时 .html 交付物直接以 text/html 直出（本身就是审阅版）；否则回 JSON 全文给 preview.html 渲染
            try:
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                rid = (q.get("id") or [""])[0]
                fname = (q.get("file") or [""])[0]
                raw = (q.get("raw") or [""])[0] == "1"
                j = read_req_file(rid, fname)
                if raw and j["ext"] in (".html", ".htm"):
                    data = j["content"].encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                self._send_json(j)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 400)
            return
        if p == "/api/req_sheet":
            # 2026-11-10 需求方：Excel 交付物也要能直接在网页里看（不用开 Excel）
            try:
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                rid = (q.get("id") or [""])[0]
                fname = (q.get("file") or [""])[0]
                html = read_req_sheet(rid, fname)
                data = html.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except Exception as e:
                msg = ("<meta charset='utf-8'><body style='font-family:sans-serif;"
                       f"padding:24px'>表格预览失败：{e}</body>")
                data = msg.encode("utf-8")
                self.send_response(400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            return
        if p == "/api/req_regen":
            # 2026-11-08 需求方：待阅卡没产出文件时，一键用 workbuddy 内置模型补出稿。
            # 模型出稿要几十秒，丢后台线程跑，前端靠轮询看到新产出。
            try:
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                rid = (q.get("id") or [""])[0]
                if not rid.startswith("REQ-"):
                    raise ValueError("id 不合法")
                threading.Thread(target=_regen_worker, args=(rid,),
                                 daemon=True).start()
                self._send_json({"ok": True, "started": True,
                                 "msg": "已开始补出稿（workbuddy 内置模型），完成后这里刷新可见"})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 400)
            return
        if p == "/api/req_material":
            try:
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                rid = (q.get("id") or [""])[0]
                if not rid.startswith("REQ-"):
                    raise ValueError("需求编号不对")
                self._send_json(read_req_material(rid))
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 400)
            return
        if p == "/api/pipeline_config":
            # 后台设置：读流水线 config.json 安全视图（key 打码）
            try:
                cfg = read_pipeline_config()
                self._send_json({"ok": True, "cfg": pipeline_config_view(cfg)})
            except Exception as e:
                self._send_json({"ok": False, "error": f"读取流水线配置失败：{e}"}, 500)
            return
        if p in ("/review", "/review.html"):
            self.path = "/review.html"
        if p in ("/", "/index.html"):
            self.path = "/dashboard.html"
        return super().do_GET()

    def do_POST(self):
        p = urllib.parse.urlparse(self.path).path
        if p in ("/api/agent_chat/open", "/api/agent_chat/submit"):
            # 2026-11-25 需求方：开真终端 / 收新产出回待阅
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
                rid = str(body.get("id") or "")
                if p == "/api/agent_chat/open":
                    self._send_json(agent_chat_open(rid, body.get("agent")))
                else:
                    self._send_json(agent_chat_submit(
                        rid, body.get("note", ""), body.get("agent", "")))
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 400)
            return
        if p in ("/api/correct_apply", "/api/correct_undo"):
            # 2026-11-21 需求方：纠错执行 / 一键退回
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
                rid = str(body.get("id") or "")
                if not rid.startswith("REQ-"):
                    raise ValueError("需求编号不对")
                if p == "/api/correct_apply":
                    pairs = _correct_pairs(body)
                    targets = _correct_targets(body)
                    self._send_json(correct_apply(rid, pairs, targets))
                else:
                    self._send_json(correct_undo(rid, str(body.get("backup") or "")))
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 400)
            return
        if p == "/api/pipeline_config":
            # 后台设置保存：key 留空 = 不改；白名单字段 + 原子写 + 写前备份
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
                if not isinstance(body, dict):
                    raise ValueError("payload 必须是对象")
                cfg = read_pipeline_config()
                # 1) 密钥：空 = 不改
                for k in PIPE_KEY_FIELDS:
                    v = str(body.get("keys", {}).get(k, "") or "").strip()
                    if v:
                        cfg[k] = v
                # 2) 端点：直接更新（允许清空）
                for u in PIPE_URL_FIELDS:
                    if u in body.get("urls", {}):
                        cfg[u] = str(body["urls"][u] or "").strip()
                # 3) ASR
                ap = str(body.get("asr_provider", "") or "").strip().lower()
                if ap:
                    if ap not in PIPE_ASR:
                        raise ValueError(f"asr_provider 只支持：{'/'.join(PIPE_ASR)}")
                    cfg["asr_provider"] = ap
                am = str(body.get("asr_model", "") or "").strip()
                if body.get("asr_model") is not None:
                    cfg["asr_model"] = am
                # 4) 模型角色：白名单校验
                roles_in = body.get("model_roles", {}) or {}
                mr = cfg.setdefault("model_roles", {})
                for r in PIPE_ROLES:
                    if r not in roles_in:
                        continue
                    spec = roles_in[r] or {}
                    plat = str(spec.get("platform", "") or "").strip()
                    model = str(spec.get("model", "") or "").strip()
                    if plat and plat not in PIPE_PLATFORMS:
                        raise ValueError(f"{r} 的平台 {plat} 不在支持列表")
                    if plat:
                        mr.setdefault(r, {})["platform"] = plat
                    if model:
                        mr.setdefault(r, {})["model"] = model
                # 5) 素材入口（2026-12-05）：只在 body 带 inboxes 时才覆盖，
                #    其他设置保存不会把入口列表顺手清空。
                if "inboxes" in body:
                    arr = body.get("inboxes")
                    if not isinstance(arr, list):
                        raise ValueError("inboxes 必须是数组")
                    clean, seen = [], set()
                    for it in arr:
                        if not isinstance(it, dict):
                            continue
                        p = str(it.get("path") or "").strip().strip('"')
                        if not p:
                            continue
                        p = p.rstrip("\\/")  # 同一目录别出现尾斜杠两种写法
                        if not p:
                            continue
                        if p.lower() in seen:
                            continue
                        seen.add(p.lower())
                        clean.append({"path": p,
                                      "label": (str(it.get("label") or "外部入口").strip()
                                                or "外部入口")[:20],
                                      "enabled": bool(it.get("enabled", True))})
                    cfg["extra_inboxes"] = clean
                save_pipeline_config(cfg)
                self._send_json({"ok": True,
                                 "msg": "已保存，心跳每轮自动重读配置，即刻生效",
                                 "cfg": pipeline_config_view(cfg)})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 400)
            return
        if p == "/api/save":
            try:
                n = int(self.headers.get("Content-Length", 0))
                obj = json.loads(self.rfile.read(n).decode("utf-8"))
                save_data(obj)
                self._send_json({"ok": True})
            except Exception as e:
                self._send_json({"ok": False, "error": repr(e)}, 400)
            return
        if p == "/api/answer":
            try:
                n = int(self.headers.get("Content-Length", 0))
                # 回答里可能带 base64 图片：上限 40MB，超限明确报错而不是打爆服务
                if n <= 0 or n > 40 * 1024 * 1024:
                    raise ValueError("附件太大（单次最多 40MB），请改发飞书群或微信 claw")
                req = json.loads(self.rfile.read(n).decode("utf-8"))
                self._send_json(handle_answer(req))
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 400)
            return
        if p in ("/api/lex_confirm", "/api/lex_dismiss"):
            try:
                n = int(self.headers.get("Content-Length", 0))
                if n <= 0 or n > 64 * 1024:
                    raise ValueError("请求不合法")
                fn = handle_lex_confirm if p == "/api/lex_confirm" else handle_lex_dismiss
                self._send_json(fn(json.loads(self.rfile.read(n).decode("utf-8"))))
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 400)
            return
        if p == "/api/req_title":
            try:
                n = int(self.headers.get("Content-Length", 0))
                if n <= 0 or n > 8192:
                    raise ValueError("请求不合法")
                req = json.loads(self.rfile.read(n).decode("utf-8"))
                self._send_json(handle_req_title(req))
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 400)
            return
        if p == "/api/review":
            try:
                n = int(self.headers.get("Content-Length", 0))
                req = json.loads(self.rfile.read(n).decode("utf-8"))
                self._send_json(handle_review(req))
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 400)
            return
        if p in ("/api/intake", "/api/dispatch", "/api/project_new", "/api/task_undo",
                 "/api/task_to_req", "/api/rollback"):
            try:
                n = int(self.headers.get("Content-Length", 0))
                if n <= 0 or n > 256 * 1024:
                    raise ValueError("请求不合法")
                req = json.loads(self.rfile.read(n).decode("utf-8"))
                fn = {"/api/intake": handle_intake,
                      "/api/dispatch": handle_dispatch,
                      "/api/project_new": handle_project_new,
                      "/api/task_undo": handle_task_undo,
                      "/api/task_to_req": handle_task_to_req,
                      "/api/rollback": handle_rollback}[p]
                self._send_json(fn(req))
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 400)
            return
        if p == "/api/verify":
            # 模型答复可能要几十秒；服务是 ThreadingHTTPServer，不会挡住别的请求
            try:
                n = int(self.headers.get("Content-Length", 0))
                if n <= 0 or n > 64 * 1024:
                    raise ValueError("问题太长或不合法")
                req = json.loads(self.rfile.read(n).decode("utf-8"))
                self._send_json(handle_verify(req))
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 400)
            return
        self.send_response(404)
        self.end_headers()

    def log_message(self, fmt, *args):
        msg = fmt % args
        if "POST" in msg or " 40" in msg or " 50" in msg:
            print("[http]", msg, flush=True)


def is_our_server(port):
    """端口上跑的是不是本工作台（而不是别的程序）"""
    try:
        req = urllib.request.Request(
            f"http://{HOST}:{port}/api/ping",
            headers={"Cache-Control": "no-cache"},
        )
        with urllib.request.urlopen(req, timeout=1.2) as r:
            d = json.loads(r.read().decode("utf-8"))
        return d.get("app") == APP_TAG
    except Exception:
        return False


def write_port(port):
    try:
        with open(PORT_FILE, "w", encoding="utf-8") as f:
            f.write(str(port))
    except Exception:
        pass


def open_url(url, port, no_browser):
    """等服务真正可访问后再开浏览器（多重方式兜底，并打印结果便于排查）"""
    if no_browser:
        return

    def _go():
        for _ in range(80):
            if is_our_server(port):
                break
            time.sleep(0.25)
        else:
            print("（等待服务就绪超时，未自动打开浏览器）", flush=True)
            return
        # 1) Windows start 命令：最原生，等价于双击 http 链接
        try:
            subprocess.run('start "" "' + url + '"', shell=True, timeout=10)
            print("已请求浏览器打开看板（start 命令）。", flush=True)
            return
        except Exception as e:
            print("start 命令打开失败：", repr(e), flush=True)
        # 2) os.startfile
        try:
            os.startfile(url)  # type: ignore[attr-defined]
            print("已请求浏览器打开看板（os.startfile）。", flush=True)
            return
        except Exception as e:
            print("os.startfile 打开失败：", repr(e), flush=True)
        # 3) webbrowser
        try:
            webbrowser.open(url)
            print("已请求浏览器打开看板（webbrowser）。", flush=True)
            return
        except Exception as e:
            print("webbrowser 打开失败：", repr(e), flush=True)
        print("⚠️ 自动打开浏览器均失败，请手动复制以下地址到浏览器：", flush=True)
        print("   " + url, flush=True)

    threading.Thread(target=_go, daemon=True).start()


def main():
    global BIND_HOST
    no_browser = "--no-browser" in sys.argv
    if "--lan" in sys.argv:
        BIND_HOST = "0.0.0.0"
    os.chdir(BASE)

    # 1) 已有本工作台实例在跑 -> 直接开浏览器，不重复起
    for p in range(START_PORT, START_PORT + PORT_TRY):
        if is_our_server(p):
            url = f"http://{HOST}:{p}/dashboard.html"
            print(f"看板已在运行：{url}", flush=True)
            print("（无需重复启动；如页面异常可关闭所有 python 窗口后重试）", flush=True)
            write_port(p)
            open_url(url, p, no_browser)
            return

    # 2) 找可用端口（跳过被其他程序占用的）
    httpd = None
    port = None
    for p in range(START_PORT, START_PORT + PORT_TRY):
        try:
            httpd = ThreadingHTTPServer((BIND_HOST, p), Handler)
            port = p
            break
        except OSError:
            continue
    if httpd is None:
        print(f"错误：{START_PORT}~{START_PORT + PORT_TRY - 1} 端口均被占用，无法启动。", flush=True)
        return

    url = f"http://{HOST}:{port}/dashboard.html"
    write_port(port)
    print("=" * 46, flush=True)
    print("  智能工作台看板已启动", flush=True)
    print(f"  访问地址：{url}", flush=True)
    if BIND_HOST == "0.0.0.0":
        print(f"  手机待审页：http://{lan_ip()}:{port}/review", flush=True)
    print("  保持此窗口开启（关闭即停止服务）。", flush=True)
    print("=" * 46, flush=True)
    open_url(url, port, no_browser)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止服务。", flush=True)


if __name__ == "__main__":
    main()
