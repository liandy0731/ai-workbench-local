#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""四角色模型路由（2026-11-10 老黄定）

一句话：把「谁在干活」和「用哪家的哪个模型、哪把 key」分开。
调用方只声明自己是哪个角色；型号、接口地址、密钥、关思考写法全部收在这一个
文件里，型号写在 config.json 的 model_roles，不散到四个函数里去。

四个角色（国产平替对位）：
  analyst  分析员｜追问 / 需求稿 / 素材归类 → DeepSeek V4.1 Flash（deepseek-flash）
  reviewer 评审员｜按验收标准自检        → Kimi K2.6（kimi-k2.6）
  writer   写手  ｜内置出稿 / 重写        → Qwen3.8-Max（qwen3.8-max）
  verifier 核实员｜核实细节              → 智谱 GLM-5.3-Flash（原样保留）

老黄 2026-11-10 的两条硬要求：
  1. DeepSeek 走他自己账号的官方 key，不走阿里云百炼；
  2. Kimi 走 Moonshot 开放平台自有账号，也不走百炼。
百炼 key 只留给 Qwen 写手和录音转写。

关思考的写法各家不一样（这是 11-07 长素材挂住的根因）：
  DeepSeek / Kimi → {"thinking": {"type": "disabled"}}
  Qwen3.8-Max     → 默认非思考，显式传 enable_thinking=false
  GLM-5.3-Flash   → 官方写明思考关不掉，只留在频次极低的核实环节，不传开关

型号与接口地址都在 2026-11-10 用真实 key 逐个验过连通性（都能返回「收到」）。
"""
import json
import os
import time
from datetime import datetime

import requests

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(BASE, "config.json")
LOG = os.path.join(BASE, "watcher.log")
# DeepSeek 官方 key 的历史存放处（电竞酒店项目，老黄自己充值过的账号）。
# config.json 的 deepseek_api_key 留空时自动读它，零新增配置也能跑。
DEEPSEEK_FALLBACK_CFG = r"D:\WorkBuddy\电竞化酒店改造\config.json"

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
        "extra": {"thinking": {"type": "disabled"}},
        "temperature": False,   # Kimi 官方文档：无需设置 temperature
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
}

ROLE_DEFAULTS = {
    "analyst": {"platform": "deepseek", "model": "deepseek-flash", "label": "分析员"},
    "reviewer": {"platform": "moonshot", "model": "kimi-k2.6", "label": "评审员"},
    "writer": {"platform": "bailian", "model": "qwen3.8-max", "label": "写手"},
    "verifier": {"platform": "zhipu", "model": "glm-5.3-flash", "label": "核实员"},
}

# 缺 key 时的兜底：宁可降级也别把流水线挂死。降级会写进日志和 spec，
# 而且评审员降级到智谱、写手仍是阿里，仍满足「评审和写稿不同家族」。
ROLE_FALLBACK = {
    "analyst": {"platform": "zhipu", "model": "glm-4-plus"},
    "reviewer": {"platform": "zhipu", "model": "glm-4-plus"},
    "writer": {"platform": "zhipu", "model": "glm-4-plus"},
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
    """按平台取密钥。任何日志、异常、返回值都不许带出密钥原文。"""
    if platform == "deepseek":
        k = (cfg.get("deepseek_api_key") or "").strip()
        if k:
            return k
        try:
            with open(DEEPSEEK_FALLBACK_CFG, encoding="utf-8") as f:
                return (json.load(f).get("llm_api_key") or "").strip()
        except Exception:
            return ""
    field = PLATFORMS.get(platform, {}).get("key_field")
    return (cfg.get(field) or "").strip() if field else ""


def resolve(role, model_override=None, cfg=None):
    """把一个角色解析成可直接发请求的配置。

    返回 dict：role / platform / url / key / model / extra / temperature /
              degraded / note / label / platform_label
    model_override 只给「核实细节」用：它历史上显式传主模型名，保留这个口径。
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
    if not key:
        fb = ROLE_FALLBACK.get(role)
        if fb:
            note = (f"{spec['platform']} 的 key 未配置，自动降级到 "
                    f"{fb['platform']}/{fb['model']}")
            platform = fb["platform"]
            spec["platform"] = platform
            spec["model"] = fb["model"]
            key = _key(platform, cfg)
            degraded = True
    if model_override:
        spec["model"] = str(model_override).strip()

    p = PLATFORMS[platform]
    url = p["url"] or (cfg.get("api_url") or "").strip()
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
        "extra": dict(p["extra"]),
        "temperature": p["temperature"],
        "degraded": degraded,
        "note": note,
        "label": spec["label"],
    }


def chat(role, system, user, timeout=120, retries=2, model_override=None):
    """按角色发一次对话，返回正文字符串。含重试与「思考吃掉输出」的明确报错。"""
    spec = resolve(role, model_override=model_override)
    tag = f"{role}({spec['label']}) → {spec['platform_label']}/{spec['model']}"
    if spec["degraded"]:
        tag += "｜降级"
        log(f"[模型路由] {tag}｜{spec['note']}")
    else:
        log(f"[模型路由] {tag}")

    payload = {
        "model": spec["model"],
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        **spec["extra"],
    }
    if spec["temperature"]:
        payload["temperature"] = 0.3
    last = None
    for attempt in range(1, max(1, retries) + 1):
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
            log(f"[模型路由] {role} 第 {attempt} 次失败（{type(e).__name__}），"
                + ("2秒后重试" if attempt < retries else "放弃"))
            if attempt < retries:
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


def asr_model():
    """录音转写型号。默认仍是 paraformer-v2；老黄点头后把 config.json 的
    asr_model 改成 fun-asr 即可一行切换，不用动代码。"""
    try:
        return (load_cfg().get("asr_model") or "paraformer-v2").strip()
    except Exception:
        return "paraformer-v2"
