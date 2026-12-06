#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""需求流水线 · 心跳脚本

扫描两个入口，发现新文件就：
  1. 读取内容，结合 context.md 上下文调模型做需求分析（负责人到底要需求方干啥）
  2. 分析报告写入 分析版\\
  3. 识别出明确需求时推工作台待审队列
  4. 需求摘要追加进 context.md（越用越懂上下文）
  5. 原始文件移入 inbox\\已处理\\（助理通道移入 <项目>\\_原始\\_已归档\\）

三个入口（2026-11-18 加飞书 Claw 语音缓存）：
  A. 本地 inbox\\ —— 需求方手动丢文件、手机 OB「待入库」同步进来的
  B. 助理通道 D:\\WorkBuddy\\Claw\\inbox\\<项目>\\_原始\\ —— 只认这一层；C. 飞书 Claw 语音缓存（Temp\feishu-media）—— 手机语音先落这里，2026-11-18 起自动接进录音投递

方案A·定死分工（2026-11-01 需求方确认）：
  Claw 只负责把原始素材落进 _原始\\，分析权归 watcher 独占。
  Claw 的分析产出（00_入口/02_拆解/05_分析/06_评估/排期图等）留在项目根目录，
  不进 _原始\\，watcher 也永远不扫，杜绝「分析成果被当成新需求再分析一遍」。

启动：双击同目录 启动心跳.bat（或 python watcher.py）
日志：watcher.log
"""

import json
from identity import R  # 身份文案脱敏层
import os
import random
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import zipfile
from datetime import datetime

import requests

import model_router

# ===================== 配置 =====================
BASE = os.path.dirname(os.path.abspath(__file__))
INBOX = os.path.join(BASE, "inbox")
DONE = os.path.join(INBOX, "已处理")
OUT = os.path.join(BASE, "分析版")
CONTEXT_MD = os.path.join(BASE, "context.md")
LOG = os.path.join(BASE, "watcher.log")

WORKBENCH = r"D:\WorkBuddy\个人工作台\workbench"
ADD_TASK = os.path.join(WORKBENCH, "add_task.py")
PUSH_PENDING = os.path.join(WORKBENCH, "push_pending.py")

# Obsidian 镜像目录（需求方要求：原始素材 + 分析报告 + 台账全部进 OB）
# 注意：OB 是单向镜像，在 OB 里手改不会回写本地，改内容请改本地那份
OB_ROOT = R(r"D:\BaiduSyncdisk\ObsidianVaults\MyVault\项目\企业AI落地\[[leader]]需求")
OB_RAW = os.path.join(OB_ROOT, "原始素材")
OB_REPORT = os.path.join(OB_ROOT, "分析报告")
OB_LEDGER = os.path.join(OB_ROOT, "台账.md")
# 录音转写原文专存（2026-11-05 需求方要求：所有录音转文本后的原文都在 OB 单独存一份）
OB_TRANSCRIPT = os.path.join(OB_ROOT, "录音转写")
# 手机端通道：手机 Obsidian 写到这里 → 百度同步回本机 → watcher 自动搬进 inbox
OB_WAIT = os.path.join(OB_ROOT, "待入库")

# 额外扫描目录（素材入口）：默认是助理（Claw）落盘目录。
# 2026-12-05 需求方：要解耦——同一台机器上再挂一个「微信/工作台转发记录」入口，
# 路径在「工作台 ⚙ 设置 → 素材入口」配置，落进 config.json 的 extra_inboxes。
# 心跳每轮重读配置，改完即生效，不用重启；下面这个常量只是「没配置过」时的兜底。
DEFAULT_EXTRA_INBOXES = [r"D:\WorkBuddy\Claw\inbox"]

# 录音投递通道（2026-11-05 新增）：桌面「录音投递.bat」打开的就是这个文件夹，
# 手机/录音笔传上来的录音直接丢这里，心跳自动搬进 inbox 走转写分析
RECORDER_INBOX = os.path.join(BASE, "录音投递")

# 飞书 Claw 语音缓存通道（2026-11-18 需求方：「手机录音经飞书 claw 发，是试过最顺的方式」）。
# 病根：飞书侧把语音下到这个 Temp 目录就停了，watcher 四个入口都扫不到。
# 11-11 / 11-13 / 11-16 每次都是 AI 会话手动 cp 才进的流水线，今天没人 cp 就卡了 3 小时。
# 现在由心跳自己接管：只收「启用后新增」的音频，首次运行把现存文件记为已看过，不翻旧账。
_FEISHU_TEMP = (os.environ.get("TEMP") or os.environ.get("TMP")
                or os.path.join(os.path.expanduser("~"), "AppData", "Local", "Temp"))
FEISHU_MEDIA_DIR = os.path.join(_FEISHU_TEMP, "feishu-media")
FEISHU_MEDIA_LEDGER = os.path.join(BASE, "飞书缓存_已接管.json")
FEISHU_MEDIA_MAX_AGE_HOURS = 24  # 超过一天没被接管的不碰（避免把飞书陈年缓存翻出来重投）

# ===== 方案A·定死分工（2026-11-01 需求方确认）=====
# Claw 只负责把「原始素材」落进 <项目>\_原始\，分析权归 watcher 独占。
# 项目其他目录（00_知识库入口、02_需求分析、06_需求评估、政策文件、附件、往来记录）
# 一律不扫——助理的分析产出不会再被当成「负责人的新需求」二次分析。
# 入库后的原始素材搬到 _原始\_已归档\（不删除，可回捞）。
RAW_DIRNAME = "_原始"
RAW_ARCHIVED = "_已归档"

# 已处理内容指纹库：按内容 md5 去重，助理重组目录/重复导出都不会二次登记
STATE = os.path.join(BASE, "processed_hashes.json")

# 模型配置：只从同目录 config.json 读。需求方 2026-11-10 14:2x 明确
# 「DeepSeek 的 key 我重新写一个，不要用电竞化酒店改造的 key」，
# 所以这里原有的跨项目备用 key 回退已彻底删除。
# 实际大模型调用现在全部走 model_router（四角色路由）；本函数只给分析报告
# 显示「模型」字段用，读不到配置就如实写「未配置」，不抛错打断写报告。
# 注：token.youtaihua.com 中转两把 key 均已欠费（insufficient_balance），2026-10-30 实测
_API_CFG = os.path.join(BASE, "config.json")


def extra_inboxes():
    """素材入口清单：[{path, label, enabled}]，每轮心跳重读配置。

    优先级：config.json 的 extra_inboxes > DEFAULT_EXTRA_INBOXES。
    配置项支持两种写法：字符串（路径，别名默认 claw）或对象 {path,label,enabled}。
    - 没配置过 → 用默认 Claw（目录不存在就跳过，保持老行为）
    - 配置过 → 严格按配置来，停用的不扫、路径失效的不扫，也不偷偷把 Claw 加回来
      （否则设置页里根本关不掉）
    """
    try:
        with open(_API_CFG, encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        cfg = {}
    raw = cfg.get("extra_inboxes")
    items = []
    if raw is None:
        items = [{"path": d, "label": "claw", "enabled": True}
                 for d in DEFAULT_EXTRA_INBOXES]
    else:
        for it in (raw if isinstance(raw, list) else []):
            if isinstance(it, str):
                it = {"path": it}
            if not isinstance(it, dict):
                continue
            p = str(it.get("path") or "").strip().strip('"')
            if not p:
                continue
            items.append({"path": p,
                          "label": str(it.get("label") or "外部入口").strip() or "外部入口",
                          "enabled": bool(it.get("enabled", True))})
    out = []
    for it in items:
        if not it["enabled"]:
            continue
        try:
            if os.path.isdir(it["path"]):
                out.append(it)
        except Exception:
            continue
    return out


def load_model_config():
    """返回 (api_url, api_key, model, 来源说明)。只供报告显示，不承担密钥下发。"""
    try:
        with open(_API_CFG, encoding="utf-8") as f:
            cfg = json.load(f)
        if cfg.get("api_key"):
            return (cfg.get("api_url") or "", cfg["api_key"],
                    cfg.get("model") or "", R("config.json（[[owner]]自配）"))
    except Exception as e:
        log(f"读取 {_API_CFG} 失败：{e}")
    return "", "", "未配置", "config.json 读取失败或缺少 api_key"

CHECK_INTERVAL = 300  # 心跳间隔（秒），需求方定的 5 分钟，可改小
SUPPORTED_EXT = (
    ".txt", ".md", ".docx", ".doc", ".pdf", ".log",
    ".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff",
    # 音频/视频：走百炼 Paraformer 转写后进正常分析流程
    ".mp3", ".m4a", ".wav", ".amr", ".3gp", ".aac",
    ".flac", ".ogg", ".opus", ".wma", ".mp4", ".mov", ".webm",
)
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff")
AUDIO_EXT = (
    ".mp3", ".m4a", ".wav", ".amr", ".3gp", ".aac",
    ".flac", ".ogg", ".opus", ".wma", ".mp4", ".mov", ".webm",
)
CONTEXT_CHARS = 3000  # 喂给模型的上下文摘要最大字符数
LOCK_PORT = 47823  # 单实例锁端口：双开会让同一条需求被分析两遍、推两条待审
_LOCK_SOCK = None

# ===== 录音转写（主：火山 Seed-ASR 2.0；回退：阿里云百炼，都带说话人分离）=====
# 主路径：火山豆包录音文件识别 2.0（0.8 元/小时），key 在 config.json 的 volcengine_asr_key。
# 回退：阿里云百炼（火山 key 未填 / 火山失败时自动接管，绝不吞件），型号由 asr_model 指定。
# 旧的百炼流程保留：getPolicy 拿上传凭证 → 传 OSS → oss:// 提交 → 轮询 → 下载结果 JSON。
BAILIAN_BASE = "https://dashscope.aliyuncs.com/api/v1"
ASR_MODEL = "paraformer-v2"   # 默认值；实际型号由 load_asr_model() 从 config.json 读
ASR_POLL_INTERVAL = 10   # 轮询间隔（秒）
ASR_TIMEOUT = 1800       # 转写超时（秒），5 小时录音一般几分钟出结果，留足余量
TRANSCRIPT_DIR = os.path.join(BASE, "_转写缓存")  # 转写稿缓存：LLM 分析失败重试时不重复计费转写

# 火山官方文档（docs.volcengine.com/docs/6561/2606791）：submit 的 audio.url 是必选，
# 只接受公网可访问的音频地址。实测百炼临时 OSS 上传后是 private（公网 GET 403），
# 不能拿来当中转；把内部会议录音传第三方临时文件床更是不允许的。
# 因此走 audio.data 本地 base64 直传：官方文档虽只列 url，但 2026-11-10 15:08 用真 key
# 实测接口接受（2.26MB 会议录音 10.7 秒出稿），不必上 TOS、不必公网地址。
# 只有「服务端拒绝」或「压完仍超 VOLC_INLINE_HARD_MB」才抛 VolcNeedsPublicUrl 回退百炼。
VOLC_ASR_SUBMIT = "https://openspeech.bytedance.com/api/v3/auc/bigmodel/submit"
VOLC_ASR_QUERY = "https://openspeech.bytedance.com/api/v3/auc/bigmodel/query"
VOLC_ASR_RESOURCE = "volc.seedasr.auc"
VOLC_INLINE_MAX_MB = 24       # 原文件超过就先用 ffmpeg 压成 32k 单声道 mp3
# 压缩后的硬上限（2026-11-10 15:1x 实测上调 40 → 90）：
#   火山官方对录音文件识别的限制是「文件 ≤512MB、时长 ≤5 小时」，不是 40MB；
#   之前 40MB 是自己的保守猜测。实测 45MB / 100MB 的 base64 请求体都直接返回
#   20000000 OK（100MB 体 7.5 秒传完），服务端不卡 body 大小。
#   32k 单声道 mp3 实测约 14MB/小时（11.7 分钟 2.7MB），90MB ≈ 6.4 小时，
#   已超过火山 5 小时的时长上限 —— 也就是「只要火山肯收，我们就能直传」，不必回退百炼。
VOLC_INLINE_HARD_MB = 90      # 压缩后仍超过（≈6 小时音频）才放弃直传，交给回退通道
VOLC_SUPPORTED_FMT = ("wav", "mp3", "ogg", "spx", "amr", "aac", "m4a")


class VolcNeedsPublicUrl(RuntimeError):
    """这条本地录音无法直传火山，需要公网音频 URL（TOS 等），交给回退通道。"""
# ========================================================

# ===== 本地 OCR（离线，不联网）=====
# rapidocr(PP-OCRv6 small) + onnxruntime + pymupdf，2026-10-31 为项目A扫描件装好。
# 实测 180dpi 约 4 秒/页；单份最多 OCR 25 页，防止一份大部头把心跳拖过周期。
OCR_DPI = 180
OCR_MAX_PAGES = 25
PDF_MIN_TEXT_CHARS = 40   # PDF 抽出的有效字符少于这个数 → 判定扫描件，转 OCR
_OCR_ENGINE = None
# ================================================


def log(msg):
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def _ocr_engine():
    """懒加载本地 OCR 引擎：只有真遇到图片/扫描件才初始化，省掉每次启动的几秒"""
    global _OCR_ENGINE
    if _OCR_ENGINE is None:
        from rapidocr import RapidOCR
        log("首次加载本地 OCR 引擎（rapidocr / PP-OCRv6 small，离线）")
        _OCR_ENGINE = RapidOCR()
    return _OCR_ENGINE


def _ocr_any(engine, data):
    r = engine(data)
    return "\n".join(str(x) for x in (r.txts or ()))


def read_image(path):
    """图片直接过本地 OCR"""
    try:
        text = _ocr_any(_ocr_engine(), path)
        log(f"OCR 图片 {os.path.basename(path)}：{len(text)} 字")
        return text
    except Exception as e:
        log(f"图片 OCR 失败 {path}：{e}")
        return ""


def read_pdf(path):
    """PDF 先抽文本层；抽不出来（扫描件）再逐页 OCR"""
    try:
        import pymupdf
    except ImportError:
        log(f"未装 pymupdf，无法解析 PDF：{path}")
        return ""
    try:
        with pymupdf.open(path) as doc:
            text = "\n".join(page.get_text() for page in doc)
            if len("".join(text.split())) >= PDF_MIN_TEXT_CHARS:
                log(f"PDF 文本层直取 {os.path.basename(path)}：{len(text)} 字")
                return text
            total = min(len(doc), OCR_MAX_PAGES)
            log(f"PDF 无文本层，转 OCR：{os.path.basename(path)}（识别 {total}/{len(doc)} 页）")
            engine = _ocr_engine()
            chunks = []
            for i in range(total):
                pix = doc[i].get_pixmap(dpi=OCR_DPI)
                chunks.append(f"\n===== 第 {i + 1} 页 =====\n{_ocr_any(engine, pix.tobytes('png'))}")
            if len(doc) > total:
                chunks.append(f"\n（原件共 {len(doc)} 页，只识别前 {total} 页）")
            return "".join(chunks).strip()
    except Exception as e:
        log(f"PDF 解析失败 {path}：{e}")
        return ""


def read_doc(path):
    """老版 .doc：借本机 Word 转纯文本；不可用就明确报错，不静默丢件"""
    try:
        import win32com.client as win32
    except ImportError:
        log(f"未装 pywin32，.doc 无法解析，请另存为 docx/pdf：{path}")
        return ""
    word = None
    try:
        word = win32.DispatchEx("Word.Application")
        word.Visible = False
        word.DisplayAlerts = 0
        doc = word.Documents.Open(os.path.abspath(path), ReadOnly=True, AddToRecentFiles=False)
        try:
            text = doc.Content.Text
        finally:
            doc.Close(False)
        log(f"Word 转换 {os.path.basename(path)}：{len(text)} 字")
        return text
    except Exception as e:
        log(f".doc 解析失败 {path}：{e}")
        return ""
    finally:
        if word is not None:
            try:
                word.Quit()
            except Exception:
                pass


def read_text(path):
    """统一读取入口：txt/md 编码兜底，docx/pdf/doc 提正文，图片走本地 OCR"""
    low = path.lower()
    if low.endswith(".pdf"):
        return read_pdf(path)
    if low.endswith(".doc"):
        return read_doc(path)
    if low.endswith(".docx"):
        try:
            with zipfile.ZipFile(path) as z:
                xml = z.read("word/document.xml").decode("utf-8", "ignore")
            # 按段落取文本，直接拼 <w:t> 会把整篇糊成一坨，模型看不懂层次
            lines = []
            for para in re.findall(r"<w:p[ >].*?</w:p>", xml, re.S):
                ts = re.findall(r"<w:t[^>]*>([^<]*)</w:t>", para)
                if ts:
                    lines.append("".join(ts))
            text = "\n".join(lines)
            return text if text.strip() else ""
        except Exception as e:
            log(f"docx 解析失败 {path}: {e}")
            return ""
    if low.endswith(IMAGE_EXT):
        return read_image(path)
    for enc in ("utf-8", "gbk"):
        try:
            with open(path, encoding=enc) as f:
                return f.read()
        except UnicodeDecodeError:
            continue
        except OSError as e:
            log(f"读取失败 {path}: {e}")
            return ""
    log(f"编码无法识别，跳过 {path}")
    return ""


def load_bailian_key():
    """从 config.json 读百炼 key（每轮重读，需求方填完保存即生效）"""
    try:
        with open(_API_CFG, encoding="utf-8") as f:
            return (json.load(f).get("bailian_api_key") or "").strip()
    except Exception:
        return ""


def load_asr_model():
    """百炼「回退通道」的转写型号（2026-11-10 改成可配置）。

    主路径已经换成火山 Seed-ASR 2.0（asr_provider=volcengine）；
    只有火山 key 没填、或火山转写失败时才会走到这里。
    config.json 的 asr_model 改一行就能切，不用动代码：
      paraformer-v2  老型号，0.288 元/小时，准确率一般
      fun-asr        新一代大模型 ASR，0.792 元/小时 ← 当前回退配置
    两个型号共用同一个百炼异步转写接口，说话人分离参数原样有效。
    """
    return model_router.asr_model()


def _fmt_ms(ms):
    """毫秒 → [mm:ss]"""
    s = int(ms // 1000)
    return f"[{s // 60:02d}:{s % 60:02d}]"


def _bailian_upload(path, api_key):
    """本地文件传到百炼临时 OSS，返回 oss:// 地址。
    流程照抄 dashscope SDK _oss_upload.py：getPolicy → OSS 表单上传 → oss://key"""
    # 1. 拿上传凭证
    r = requests.get(
        f"{BAILIAN_BASE}/uploads",
        params={"action": "getPolicy", "model": load_asr_model()},
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=30,
    )
    r.raise_for_status()
    cert = r.json().get("data") or {}
    for k in ("policy", "signature", "upload_host", "upload_dir", "oss_access_key_id"):
        if not cert.get(k):
            raise RuntimeError(f"上传凭证缺字段 {k}：{str(cert)[:200]}")
    # 2. 表单上传到 OSS（不带 Authorization，别把 key 泄给存储端）
    fname = os.path.basename(path)
    key = cert["upload_dir"] + "/" + fname
    import mimetypes
    with open(path, "rb") as fh:
        up = requests.post(
            cert["upload_host"],
            data={
                "OSSAccessKeyId": cert["oss_access_key_id"],
                "Signature": cert["signature"],
                "policy": cert["policy"],
                "key": key,
                "x-oss-object-acl": cert.get("x_oss_object_acl", "default"),
                "x-oss-forbid-overwrite": cert.get("x_oss_forbid_overwrite", "true"),
                "success_action_status": "200",
                "x-oss-content-type": mimetypes.guess_type(path)[0] or "application/octet-stream",
            },
            files={"file": (fname, fh)},
            timeout=3600,
        )
    if up.status_code != 200:
        raise RuntimeError(f"OSS 上传失败 status={up.status_code}: {up.text[:200]}")
    return "oss://" + key


def _find_transcription_url(obj):
    """递归找 transcription_url——百炼任务结果层级有嵌套，不同版本形状不一，别写死路径"""
    if isinstance(obj, dict):
        if obj.get("transcription_url"):
            return obj["transcription_url"]
        for v in obj.values():
            r = _find_transcription_url(v)
            if r:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find_transcription_url(v)
            if r:
                return r
    return None


def _bailian_transcribe(path, api_key):
    """提交转写任务并轮询到出结果，返回结果 JSON（含 transcripts）"""
    oss_url = _bailian_upload(path, api_key)
    log(f"录音已上传百炼临时 OSS：{oss_url[:80]}")
    r = requests.post(
        f"{BAILIAN_BASE}/services/audio/asr/transcription",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "X-DashScope-Async": "enable",
            "X-DashScope-OssResourceResolve": "enable",
        },
        json={
            "model": load_asr_model(),
            "input": {"file_urls": [oss_url]},
            "parameters": {
                "diarization_enabled": True,      # 说话人分离
                "disfluency_removal_enabled": True,  # 去掉嗯啊语气词
                "language_hints": ["zh", "en"],
            },
        },
        timeout=60,
    )
    r.raise_for_status()
    body = r.json()
    task_id = (body.get("output") or {}).get("task_id")
    if not task_id:
        raise RuntimeError(f"转写任务提交失败：{str(body)[:300]}")
    log(f"转写任务已提交：{task_id}")
    # 3. 轮询
    deadline = time.time() + ASR_TIMEOUT
    while time.time() < deadline:
        time.sleep(ASR_POLL_INTERVAL)
        q = requests.get(
            f"{BAILIAN_BASE}/tasks/{task_id}",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=30,
        )
        q.raise_for_status()
        out = q.json().get("output") or {}
        # 注意：字段是 task_status，不是 status
        status = out.get("task_status") or out.get("status")
        if status == "SUCCEEDED":
            url = _find_transcription_url(out)
            if not url:
                raise RuntimeError(f"转写成功但找不到 transcription_url：{str(out)[:300]}")
            # 4. 下载转写结果 JSON
            tr = requests.get(url, timeout=120)
            tr.raise_for_status()
            return tr.json()
        if status == "FAILED":
            raise RuntimeError(f"转写任务失败：{str(out.get('message') or out)[:300]}")
        log(f"转写中 status={status}，{ASR_POLL_INTERVAL}s 后再查")
    raise RuntimeError(f"转写超时（{ASR_TIMEOUT}s）")


def _transcript_to_text(data):
    """百炼结果 JSON → 带说话人标签和时间戳的文本。
    说话人1/2 是声纹自动分的编号，不代表真实身份，由后续 LLM 结合内容判断。"""
    lines = []
    for tr in data.get("transcripts", []):
        last_spk = None
        buf = []
        for sent in tr.get("sentences", []):
            spk = sent.get("speaker_id")
            text = (sent.get("text") or "").strip()
            if not text:
                continue
            if spk != last_spk and buf:
                lines.append(f"{_fmt_ms(sent.get('begin_time', 0))} 说话人{last_spk}：{''.join(buf)}")
                buf = []
            last_spk = spk
            buf.append(text)
        if buf:
            lines.append(f"说话人{last_spk}：{''.join(buf)}")
    return "\n".join(lines).strip()


# ---------------- 火山豆包录音文件识别 2.0（Seed-ASR）----------------

def load_asr_provider():
    """录音转写主路径：volcengine（默认）或 bailian，config.json 一行可切。"""
    return model_router.asr_provider()


def load_volc_asr_cfg():
    """读火山语音凭据。新版控制台一个 X-Api-Key；旧版两个值。缺则 None。
    返回只在内存里用，绝不进日志、异常或返回值之外的地方。"""
    try:
        with open(_API_CFG, encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        return None
    key = (cfg.get("volcengine_asr_key") or "").strip()
    app_id = (cfg.get("volcengine_asr_app_id") or "").strip()
    access = (cfg.get("volcengine_asr_access_key") or "").strip()
    if not key and not (app_id and access):
        return None
    return {"key": key, "app_id": app_id, "access": access}


def _volc_headers(cfg, task_id, submit=True):
    h = {
        "X-Api-Resource-Id": VOLC_ASR_RESOURCE,
        "X-Api-Request-Id": task_id,
        "Content-Type": "application/json",
    }
    if submit:
        h["X-Api-Sequence"] = "-1"   # 官方固定值
    if cfg["key"]:
        h["X-Api-Key"] = cfg["key"]
    else:
        h["X-Api-App-Key"] = cfg["app_id"]
        h["X-Api-Access-Key"] = cfg["access"]
    return h


def _cleanup_tmp(path):
    if path and os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            pass


def _volc_prepare_audio(path):
    """本地录音 → (audio 请求体, 临时文件路径或 None)。

    官方 submit 文档只列了 audio.url（公网地址）；这里用的是 audio.data（base64 直传）：
    文件不出本机、不需要额外对象存储凭据。2026-11-10 15:08 真 key 实测可用
    （2.26MB 会议录音 10.7 秒出 995 字），45MB / 100MB 请求体也都能提交成功。
    只有服务端不认、ffmpeg 不可用、或压完仍超 VOLC_INLINE_HARD_MB 才抛
    VolcNeedsPublicUrl，交给百炼回退，不吞件。
    """
    import base64
    import tempfile
    fmt = os.path.splitext(path)[1].lstrip(".").lower()
    if fmt not in VOLC_SUPPORTED_FMT:
        fmt = "mp3"
    src, tmp = path, None
    if os.path.getsize(path) / 1048576 > VOLC_INLINE_MAX_MB:
        tmp = os.path.join(tempfile.gettempdir(),
                           "volcasr_" + os.path.splitext(os.path.basename(path))[0][:40]
                           + ".mp3")
        try:
            p = subprocess.run(
                ["ffmpeg", "-y", "-loglevel", "error", "-i", path,
                 "-ac", "1", "-ar", "16000", "-b:a", "32k", tmp],
                capture_output=True, timeout=600,
            )
        except Exception as e:
            _cleanup_tmp(tmp)
            raise VolcNeedsPublicUrl(f"大文件需要本机 ffmpeg 压缩，但转码不可用：{e}")
        if p.returncode != 0 or not os.path.exists(tmp):
            _cleanup_tmp(tmp)
            raise VolcNeedsPublicUrl("大文件 ffmpeg 转码失败，需要公网音频 URL")
        src, fmt = tmp, "mp3"
    with open(src, "rb") as f:
        raw = f.read()
    if len(raw) / 1048576 > VOLC_INLINE_HARD_MB:
        _cleanup_tmp(tmp)
        raise VolcNeedsPublicUrl(
            f"压缩后仍有 {len(raw) / 1048576:.1f}MB，超过直传上限，需要公网音频 URL")
    return {"data": base64.b64encode(raw).decode("ascii"), "format": fmt}, tmp


def _volc_transcribe(path, cfg):
    """提交 + 轮询，返回火山结果 JSON。说话人分离按官方长会议推荐配 ssd_version=300。"""
    import uuid
    audio, tmp = _volc_prepare_audio(path)
    task_id = str(uuid.uuid4())
    body = {
        "user": {"uid": "erkang-workbench"},
        "audio": audio,
        "request": {
            "model_name": "bigmodel",
            "enable_speaker_info": True,
            "show_utterances": True,
            "ssd_version": "300",
            "enable_itn": True,
            "enable_punc": True,
            "enable_ddc": True,
        },
    }
    try:
        r = requests.post(VOLC_ASR_SUBMIT, headers=_volc_headers(cfg, task_id),
                          json=body, timeout=180)
        code = (r.headers.get("X-Api-Status-Code") or "").strip()
        msg = (r.headers.get("X-Api-Message") or "").strip()
        r.raise_for_status()
        if code and code != "20000000":
            if code in ("45000001", "45000151"):
                raise VolcNeedsPublicUrl(
                    "火山拒绝了本地直传（参数或格式不认），需要公网音频 URL")
            raise RuntimeError(f"火山提交任务失败 code={code} msg={msg[:120]}")
        log(f"火山转写任务已提交：{task_id}")
        deadline = time.time() + ASR_TIMEOUT
        while time.time() < deadline:
            time.sleep(ASR_POLL_INTERVAL)
            q = requests.post(VOLC_ASR_QUERY,
                             headers=_volc_headers(cfg, task_id, submit=False),
                             json={}, timeout=30)
            qcode = (q.headers.get("X-Api-Status-Code") or "").strip()
            qmsg = (q.headers.get("X-Api-Message") or "").strip()
            q.raise_for_status()
            if qcode == "20000000":
                return q.json()
            if qcode in ("20000001", "20000002"):
                log(f"火山转写中 code={qcode}，{ASR_POLL_INTERVAL}s 后再查")
                continue
            raise RuntimeError(f"火山查询失败 code={qcode} msg={qmsg[:120]}")
        raise RuntimeError(f"火山转写超时（{ASR_TIMEOUT}s）")
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _volc_result_to_text(data):
    """火山结果 JSON → 和百炼一致的「[mm:ss] 说话人N：」文本。
    说话人编号是声纹聚类结果，不代表真实身份，由后续 LLM 结合内容判断。"""
    result = data.get("result") or {}
    if isinstance(result, list):          # 文档里 result 有时是 list，有时是 dict
        result = result[0] if result else {}
    utts = result.get("utterances") or []
    lines, last_spk, buf, first_ms = [], None, [], 0
    for u in utts:
        add = u.get("additions") or {}
        spk = add.get("speaker") or u.get("speaker") or u.get("speaker_id")
        text = (u.get("text") or "").strip()
        if not text:
            continue
        if spk != last_spk and buf:
            lines.append(f"{_fmt_ms(first_ms)} 说话人{last_spk}：{''.join(buf)}")
            buf = []
        if not buf:
            first_ms = u.get("start_time", 0)
        last_spk = spk
        buf.append(text)
    if buf:
        lines.append(f"{_fmt_ms(first_ms)} 说话人{last_spk}：{''.join(buf)}")
    if not lines and result.get("text"):
        return str(result["text"]).strip()
    return "\n".join(lines).strip()


def _lexicon_text(text, name):
    """2026-11-24 需求方：新转写回填后按确认过的词表纠一遍，再进纪要。

    缓存原稿保持不动（可追溯），只把纠后文本交给下游；停用规则即可退回。
    词表模块缺失/报错不吞件，按原稿继续。
    """
    try:
        import transcript_lexicon
        new, hits = transcript_lexicon.apply_and_log(text, name)
        if hits:
            log(f"转写词表自动纠（{name}）：" + "、".join(
                f'{h["from"]}→{h["to"]}×{h["count"]}' for h in hits[:8]))
        return new
    except Exception as e:
        log(f"转写词表应用异常（按原稿继续）：{name}｜{e}")
        return text


def transcribe_audio(path):
    """音频/视频入口：转写并缓存。成功返回文本，失败返回 None（文件已移 _待人工 并弹窗）。
    缓存在 _转写缓存/<文件名>.md——LLM 分析失败文件回 inbox 重试时，不重复计费转写。"""
    name = os.path.basename(path)
    stem = os.path.splitext(name)[0]
    os.makedirs(TRANSCRIPT_DIR, exist_ok=True)
    cache = os.path.join(TRANSCRIPT_DIR, stem + ".md")
    if os.path.exists(cache):
        try:
            with open(cache, encoding="utf-8") as f:
                text = f.read().strip()
            if text:
                log(f"命中转写缓存，跳过重复转写：{name}")
                return _lexicon_text(text, name)
        except OSError:
            pass
    # 重发同一份录音但改了文件名（微信/飞书转发常改名）→ 认音频指纹，
    # 直接复用历史转写稿，不重复调百炼、不重复计费
    try:
        import audio_dedup
        reused = audio_dedup.cached_transcript(path)
        if reused:
            text, by = reused
            log(f"重发录音复用历史转写稿（{by}），跳过重复转写：{name}")
            return _lexicon_text(text, name)
    except Exception as e:
        log(f"录音重发检查异常（不影响正常转写）：{name}｜{e}")
    provider = load_asr_provider()
    bailian_key = load_bailian_key()
    volc_cfg = load_volc_asr_cfg() if provider == "volcengine" else None
    if provider == "volcengine" and not volc_cfg:
        log("火山 ASR key 未配置 → 自动回退百炼；填 config.json 的 "
            "volcengine_asr_key 后自动切回")
        provider = "bailian"
    try:
        if provider == "volcengine":
            try:
                text = _volc_result_to_text(_volc_transcribe(path, volc_cfg))
                if not text:
                    raise RuntimeError("火山转写结果为空")
                log(f"转写完成（火山 Seed-ASR 2.0）：{name} → {len(text)} 字")
            except Exception as e:
                if not bailian_key:
                    raise
                log(f"火山转写失败，自动回退百炼：{name}｜"
                    f"{type(e).__name__}: {str(e)[:160]}")
                text = _transcript_to_text(_bailian_transcribe(path, bailian_key))
                if not text:
                    raise RuntimeError("百炼回退转写结果为空")
                log(f"回退百炼转写完成：{name} → {len(text)} 字")
        else:
            if not bailian_key:
                _move_manual(path, "百炼 key 未配置")
                notify("录音待转写", f"{name}｜config.json 的 bailian_api_key 还没填，已移入 _待人工")
                return None
            text = _transcript_to_text(_bailian_transcribe(path, bailian_key))
            if not text:
                raise RuntimeError("转写结果为空")
            log(f"转写完成（百炼）：{name} → {len(text)} 字")
        with open(cache, "w", encoding="utf-8") as f:
            f.write(text)          # 缓存写原稿，纠后文本只交给下游
        return _lexicon_text(text, name)
    except Exception as e:
        log(f"转写失败：{name}｜{e}")
        _move_manual(path, str(e)[:80])
        notify("录音转写失败", f"{name}｜{str(e)[:60]}｜已移入 _待人工")
        return None


def _move_manual(path, reason):
    """转写不了不能静默吞件：移入 inbox/_待人工，等需求方处理"""
    manual = os.path.join(INBOX, "_待人工")
    os.makedirs(manual, exist_ok=True)
    dst = os.path.join(manual, os.path.basename(path))
    if os.path.exists(dst):
        stem, ext = os.path.splitext(os.path.basename(path))
        dst = os.path.join(manual, f"{stem}_{datetime.now().strftime('%H%M%S')}{ext}")
    try:
        shutil.move(path, dst)
    except Exception as e:
        log(f"移入 _待人工 失败：{path}｜{e}")
    log(f"移入 _待人工（{reason}）：{os.path.basename(path)}")


SYSTEM_PROMPT = R("""你是[[owner]]的需求分析助手。[[owner]]是[[company]]旗下「[[product]]」的产品经理，他的老大是[[leader]]（[[leader_en]]，中文名[[leader_full]]）。[[owner]]把[[leader]]发来的消息、聊天记录、录音转写文本放进 inbox，你要判断：这条信息到底是不是要[[owner]]干活、要干啥。
注意：录音转写文本里的「说话人1/说话人2」是声纹自动分离的编号，不代表真实身份，你要结合称呼、语气和内容判断哪个是[[leader]]、哪个是[[owner]]，再判断哪些事是派给[[owner]]的。

工作台背景：
- [[product]]分两条线：高校线（面向C端）、企业线（私有化部署）
- 工作台现有项目（实时列表见用户消息，登记时 project 必须从里面选）：

分析要求：
1. 用大白话，站在产品经理视角判断需求本身，不堆术语
2. 关联上下文：这条信息和之前哪些需求/项目有关，要明确指出
3. 模糊的地方必须列出「需要跟[[leader]]确认的问题」
4. **核心判断标准（[[owner]]明确）**：[[leader]]的所有活儿都是[[owner]]的活儿——[[owner]]就是给[[leader]]做落地的。所以只要内容涉及[[leader]]要推进/负责的事，一律 register=true，不要因为「[[leader]]没直接点名[[owner]]」就跳过。
5. 若[[leader]]尚未明确派工、需要[[owner]]主动跟进或等分工，title 前缀加「待确认・」，iu 用 重要不紧急；已明确要[[owner]]交付的，title 不加前缀，按紧急程度填 iu。
6. 纯通知、纯闲聊、与[[leader]]工作无关的内容，register=false。
7. 只输出 JSON，不要输出任何其他文字

JSON 字段：
{"has_requirement": true/false,
 "title": "登记标题，20字内",
 "project": "所属项目名，从现有项目里选，实在不属于就填 无项目",
 "iu": "重要且紧急/重要不紧急/紧急不重要/不重要不紧急",
 "due": "YYYY-MM-DD 或 null",
 "requirement": "[[leader]]到底要[[owner]]干啥（大白话）",
 "background": "上下文关联说明",
 "questions": ["需要跟[[leader]]确认的问题"],
 "deliverable": "预期交付物：方案/demo/报告/其他",
 "register": true/false}""")


def load_projects():
    """动态读取工作台实时项目名，登记和提问都用最新列表"""
    try:
        with open(os.path.join(WORKBENCH, "data.json"), encoding="utf-8") as f:
            names = [p.get("name", "") for p in json.load(f).get("projects", [])]
        return [n for n in names if n]
    except Exception as e:
        log(f"读取工作台项目列表失败：{e}")
        return ["无项目"]


def ask_llm(content, src_name):
    recent = ""
    try:
        with open(CONTEXT_MD, encoding="utf-8") as f:
            recent = f.read()[-CONTEXT_CHARS:]
    except OSError:
        pass
    projects = "、".join(load_projects())
    user_msg = (
        f"【工作台现有项目（project 字段只能从这里选）】\n{projects}\n\n"
        f"【上下文（近期需求与背景摘要）】\n{recent}\n\n"
        f"【本次入库信息】\n来源文件：{src_name}\n入库时间："
        f"{datetime.now().strftime('%Y-%m-%d %H:%M')}\n内容：\n{content}"
    )
    # 素材归类/摘要属于「分析员」，跟需求稿走同一条模型路由。
    # 原先这里直接吃 config.json 的主模型 glm-5.3-flash（思考关不掉），
    # 长转写稿偶发把输出预算耗光、挂到 300s；现在统一走关思考的 DeepSeek Flash。
    log("本次分析走模型路由：analyst（分析员）")
    text = model_router.chat("analyst", SYSTEM_PROMPT, user_msg, timeout=300)
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError(f"模型未返回 JSON：{text[:200]}")
    return json.loads(m.group(0))


def write_analysis(j, src_name, registered, err=""):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M")
    stem = os.path.splitext(src_name)[0]
    lines = [
        f"# 需求分析 · {stem}",
        "",
        f"**分析时间**：{ts}　**来源**：{src_name}　"
        f"**模型**：{model_router.model_name('analyst') or '未配置'}",
        "",
        R("## [[leader]]要[[owner]]干啥"),
        j.get("requirement", "（未识别出明确需求）"),
        "",
        "## 上下文关联",
        j.get("background", "（无）"),
        "",
        "## 预期交付物",
        j.get("deliverable", "（未明确）"),
        "",
        R("## 需要跟[[leader]]确认的问题"),
    ]
    # 兜底：模型偶尔把问题返回成 {"问题":…} 对象，别把 dict 串写进分析版
    qs = [(q if isinstance(q, str) else
           (str(q.get("问题") or q.get("question") or q.get("text") or "")
            if isinstance(q, dict) else str(q)))
          for q in (j.get("questions") or [])]
    qs = [q for q in qs if q]
    lines += [f"- {q}" for q in qs] if qs else ["- （无，需求明确）"]
    lines += [
        "",
        "## 工作台登记",
        f"- 状态：{registered}",
        f"- 标题：{j.get('title', '—')}",
        f"- 项目：{j.get('project', '—')}　重要紧急度：{j.get('iu', '—')}"
        f"　截止：{j.get('due') or '—'}",
    ]
    if err:
        lines += ["", f"## 异常", err]
    path = os.path.join(OUT, f"{datetime.now().strftime('%Y-%m-%d_%H%M')}_{stem}.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return path


def detect_origin(path):
    """判断文件从哪个通道进来：ob（手机待入库）/ claw（助理 _原始）/ inbox（本地）"""
    p = os.path.abspath(path).lower()
    # 助理素材搬进本地 inbox 时会带 claw_ 前缀，靠它识别来源通道
    if os.path.basename(p).startswith("claw_"):
        return "claw"
    try:
        if p.startswith(os.path.abspath(OB_WAIT).lower()):
            return "ob"
        for d in extra_inboxes():
            if p.startswith(os.path.abspath(d["path"]).lower()):
                return d["label"] or "claw"
    except Exception:
        pass
    return "inbox"


def push_lex_confirm(src_name, candidates):
    """转写命中候选词表规则 → 推一张确认卡到工作台追问队列（不阻塞转写链路）。

    卡片 kind=lex_confirm，与 REQ- 需求卡分开；status=pending，
    需求方点「启用」由工作台 /api/lex_confirm 落 active 并回写留档。
    """
    pending = os.path.join(WORKBENCH, "pending_review.json")
    if not os.path.exists(pending) or not candidates:
        return False
    try:
        with open(pending, encoding="utf-8") as f:
            d = json.load(f)
        items = d.setdefault("items", [])
        # 同一来源的未处理确认卡不重复推（重试幂等）
        if any(x.get("kind") == "lex_confirm" and x.get("status") == "pending"
               and x.get("source_file") == src_name for x in items):
            return False
        cid = "LEX-" + datetime.now().strftime("%Y%m%d%H%M%S") + \
              "".join(random.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(3))
        items.append({
            "id": cid,
            "kind": "lex_confirm",
            "status": "pending",
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "source_file": src_name,
            "origin": "pipeline",
            "title": f"转写词表待确认 · {os.path.splitext(src_name)[0]}",
            "candidates": candidates,
            "review": None,
        })
        tmp = pending + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
        os.replace(tmp, pending)
        log(f"转写词表确认卡已推工作台：{cid}（{src_name}，{len(candidates)} 条候选）")
        return True
    except Exception as e:
        log(f"转写词表确认卡推送失败（不影响转写）：{src_name}｜{e}")
        return False


def push_to_pending(j, src_name, origin="inbox"):
    """把 AI 分析草稿推进工作台待审队列（不直接登记看板）。
    返回 (是否成功, 说明文字)。"""
    if not os.path.exists(PUSH_PENDING):
        return False, "找不到 push_pending.py"
    tmp = os.path.join(BASE, "_draft_tmp.json")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(j, f, ensure_ascii=False)
        r = subprocess.run(
            [sys.executable, PUSH_PENDING, "--draft-file", tmp,
             "--source", src_name, "--origin", origin],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=60,
        )
        out = ((r.stdout or "") + (r.stderr or "")).strip()
        return r.returncode == 0, out[:160]
    except Exception as e:
        return False, f"异常：{e}"
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def register_task(j, src_name):
    cmd = [
        sys.executable, ADD_TASK, j.get("title", "需求流水线"),
        "--project", j.get("project") or "无项目",
        "--iu", j.get("iu") or "重要不紧急",
        "--progress", "需求已自动登记，待分析确认",
        "--note", f"来源：需求流水线入库（{src_name}）｜交付物：{j.get('deliverable', '未明确')}",
    ]
    due = j.get("due")
    if due:
        cmd += ["--due", str(due)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60, encoding="utf-8", errors="replace")
        ok = r.returncode == 0
        log(f"登记 {'成功' if ok else '失败'}：{j.get('title')} {r.stdout.strip()[:120]} {r.stderr.strip()[:120]}")
        return "已登记到工作台看板" if ok else f"登记失败（exit={r.returncode}）"
    except Exception as e:
        log(f"登记异常：{e}")
        return f"登记异常：{e}"


def append_context(j, src_name):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M")
    line = f"- {ts}｜{j.get('title', '未命名')}｜{j.get('requirement', '')[:80]}（来源：{src_name}）\n"
    try:
        with open(CONTEXT_MD, "a", encoding="utf-8") as f:
            f.write(line)
    except OSError as e:
        log(f"context.md 追加失败：{e}")


def move_done(src):
    os.makedirs(DONE, exist_ok=True)
    dst = os.path.join(DONE, os.path.basename(src))
    if os.path.exists(dst):
        stem, ext = os.path.splitext(os.path.basename(src))
        dst = os.path.join(DONE, f"{stem}_{datetime.now().strftime('%H%M%S')}{ext}")
    shutil.move(src, dst)


def feishu_push(text):
    """飞书群机器人推送（webhook 配在 config.json，消息自动带「流水线」关键词前缀）"""
    hook = ""
    try:
        with open(_API_CFG, encoding="utf-8") as f:
            hook = (json.load(f).get("feishu_webhook") or "").strip()
    except Exception:
        return
    if not hook:
        return
    try:
        requests.post(hook, json={"msg_type": "text",
                                  "content": {"text": "【流水线】" + text}}, timeout=10)
    except Exception as e:
        log(f"飞书推送失败：{e}")


def feishu_push_file(filepath):
    """飞书群推文件：webhook 发不了文件，走应用 bot 上传+发送（feishu_link）"""
    try:
        import feishu_link
        if feishu_link.push_file(filepath):
            return True
        feishu_push(f"（文件推送失败，请到本机查看：{filepath}）")
    except Exception as e:
        log(f"飞书文件推送失败：{e}")
        feishu_push(f"（文件推送失败，请到本机查看：{filepath}）")
    return False


def notify(title, msg):
    """双通道通知：桌面右下角弹窗 + 飞书群推送（2026-11-06 需求方要求）"""
    feishu_push(f"{title}｜{msg}")
    ps = (
        "Add-Type -AssemblyName System.Windows.Forms;"
        "Add-Type -AssemblyName System.Drawing;"
        "$n=New-Object System.Windows.Forms.NotifyIcon;"
        "$n.Icon=[System.Drawing.SystemIcons]::Information;"
        f"$n.BalloonTipTitle='{title}';"
        f"$n.BalloonTipText='{msg}';"
        "$n.Visible=$true;$n.ShowBalloonTip(15000);"
        "Start-Sleep -Seconds 8;$n.Dispose()"
    )
    try:
        import base64
        enc = base64.b64encode(ps.encode("utf-16-le")).decode()
        # PATH 里常找不到 powershell，直接按绝对路径解析
        exe = next(
            (p for p in (
                os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                             r"System32\WindowsPowerShell\v1.0\powershell.exe"),
                os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                             r"SysWOW64\WindowsPowerShell\v1.0\powershell.exe"),
            ) if os.path.exists(p)),
            "powershell.exe",
        )
        subprocess.Popen(
            [exe, "-NoProfile", "-WindowStyle", "Hidden", "-EncodedCommand", enc],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        log(f"已发送桌面通知：{title}")
    except Exception as e:
        log(f"通知发送失败：{e}")


def mirror_to_ob(content, src_name, report_path, j, registered):
    """单向镜像到 Obsidian：原始素材 + 分析报告 + 台账一行"""
    try:
        os.makedirs(OB_RAW, exist_ok=True)
        os.makedirs(OB_REPORT, exist_ok=True)
        now = datetime.now()
        base = f"{now.strftime('%Y-%m-%d_%H%M')}_{os.path.splitext(src_name)[0]}"

        raw_path = os.path.join(OB_RAW, base + ".md")
        with open(raw_path, "w", encoding="utf-8") as f:
            f.write(
                "---\n"
                f"date: {now.strftime('%Y-%m-%d %H:%M')}\n"
                f"source: {src_name}\n"
                "type: 需求流水线-原始素材\n"
                "---\n\n" + content
            )

        shutil.copy2(report_path, os.path.join(OB_REPORT, base + ".md"))

        if not os.path.exists(OB_LEDGER):
            with open(OB_LEDGER, "w", encoding="utf-8") as f:
                f.write("# 需求流水线台账\n\n> 流水线自动追加，勿手改结构；详情见「分析报告」「原始素材」\n\n")
        with open(OB_LEDGER, "a", encoding="utf-8") as f:
            f.write(
                f"- {now.strftime('%Y-%m-%d %H:%M')}｜[[{base}]]｜{j.get('title', '')}"
                f"｜{j.get('project', '')}｜{j.get('deliverable', '')}"
                f"｜截止 {j.get('due') or '—'}｜{registered}\n"
            )
        log(f"已镜像到 OB：{base}")
    except Exception as e:
        log(f"OB 镜像失败（不影响本地流程）：{e}")


def _builtin_gate(path):
    """内置转写门（2026-11-24 需求方拍板改造）：心跳扫到录音就当场进入转写闭环，
    不再排队傻等自动化。内置缓存命中仍优先用缓存；没命中就走 API 转写（豆包/火山）。
    40 分钟 timeout 配置保持原样不动，只作为历史字段保留，心跳不再等它。
    """
    try:
        import builtin_asr
    except Exception:
        return "proceed"
    if not builtin_asr.enabled():
        return "proceed"
    name = os.path.basename(path)
    st = builtin_asr.state(path)
    if st == "done":
        return "proceed"          # 自动化已回填缓存，transcribe_audio 直接命中
    if st is None:
        builtin_asr.enqueue(path)  # 留痕；转写成功后 mark_settled 会移入 _done
        log(f"录音进门，内置缓存未就绪，立即进入转写闭环：{name}")
        return "proceed"
    if st == "pending":
        log(f"排队中的录音立即进入转写闭环：{name}")
        return "proceed"
    if st == "failed":
        log(f"内置转写失败（{builtin_asr.fail_reason(path)}），走转写闭环：{name}")
        return "proceed"
    return "proceed"


def process(path):
    name = os.path.basename(path)
    is_audio = name.lower().endswith(AUDIO_EXT)
    dedup = None
    if is_audio:
        _builtin_gate(path)  # 缓存命中优先；没命中就当场走下面的 API 转写，不再等
    log(f"发现新入库：{name}")
    # 收到素材即时反馈（2026-11-05 需求方要求：收件要有回音）
    if is_audio:
        feishu_push(f"已收到录音素材：{name}，正在转写（约1-3分钟）→ 之后进入需求分析")
    else:
        feishu_push(f"已收到素材：{name}，正在解析 → 之后进入需求分析")
    if is_audio:
        content = transcribe_audio(path)
        if content is None:
            return  # 转写失败/未配 key，已移 _待人工 并弹窗
        # 内置优先队列收尾：API 兜底/缓存命中都算落定，清掉排队条目防重复回填
        try:
            import builtin_asr
            builtin_asr.mark_settled(path)
        except Exception:
            pass
        # ===== 录音重发分流（2026-11-07 需求方要求）=====
        # 老的 processed_hashes 是「处理过就一律跳过」，会把没评审过的录音也吞掉。
        # 这里先按「有没有评审过」判定：评审过的跳过，没评审过的照常加进来。
        try:
            import audio_dedup
            dedup = audio_dedup.check(path, content)
        except Exception as e:
            log(f"录音重发判定异常（按新录音正常处理）：{name}｜{e}")
        if dedup and dedup.get("action") == "skip":
            log(f"录音重发已跳过（已评审）：{name}｜{dedup['verdict']}｜{dedup['match_by']}")
            feishu_push(f"录音「{name}」重发已跳过：{dedup['verdict']}；"
                        f"不新建需求、不再推待审。"
                        f"（认出是同一份的依据：{dedup['match_by']}）")
            move_done(path)
            return
        if dedup and dedup.get("action") == "attach":
            try:
                import demand_agent
                res = demand_agent.attach_material(
                    dedup["req_id"], name, content, [dedup["reason"]])
            except Exception as e:
                res = None
                log(f"录音挂回已有需求失败（退回按新录音处理）：{name}｜{e}")
            if res is not None:
                log(f"录音重发已挂回未评审需求：{name} → {dedup['req_id']}")
                feishu_push(f"录音「{name}」没评审过，转写全文已挂回已有需求 "
                            f"{dedup['req_id']}，不重复建第二条：{dedup['verdict']}")
                move_done(path)
                return
            dedup = None  # 挂靠没成，按新录音正常入库
        # 转写命中候选词表规则 → 推确认卡到追问队列（按原稿继续走，不阻塞）
        try:
            import transcript_lexicon
            cands = transcript_lexicon.detect_candidates(content)
            if cands:
                push_lex_confirm(name, cands)
        except Exception as e:
            log(f"转写词表候选检测异常（不影响分析）：{name}｜{e}")
        # 转写稿单独留档（分析版），原始音频照常归档，方便回听核对
        # 同一文件重试时复用同一份留档名，避免分析版堆重复文件
        try:
            os.makedirs(OUT, exist_ok=True)
            tp = os.path.join(OUT, f"转写稿_{os.path.splitext(name)[0]}.md")
            if not os.path.exists(tp):
                with open(tp, "w", encoding="utf-8") as f:
                    try:
                        import builtin_asr
                        engine = builtin_asr.engine_label(path)
                    except Exception:
                        engine = "百炼 " + ASR_MODEL
                    f.write(f"# 录音转写稿 · {os.path.splitext(name)[0]}\n\n"
                            f"**来源**：{name}　**转写**：{engine}（说话人分离，编号≠真实身份）\n\n---\n\n{content}\n")
                log(f"转写稿已留档：{tp}")
            else:
                log(f"转写稿留档已存在，跳过：{tp}")
        except OSError as e:
            log(f"转写稿留档失败：{e}")
        # OB 专存：录音转写原文单独存一份（需求方 2026-11-05 要求）
        try:
            os.makedirs(OB_TRANSCRIPT, exist_ok=True)
            ob_tp = os.path.join(OB_TRANSCRIPT, f"{os.path.splitext(name)[0]}.md")
            with open(ob_tp, "w", encoding="utf-8") as f:
                f.write("---\n"
                        f"date: {datetime.now().strftime('%Y-%m-%d %H:%M')}\n"
                        f"source: {name}\n"
                        "type: 录音转写\n"
                        "---\n\n" + content + "\n")
            log(f"转写原文已存 OB：{ob_tp}")
        except OSError as e:
            log(f"转写原文存 OB 失败：{e}")
    else:
        content = read_text(path)
    if not content.strip():
        # 读不出文字不能静默归档，否则 OCR 一挂磨就把素材吞了没人知道
        try:
            size_kb = os.path.getsize(path) // 1024
        except OSError:
            size_kb = 0
        failed_dir = os.path.join(INBOX, "_待人工")
        os.makedirs(failed_dir, exist_ok=True)
        try:
            shutil.move(path, os.path.join(failed_dir, name))
        except Exception as e:
            log(f"移入 _待人工 失败：{name}｜{e}")
        log(f"读不出文字（{size_kb}KB），已移入 inbox/_待人工：{name}")
        notify("素材读不出文字", f"{name}｜{size_kb}KB｜已移到 inbox\\_待人工，请转格式或手动处理")
        return
    h = content_hash(content)
    state = _load_state()
    # 没评审过的录音要「加进来」，不能被老的「处理过就跳过」指纹库拦掉。
    # 2026-12-02 修：若音频指纹已认出是历史录音，即使重发判定误报 new，
    # 也不许绕开指纹库——否则重复建单 + 重复调 ASR 计费。
    audio_known = False
    if is_audio:
        try:
            import audio_dedup as _ad
            afp = _ad.audio_fp(path)
            if afp:
                audio_known = any(
                    afp in (r.get("audio_fps") or [])
                    for r in (_ad.load_ledger().get("records") or {}).values())
        except Exception:
            pass
    bypass_hash = bool(is_audio and dedup and dedup.get("action") == "new"
                       and not audio_known)
    if h in state and not bypass_hash:
        log(f"内容已处理过（指纹命中 {state[h]}），跳过：{name}")
        move_done(path)
        return
    if bypass_hash:
        log(f"录音未评审，重发按新素材入库（绕开旧指纹拦截）：{name}")
    # 2026-11-06 起交给需求分析 agent（状态机会话），不再走一次性分析+工作台推送
    # 防重复：claw 会把录音转写稿落 _原始（claw_*_录音转写.md），与 watcher 自己的转写
    # 是同一份录音，按主题名匹配近 24h 内已建会话，命中则跳过
    m_topic = re.match(r"claw_.+_(.+)_录音转写\.md$", name)
    if m_topic:
        topic = m_topic.group(1)
        sess_dir = os.path.join(BASE, "需求会话")
        if os.path.isdir(sess_dir):
            cutoff = time.time() - 86400
            for fn in os.listdir(sess_dir):
                if not fn.endswith(".json"):
                    continue
                if os.path.getmtime(os.path.join(sess_dir, fn)) < cutoff:
                    continue
                try:
                    s = json.load(open(os.path.join(sess_dir, fn), encoding="utf-8"))
                except Exception:
                    continue
                if topic and topic in (s.get("source_file") or ""):
                    log(f"重复素材（claw 转写稿与已建会话 {s['id']} 同主题），跳过：{name}")
                    feishu_push(f"检测到重复素材（{s['id']} 已在分析），已跳过：{name}")
                    mirror_raw_to_ob(content, name)
                    state[h] = f"{datetime.now().strftime('%Y-%m-%d %H:%M')} {name}"
                    _save_state(state)
                    move_done(path)
                    return
    # 同一批素材自动归拢（第二层防线）：分批到达 / 飞书单独发的附件，
    # 有证据就挂回已有需求，不再另起一条需求让 AI 只看到半份材料。
    attached_to = None
    # 重发的一批录音彼此是独立的会，不能因为「落盘时间近、词语撞上」被并成一条需求。
    # 同批归拢本来是给「聊天记录 + 后补附件」用的，音频默认各走各的。
    skip_batch = False
    if is_audio and dedup and dedup.get("action") == "new":
        try:
            import audio_dedup as _ad
            skip_batch = bool(_ad.load_cfg().get("keep_separate", True))
        except Exception:
            skip_batch = True
    if skip_batch:
        log(f"重发录音按独立需求处理，跳过同批挂靠：{name}")
    if not skip_batch:
        try:
            import material_batch
            hit = material_batch.find_attachable_session(name, content)
            if hit:
                import demand_agent
                s_hit, _score, why = hit
                demand_agent.attach_material(s_hit["id"], name, content, why)
                attached_to = s_hit["id"]
        except Exception as e:
            log(f"同批挂靠检查失败（退回按新需求正常处理）：{name}｜{e}")
            attached_to = None
    if not attached_to:
        try:
            import demand_agent
            demand_agent.new_session(name, content)
        except Exception as e:
            log(f"需求 agent 启动失败（文件留在 inbox 下轮重试）：{name}｜{e}")
            feishu_push(f"{name} 需求分析启动失败，下轮自动重试")
            return
    else:
        log(f"同批素材已挂靠：{name} → {attached_to}（未新建需求）")
    mirror_raw_to_ob(content, name)
    state[h] = f"{datetime.now().strftime('%Y-%m-%d %H:%M')} {name}"
    _save_state(state)
    move_done(path)
    log(f"已归档：{name} → inbox/已处理（需求会话接管）")


def mirror_raw_to_ob(content, src_name):
    """单向镜像原始素材到 OB（新流程只镜像素材，分析产物由需求 agent 管理）"""
    try:
        os.makedirs(OB_RAW, exist_ok=True)
        base = f"{datetime.now().strftime('%Y-%m-%d_%H%M')}_{os.path.splitext(src_name)[0]}"
        with open(os.path.join(OB_RAW, base + ".md"), "w", encoding="utf-8") as f:
            f.write("---\n"
                    f"date: {datetime.now().strftime('%Y-%m-%d %H:%M')}\n"
                    f"source: {src_name}\n"
                    "type: 需求流水线-原始素材\n"
                    "---\n\n" + content)
        log(f"原始素材已镜像 OB：{base}")
    except Exception as e:
        log(f"OB 原始素材镜像失败：{e}")


def pull_from_ob_wait():
    """把 OB「待入库」目录里的手机端笔记搬进本地 inbox（手机 → 百度同步 → 本机）"""
    if not os.path.isdir(OB_WAIT):
        return
    for name in sorted(os.listdir(OB_WAIT)):
        p = os.path.join(OB_WAIT, name)
        if not os.path.isfile(p) or name.startswith(".") or name.startswith("~"):
            continue
        if not name.lower().endswith(SUPPORTED_EXT):
            continue
        # 手机通道的音频不读内容，原样搬进 inbox 交给转写流程
        if name.lower().endswith(AUDIO_EXT):
            dst = os.path.join(INBOX, name)
            if os.path.exists(dst):
                stem, ext = os.path.splitext(name)
                dst = os.path.join(INBOX, f"{stem}_{datetime.now().strftime('%H%M%S')}{ext}")
            try:
                shutil.move(p, dst)
                log(f"手机通道接收到音频：{name}")
            except Exception as e:
                log(f"手机通道音频搬运失败 {name}：{e}")
            continue
        try:
            text = read_text(p)
            if not text.strip():
                continue
            if name.lower().endswith(".docx"):
                name = os.path.splitext(name)[0] + ".txt"
            dst = os.path.join(INBOX, name)
            with open(dst, "w", encoding="utf-8") as f:
                f.write(text)
            os.remove(p)  # 内容已进 inbox，镜像时会重新生成「原始素材」，不留重复
            log(f"手机通道接收到：{name}")
        except Exception as e:
            log(f"手机通道搬运失败 {name}：{e}")


def _load_state():
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_state(s):
    try:
        with open(STATE, "w", encoding="utf-8") as f:
            json.dump(s, f, ensure_ascii=False, indent=1)
    except Exception as e:
        log(f"指纹库写入失败：{e}")


def content_hash(text):
    import hashlib
    norm = "".join(text.split())  # 忽略空白差异
    return hashlib.md5(norm.encode("utf-8")).hexdigest()


def pull_from_extra():
    """方案A·定死分工：Claw 只落原始素材，watcher 独占分析。

    只扫 <项目>\\_原始\\ 下的 txt/md/docx/log（递归，跳过 _已归档\\）；
    项目根目录下的 00_/02_/05_/06_ 等分析产出、政策文件、附件、往来记录一律不碰。
    同一主题的整理版 + 原文会合并成一份入库，避免重复登记。
    """
    for item in extra_inboxes():
        src_dir = item["path"]
        if not os.path.isdir(src_dir):
            continue
        for proj in sorted(os.listdir(src_dir)):
            proj_path = os.path.join(src_dir, proj)
            if proj.startswith(".") or not os.path.isdir(proj_path):
                continue
            raw_root = os.path.join(proj_path, RAW_DIRNAME)
            if not os.path.isdir(raw_root):
                continue
            groups = {}
            for root, dirs, files in os.walk(raw_root):
                dirs[:] = [d for d in dirs if d != RAW_ARCHIVED and not d.startswith(".")]
                for name in sorted(files):
                    if name.startswith("~") or not name.lower().endswith(SUPPORTED_EXT):
                        continue
                    # 音频/视频不进文本合并组：原样搬进 inbox 走转写流程
                    #（2026-11-05 修：之前 read_text 读二进制返回空，音频被误扫进 _待人工）
                    if name.lower().endswith(AUDIO_EXT):
                        dst = os.path.join(INBOX, name)
                        if os.path.exists(dst):
                            stem, ext = os.path.splitext(name)
                            dst = os.path.join(INBOX, f"{stem}_{datetime.now().strftime('%H%M%S')}{ext}")
                        try:
                            shutil.move(os.path.join(root, name), dst)
                            log(f"助理音频接入：{proj}/{name}")
                        except Exception as e:
                            log(f"助理音频搬运失败 {proj}/{name}：{e}")
                        continue
                    key = re.sub(r"(聊天记录原文|聊天记录|_整理版|_原始包|_OCR全文|_OCR)$", "",
                                 os.path.splitext(name)[0]).strip("_")
                    # 飞书落盘文件名带 日期_时分秒_ 前缀，一并去掉，素材名才干净
                    key = re.sub(r"^\d{4}-\d{2}-\d{2}[_\s]*(\d{6}[_\s]*)?",
                                 "", key).strip("_") or "未命名"
                    groups.setdefault(key, []).append(os.path.join(root, name))

            # ===== 同一批素材自动归拢（2026-11-07，需求方需求）=====
            # 需求方一次发来的「聊天记录 + 批复截图」会因文件名不同被拆成多条需求，
            # 写纪要的那条拿不到批复正文。有可核对证据才合并：共享主题词 /
            # 正文直接引用 / 主文档+附件搭配且落盘相邻。只靠「时间接近」不合并。
            merged_keys = set()
            try:
                import material_batch
                mbcfg = material_batch.load_cfg()
                if mbcfg.get("enabled", True) and len(groups) > 1:
                    items = []
                    for gkey, gpaths in groups.items():
                        names = [os.path.basename(p) for p in gpaths]
                        main_name = next(
                            (n for n in names if material_batch.kind_of(n) == "main"), names[0])
                        txt = ""
                        for p in gpaths:
                            if p.lower().endswith((".md", ".txt", ".log")):
                                try:
                                    txt += (read_text(p) or "")[:4000]
                                except Exception:
                                    pass
                        try:
                            mt = min(os.path.getmtime(p) for p in gpaths)
                        except OSError:
                            mt = time.time()
                        items.append({"name": main_name, "text": txt, "mtime": mt,
                                      "project": proj, "paths": gpaths, "key": gkey})
                    for batch in material_batch.group_batches(items, mbcfg):
                        if len(batch) < 2:
                            continue
                        all_paths = [p for it in batch for p in it["paths"]]
                        parts = []
                        for p in sorted(all_paths, key=lambda x: (
                                0 if x.lower().endswith((".md", ".txt", ".log")) else 1, x)):
                            try:
                                t = read_text(p)
                            except Exception as e:
                                log(f"同批素材读取失败 {os.path.basename(p)}：{e}")
                                continue
                            if t and t.strip():
                                parts.append({"name": os.path.basename(p), "text": t,
                                              "mtime": os.path.getmtime(p), "project": proj})
                        if len(parts) < 2:
                            continue
                        reasons = []
                        for i in range(len(batch) - 1):
                            _, rs = material_batch.evidence(batch[i], batch[i + 1], mbcfg)
                            reasons.extend(rs)
                        bid = material_batch.new_batch_id(
                            proj + "|" + "|".join(it["key"] for it in batch))
                        body, report = material_batch.build_merged_material(
                            parts, bid, reasons, mbcfg)
                        dst = os.path.join(INBOX, f"claw_{proj}_同批_{bid}.md")
                        if os.path.exists(dst):
                            continue
                        with open(dst, "w", encoding="utf-8") as f:
                            f.write(body)
                        archive_raw(all_paths)
                        merged_keys.update(it["key"] for it in batch)
                        log(f"同批素材归拢：{proj}｜{bid}｜{len(parts)} 份 → "
                            f"{os.path.basename(dst)}｜配对销账 {report['paired']} 处｜"
                            f"未确认占位符 {report['unpaired_placeholders']} 个")
                        material_batch.log_batch({
                            "action": "入库前跨文件归拢", "batch_id": bid,
                            "target": os.path.basename(dst), "project": proj,
                            "files": "、".join(os.path.basename(p) for p in all_paths),
                            "reasons": reasons[:6], "report": report})
                        feishu_push(
                            f"检测到同一批素材共 {len(parts)} 份，已归拢成一条需求再分析"
                            f"（批次 {bid}）：{'、'.join(os.path.basename(p) for p in all_paths)[:180]}\n"
                            f"可核对配对 {report['paired']} 处；仍有 "
                            f"{report['unpaired_placeholders']} 个附件占位符无法确认对应关系，"
                            f"未替你猜。")
            except Exception as e:
                log(f"同批归拢预处理失败（不影响单份素材正常入库）：{e}")

            for key, paths in groups.items():
                if key in merged_keys:
                    continue
                dst = os.path.join(INBOX, f"claw_{proj}_{key}.md")
                if os.path.exists(dst):
                    archive_raw(paths)  # 同名已入过库，源文件归档，靠内容指纹兜底
                    continue
                # 2026-11-07 修：原逻辑「同组只要有 md/txt 就跳过所有 pdf/doc」，
                # 会把聊天记录里提到的批复 PDF 正文直接丢掉——需求方质疑的正是这个。
                # 现在只有「这份 PDF 自己带着 _OCR全文/_整理版」才跳过；聊天记录不算它的文字版。
                def _own_text_ver(pdf_path):
                    stem = os.path.splitext(os.path.basename(pdf_path))[0]
                    return any(
                        q.lower().endswith((".md", ".txt"))
                        and stem in os.path.splitext(os.path.basename(q))[0]
                        and re.search(r"(_OCR全文|_整理版|_OCR)", os.path.basename(q))
                        for q in paths)
                texts = []
                for p in sorted(paths, key=lambda x: (0 if x.lower().endswith((".md", ".txt")) else 1, x)):
                    if p.lower().endswith((".pdf", ".doc", ".docx")) and _own_text_ver(p):
                        continue
                    t = read_text(p)
                    if t.strip():
                        texts.append((os.path.basename(p), t))
                if not texts:
                    # 一个都读不出来（OCR/格式不支持）：移进 _待人工 并报一次，别每轮无声重试
                    manual = os.path.join(raw_root, "_待人工")
                    os.makedirs(manual, exist_ok=True)
                    moved = []
                    for p in paths:
                        try:
                            shutil.move(p, os.path.join(manual, os.path.basename(p)))
                            moved.append(os.path.basename(p))
                        except Exception:
                            pass
                    if moved:
                        log(f"读不出文字，移入 _原始/_待人工：{proj}/{key}｜{moved}")
                        notify("素材读不出文字", f"{proj}｜{'、'.join(moved)[:60]}｜已移到 _原始\\_待人工")
                    continue
                body = ""
                for i, (name, t) in enumerate(texts):
                    head = f"\n\n---\n\n## 附：{name}\n\n" if i else ""
                    # 附件实体（PDF/图片等）确实读出正文时留个标记，
                    # 让 demand_agent.material_gap 知道这份附件不是「只有文件名」
                    if name.lower().endswith((".pdf", ".doc", ".docx", ".jpg", ".jpeg",
                                             ".png", ".webp", ".bmp", ".tif", ".tiff")):
                        head += f"【附件正文·已读取】{name}\n\n"
                    body += head + t
                try:
                    with open(dst, "w", encoding="utf-8") as f:
                        f.write(body)
                    archive_raw(paths)
                    log(f"助理原始素材接入：{proj}/{key}（合并 {len(texts)} 份）→ {os.path.basename(dst)}")
                except Exception as e:
                    log(f"助理原始素材搬运失败 {proj}/{key}：{e}")


def archive_raw(paths):
    """把已入库的原始素材搬进 _原始\\_已归档\\：不删除，出问题可回捞"""
    for p in paths:
        try:
            root = os.path.dirname(os.path.abspath(p))
            while os.path.basename(root) != RAW_DIRNAME and os.path.dirname(root) != root:
                root = os.path.dirname(root)
            done = os.path.join(root, RAW_ARCHIVED)
            os.makedirs(done, exist_ok=True)
            dst = os.path.join(done, os.path.basename(p))
            if os.path.exists(dst):
                stem, ext = os.path.splitext(os.path.basename(p))
                dst = os.path.join(done, f"{stem}_{datetime.now().strftime('%H%M%S')}{ext}")
            shutil.move(p, dst)
        except Exception as e:
            log(f"原始素材归档失败 {p}：{e}")


def pull_from_feishu_media():
    """飞书 Claw 语音缓存 → 录音投递（2026-11-18 根治手动 cp）。

    以前手机经飞书发录音，文件只落在 Temp/feishu-media，四个入口都扫不到；
    每次都是人在会话里手动 cp 才进流水线。现在心跳每轮自己接管：
    - 首次运行：把缓存里现存文件全部记为「已看过」，不翻旧账、不重复入库；
    - 之后只接管新出现的音频（mtime 在 24h 内），复制到录音投递；
    - 原件保留在缓存（飞书客户端可能还要用），靠台账去重。
    """
    if not os.path.isdir(FEISHU_MEDIA_DIR):
        return
    ledger = {}
    try:
        if os.path.isfile(FEISHU_MEDIA_LEDGER):
            with open(FEISHU_MEDIA_LEDGER, encoding="utf-8") as f:
                ledger = json.load(f) or {}
    except Exception as e:
        log(f"飞书语音缓存台账读取失败，本轮跳过：{e}")
        return
    first_run = not os.path.isfile(FEISHU_MEDIA_LEDGER)
    now = time.time()
    os.makedirs(RECORDER_INBOX, exist_ok=True)
    changed = False
    for name in sorted(os.listdir(FEISHU_MEDIA_DIR)):
        p = os.path.join(FEISHU_MEDIA_DIR, name)
        if not os.path.isfile(p) or name.startswith((".", "~", "_")):
            continue
        if not name.lower().endswith(AUDIO_EXT):
            continue
        try:
            st = os.stat(p)
        except OSError:
            continue
        key = f"{name}|{int(st.st_mtime)}|{st.st_size}"
        if first_run or key in ledger:
            if first_run:
                ledger[key] = {"seen_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
                changed = True
            continue
        if now - st.st_mtime > FEISHU_MEDIA_MAX_AGE_HOURS * 3600:
            ledger[key] = {"skipped": "超过接管时限", "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
            changed = True
            continue
        stamp = datetime.fromtimestamp(st.st_mtime).strftime("%Y%m%d_%H%M%S")
        dst_name = f"飞书_{stamp}_{name}"
        dst = os.path.join(RECORDER_INBOX, dst_name)
        try:
            shutil.copy2(p, dst)   # 不删原件：飞书客户端可能还要回听
            ledger[key] = {"taken": dst_name, "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
            changed = True
            log(f"飞书语音缓存接管：{name} → 录音投递/{dst_name}")
        except Exception as e:
            log(f"飞书语音缓存接管失败 {name}：{e}")
    if changed:
        try:
            tmp = FEISHU_MEDIA_LEDGER + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(ledger, f, ensure_ascii=False, indent=2)
            os.replace(tmp, FEISHU_MEDIA_LEDGER)
        except Exception as e:
            log(f"飞书语音缓存台账写入失败：{e}")


def pull_from_recorder():
    """录音投递通道：把 录音投递\\ 里的文件原样搬进 inbox（不读内容，音频交给转写流程）"""
    if not os.path.isdir(RECORDER_INBOX):
        return
    for name in sorted(os.listdir(RECORDER_INBOX)):
        p = os.path.join(RECORDER_INBOX, name)
        if not os.path.isfile(p) or name.startswith(".") or name.startswith("~"):
            continue
        dst = os.path.join(INBOX, name)
        if os.path.exists(dst):
            stem, ext = os.path.splitext(name)
            dst = os.path.join(INBOX, f"{stem}_{datetime.now().strftime('%H%M%S')}{ext}")
        try:
            shutil.move(p, dst)
            log(f"录音投递接收到：{name}")
        except Exception as e:
            log(f"录音投递搬运失败 {name}：{e}")


ANSWER_DIR = r"D:\WorkBuddy\Claw\需求答复"  # claw 落需求方的回答/评审/批阅指令

def pull_answers():
    """需求答复通道：claw 落盘需求方的指令，第一行格式「REQ编号|动作|内容」。
    动作：回答 / 评审通过 / 评审驳回 / 批阅可以 / 批阅意见 / 核实（2026-11-09 新增）"""
    if not os.path.isdir(ANSWER_DIR):
        return
    for name in sorted(os.listdir(ANSWER_DIR)):
        p = os.path.join(ANSWER_DIR, name)
        if not os.path.isfile(p) or name.startswith(".") or name.startswith("~"):
            continue
        try:
            text = open(p, encoding="utf-8", errors="replace").read().strip()
        except OSError as e:
            log(f"需求答复读取失败 {name}：{e}")
            continue
        done_dir = os.path.join(ANSWER_DIR, "已处理")
        os.makedirs(done_dir, exist_ok=True)
        try:
            shutil.move(p, os.path.join(done_dir, name))
        except Exception as e:
            log(f"需求答复归档失败 {name}：{e}")
            continue
        first = text.split("\n", 1)[0].strip()
        body = text.split("\n", 1)[1].strip() if "\n" in text else ""
        parts = [x.strip() for x in first.split("|")]
        if len(parts) < 2 or not parts[0].startswith("REQ-"):
            log(f"需求答复格式不识别：{name}")
            feishu_push(f"需求答复格式不识别：{name}｜第一行需为「REQ编号|动作|内容」")
            continue
        req_id, action = parts[0], parts[1]
        arg = parts[2] if len(parts) > 2 else ""
        executor = parts[3] if len(parts) > 3 else "codex"
        proj = parts[4] if len(parts) > 4 else ""
        import demand_agent
        try:
            if action == "回答":
                src = "feishu" if name.startswith("feishu_") else "claw"
                demand_agent.apply_answer(req_id, body or arg, source=src)
            elif action == "进门判定":
                # 群里简码：归档出纪要 / 转需求。混合处置只能在工作台勾选片段。
                doc = parts[3] if len(parts) > 3 and parts[3] else "summary"
                demand_agent.apply_intake(
                    req_id, {"route": arg, "doc_kind": doc},
                    source="feishu")
            elif action == "执行回答":
                demand_agent.apply_exec_answer(req_id, body or arg, source="feishu")
            elif action == "评审通过":
                demand_agent.apply_review(req_id, "通过", assignment=(arg or None),
                                          executor=executor, project_id=proj)
            elif action == "评审驳回":
                demand_agent.apply_review(req_id, "驳回")
            elif action == "批阅可以":
                demand_agent.apply_feedback(req_id, "", final_ok=True)
            elif action == "批阅意见":
                demand_agent.apply_feedback(req_id, body or arg)
            elif action in ("核实", "核实细节"):
                # 2026-11-09 需求方：问清文章细节再决定，不归档也不重做
                src = "feishu" if name.startswith("feishu_") else "claw"
                rec = demand_agent.verify_detail(req_id, body or arg, source=src)
                feishu_push(
                    f"【{req_id} 核实答复】\n问：{rec['q']}\n答：{rec['a']}\n\n"
                    f"谁答的：{rec.get('answer_who') or '内置核实助手'}"
                    f"（这份产出由 {rec.get('executor_label') or '未记录的执行器'} 完成）。\n"
                    "（只是核实，产出仍在④待阅队列；确认后再回「批阅可以」或「批阅意见」）")
            else:
                feishu_push(f"需求答复动作不识别：{action}（{name}）")
        except FileNotFoundError:
            feishu_push(f"找不到需求会话 {req_id}（{name}）")
        except Exception as e:
            log(f"需求答复处理失败 {name}：{e}")
            feishu_push(f"需求答复处理失败 {name}：{e}")


def retry_stuck_analyzing():
    """analyzing 卡住超过 10 分钟（如 LLM 超时后没人管）→ 自动续跑一轮。

    每轮最多捞 2 条：批量录音一次进来时，续跑也会调模型，
    全捞会把本轮扫描堵死，飞书指令没人接。
    """
    sess_dir = os.path.join(BASE, "需求会话")
    if not os.path.isdir(sess_dir):
        return
    cutoff = time.time() - 600
    done = 0
    for fn in os.listdir(sess_dir):
        if done >= 2:
            break
        if not fn.endswith(".json"):
            continue
        p = os.path.join(sess_dir, fn)
        try:
            if os.path.getmtime(p) > cutoff:
                continue
            s = json.load(open(p, encoding="utf-8"))
        except Exception:
            continue
        if s.get("status") != "analyzing":
            continue
        # 2026-11-12 进门免判定：intake_pending = 出纪要失败等需求方重试，不是「卡住」。
        if s.get("intake_pending"):
            continue
        # dispatch_pending 分两种：纪要已出=等需求方分流（不是卡住，绝不能续跑
        # 需求分析绕过分流卡）；纪要没出=出稿 worker 可能死了，补拉一个。
        if s.get("dispatch_pending"):
            if s.get("digest_path"):
                continue
            try:
                import demand_agent
                log(f"{s['id']} 出纪要卡住超10分钟，补拉 worker")
                demand_agent._start_analysis_worker(s["id"])
                done += 1
            except Exception as e:
                log(f"{s['id']} 补拉出纪要 worker 失败：{e}")
            continue
        try:
            import demand_agent
            log(f"{s['id']} analyzing 卡住超10分钟，自动续跑")
            demand_agent._run_round(s)
            done += 1
        except Exception as e:
            log(f"{s['id']} 自动续跑失败：{e}")


def retry_stuck_executing():
    """executing/self_review 卡住超 30 分钟 → 拉独立 worker 补跑。

    场景：心跳或工作台服务被重启，早期 daemon 线程被杀，会话永远卡在执行中。
    2026-11-07 后派发已改为独立进程，这里只作兜底。
    """
    sess_dir = os.path.join(BASE, "需求会话")
    if not os.path.isdir(sess_dir):
        return
    cutoff = time.time() - 1800
    for fn in os.listdir(sess_dir):
        if not fn.endswith(".json"):
            continue
        p = os.path.join(sess_dir, fn)
        try:
            if os.path.getmtime(p) > cutoff:
                continue
            s = json.load(open(p, encoding="utf-8"))
        except Exception:
            continue
        if s.get("status") not in ("executing", "self_review"):
            continue
        last = s.get("respawn_at", 0)
        if last and time.time() - last < 1800:
            continue
        try:
            import demand_agent
            out_dir = s.get("output_dir") or ""
            if not out_dir or not os.path.isdir(out_dir):
                continue
            mode = "exec" if s["status"] == "executing" else "review"
            s["respawn_at"] = time.time()
            demand_agent._save(s)
            demand_agent._start_worker(s["id"], out_dir, mode)
            log(f"{s['id']} {s['status']} 卡住超30分钟，独立 worker 自动补跑（{mode}）")
        except Exception as e:
            log(f"{s['id']} 自动补跑失败：{e}")


def _audio_needs_asr(p):
    """这份音频要不要真调百炼？命中历史转写稿（原名或音频指纹）就不用"""
    stem = os.path.splitext(os.path.basename(p))[0]
    if os.path.exists(os.path.join(TRANSCRIPT_DIR, stem + ".md")):
        return False
    try:
        import audio_dedup
        return audio_dedup.cached_transcript(p) is None
    except Exception:
        return True


def resolve_stale_exec_asks():
    """执行追问超时兜底：超过 30 分钟没答 → 按最保守假设继续，绝不把单子挂死。

    起独立 worker 续跑，不阻塞心跳主循环；同一条只触发一次。
    """
    sess_dir = os.path.join(BASE, "需求会话")
    if not os.path.isdir(sess_dir):
        return
    try:
        import demand_agent
        import exec_ask
    except Exception:
        return
    for fn in os.listdir(sess_dir):
        if not fn.endswith(".json"):
            continue
        p = os.path.join(sess_dir, fn)
        try:
            s = json.load(open(p, encoding="utf-8"))
        except Exception:
            continue
        if not s.get("exec_ask_at") or s.get("exec_ask_timeout_started"):
            continue
        if not exec_ask.is_stale(s):
            continue
        s["exec_ask_timeout_started"] = True
        s["exec_ask_round"] = exec_ask.MAX_EXEC_ASKS  # 超时后不许再举手，防循环
        try:
            demand_agent._save(s)
        except Exception:
            continue
        try:
            import subprocess
            flags = 0x08000000 | 0x00000200
            subprocess.Popen(
                [sys.executable, os.path.join(BASE, "exec_worker.py"),
                 s["id"], "execask"],
                cwd=BASE, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                close_fds=True, creationflags=flags)
            log(f"{s['id']} 执行追问超时，已拉起独立 worker 按最保守口径继续")
        except Exception as e:
            log(f"{s['id']} 执行追问超时续跑失败：{e}")


def scan_once():
    retry_stuck_analyzing()
    retry_stuck_executing()
    resolve_stale_exec_asks()
    pull_answers()
    pull_from_feishu_media()   # 手机飞书语音：先接进录音投递，本轮就能被 pull_from_recorder 搬走
    pull_from_recorder()
    pull_from_ob_wait()
    pull_from_extra()
    # 一次投十几份录音时，真要调转写的分批做：否则一轮串行转写几十分钟，
    # pull_answers（飞书指令）和状态推进全被堵在后面没人接。
    try:
        import audio_dedup
        cap = int(audio_dedup.load_cfg().get("max_per_tick", 2))
    except Exception:
        cap = 2
    budget, deferred = cap, 0
    for name in sorted(os.listdir(INBOX)):
        p = os.path.join(INBOX, name)
        if not os.path.isfile(p):
            continue
        if name.startswith("~") or not name.lower().endswith(SUPPORTED_EXT):
            continue
        if name.lower().endswith(AUDIO_EXT) and _audio_needs_asr(p):
            # 2026-11-24：pending 不再跳过，心跳扫到就当场转写；每轮限额只防指令通道被堵
            if budget <= 0:
                deferred += 1
                continue
            budget -= 1
        process(p)
    if deferred:
        log(f"本轮 {deferred} 份新录音排队等下轮转写（每轮最多 {cap} 份，不阻塞指令通道）")


def acquire_single_instance():
    """单实例锁：占用本地端口，拿不到说明已有心跳在跑，直接退出。
    防的是「双击两次 / 自启+手动」双开——双开会把同一条需求分析两遍、推两条待审。"""
    global _LOCK_SOCK
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", LOCK_PORT))
        s.listen(1)
        _LOCK_SOCK = s
        return True
    except OSError:
        try:
            s.close()
        except OSError:
            pass
        return False


def main():
    os.makedirs(INBOX, exist_ok=True)
    os.makedirs(OUT, exist_ok=True)
    if not acquire_single_instance():
        msg = f"已有心跳在运行（本地端口 {LOCK_PORT} 被占用），本进程退出，不重复分析"
        log(msg)
        print(msg)
        return
    log(f"心跳启动，每 {CHECK_INTERVAL} 秒扫描 {INBOX}")
    # 飞书长连接守护（阶段2「进」方向）：群里@机器人/单聊的消息 → 需求答复通道
    try:
        import feishu_link
        threading.Thread(target=feishu_link.start, daemon=True).start()
        log("飞书长连接守护已启动（群消息 → 需求答复）")
    except Exception as e:
        log(f"飞书长连接守护启动失败（不影响心跳）：{e}")
    while True:
        try:
            scan_once()
        except Exception as e:
            log(f"本轮扫描异常：{e}")
        time.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    main()
