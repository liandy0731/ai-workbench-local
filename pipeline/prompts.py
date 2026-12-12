# -*- coding: utf-8 -*-
"""提示词注册表：各环节提示词从这里取，可在工作台「设置 · 提示词」里改。

2026-12-09 需求方拍板：设置分两块——①模型与密钥（已有）②各环节提示词。
本模块只做三件事：
  1. 登记每个环节的提示词键、分组、用途、必守片段；
  2. prompt_of(key) 优先读 config.json 的 prompts 段，没配/读坏就回落到代码里的默认值；
  3. save/reset 时做「必守校验」——文本不能空、默认里出现过的 [[变量]] 必须保留、
     该环节的结构性片段（例如纪要四块标题、分流清单的 JSON 字段）不许删。

设计约束（别乱改）：
- 默认值一律用函数惰性取（lambda），不在本模块复制正文：
  提示词正文只有一份，改代码里的常量就等于改默认值，works 台「恢复默认」直接回落到它。
- 这里不 import demand_agent / intake_router 的顶层，避免循环依赖；惰性函数里再 import。
- 任何异常都回落默认，绝不让「配置读坏」把出稿整条线打挂。
"""
import json
import os
import re
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE, "config.json")

_VAR_RE = re.compile(r"\[\[([A-Za-z_][A-Za-z0-9_]*)\]\]")


def _cfg():
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _default_digest(kind):
    import intake_router
    return intake_router.default_digest(kind)


def _default_dispatch():
    import intake_router
    return intake_router.default_dispatch_block_spec()


def _default_attr(name):
    import demand_agent
    return getattr(demand_agent, name, "")


# ---------- 注册表 ----------
# guards：这个环节的「结构性必守片段」，删掉就会出废稿，保存前拦住。
# 变量（[[owner]] 等）不用写在这里，save() 会拿默认值里的变量自动比对。
REGISTRY = [
    {
        "key": "digest.minutes",
        "group": "纪要出稿",
        "name": "会议纪要（录音）",
        "desc": "进门第一稿。四块固定：核心结论 / 议题 / 待办表 / 未决与风险，"
                "出处只进⑤附录，正文不许挂时间戳。",
        "guards": ["① 核心结论", "② 议题", "③ 待办", "④ 未决事项与风险", "时间戳"],
        "default": lambda: _default_digest("minutes"),
    },
    {
        "key": "digest.chat_digest",
        "group": "纪要出稿",
        "name": "微信聊天 · 内容汇总与精髓提炼",
        "desc": "聊天记录进门稿：要点 / 结论 / 待确认 / 原话摘录，文末附「素材范围」。"
                "条目内不挂时间，时间只留文末一处。",
        "guards": ["素材范围"],
        "default": lambda: _default_digest("chat_digest"),
    },
    {
        "key": "digest.summary",
        "group": "纪要出稿",
        "name": "内容总结（普通文档 / 文字素材）",
        "desc": "非录音、非聊天的素材进门稿。",
        "guards": [],
        "default": lambda: _default_digest("summary"),
    },
    {
        "key": "digest.essence",
        "group": "纪要出稿",
        "name": "精髓提炼",
        "desc": "只留核心观点、关键判断、可执行结论，不铺陈过程。",
        "guards": [],
        "default": lambda: _default_digest("essence"),
    },
    {
        "key": "dispatch.rule",
        "group": "纪要出稿",
        "name": "分流清单规则（按事拆）",
        "desc": "纪要正文写完后要附的机器可读清单。前端靠它渲染分流卡，"
                "字段和 JSON 契约不许删。",
        "guards": ["DISPATCH", '"route"', '"quote"', '"todos"'],
        "default": _default_dispatch,
    },
    {
        "key": "analyst",
        "group": "需求分析",
        "name": "需求分析 / 追问",
        "desc": "把纪要条目细化成需求稿，追问也用它答问。这条最影响追问口径。",
        "guards": ["不替"],
        "default": lambda: _default_attr("ANALYST_SYSTEM"),
    },
    {
        "key": "review",
        "group": "自批阅",
        "name": "产出自检（对照验收标准）",
        "desc": "执行完自动质检，不达标打回重做。",
        "guards": [],
        "default": lambda: _default_attr("REVIEW_SYSTEM"),
    },
    {
        "key": "exec.review",
        "group": "自批阅",
        "name": "执行评审（外部执行器产出）",
        "desc": "外部 Codex / DSH 交回来的产出用这一条评。",
        "guards": [],
        "default": lambda: _default_attr("EXEC_SYSTEM"),
    },
    {
        "key": "workbuddy.exec",
        "group": "出稿执行",
        "name": "内置模型出稿（workbuddy 兜底）",
        "desc": "没有外部执行器时，由内置模型直接写产出。",
        "guards": [],
        "default": lambda: _default_attr("WORKBUDDY_EXEC_SYSTEM"),
    },
    {
        "key": "verify",
        "group": "批阅核实",
        "name": "按原文核实",
        "desc": "批阅时问「这句话哪来的」，只用文档原文回答，不替作者解释。",
        "guards": [],
        "default": lambda: _default_attr("VERIFY_SYSTEM"),
    },
]

_BY_KEY = {x["key"]: x for x in REGISTRY}


def keys():
    return [x["key"] for x in REGISTRY]


def exists(key):
    return key in _BY_KEY


def default_of(key):
    """代码里的默认值。取不到就返回空串（不抛，避免把调用方带崩）。"""
    spec = _BY_KEY.get(key)
    if not spec:
        return ""
    try:
        return str(spec["default"]() or "")
    except Exception:
        return ""


def override_of(key):
    p = _cfg().get("prompts") or {}
    item = p.get(key)
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        return str(item.get("text") or "")
    return ""


def prompt_of(key):
    """实际使用的提示词：配置里有就用配置，否则用代码默认值。"""
    if not exists(key):
        return ""
    ov = override_of(key).strip()
    if ov:
        return override_of(key)
    return default_of(key)


# ---------- 校验 ----------
def check(key, text):
    """返回问题列表，空列表=通过。只查「删了就会出废稿」的东西。"""
    if not exists(key):
        return ["未知的提示词键"]
    text = str(text or "")
    if not text.strip():
        return ["内容不能为空（要清空请用「恢复默认」）"]
    problems = []
    if len(text.strip()) < 40:
        problems.append("太短了（不足 40 字），像是误删")
    spec = _BY_KEY[key]
    miss = [g for g in (spec.get("guards") or []) if g not in text]
    if miss:
        problems.append("缺少必守片段：" + "、".join(miss))
    # 默认值里的变量必须原样保留（[[owner]] 之类在发给模型前会被替换）
    dv = set(_VAR_RE.findall(default_of(key)))
    nv = set(_VAR_RE.findall(text))
    lost = sorted(dv - nv)
    if lost:
        problems.append("丢了变量占位：" + "".join(f"[[{v}]]" for v in lost))
    return problems


def save(key, text):
    """保存一条提示词（写 config.json 的 prompts 段），返回校验问题列表。"""
    problems = check(key, text)
    if problems:
        return problems
    cfg = _cfg()
    p = cfg.get("prompts")
    if not isinstance(p, dict):
        p = {}
    p[key] = {"text": str(text), "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M")}
    cfg["prompts"] = p
    _write(cfg)
    return []


def reset(key):
    if not exists(key):
        raise ValueError("未知的提示词键")
    cfg = _cfg()
    p = cfg.get("prompts")
    if isinstance(p, dict):
        p.pop(key, None)
        cfg["prompts"] = p
        _write(cfg)
    return True


def _write(cfg):
    bak = CONFIG_PATH + ".bak-prompts"
    try:
        if os.path.exists(CONFIG_PATH):
            with open(CONFIG_PATH, encoding="utf-8") as f:
                old = f.read()
            with open(bak, "w", encoding="utf-8") as f:
                f.write(old)
    except Exception:
        pass
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, CONFIG_PATH)


def view():
    """给工作台「设置 · 提示词」的安全视图。"""
    out = []
    for spec in REGISTRY:
        key = spec["key"]
        ov = override_of(key)
        try:
            updated = ((_cfg().get("prompts") or {}).get(key) or {}).get("updated_at") or ""
        except Exception:
            updated = ""
        out.append({
            "key": key,
            "group": spec["group"],
            "name": spec["name"],
            "desc": spec["desc"],
            "guards": spec.get("guards") or [],
            "vars": sorted(set(_VAR_RE.findall(default_of(key)))),
            "text": ov if ov.strip() else default_of(key),
            "customized": bool(ov.strip()),
            "updated_at": updated if ov.strip() else "",
        })
    return out
