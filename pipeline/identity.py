# -*- coding: utf-8 -*-
"""身份文案脱敏层：真实人名/公司名只放本地 config.json（已 gitignore）。

代码与提示词里一律用占位符 ``[[key]]``，运行时由 ``R()`` 从 config.json 的
``identity`` 段读取并替换；未配置时回落到通用角色称谓，保证仓库快照
clone 出来、不填任何真实信息也能正常跑、且看不到真实姓名。

真实姓名是**功能依赖**：录音转写里说话人识别、需求归拢、AI 判断
「谁派活给谁」都靠这些词。改成占位符后由本地配置填回，功能不变。

用法：
    from identity import R
    SYSTEM_PROMPT = R(\"\"\"你是[[owner]]的需求分析助手……[[leader]]是[[owner]]的上级……\"\"\")

配置示例（写进本地 config.json，不要提交）：
    "identity": {
        "owner": "需求方", "leader": "负责人", "leader_full": "负责人",
        "leader_en": "Leader", "company": "本公司",
        "product": "AI工作台", "project_dir": "负责人需求"
    }
"""
import json
import os

BASE = os.path.dirname(os.path.abspath(__file__))
_CFG_PATH = os.path.join(BASE, "config.json")

# 通用回落称谓：仓库快照默认值，无任何真实身份信息
DEFAULTS = {
    "owner": "需求方",
    "leader": "负责人",
    "leader_full": "负责人",
    "leader_en": "Leader",
    "company": "本公司",
    "product": "AI工作台",
    "project_dir": "需求项目",
}

_cache = None


def _load():
    global _cache
    if _cache is not None:
        return _cache
    cfg = {}
    try:
        with open(_CFG_PATH, encoding="utf-8") as f:
            cfg = json.load(f) or {}
    except (OSError, ValueError):
        pass
    ident = cfg.get("identity") or {}
    merged = dict(DEFAULTS)
    for k, v in ident.items():
        if k in DEFAULTS and isinstance(v, str) and v.strip():
            merged[k] = v.strip()
    _cache = merged
    return _cache


def get(key):
    """取单个身份称谓（已填回真实值或通用回落）。"""
    if key not in DEFAULTS:
        raise KeyError("unknown identity key: %s" % key)
    return _load()[key]


def R(text):
    """把文本里的 [[key]] 占位符替换为本地配置值。非字符串原样返回。"""
    if not isinstance(text, str):
        return text
    vals = _load()
    for k, v in vals.items():
        text = text.replace("[[%s]]" % k, v)
    return text


def configured():
    """本地是否填了真实身份（用于日志提示，不泄露具体值）。"""
    return bool((_load().get("owner") or "") and _load()["owner"] != DEFAULTS["owner"])


def reset():
    """清缓存，测试用。"""
    global _cache
    _cache = None
