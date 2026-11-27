#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""四角色模型路由（2026-11-10 需求方定）

一句话：把「谁在干活」和「用哪家的哪个模型、哪把 key」分开。
调用方只声明自己是哪个角色；型号、接口地址、密钥、关思考写法全部收在这一个
文件里，型号写在 config.json 的 model_roles，不散到四个函数里去。

四个角色（国产平替对位，2026-11-10 14:2x 需求方再调整）：
  analyst  分析员｜追问 / 需求稿 / 素材归类 → DeepSeek V4.1 Flash（deepseek-flash）
  reviewer 评审员｜按验收标准自检        → Kimi K3.1 Pro（kimi-k3.1-pro）
  writer   写手  ｜内置出稿 / 重写        → Qwen3.8-Max（qwen3.8-max）
  verifier 核实员｜核实细节              → 智谱 GLM-5.3-Flash（原样保留）

需求方 2026-11-10 的三条硬要求：
  1. DeepSeek 走他自己重新给的官方 key，**不再复用电竞化酒店改造那把**；
  2. Kimi 走 Moonshot 开放平台自有账号（K3.1 Pro），也不走百炼；
  3. 百炼 key 只留给 Qwen 写手和录音转写的回退通道。

关思考的写法各家不一样（这是 11-07 长素材挂住的根因）：
  DeepSeek / Kimi K2.6 → {"thinking": {"type": "disabled"}}
  Kimi K3.1 Pro        → 官方写明思考常开、传 thinking 会报错，
                          改用顶层 reasoning_effort=low 压低思考量，
                          并且不传 temperature（官方固定值）
  Qwen3.8-Max          → 默认非思考，显式传 enable_thinking=false
  GLM-5.3-Flash        → 思考关不掉，只留在频次极低的核实环节，不传开关

K3.1 Pro 是旗舰思考模型，单次比 K2.6 慢、贵，所以 chat() 对它抬高超时下限。
型号与接口地址（除 K3.1 Pro / 火山 ASR 待真实 key 复验外）都在
2026-11-10 用真实 key 逐个验过连通性。
"""
import json
import os
import time
from datetime import datetime

import requests

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(BASE, "config.json")
LOG = os.path.join(BASE, "watcher.log")
# 2026-11-10 14:2x 需求方明确：「DeepSeek 的 key 我重新写一个给你，不要用电竞化酒店改造的 key」。
# 因此彻底移除过去「留空自动读别的项目配置文件」的回退。
# deepseek_api_key 是分析员唯一密钥来源；留空只降级到百炼并在日志写明，绝不读别的项目文件。

PLATFORMS = {
    "deepseek": {
        "url": "https://api.deepseek.com/chat/completions",
        "key_field": "deepseek_api_key",
        "extra": {"thinking": {"type": "disabled"}},
        "temperature": True,
        "label": "DeepSeek 官方",
    },
    "moonshot": {
        "url": "https://api.moonshot.cn/v1/chat/completions",
        "key_field": "kimi_api_key",
        "extra": {},             # 按型号在 _extra_for() 里决定，K3.1 不能传 thinking
        "temperature": False,   # Kimi 官方文档：无需设置 temperature
        "min_timeout": 300,     # K3.1 Pro 是思考模型，120s 不够，抬高下限
        "label": "Moonshot 开放平台",
    },
    "bailian": {
        "url": "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
        "key_field": "bailian_api_key",
        "extra": {"enable_thinking": False},
        "temperature": True,
        "label": "阿里云百炼",
    },
    "zhipu": {
        "url": "",              # 从 config.json 的 api_url 读
        "key_field": "api_key",
        "extra": {},            # 思考关不掉，不传任何开关
        "temperature": True,
        "label": "智谱官方",
    },
    # 2026-11-13 需求方要求预留：ccSwitch 等 OpenAI 兼容代理，接 Claude/GPT 等模型。
    # 用法：角色 platform 填 "custom"，config.json 填 custom_api_url（完整
    # /v1/chat/completions 地址）+ custom_api_key。key 缺失自动走既有降级逻辑。
    "custom": {
        "url": "",              # 从 config.json 的 custom_api_url 读
        "key_field": "custom_api_key",
        "extra": {},
        "temperature": True,
        "label": "自定义/OpenAI兼容",
    },
}

ROLE_DEFAULTS = {
    "analyst": {"platform": "deepseek", "model": "deepseek-flash", "label": "分析员"},
    "reviewer": {"platform": "moonshot", "model": "kimi-k3.1-pro", "label": "评审员"},
    "writer": {"platform": "bailian", "model": "qwen3.8-max", "label": "写手"},
    "verifier": {"platform": "zhipu", "model": "glm-5.3-flash", "label": "核实员"},
}

# 缺 key 时的兜底：宁可降级也别把流水线挂死。降级会写进日志和 spec。
# 2026-11-10 14:3x 实测智谱 key 返回 429「余额不足或无可用资源包」，
# 原来「降级到智谱」这条路已经走不通，改成百炼 qwen3.8-flash（已验证可用）。
# 代价：降级期间评审员与写手同属阿里家族，只是临时兜底；填上三把新 key
# 后自动恢复「Moonshot 评审 / 阿里写稿」的跨家族对位。
ROLE_FALLBACK = {
    "analyst": {"platform": "bailian", "model": "qwen3.8-flash"},
    "reviewer": {"platform": "bailian", "model": "qwen3.8-flash"},
    "writer": {"platform": "bailian", "model": "qwen3.8-flash"},
}

ROLE_ORDER = ("analyst", "reviewer", "writer", "verifier")


def log(msg):
    """与 watcher.log 同格式；不 import watcher，避免循环依赖。"""
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def load_cfg():
    try:
        with open(CONFIG, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _key(platform, cfg):
    """按平台取密钥。只从 config.json 读，任何日志/异常都不许带出密钥原文。"""
    field = PLATFORMS.get(platform, {}).get("key_field")
    return (cfg.get(field) or "").strip() if field else ""


def _extra_for(platform, model):
    """各家「少思考/不思考」的写法不一样，而且跟型号相关。

    Kimi K3.1 Pro 官方文档：思考常开、Preserved Thinking 常开，
    **传 thinking 参数会直接报错**；只能用顶层 reasoning_effort 调低思考量。
    K2.6 及更早的 Kimi 仍用 thinking.type=disabled。
    """
    m = str(model or "").lower()
    if platform == "moonshot":
        if m.startswith("kimi-k3"):
            return {"reasoning_effort": "low"}
        return {"thinking": {"type": "disabled"}}
    return dict(PLATFORMS[platform]["extra"])


def resolve(role, model_override=None, cfg=None, force_fallback=False):
    """把一个角色解析成可直接发请求的配置。

    返回 dict：role / platform / url / key / model / extra / temperature /
              degraded / note / label / platform_label
    model_override 只给「核实细节」用：它历史上显式传主模型名，保留这个口径。
    force_fallback 给 chat() 的运行时兜底用：主平台报余额不足时临时换兜底模型，
    **不改 config.json、不改默认型号**，日志会写明。
    """
    if role not in ROLE_DEFAULTS:
        raise ValueError(f"未知模型角色：{role}")
    cfg = cfg if cfg is not None else load_cfg()
    override = (cfg.get("model_roles") or {}).get(role) or {}
    spec = dict(ROLE_DEFAULTS[role])
    for k in ("platform", "model"):
        if override.get(k):
            spec[k] = str(override[k]).strip()

    platform = spec["platform"]
    if platform not in PLATFORMS:
        platform = "zhipu"
        spec["platform"] = platform
    key = _key(platform, cfg)
    degraded, note = False, ""
    if force_fallback:
        fb = ROLE_FALLBACK.get(role) or ROLE_FALLBACK["writer"]
        note = (f"{platform} 本次调用不可用，临时改用兜底 "
                f"{fb['platform']}/{fb['model']}（配置未改）")
        platform = fb["platform"]
        spec["platform"] = platform
        spec["model"] = fb["model"]
        key = _key(platform, cfg)
        degraded = True
    elif not key:
        fb = ROLE_FALLBACK.get(role)
        if fb:
            note = (f"{spec['platform']} 的 key 未配置，自动降级到 "
                    f"{fb['platform']}/{fb['model']}")
            platform = fb["platform"]
            spec["platform"] = platform
            spec["model"] = fb["model"]
            key = _key(platform, cfg)
            degraded = True
    # 兜底时型号必须跟着平台走：核实细节会显式传主模型名（glm-5.3-flash），
    # 若照旧覆盖，切到百炼后仍发智谱型号，百炼直接拒掉，兜底等于没做。
    if model_override and not (force_fallback or degraded):
        spec["model"] = str(model_override).strip()

    p = PLATFORMS[platform]
    url = p["url"] or (cfg.get("api_url") or "").strip()
    if platform == "moonshot":
        # 需求方的 Moonshot 账号可能在国际站；kimi_api_url 可覆盖，默认国内站
        url = (cfg.get("kimi_api_url") or "").strip() or url
    if platform == "custom":
        # ccSwitch 等本地/远程 OpenAI 兼容代理，地址完全由配置决定；
        # 不回落 api_url（那是智谱端点），缺地址直接报错，别打错门。
        url = (cfg.get("custom_api_url") or "").strip()
    if not url or not key:
        raise RuntimeError(
            f"模型路由 {role}：{p['label']} 缺接口地址或密钥，请检查 config.json")

    return {
        "role": role,
        "platform": platform,
        "platform_label": p["label"],
        "url": url,
        "key": key,
        "model": spec["model"],
        "extra": _extra_for(platform, spec["model"]),
        "temperature": p["temperature"],
        "min_timeout": p.get("min_timeout", 0),
        "degraded": degraded,
        "note": note,
        "label": spec["label"],
    }


def _no_balance(e):
    """主平台报「没钱了」：智谱返回 429 / 错误码 1113 / 余额不足提示。"""
    s = str(e)
    return ("429" in s or "1113" in s
            or "余额不足" in s or "无可用资源包" in s)


def chat(role, system, user, timeout=120, retries=2, model_override=None):
    """按角色发一次对话，返回正文字符串。

    含重试、「思考吃掉输出」的明确报错，以及主平台余额不足时的运行时兜底：
    只在智谱报没钱时临时改走百炼 qwen3.8-flash，不改 config、不改默认型号，
    日志写明；填上三把新 key 后自动回到原对位。
    """
    spec = resolve(role, model_override=model_override)
    timeout = max(timeout, spec.get("min_timeout", 0))
    tag = f"{role}({spec['label']}) → {spec['platform_label']}/{spec['model']}"
    if spec["degraded"]:
        tag += "｜降级"
        log(f"[模型路由] {tag}｜{spec['note']}")
    else:
        log(f"[模型路由] {tag}")

    last = None
    tried_fallback = False
    limit = max(1, retries)
    attempt = 0
    while attempt < limit:
        attempt += 1
        payload = {
            "model": spec["model"],
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
            **spec["extra"],
        }
        if spec["temperature"]:
            payload["temperature"] = 0.3
        try:
            resp = requests.post(
                spec["url"],
                headers={"Authorization": f"Bearer {spec['key']}"},
                json=payload,
                timeout=timeout,
            )
            resp.raise_for_status()
            msg = (resp.json().get("choices") or [{}])[0].get("message") or {}
            content = (msg.get("content") or "").strip()
            if not content:
                if msg.get("reasoning_content"):
                    raise RuntimeError("模型把输出预算全耗在思考上了（content 为空）")
                raise RuntimeError("模型返回了空回答")
            return content
        except Exception as e:
            last = e
            if (not tried_fallback and spec["platform"] == "zhipu"
                    and _no_balance(e)):
                tried_fallback = True
                spec = resolve(role, model_override=model_override,
                                force_fallback=True)
                attempt -= 1          # 换模型不算一次失败，兜底也有完整重试次数
                log(f"[模型路由] {role} 主平台余额不足，{spec['note']}")
                continue
            log(f"[模型路由] {role} 第 {attempt} 次失败（{type(e).__name__}），"
                + ("2秒后重试" if attempt < limit else "放弃"))
            if attempt < limit:
                time.sleep(2)
    raise last


def model_name(role):
    """给页面/核实卡片显示用的模型名；取不到就返回空串，不影响主流程。"""
    try:
        return resolve(role)["model"]
    except Exception:
        return ""


def describe():
    """四角色当前实际生效的配置，一行一个。不输出密钥。"""
    lines = []
    for role in ROLE_ORDER:
        try:
            s = resolve(role)
            lines.append(f"{role:9s} {s['label']}｜{s['platform_label']}/"
                         f"{s['model']}" + ("｜降级" if s["degraded"] else ""))
        except Exception as e:
            lines.append(f"{role:9s} 不可用：{type(e).__name__}")
    return "\n".join(lines)


def asr_provider():
    """录音转写走哪家。2026-11-10 14:2x 需求方定：主路径换火山 Seed-ASR 2.0。

    volcengine  火山豆包录音文件识别 2.0（默认，0.8 元/小时）
    bailian     阿里云百炼（回退通道，key 未填或火山失败时自动接管，不吞件）
    """
    try:
        v = (load_cfg().get("asr_provider") or "volcengine").strip().lower()
        return v if v in ("volcengine", "bailian") else "volcengine"
    except Exception:
        return "volcengine"


def asr_model():
    """百炼「回退通道」的转写型号（主路径是火山 Seed-ASR 2.0）。

    config.json 的 asr_model 一行可切：
      paraformer-v2  老型号，0.288 元/小时
      fun-asr        新一代，0.792 元/小时（当前回退配置）
    两个百炼型号共用同一个异步转写接口，说话人分离参数原样有效。
    """
    try:
        return (load_cfg().get("asr_model") or "paraformer-v2").strip()
    except Exception:
        return "paraformer-v2"
