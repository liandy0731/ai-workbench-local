#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""需求分析 Agent · 状态机版（2026-11-06 阶段1-4）

每个需求一份会话档案（需求会话/REQ-xxx.json），跨天不断。
状态流：analyzing → asking →(回答)→ ready →(评审)→ approved → executing
        → self_review →(达标)→ 待批阅 →(老黄说可以)→ done；评审驳回 → rejected

交互通道：
  推送（机器→人）：飞书 webhook（复用 watcher.feishu_push）
  回答（人→机器）：claw 把老黄的回答落盘到 D:\WorkBuddy\Claw\需求答复\<REQ-ID>*.md，
                 watcher 扫到后调 apply_answer / apply_review
执行：自己做 → subprocess 调 Codex/DSH，产出落 执行产出/<REQ-ID>/；
      自批阅：评审 LLM 按验收标准打分，不达标带问题打回重做（上限3轮），达标才推老黄。
"""
import json
import os
import re
import base64
import subprocess
import sys
import threading
import time
from datetime import datetime

import requests

import material_brief
import material_time
import meeting_minutes

BASE = os.path.dirname(os.path.abspath(__file__))
SESSION_DIR = os.path.join(BASE, "需求会话")
ANSWER_DIR = r"D:\WorkBuddy\Claw\需求答复"
OUTPUT_DIR = r"D:\Codex CLI\执行产出"  # 2026-11-06 老黄指定：Codex 工作产物区
# 产出目录里的工程垃圾目录：自检/清单都不扫（真单子动辄 2 万文件，会把模型 prompt 撑爆）
OUTPUT_JUNK_DIRS = {"node_modules", ".git", "__pycache__", "dist", "build",
                    "target", ".venv", "venv", ".next", ".idea", ".vscode"}
MAX_ROUNDS = 3       # 追问最多 3 轮（老黄 17:37 定），第 4 轮强制出稿不再问
MAX_QUESTIONS = 5    # 每轮追问最多 5 个问题（老黄 17:37 定）
MAX_SELF_REVIEW = 3  # 自批阅轮数上限

# ---------- 素材保真（2026-11-07 老黄质疑「不看原文不看PDF怎么不是瞎猜」后补） ----------
# 微信/飞书聊天导出常常只留下 [文件] xx.pdf / [图片] xx.pic 这类文件名占位符，
# 文件本体根本没进系统。以前 AI 会自己把「看不到」写成「不需要看」，
# 还把「不依赖PDF正文」写进验收标准，等于把缺陷包装成任务边界。
ATTACH_RE = re.compile(r"\[(图片|文件|视频|语音|附件)\]\s*([^\r\n]+)")
ATTACH_BODY_MARK = "【附件正文·已读取】"


def scan_attachments(material):
    """列出素材里提到的附件，并标出哪些确实读到了正文"""
    text = material or ""
    read_names, read_stems = set(), set()
    for m in re.finditer(r"【附件正文·已读取】([^\r\n】]+)", text):
        n = m.group(1).strip()
        read_names.add(n)
        read_stems.add(os.path.splitext(n)[0])
    out = []
    for m in ATTACH_RE.finditer(text):
        name = m.group(2).strip()
        stem = os.path.splitext(name)[0]
        # 微信导出图片占位符常是 .pic，实体是 .jpg/.png，按主名比对才不误报
        read = (name in read_names or stem in read_stems
                or any(r in name or name in r for r in read_names))
        out.append({"kind": m.group(1), "name": name, "read": read})
    return out


def material_gap(material):
    """只有附件名、没读到正文 → 返回一段必须让老黄看见的缺口说明；否则空串"""
    missing = [a for a in scan_attachments(material) if not a["read"]]
    if not missing:
        return ""
    names = "、".join(a["name"] for a in missing[:6])
    more = f" 等共 {len(missing)} 个" if len(missing) > 6 else ""
    extra = ""
    if "【同批附件·对应关系未确认】" in (material or ""):
        extra = (" 注意：同批已附上若干附件正文（见「同批附件」段落），系统只是无法"
                 "确认它们各自对应哪个占位符；请按正文内容核对，不得按文件名推断，"
                 "也不得把未核对的内容写成已核实。")
    return (f"⚠️ 素材缺口：原文提到 {len(missing)} 个附件（{names}{more}），"
            f"本次只收到文件名、没拿到文件本体，附件里的正文/图片内容一律没读到。"
            f"凡是要靠这些附件才能确认的信息，必须标「未核实」，不能凭文件名推断。"
            + extra)


def write_material_files(s, out_dir):
    """派发前把逐条原文落进产出目录，让真正干活的 AI 有原件可读"""
    os.makedirs(out_dir, exist_ok=True)
    gap = material_gap(s.get("material", ""))
    with open(os.path.join(out_dir, "_原始素材.md"), "w", encoding="utf-8") as f:
        f.write(f"# {s['id']} 原始素材（逐条全文，未经改写）\n\n"
                f"来源：{s.get('source_file', '')}\n\n"
                f"---\n\n{s.get('material', '')}\n")
    if gap:
        with open(os.path.join(out_dir, "_素材缺口.md"), "w", encoding="utf-8") as f:
            f.write(gap + "\n")
    return gap


sys.path.insert(0, BASE)
import watcher  # 复用 feishu_push / notify / load_model_config / log


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def _llm(system, user, timeout=120, model=None):
    """模型调用。2026-11-07：从 300s 降到 120s + 一次重试。

    智谱接口偶发挂起（15:30 那次整整 300 秒才超时），批量录音时
    同步调用会把一轮心跳堵死；现在分析已走独立进程，这里再缩短失败等待。

    model：显式指定模型时跳过下面的「分析专用模型」替换（2026-11-09）。
    核实细节这类要跟「内置 AI 出稿」保持同一口径的场合，必须用主模型。
    """
    api_url, api_key, cfg_model, _src = watcher.load_model_config()
    if not model:
        model = cfg_model
        # 分析专用模型（2026-11-07）：glm-5.3-flash 是「始终思考」的推理模型，
        # 长素材分析时思考链把输出预算吃光，content 为空、请求挂到超时（实测 300s 不返回）；
        # 结构化 JSON 抽取换不推理的快模型，实测 3 秒出完整稿。主 model 不动。
        try:
            with open(os.path.join(BASE, "config.json"), encoding="utf-8") as f:
                am = (json.load(f).get("analysis_model") or "").strip()
            if am:
                model = am
        except Exception:
            pass
    last = None
    for attempt in (1, 2):
        try:
            resp = requests.post(
                api_url,
                headers={"Authorization": f"Bearer {api_key}"},
                json={"model": model, "temperature": 0.3,
                      "messages": [{"role": "system", "content": system},
                                   {"role": "user", "content": user}]},
                timeout=timeout,
            )
            resp.raise_for_status()
            return resp.json()["choices"][0]["message"]["content"]
        except Exception as e:
            last = e
            watcher.log(f"模型调用第 {attempt} 次失败（{type(e).__name__}），"
                        f"{'2秒后重试' if attempt == 1 else '放弃'}")
            if attempt == 1:
                time.sleep(2)
    raise last


def main_model_name():
    """当前配置的「主模型」名。核实细节要用它，跟内置 AI 出稿保持同一口径。"""
    try:
        _u, _k, m, _s = watcher.load_model_config()
        return (m or "").strip()
    except Exception:
        return ""


EXECUTOR_LABELS = {
    "codex": "Codex",
    "dsh": "DSH",
    "workbuddy": "内置 AI（WorkBuddy）",
}

# ---------- 2026-11-09 老黄：批阅意见里点名「换谁重做」 ----------
# 以前「请你用 Codex 重新做吧」只被当成改内容的意见拼进 prompt，
# executor 仍沿用会话档案里的旧值（DSH → DSH），点重做等于白点。
# 这里在派活前把「换谁做」解析出来；工作台 / 飞书 / Claw 三条通道共用。
EXEC_ALIASES = [
    ("workbuddy", r"workbuddy|内置\s*ai|内置模型|内置助手|内置\s*出稿"),
    ("codex", r"codex"),
    ("dsh", r"dsh|deepseek(?:\s*cli|\s*coding)?|d\s*sh"),
]
_ASSIGN_VERB = (r"(?:改用|换成|换到|改由|改派|指定|交给|派给|切到|切回|"
                r"请用|请让|请交|让|用|由|要|调)")
_ASSIGN_NEG = r"(?:不要再用|不用再|不要|不用|不许|别再|别|不再|不)"
# 目标后面必须跟重做动作或句读边界，避免「Codex 写的那段不对」被误判成指派
_ASSIGN_TAIL = (r"\s*(?:重做|重新|再做|做一遍|生成|执行|产出|跑一遍|"
                r"来做|去做|来写|去写|吧|了|，|,|。|！|!|\.|\)|）|$)")


def parse_redo_executor(text):
    """从批阅意见里找「让谁重做」。只认明确指派，提到名字不算换人。

    返回 (executor 或 None, 命中的原文片段)。否定句（别用 DSH）只排除、
    不擅自猜另一个执行器；多个候选取最先出现的非否定项。
    """
    t = str(text or "")
    low = t.lower()
    hits = []
    for exe, alias in EXEC_ALIASES:
        for m in re.finditer(alias, low, re.I):
            left = low[max(0, m.start() - 16):m.start()]
            right = low[m.end():m.end() + 16]
            verb = re.search(_ASSIGN_VERB + r"\s*$", left)
            if not verb or not re.match(_ASSIGN_TAIL, right):
                continue
            neg = re.search(_ASSIGN_NEG + r"\s*$", left[:verb.start()])
            hits.append((m.start(), exe, bool(neg),
                         t[max(0, m.start() - 8):m.end() + 10].strip()))
    for _, exe, neg, snippet in sorted(hits):
        if not neg:
            return exe, snippet
    return None, ""


def executor_of(s):
    """会话实际由谁执行；老档案没记 executor 时按兜底标记推断。"""
    e = str(s.get("executor") or "").strip().lower()
    if not e and s.get("workbuddy_fallback"):
        e = "workbuddy"
    return e


def executor_label(s):
    """给人看的执行者名字；未知就直说没记录，不猜。"""
    e = executor_of(s)
    return EXECUTOR_LABELS.get(e, e or "未记录")


def _save(s):
    s["updated_at"] = _now()
    path = os.path.join(SESSION_DIR, s["id"] + ".json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=1)
    return path


def _load(req_id):
    path = os.path.join(SESSION_DIR, req_id + ".json")
    if not os.path.exists(path):
        raise FileNotFoundError(req_id)
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ---------- 运行台账（2026-11-09 老黄：后台到底有几个任务在跑，是 Codex 还是 DSH） ----------
# 会话档案只记「状态」，看不出干活的程序是活着还是被杀了。历史上踩过坑：
# 服务重启把 daemon 线程里的 codex 一起带走，会话永远卡在 executing，页面毫无察觉。
# 所以每个独立 worker 开工时在「运行台账/<REQ-ID>.json」立一块牌子，跑的过程中
# 每 5 秒报一次平安，收工撤牌。工作台 /api/running 读牌子判断「正常 / 可能卡住」。
RUN_DIR = os.path.join(BASE, "运行台账")
RUN_HEARTBEAT_SEC = 5


def _run_ts():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _run_path(req_id):
    return os.path.join(RUN_DIR, str(req_id) + ".json")


def _write_run(req_id, data):
    os.makedirs(RUN_DIR, exist_ok=True)
    p = _run_path(req_id)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, p)
    return p


def run_marker_start(req_id, executor="", mode="exec", stage="正在启动"):
    """worker 开工立牌：谁在跑、跑哪一单、什么时候开始。"""
    title, out_dir = "", ""
    try:
        s = _load(req_id)
        executor = executor or s.get("executor") or ""
        title = s.get("title") or ""
        out_dir = s.get("output_dir") or ""
    except Exception:
        pass
    return _write_run(req_id, {
        "req_id": req_id, "pid": os.getpid(), "executor": executor,
        "mode": mode, "stage": stage, "title": title, "output_dir": out_dir,
        "started_at": _run_ts(), "heartbeat_at": _run_ts(), "state": "running",
    })


def run_marker_touch(req_id, **fields):
    """报平安 + 更新阶段。**只更新已立的牌，绝不自己造牌**。

    2026-11-09 踩过：self_review 在单测 / 手工调用里也会跑，早期版本会顺手
    造出一块「正在自检」的牌子，测试跑完没人撤，执行中页卡上就多出几个
    永远卡住的假任务。立牌权只归 run_marker_start（worker 开工时调）。
    """
    p = _run_path(req_id)
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return None
    d.update(fields)
    d["state"] = "running"
    d["heartbeat_at"] = _run_ts()
    return _write_run(req_id, d)


def run_marker_finish(req_id):
    """收工撤牌。终态以会话档案为准，不靠台账留历史。"""
    try:
        os.remove(_run_path(req_id))
    except OSError:
        pass


def run_marker_heartbeat(req_id, stop_evt, sec=RUN_HEARTBEAT_SEC):
    """后台报平安：worker 里 subprocess.run 会阻塞几十分钟，靠它证明程序还活着。"""
    while not stop_evt.wait(sec):
        try:
            run_marker_touch(req_id)
        except Exception:
            pass


def _extract_json(text):
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("模型未返回 JSON：" + text[:150])
    return json.loads(m.group(0))


# ---------- 产出目录命名（2026-11-08 老黄：纯 REQ 编号看不出内容，翻目录全靠猜） ----------
_BAD_DIR_CHARS = re.compile(r'[\\/:*?"<>|\r\n\t]')
MAX_DIR_TITLE = 40      # 中文标题截到 40 字，防 Windows 路径过长
_FALLBACK_DIR_TITLE = "未命名需求"


def safe_dir_name(title, fallback=_FALLBACK_DIR_TITLE):
    """把需求标题洗成合法目录名：去掉 \\/:*?"<>| 与控制符，空白压成下划线，限长。"""
    name = _BAD_DIR_CHARS.sub("", str(title or ""))
    name = re.sub(r"\s+", "_", name).strip("._ ")
    if len(name) > MAX_DIR_TITLE:
        name = name[:MAX_DIR_TITLE].rstrip("._ ")
    return name or fallback


def output_dir_name(s):
    """目录名＝时间_中文需求名，如 20261107-155432_尔康AI工作台需求整理。

    时间取需求编号后半段（创建那一刻），所以按目录名排序＝按时间排序；
    中文名让老黄在资源管理器里一眼看出这单干什么，不用回头查编号。
    """
    rid = str(s.get("id") or "")
    stamp = rid[4:] if rid.startswith("REQ-") else datetime.now().strftime("%Y%m%d-%H%M%S")
    return f"{stamp}_{safe_dir_name(s.get('title'))}"


def output_dir_for(s):
    """解析产出目录（不创建）：老单沿用档案记录，新单按「时间_中文名」生成。

    三级兜底，任何一级命中都不搬动已存在的产物：
      ① 会话档案里记的 output_dir（老单迁移过的路径也在这里）；
      ② 新命名规则算出来的目录；
      ③ 迁移前的纯编号目录 OUTPUT_DIR/REQ-xxx。
    """
    cur = str(s.get("output_dir") or "").strip()
    if cur and os.path.isdir(cur):
        return cur
    cand = os.path.join(OUTPUT_DIR, output_dir_name(s))
    if os.path.isdir(cand):
        return cand
    legacy = os.path.join(OUTPUT_DIR, str(s.get("id") or ""))
    if os.path.isdir(legacy):
        return legacy
    return cand


# ---------- 阶段1：分析 + 苏格拉底追问 ----------

ANALYST_SYSTEM = """你是老黄的需求分析 agent。老黄是尔康制药旗下「尔康AI工作台」的产品经理，
他的老大是超哥（Gavin，孙超）。素材是超哥的录音转写/聊天记录/批复文件/文字。
你的任务：把素材加工成一份机器可执行的完整需求稿，四要素缺一不可：
  1.背景：为什么做、关联什么项目
  2.要做的事：具体任务清单，可执行
  3.交付物：做成什么样才算交付
  4.验收标准：老黄（或评审agent）据此判断合格
规则：
- 素材信息足够 → complete=true，四要素直接给完整稿
- 信息不足 → complete=false，**把所有拿不准的都列进 questions**（每轮最多5个，
  一般先问最关键的2-3个；别为凑数硬问）。别替老黄假设、别自行补全、
  别为了少问就把不确定的写成确定。已经问过并有答案的不要重复问。
- 【追问预算·硬规则（2026-11-07 老黄定）】整份素材**最多追问 3 轮**，
  每轮**最多 5 个问题**。用户消息里会写明现在是第几轮、还剩几轮。
  第 3 轮是最后一轮：把剩下最关键的问完，之后系统会强制出需求稿，
  不许再开第 4 轮。反复追问同一批细节＝为了追问而追问，忘了最初目的，
  所以宁可在第 2-3 轮就带着「未明确项」出稿，让老黄在需求确认环节拍板。
- 【不替老黄判类型·硬规则（2026-11-07 老黄明确纠正）】
  这份素材到底要「提取成待办需求」「直接出一份会议纪要/内容总结」「直接归档不用做」
  还是别的处理方式，**只能由老黄判定**。你不许替他选，也不许因为素材像会议录音
  就默认它只要一份纪要。系统会把「这份素材怎么处理」单独交给老黄选，
  你不用再问类型，专注问内容本身哪些没说清。
- 【追问必须有出处·硬规则】每一个 question 都要在 brief.拿不准 里给出
  「依据原文」：原文里到底哪一句让你觉得必须问，必须是逐条原文里的连续片段，
  不许改写、不许编造、不许写「根据上下文推断」。找不到出处就宁可不问。
  系统会把对不上原文的依据标成「未核对」，老黄据此判断这一问合不合理。
- 【不许越界追问·硬规则】不要问执行阶段才该由执行 AI 回答的问题：
  具体 API / 技术可行性 / 数据来源 / 系统实现方式 / 成本 / 优先级排序 / 指标口径。
  这些老黄回答不了，也不该在需求确认阶段问。追问只围绕：
  ① 原文里哪件事到底做不做、范围到哪 ② 要什么形式的东西、给谁、什么时候要
  ③ 哪些关键信息原文确实没有、必须由老黄补。
- 超哥的所有活儿都是老黄的活儿；说话人编号不代表身份，结合内容判断
- 【素材保真·硬规则】四要素里的每一条事实都必须能在【原始素材】逐条原文里找到出处；
  原文没有的，不许补、不许推测、不许"合理补全"
- 【附件缺口·硬规则】若给出【素材缺口】（原文提到 PDF/图片但只有文件名、没读到正文）：
  ① 必须在 questions 里明确向老黄索要原件，说明具体缺哪几个文件；
  ② 严禁写「不依赖PDF正文」「老黄无法查看」「无需查看附件」「仅据摘述整理」这类
     把能力缺失合理化成任务边界的话，严禁据此降低验收标准；
  ③ 需求稿「背景」里要如实注明哪些信息因为附件缺失而尚未核实，把判断权交回老黄
- 只输出JSON：{"complete": true/false, "title": "20字内", "project": "项目名",
  "draft": {"背景":"","要做的事":"","交付物":"","验收标准":""},
  "questions": ["问题1的纯文本", "问题2的纯文本"],
  "brief": {"内容概要":[{"部分":"① 开头在聊什么 / 背景",
                       "点":[{"点":"一句话归纳","原文":"逐条原文里的连续片段"}]}],
            "读到了什么":[{"点":"一句话归纳","原文":"逐条原文里的连续片段"}],
            "拿不准":[{"问题":"与 questions 里一致的问题文本","依据原文":"逐条原文里的连续片段"}]}}
- 【内容概要·硬规则（2026-11-07 老黄定）】brief.内容概要 是给老黄看的
  「我从原件里读到了什么」：分 3-4 个部分，每部分 2-3 个小点，
  每点用**一句话归纳**（不是抄整段原文），让人一眼认出这是哪份素材。
  但每个点必须附一条「原文」＝逐条原文里真实存在的连续片段，供系统核对；
  核对不上的点会被标「引句未核对」，整份核对不上系统会退回纯规则层。
  【补充后要更新】老黄在第 2、3 轮回答里补充了新信息时，概要必须体现这些补充，
  不能还停留在第 1 轮的读法；用户消息里会列出【老黄已补充的要点】。
  系统另外会把老黄历轮回答单列成「你补充后新增/确认的要点」，你不用重复抄。
  【输出格式·硬规则】questions **只能是字符串数组**，每项就是问题文本本身；
  严禁写成 {"问题":"…","依据原文":"…"} 这样的对象，严禁数组嵌套、严禁把依据原文塞进
  questions——那样工作台会把问题显示成 [object Object]。依据原文一律放 brief.拿不准，
  用「问题」字段与 questions 的文本对齐。brief 里的「原文」必须真的出现在素材里，
  否则该条会被系统丢弃。"""


# ---------- 工作台同步：REQ 会话状态变化 → 工作台待审队列 ----------

WORKBENCH_PENDING = r"D:\WorkBuddy\个人工作台\workbench\pending_review.json"


def _read_pending_raw():
    """读原始待办台账（不过滤任何 kind），保留除 items 外的其它字段。"""
    if not os.path.exists(WORKBENCH_PENDING):
        return {"items": []}
    try:
        with open(WORKBENCH_PENDING, encoding="utf-8") as f:
            d = json.load(f)
        d.setdefault("items", [])
        return d
    except Exception:
        return {"items": []}


def _write_pending_raw(d):
    """原子替换落盘：心跳 / 分析 worker / 工作台三个进程都会写这份台账，
    直接 open(w) 会让别的进程读到半截 JSON，工作台就会短暂显示空队列。
    """
    tmp = f"{WORKBENCH_PENDING}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, WORKBENCH_PENDING)


def _output_names(out_dir):
    """产出目录里可直接阅读的文件名（下划线开头的内部文件不算）。"""
    try:
        return [f for f in sorted(os.listdir(out_dir))
                if not f.startswith("_") and os.path.isfile(os.path.join(out_dir, f))]
    except OSError:
        return []


def _ask_hist(s):
    """会话里的「每轮问了什么 / 老黄答了什么 / 判了什么类型」台账。

    2026-11-07 17:37 老黄：到第 2、3 轮要能看到上一轮问什么、自己怎么答的，
    否则需求一多就不记得上下文；并且处理类型要沿用上一轮、改了要能看出来。
    """
    h = s.get("ask_history")
    if not isinstance(h, list):
        h = []
        s["ask_history"] = h
    return h


def _ask_rec(s, rnd):
    h = _ask_hist(s)
    rec = next((x for x in h if isinstance(x, dict)
                and int(x.get("round") or 0) == rnd), None)
    if rec is None:
        rec = {"round": rnd, "questions": [], "at": _now()}
        h.append(rec)
    h.sort(key=lambda x: int(x.get("round") or 0) if isinstance(x, dict) else 0)
    return rec


def record_questions(s):
    """本轮追问生成后，把问题原文写进台账（同一轮重跑不重复追加）。"""
    rec = _ask_rec(s, int(s.get("round") or 1))
    rec["questions"] = [str(q) for q in (s.get("questions") or [])]
    rec["at"] = rec.get("at") or _now()
    return rec


def record_answer(s, answer_text, route, source):
    """老黄回答后写台账，算出「上一轮选的类型」与「本轮是否变更」。"""
    rnd = int(s.get("round") or 1)
    rec = _ask_rec(s, rnd)
    prev = ""
    for x in _ask_hist(s):
        if not isinstance(x, dict) or int(x.get("round") or 0) >= rnd:
            continue
        if x.get("route"):
            prev = str(x["route"])
    picked = route or "extract"
    rec["answer"] = answer_text
    rec["route"] = picked
    rec["answer_at"] = _now()
    rec["source"] = source
    rec["route_prev"] = prev
    rec["route_changed"] = bool(prev and prev != picked)
    s["prev_answer_route"] = prev
    s["last_route_changed"] = rec["route_changed"]
    return rec


# ---------- 回答里贴的图片 / 上传的文件（老黄 2026-11-07 17:37 第 7 条） ----------
# 工作台回答框支持 Ctrl+V 贴图与选文件。附件必须真的落盘、真的读到正文，
# 再追加进会话 material，下一轮分析才看得到；读不到就明确标「未核实」。
SUPPLEMENT_DIR = os.path.join(BASE, "补充素材")
ANSWER_ATT_ALLOW = {
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".pdf",
    ".txt", ".md", ".csv", ".json", ".docx", ".doc", ".xlsx", ".xls",
}
ANSWER_ATT_MAX = 10 * 1024 * 1024        # 单文件 10MB
ANSWER_ATT_TOTAL = 30 * 1024 * 1024      # 单次回答总量 30MB
ANSWER_ATT_MAX_FILES = 8


def save_answer_attachments(s, attachments):
    """把回答里带的附件落盘 → 读正文 → 追加进会话素材；返回给老黄看的一句话摘要。

    安全：只取 basename 且清洗危险字符（防路径穿越）、扩展名白名单、
    base64 严格解码、单文件/总量/数量三重上限。
    """
    if not isinstance(attachments, list) or not attachments:
        return ""
    out_dir = os.path.join(SUPPLEMENT_DIR, str(s.get("id") or "未归属"))
    os.makedirs(out_dir, exist_ok=True)
    rnd = int(s.get("round") or 1)
    saved, notes, total = [], [], 0
    for a in attachments[:ANSWER_ATT_MAX_FILES]:
        if not isinstance(a, dict):
            continue
        name = os.path.basename(str(a.get("name") or "未命名附件"))
        name = re.sub(r'[\\/:*?"<>|\r\n\t]', "_", name).strip()[:80] or "未命名附件"
        ext = os.path.splitext(name)[1].lower()
        if ext not in ANSWER_ATT_ALLOW:
            notes.append(f"{name}（不支持的格式，未入库）")
            continue
        data = str(a.get("data") or "")
        if data.startswith("data:"):
            data = data.split(",", 1)[-1]
        try:
            raw = base64.b64decode(data, validate=True)
        except Exception:
            notes.append(f"{name}（内容损坏，未入库）")
            continue
        if not raw or len(raw) > ANSWER_ATT_MAX:
            notes.append(f"{name}（空文件或超过 10MB，未入库）")
            continue
        total += len(raw)
        if total > ANSWER_ATT_TOTAL:
            notes.append(f"{name}（本批总量超限，未入库）")
            break
        path = os.path.join(out_dir, name)
        with open(path, "wb") as f:
            f.write(raw)
        try:
            body = (watcher.read_text(path) or "").strip()
        except Exception as e:
            body = ""
            watcher.log(f"{s.get('id')} 补充附件读取失败 {name}：{e}")
        if body:
            s["material"] = ((s.get("material") or "")
                             + f"\n\n===== 【老黄第 {rnd} 轮补充附件：{name}】=====\n"
                             + f"【附件正文·已读取】{name}\n{body}\n"
                             + "===== 补充附件结束 =====\n")
            notes.append(f"{name}（读到 {len(body)} 字，已并入原文）")
            saved.append({"name": name, "path": path, "chars": len(body),
                          "read": True, "round": rnd, "at": _now()})
        else:
            s["material"] = ((s.get("material") or "")
                             + f"\n\n[补充附件：{name}] 正文未读到"
                               "（OCR/解析未取到文字），涉及它的结论一律标"
                               "「未核实（附件正文未收到）」。\n")
            notes.append(f"{name}（正文未读到，已标未核实）")
            saved.append({"name": name, "path": path, "chars": 0,
                          "read": False, "round": rnd, "at": _now()})
    if not saved:
        return "；".join(notes)
    s.setdefault("answer_attachments", []).extend(saved)
    s["attachments"] = scan_attachments(s.get("material", ""))
    s["material_gap"] = material_gap(s.get("material", ""))
    watcher.log(f"{s.get('id')} 回答补充附件 {len(saved)} 个：{'；'.join(notes)[:160]}")
    return "；".join(notes)


def _sync_workbench(s, kind, output_files=None):
    """把会话状态同步成工作台待办条目（upsert，按 id 匹配）。

    kind 与工作台四个页卡一一对应：
      req_ask    → ① 追问队列
      req_review → ② 待审队列
      approval   → ④ 待阅队列（产出全文 + 批阅；2026-11-07 老黄要四页卡后恢复）
      ③ 事项管理由工作台自己的 data.json 驱动，不走这里。
    """
    try:
        d = s.get("draft") or {}
        # 展示层单点兜底：无论模型/历史数据给的是字符串还是对象，工作台只收纯文本
        qs = material_brief.normalize_questions(s.get("questions"))[0]
        raw = _read_pending_raw()
        items = raw["items"]
        entry = next((x for x in items if x.get("id") == s["id"]), None)
        if entry is None:
            entry = {"id": s["id"], "created_at": _now(), "review": None,
                     "retrieved_context": [], "source_file": s.get("source_file", ""),
                     "origin": "pipeline"}
            items.insert(0, entry)
        # 换了环节（追问→需求稿、上一轮已答→新一轮追问、重做完成）当作一张新卡：
        # 旧答案/旧评审结论挪进 review_history 留档，不丢、也不残留在新卡上。
        was_redoing = entry.get("status") == "redoing"
        if entry.get("kind") != kind or entry.get("status") != "pending":
            prev = entry.get("review")
            if prev:
                entry.setdefault("review_history", []).append(prev)
            entry["review"] = None
            entry["created_at"] = _now()
        entry["kind"] = kind
        entry["status"] = "pending"
        entry["req_status"] = s.get("status")
        entry["title"] = s.get("title", "")
        entry["questions"] = qs
        entry["round"] = s.get("round") or 0
        # 17:37 老黄：轮次上限要看得见；第 2/3 轮要能翻上一轮问答和上次选的类型
        entry["round_max"] = MAX_ROUNDS
        entry["ask_history"] = [dict(x) for x in _ask_hist(s) if isinstance(x, dict)]
        # 「上一轮你选的处理类型」：新一轮追问卡生成时 prev_answer_route 还是
        # 上次回答留下的旧值，须从台账取最近一个已答轮的类型（2026-11-08 修）。
        last_route = ""
        for x in entry["ask_history"]:
            if isinstance(x, dict) and x.get("route"):
                last_route = str(x["route"])
        entry["prev_route"] = last_route or s.get("prev_answer_route") or ""
        entry["route_changed"] = bool(s.get("last_route_changed"))
        entry["material_gap"] = s.get("material_gap") or ""
        # 素材速览（2026-11-07 老黄：回答追问前要能快速回忆这条对应哪段原文）。
        # 会话里没有就现场按规则层算一份，历史追问卡也能立刻有速览，不必重跑模型。
        entry["material_brief"] = (s.get("material_brief")
                                   or material_brief.brief_for_session(s))
        entry["source_file"] = s.get("source_file", "") or entry.get("source_file", "")
        # 2026-11-08 老黄：卡头要一眼看到时间信息——录音给录音日期+时长(分钟)，
        # 微信转发给收到需求的日期时间；一律 年月日+时:分。
        entry["time_meta"] = material_time.time_meta(
            entry.get("source_file", ""),
            received_at=s.get("created_at") or entry.get("created_at") or "",
            span=(entry.get("material_brief") or {}).get("span", ""))
        entry["draft"] = {
            "title": s.get("title", ""),
            "project": s.get("project") or "超哥需求",
            "iu": "",
            "due": "",
            "requirement": ((f"〖⚠️素材缺口〗{d.get('素材缺口', '')}\n"
                             if d.get("素材缺口") else "")
                            + f"〖背景〗{d.get('背景', '')}\n〖要做的事〗{d.get('要做的事', '')}\n"
                            f"〖交付物〗{d.get('交付物', '')}\n〖验收标准〗{d.get('验收标准', '')}"),
            "questions": qs,
        }
        entry["output_dir"] = s.get("output_dir")
        entry["output_files"] = output_files or []
        entry["exec_failed"] = bool(s.get("exec_failed"))
        entry["workbuddy_fallback"] = bool(s.get("workbuddy_fallback"))
        # 2026-11-09 老黄问「核实细节回答我的是哪个 AI」：先把「这份产出谁写的」
        # 记到卡上，否则页面上连作者都看不到，身份自然对不上。
        entry["executor"] = executor_of(s)
        entry["executor_label"] = executor_label(s)
        # 2026-11-09：换没换执行器要写在新卡上，老黄一眼能看到「说了有没有用」
        entry["redo_executor_note"] = s.get("redo_executor_note") or ""
        entry["redo_executor_from"] = s.get("redo_executor_from") or ""
        entry["redo_executor_to"] = s.get("redo_executor_to") or ""
        entry["generated_at"] = _now()
        # 2026-11-09：重做完成后推回来的卡要能一眼认出是「新产出」，
        # 否则老黄会以为刚点的重做没生效、旧卡还赖在待阅队列里。
        if was_redoing and kind == "approval":
            entry["redo_finished_at"] = _now()
            entry["redo_note"] = s.get("redo_opinion") or ""
        # 17:14 老黄：「回答完一个追问，立马给我生成了一个待审的内容，会有点懵」。
        # 卡上写清来龙去脉：这张不是凭空冒出来的，是你刚才那次回答判出来的。
        answered = int(s.get("answer_count") or 0)
        if kind in ("req_review", "approval") and answered > 0:
            route = s.get("last_answer_route") or s.get("route") or ""
            label = material_brief.ROUTE_LABELS.get(route) or "继续提取需求"
            rnd = int(s.get("last_answer_round") or 0)
            at = s.get("last_answer_at") or ""
            entry["from_ask"] = True
            entry["route"] = route
            entry["route_label"] = label
            entry["answer_round"] = rnd
            entry["answered_at"] = at
            entry["transition_note"] = (
                (f"↳ 由你第 {rnd or '?'} 轮追问的回答生成（判定：{label}）"
                 if kind == "req_review" else
                 f"↳ 这份产出来自你第 {rnd or '?'} 轮追问判定的需求（{label}）")
                + (f" · {at} 回答" if at else "")
                + (" · 在这里确认后才开工" if kind == "req_review" else ""))
        else:
            for k in ("from_ask", "route", "route_label", "answer_round",
                      "answered_at", "transition_note"):
                entry.pop(k, None)
        raw["items"] = items
        _write_pending_raw(raw)
    except Exception as e:
        try:
            watcher.log(f"{s['id']} 工作台同步失败：{e}")
        except Exception:
            pass


def _mark_ask_answered(req_id, answer_text, source="claw"):
    """回答一到就把工作台上的追问卡销掉（留答案记录），防止重复提交。

    无论回答来自飞书还是工作台都走这里：之后 _run_round 若继续追问会
    upsert 成新一轮卡；若信息够了会换成需求确认卡。
    """
    try:
        if not os.path.exists(WORKBENCH_PENDING):
            return
        d = _read_pending_raw()
        changed = False
        for x in d.get("items", []):
            if (x.get("id") == req_id and x.get("status") == "pending"
                    and x.get("kind") == "req_ask"):
                x["status"] = "answered"
                x["answered_at"] = _now()
                x["answer"] = answer_text
                x["answer_source"] = source
                x["review"] = {"action": "answer", "at": _now(),
                               "note": answer_text, "source": source}
                changed = True
        if changed:
            _write_pending_raw(d)
    except Exception as e:
        try:
            watcher.log(f"{req_id} 追问卡销账失败：{e}")
        except Exception:
            pass


def _close_workbench(s, result, note=""):
    """会话终态 → 工作台对应条目标记已处理"""
    try:
        if not os.path.exists(WORKBENCH_PENDING):
            return
        d = _read_pending_raw()
        for x in d.get("items", []):
            if x.get("id") == s["id"] and x.get("status") == "pending":
                x["status"] = result
                if result == "redoing":
                    x["redo_started_at"] = _now()
                    x["redo_executor_note"] = s.get("redo_executor_note") or ""
                    x["redo_executor_to"] = s.get("redo_executor_to") or ""
                x["review"] = {"action": result, "at": _now(),
                               "reason": note if result == "rejected" else "",
                               "note": note if result != "rejected" else ""}
        _write_pending_raw(d)
    except Exception as e:
        try:
            watcher.log(f"{s['id']} 工作台关闭条目失败：{e}")
        except Exception:
            pass


def _start_analysis_worker(req_id):
    """独立进程跑需求分析：心跳只建档案+归档，不被慢模型调用堵住整轮扫描。

    2026-11-07：老黄一次投 16 份录音，原来 new_session 同步调 LLM，
    一轮心跳被最慢的那次调用堵十几分钟，飞书指令与状态推进全没人接。
    """
    worker = os.path.join(BASE, "analysis_worker.py")
    flags = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    try:
        subprocess.Popen(
            [sys.executable, worker, req_id],
            cwd=BASE, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            close_fds=True, creationflags=flags)
        watcher.log(f"{req_id} 分析 worker 已拉起（独立进程，不阻塞心跳）")
        return True
    except Exception as e:
        watcher.log(f"{req_id} 分析 worker 拉起失败，退回同步分析：{e}")
        return False


def _recent_duplicate(source_file, minutes=60):
    """同一素材短时间内已有需求就不再建第二条。

    场景：心跳建完档案、还没归档音频时被重启，文件留在 inbox 下轮会再处理一遍。
    """
    try:
        now = datetime.now()
        for fn in os.listdir(SESSION_DIR):
            if not fn.endswith(".json"):
                continue
            s = json.load(open(os.path.join(SESSION_DIR, fn), encoding="utf-8"))
            if (s.get("source_file") or "") != source_file:
                continue
            try:
                born = datetime.strptime(s.get("created_at", ""), "%Y-%m-%d %H:%M")
            except (ValueError, TypeError):
                continue
            if 0 <= (now - born).total_seconds() <= minutes * 60:
                return s
    except Exception:
        pass
    return None


def new_session(source_file, material, async_round=True):
    """素材入库 → 建会话档案 → 起独立进程分析（不阻塞心跳主循环）"""
    os.makedirs(SESSION_DIR, exist_ok=True)
    dup = _recent_duplicate(source_file)
    if dup is not None:
        watcher.log(f"同素材已有需求 {dup['id']}，跳过重复建会话：{source_file}")
        if dup.get("status") == "analyzing" and not dup.get("draft"):
            _start_analysis_worker(dup["id"])
        return dup
    req_id = "REQ-" + datetime.now().strftime("%Y%m%d-%H%M%S")
    # 素材全文保留，不再 2 万字硬截断（老黄 2026-11-07：截断等于「只看了半段就下结论」）
    gap = material_gap(material)
    s = {"id": req_id, "title": os.path.splitext(source_file)[0],
         "source_file": source_file, "material": material,
         "material_gap": gap, "attachments": scan_attachments(material),
         "round": 0, "history": [], "draft": {}, "questions": [],
         "status": "analyzing", "assignment": None, "doc_url": None,
         "output_dir": None, "self_review_round": 0,
         "created_at": _now(), "updated_at": _now()}
    if gap:
        watcher.log(f"{req_id} 素材含附件缺口，分析时须向老黄索要原件：{gap[:100]}")
    _save(s)
    # 录音台账回写：下次同一份录音重发，能实时查到这条需求的评审状态
    try:
        import audio_dedup
        audio_dedup.link_session(source_file, material, req_id)
    except Exception:
        pass  # 台账只做辅助，不能拖垮需求分析
    watcher.log(f"需求会话建立：{req_id}（来源：{source_file}）")
    watcher.feishu_push(f"已收到素材：{source_file}，需求分析 agent 开工（{req_id}）")
    if async_round and _start_analysis_worker(req_id):
        return s
    return _run_round(s)


def attach_material(req_id, source_file, material, reasons=None, batch_id=None):
    """同一批素材后到 → 挂回已有需求（2026-11-07）。

    全量追加逐条原文、重算附件缺口；状态护栏是死规矩：
      - analyzing/asking/ready → 用完整原文重跑分析（工作台卡片 upsert 更新）
      - 已开工/待批阅 → 只归档，标 pending_material，绝不打回状态、绝不偷偷重跑
      - done/rejected/manual/merged → 不接受挂靠，飞书提示重新提需求
    """
    reasons = reasons or []
    try:
        import material_batch
    except Exception:
        material_batch = None
    s = _load(req_id)
    status = s.get("status")
    # 同一份素材不挂两次（心跳每轮都扫，防重复追加把原文撑爆）
    if material_batch and (material_batch.RE_BATCH_MARK + source_file) in s.get("material", ""):
        return None
    if status not in {"analyzing", "asking", "ready", "approved", "executing",
                      "self_review", "待批阅"}:
        watcher.feishu_push(
            f"检测到与 {req_id} 疑似同批的新素材「{source_file}」，但 {req_id} 已是"
            f"{status} 状态，未自动挂靠，也不会改动已有产出。如需重做请重新提需求。")
        return None
    bid = batch_id or ("BATCH-挂靠-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
    mark = ""
    had_gap = bool(s.get("material_gap"))
    # 会话原本有附件缺口、新素材能对上号 → 写明配对依据并销账，
    # 不能拿「文件名差不多」就把缺口抹掉（老黄：不许瞎猜）
    if had_gap and material_batch:
        for ph in material_batch.placeholder_names(s.get("material", "")):
            blk = material_batch.common_block(ph, source_file)
            if blk:
                mark += (f"{ATTACH_BODY_MARK}{ph}\n"
                         f"【同批对账】本份「{source_file}」与占位符「{ph}」"
                         f"按共享词「{blk}」配对；如不符请人工核对。\n")
    block = (f"\n\n---\n\n## 【同批归拢补充素材】{source_file}\n\n"
             f"归拢时间：{_now()}｜批次：{bid}｜"
             f"依据：{'；'.join(reasons[:3]) or '人工指定'}\n\n"
             + mark + "\n" + (material or "").strip() + "\n")
    s["material"] = s.get("material", "") + block
    s["material_gap"] = material_gap(s["material"])
    s["attachments"] = scan_attachments(s["material"])
    s.setdefault("merged_sources", []).append({
        "batch_id": bid, "at": _now(), "source_file": source_file,
        "reasons": reasons[:5], "paired": bool(mark)})
    s["batch_id"] = s.get("batch_id") or bid
    if status not in {"analyzing", "asking", "ready"}:
        s["pending_material"] = True
    _save(s)
    try:
        if material_batch:
            material_batch.log_batch({
                "action": "后到素材挂靠", "batch_id": bid, "target": req_id,
                "files": source_file, "reasons": reasons[:5],
                "paired": bool(mark), "status": status})
    except Exception:
        pass
    gap = s.get("material_gap") or ""
    watcher.log(f"同批挂靠：{source_file} → {req_id}｜状态 {status}｜"
                f"配对 {bool(mark)}｜剩余缺口 {'有' if gap else '无'}")
    watcher.feishu_push(
        f"同批素材已挂到 {req_id}（未新建需求）：{source_file}\n"
        f"依据：{'；'.join(reasons[:2]) or '人工指定'}\n"
        + (f"配对销账：{mark.count(ATTACH_BODY_MARK)} 个附件正文已对上号。\n" if mark else "")
        + (f"当前仍有素材缺口：{gap[:160]}\n" if gap else "素材缺口已全部销账。\n")
        + ("需求未开工，已用完整原文重新分析。" if status in {"analyzing", "asking", "ready"}
           else "该需求已开工/待批阅，新素材只归档、不改动本次产出；"
                "如需纳入请发「REQ编号 批阅意见：…」重做。"))
    if status in {"analyzing", "asking", "ready"}:
        s["status"] = "analyzing"
        _save(s)
        if _start_analysis_worker(req_id):
            return s
        return _run_round(s)
    return s


def _run_round(s):
    """跑一轮分析：信息够→ready+推待审；不够→asking+飞书推追问"""
    s["round"] += 1
    hist = "\n".join(f"[{'agent' if h[0] == 'a' else '老黄'}] {h[1][:800]}"
                     for h in s["history"])
    material = s.get("material", "")
    gap = s.get("material_gap") or material_gap(material)
    s["material_gap"] = gap
    feed, trunc = material, ""
    if len(feed) > 60000:
        feed = feed[:60000]
        trunc = f"\n（原文共 {len(material)} 字，此处只给前 60000 字；后半段未参与分析，必须在需求稿里注明）"
    budget = (f"【追问预算】现在是第 {s['round']}/{MAX_ROUNDS} 轮，"
              f"还剩 {max(0, MAX_ROUNDS - s['round'])} 轮可追问；"
              f"本轮最多 {MAX_QUESTIONS} 个问题。"
              + ("这是最后一轮，之后系统强制出稿，把最关键的问完。\n"
                 if s["round"] >= MAX_ROUNDS else "\n"))
    # 老黄 17:37：补充回答后，概要要按他新增的信息更新，不能停在第 1 轮的读法
    updates = ((s.get("material_brief") or {}).get("updates")
               or material_brief.answer_updates(_ask_hist(s)))
    upd_txt = "\n".join(f"  · 第{u.get('round')}轮：{u.get('text', '')}"
                        for u in updates[:8])
    user = (f"【原始素材·逐条全文，未经改写，必须逐条读】\n{feed}{trunc}\n\n"
            + (f"【素材缺口】{gap}\n\n" if gap else "")
            + f"【已进行 {s['round']}/{MAX_ROUNDS} 轮】\n" + budget
            + (f"【老黄已补充的要点·内容概要必须据此更新】\n{upd_txt}\n"
               if upd_txt else "")
            + (f"【此前对话】\n{hist}\n" if hist else "")
            + "\n请输出JSON。")
    try:
        j = _extract_json(_llm(ANALYST_SYSTEM, user))
    except Exception as e:
        watcher.log(f"{s['id']} 分析失败：{e}")
        watcher.feishu_push(f"{s['id']} 分析调用失败，下一轮心跳重试")
        s["status"] = "analyzing"
        _save(s)
        return s
    s["title"] = j.get("title") or s["title"]
    s["draft"] = j.get("draft") or {}
    # 2026-11-07 17:00 老黄截图：第二轮问题显示 [object Object]。模型把
    # 「依据原文」塞进 questions 变成了对象数组。这里统一拍平成字符串数组，
    # 并把顺带带来的依据转成 brief.拿不准，证据不丢、照样过原文校验。
    qs, q_ev = material_brief.normalize_questions(j.get("questions"))
    s["questions"] = qs[:MAX_QUESTIONS]
    llm_brief = j.get("brief") or {}
    if any(q_ev):
        reasons = [r for r in (llm_brief.get("拿不准") or []) if isinstance(r, dict)]
        have = {material_brief.question_text(r.get("问题"))[:24] for r in reasons}
        for q, ev in zip(s["questions"], q_ev):
            if ev and q[:24] not in have:
                reasons.append({"问题": q, "依据原文": ev})
        llm_brief["拿不准"] = reasons
    # 追问最多 3 轮（老黄 17:37 定）：第 4 轮起不再问，直接带着未明确项出稿，
    # 把判断权交回需求确认环节，避免为了追问而追问、忘了最初目的。
    complete = bool(j.get("complete")) or s["round"] > MAX_ROUNDS
    if complete:
        s["status"] = "ready"
        s["questions"] = []
        if gap:
            # 缺口由系统按占位符算出，不交给 LLM 自由裁量，避免它偷偷略过
            s["draft"]["素材缺口"] = gap
        s["material_brief"] = material_brief.brief_for_session(s, llm_brief)
        _save(s)
        d = s["draft"]
        # 到 3 轮上限被强制收口时，别悄悄出稿：明确告诉老黄「不再问了，你来拍板」
        forced = (not bool(j.get("complete"))) and s["round"] > MAX_ROUNDS
        watcher.feishu_push(
            f"【需求稿·待评审】{s['id']}：{s['title']}\n"
            + (f"⛔ 已到 {MAX_ROUNDS} 轮追问上限，系统停止追问、带着未明确项出稿，"
               "请你直接在需求确认环节拍板。\n" if forced else "")
            + (f"〖⚠️素材缺口〗{gap}\n" if gap else "")
            + f"〖背景〗{d.get('背景', '')}\n"
            f"〖要做的事〗{d.get('要做的事', '')}\n"
            f"〖交付物〗{d.get('交付物', '')}\n"
            f"〖验收标准〗{d.get('验收标准', '')}\n"
            f"——工作台【待审队列】可确认；不在电脑前就在本群回复，"
            f"如「{s['id']} 通过，让AI做」/"
            f"「{s['id']} 通过，我自己做」/「{s['id']} 通过，分给某人」，"
            f"或「{s['id']} 回答：…」继续补充")
        watcher.log(f"{s['id']} 需求稿就绪：{s['title']}")
        _sync_workbench(s, "req_review")
    else:
        s["status"] = "asking"
        if gap:
            # 附件缺口必须排在第一问，且由系统生成，不指望 LLM 主动想起
            names = "、".join(a["name"] for a in s.get("attachments", [])
                             if not a["read"])[:160]
            ask_att = (f"请把素材里提到的附件原件发我（{names}）；"
                       f"现在只收到文件名，正文没读到，相关内容我只能标「未核实」")
            s["questions"] = ([ask_att] + [q for q in s["questions"]
                                           if "附件原件" not in str(q)])[:MAX_QUESTIONS]
        # 先记台账再算速览：brief 要读得到「本轮问了什么 / 历轮补了什么」
        record_questions(s)
        s["material_brief"] = material_brief.brief_for_session(s, llm_brief)
        _save(s)
        qs = "；".join(f"{i + 1}.{q}" for i, q in enumerate(s["questions"]))
        b = s["material_brief"]
        # 17:37 老黄：群里/卡片上给分部分概要即可，不再铺一堆原文摘句
        peek = "".join(
            f"  · {p.get('part', '')}："
            + "；".join(str(x.get("text", ""))[:34]
                       for x in (p.get("points") or [])[:2]) + "\n"
            for p in (b.get("outline") or [])[:3])
        upd_note = (f"概要已按你第 {b['outline_updated_round']} 轮补充更新。\n"
                    if b.get("outline_updated_round") else "")
        last_note = ("这是最后一轮追问，下一轮直接出需求稿。\n"
                     if s["round"] >= MAX_ROUNDS else "")
        # 2026-11-07 老黄定：追问主入口改到智能工作台（群里信息太杂、断句容易误发）。
        # 群里仍给问题全文 + 原文速览 + 类型判定提示，作为「不在电脑前」的备用通道。
        watcher.feishu_push(
            f"【追问·已同步工作台】{s['id']} {s['title']}（第{s['round']}/{MAX_ROUNDS}轮）\n"
            f"📄 我读到的原件：{b['source_file']}｜{b['kind']}｜{b['material_len']}字"
            + (f"｜{b['span']}" if b.get("span") else "") + "\n"
            + (f"⚠️ 附件原件没收到，正文没读到：{gap[:60]}…\n" if gap else "")
            + last_note
            + (f"我从原件里读到了什么（分部分概要）：\n{peek}" if peek else "")
            + upd_note
            + f"需要你补充：{qs}\n"
            "另请说一句这份素材怎么处理：提取成待办需求 / 只要一份会议纪要或内容总结 / "
            "直接归档不用做 / 其它。类型由你定，我不替你猜。\n"
            "——推荐到智能工作台【追问队列】一次答完（按第 1 轮 / 第 2 轮分组，"
            "能看逐条原文、直接选类型，写完再提交不会误发）；"
            f"不在电脑前就在本群回「{s['id']} 回答：…」")
        watcher.log(f"{s['id']} 第{s['round']}轮追问：{qs[:100]}")
        _sync_workbench(s, "req_ask")
    return s


def apply_answer(req_id, answer_text, source="claw", background=False, route="",
                 attachments=None):
    """老黄的回答到达 → 记入历史 → 销掉追问卡 → 按他判定的类型分流。

    2026-11-07 老黄明确纠正：不是「别问了直接出纪要」，而是**拿不准的都要问**，
    由他判这份素材是「提取需求 / 出纪要 / 出总结 / 直接归档 / 其它」。
    route 来自工作台的结构化选择；飞书群里用自然语言说类型时走严格短语识别兜底。
    attachments：工作台回答里贴的图片/上传的文件（17:37 老黄第 7 条）。
    2026-11-08 老黄：最终的素材处理方式以最后一轮的提交为准——每轮提交都覆盖
    last_answer_route 并按本轮 route 分流（中途改判出纪要/归档立即生效），
    不是沿用第一轮的判定；每轮各选了什么记在 ask_history 供卡片展示。
    """
    s = _load(req_id)
    # 状态守卫：只有追问/分析环节才接受回答。
    # 否则回声或误发消息会把 executing/self_review/待批阅 状态打回 ready，毁掉执行流程
    if s.get("status") not in ("asking", "analyzing"):
        watcher.feishu_push(
            f"{req_id} 当前状态是「{s.get('status')}」，不在回答环节，这条消息已忽略。"
            f"如需批阅请发「{req_id} 批阅意见：…」")
        watcher.log(f"{req_id} 回答被状态守卫拦截（status={s.get('status')}）")
        return s
    route = ((route or "").strip()
             or material_brief.detect_route_from_text(answer_text))
    # 工作台回答里贴的图片 / 上传的文件：落盘、读正文、追加进会话素材，
    # 下一轮分析就能真的读到，不是只留个文件名（老黄 17:37 第 7 条）。
    att_note = ""
    if attachments:
        att_note = save_answer_attachments(s, attachments)
        if att_note:
            answer_text = ((answer_text or "").rstrip()
                           + f"\n\n【本次补充附件】{att_note}")
    # 记下「这次回答」的元信息，供后面生成待审/待阅卡时写清来龙去脉。
    # 老黄 17:14：回答完追问立刻冒出一张待审卡会懵，卡片必须能自证来路。
    s["answer_count"] = int(s.get("answer_count") or 0) + 1
    s["last_answer_at"] = _now()
    s["last_answer_route"] = route or "extract"
    s["last_answer_round"] = int(s.get("round") or 1)
    s["last_answer_source"] = source
    # 17:37 老黄：第 2/3 轮要能翻上一轮问答与上次选的类型，改了要看得见
    rec = record_answer(s, answer_text, route, source)
    if route in ("minutes", "summary"):
        return _answer_as_deliverable(s, answer_text, route, source)
    if route == "archive":
        return _answer_as_archive(s, answer_text, source)
    # extract / other / 没判类型：原逻辑，继续把拿不准的问清楚
    s["history"].append(["u", f"{_now()} {source}：{answer_text}"])
    s["status"] = "analyzing"
    _save(s)
    _mark_ask_answered(req_id, answer_text, source)
    # 群只同步状态，不要求老黄再回一遍
    tail = ""
    if rec.get("route_changed"):
        old_label = material_brief.ROUTE_LABELS.get(rec.get("route_prev"),
                                                    rec.get("route_prev") or "未选")
        new_label = material_brief.ROUTE_LABELS.get(rec.get("route"),
                                                    rec.get("route") or "未选")
        tail += f"处理类型由「{old_label}」变更为「{new_label}」，已按本轮选择执行。"
    if att_note:
        tail += f"补充附件已入库：{att_note[:90]}。"
    if source == "workbench":
        watcher.feishu_push(
            f"{req_id} 你已在智能工作台回答追问，AI 继续分析（状态同步，群里无需重复回复）。"
            "结果稍后会出现在工作台【待审队列】或【追问队列】，不用在这里等"
            + (f"\n{tail}" if tail else ""))
    elif source != "feishu":
        snippet = (answer_text or "").strip().replace("\n", " ")[:40]
        watcher.feishu_push(f"{req_id} 已收到你的回答「{snippet}…」，agent 继续分析"
                            + (f"\n{tail}" if tail else ""))
    if background and _start_analysis_worker(req_id):
        return s
    return _run_round(s)


def _answer_as_deliverable(s, text, route, source):
    """老黄判定「只要一份会议纪要 / 内容总结」→ 不再追问，直接出需求确认卡。

    四要素由系统按原文事实构造（不编造内容），交付物按老黄判的类型写死；
    仍需他在工作台点一次「确认」才开工，不跳过需求确认这道关。
    """
    label = material_brief.ROUTE_LABELS.get(route, route)
    b = s.get("material_brief") or material_brief.brief_for_session(s)
    extra = (text or "").strip()
    # 文本只是「只要一份会议纪要」这类类型表述时，不重复拼进交付物
    if len(extra) <= 24 and material_brief.detect_route_from_text(extra):
        extra = ""
    if route == "minutes":
        # 老黄 2026-11-07 16:47 定的纪要硬规格：三块缺一不可，写进需求确认卡让他先过目
        deliverable = meeting_minutes.deliverable_spec(extra[:160] if extra else "")
        task = meeting_minutes.task_spec()
        acceptance = meeting_minutes.acceptance_spec()
        s["minutes_spec"] = meeting_minutes.SPEC_VERSION
    else:
        deliverable = b.get("suggest_deliverable") or "一份内容总结"
        if extra:
            deliverable += f"；老黄补充：{extra[:160]}"
        task = ("按逐条原文整理，保留结论、讨论点、待办与分歧；"
                "不添加原文没有的信息；转写不清或存疑处标「未核实」并给出原文位置。")
        acceptance = ("每条内容都能回溯到原文（带时间戳/出处）；人名、数字、时间以原文为准；"
                      "存疑处明确标注，不擅自推断；没读到的附件内容不得写成已读。")
    s["history"].append(
        ["u", f"{_now()} {source}：判定「{label}」" + (f"。{extra}" if extra else "")])
    s["questions"] = []
    s["status"] = "ready"
    s["route"] = route
    s["draft"] = {
        "背景": (f"素材来源：{s.get('source_file', '')}（{b.get('kind', '')}，"
                 f"共 {b.get('material_len', 0)} 字"
                 + (f"，{b['span']}" if b.get("span") else "") + "）。"
                 f"老黄判定为「{label}」，不提取待办需求，只按逐条原文整理。"),
        "要做的事": task,
        "交付物": deliverable,
        "验收标准": acceptance,
    }
    if s.get("material_gap"):
        s["draft"]["素材缺口"] = s["material_gap"]
    _save(s)
    _mark_ask_answered(s["id"], f"[{label}] {extra}", source)
    watcher.log(f"{s['id']} 老黄判定「{label}」，已生成需求确认卡，停止追问")
    watcher.feishu_push(
        f"{s['id']} 你判定「{label}」，不再追问，已按现有原文生成需求确认卡"
        f"（交付物：{deliverable[:70]}）。这张卡由你刚才的回答生成，"
        "在智能工作台【待审队列】，你点确认后才开工。")
    _sync_workbench(s, "req_review")
    return s


def _answer_as_archive(s, text, source):
    """老黄判定「直接归档、不用做」→ 销卡、留档、不生成任何产出。"""
    label = material_brief.ROUTE_LABELS["archive"]
    s["history"].append(
        ["u", f"{_now()} {source}：判定「{label}」" + (f"。{text}" if text else "")])
    s["questions"] = []
    s["status"] = "done"
    s["route"] = "archive"
    _save(s)
    try:
        d = _read_pending_raw()
        changed = False
        for x in d.get("items", []):
            if (x.get("id") == s["id"] and x.get("status") == "pending"
                    and x.get("kind") == "req_ask"):
                x["status"] = "archived"
                x["answered_at"] = _now()
                x["answer"] = text
                x["answer_source"] = source
                x["route"] = "archive"
                x["review"] = {"action": "archived", "at": _now(),
                               "note": text, "source": source}
                changed = True
        if changed:
            _write_pending_raw(d)
    except Exception as e:
        watcher.log(f"{s['id']} 归档销卡失败：{e}")
    watcher.log(f"{s['id']} 老黄判定「{label}」，已归档，不生成产出")
    watcher.feishu_push(f"{s['id']} 你判定「{label}」，已从待办移除并留档，不会生成产出。")
    return s


# ---------- 阶段2/3：评审 + 分工 + 交付包 ----------

def apply_review(req_id, verdict, assignment=None, note="", executor="codex"):
    """评审指令到达：verdict=通过/驳回；assignment=self 或 同事名"""
    s = _load(req_id)
    if verdict == "驳回":
        s["status"] = "rejected"
        _save(s)
        _close_workbench(s, "rejected", note or "工作台/飞书驳回")
        watcher.feishu_push(f"{req_id} 已驳回，素材已归档，流程结束")
        watcher.log(f"{req_id} 评审驳回")
        return s
    s["status"] = "approved"
    s["assignment"] = assignment or "未指定"
    if note:
        s["review_note"] = note
        s.setdefault("history", []).append(["u", f"{_now()} 工作台评审补充：{note}"])
        watcher.log(f"{req_id} 评审补充：{note[:80]}")
    _save(s)
    _close_workbench(s, "approved",
                     f"分工：{s['assignment']}" + (f"；补充：{note}" if note else ""))
    # 分工四分类：ai|codex|dsh|workbuddy=派AI执行 / self|manual=老黄人工做（不派AI） / 其他=同事交付包
    # 2026-11-08 老黄：codex/dsh 之外加「让 AI 做（workbuddy）」，workbuddy=内置模型直接出稿。
    # assignment 直接点名执行器时以它为准；assignment=="ai" 时看 executor 参数（飞书「ai|dsh」带的）
    if s["assignment"] in ("ai", "codex", "dsh", "workbuddy"):
        if s["assignment"] in ("codex", "dsh", "workbuddy"):
            executor = s["assignment"]
        elif executor not in ("codex", "dsh", "workbuddy"):
            executor = "codex"
        watcher.feishu_push(f"{req_id} {s['title']} 通过，由 {executor} 自动执行")
        return dispatch(s, executor)
    if s["assignment"] in ("self", "manual", "人工"):
        s["status"] = "manual"
        _save(s)
        watcher.feishu_push(
            f"{req_id} {s['title']} 通过，分工：你自己人工做（不派AI）。"
            f"做完后群里发「{req_id} 批阅可以」归档，或发「{req_id} 批阅意见：…」让AI协助")
        watcher.log(f"{req_id} 人工执行登记")
        return s
    pkg = build_handoff(s, s["assignment"])
    watcher.feishu_push(
        f"{req_id} {s['title']} 通过，分工：{s['assignment']}。交付包已生成（见下条）")
    watcher.feishu_push(pkg)
    watcher.log(f"{req_id} 交付包已生成（{s['assignment']}）")
    return s


def build_handoff(s, colleague):
    """同事交付包：背景+要做的事+预期结果，老黄直接复制转发"""
    d = s.get("draft") or {}
    return (
        f"——交付包（转发给 {colleague}）——\n"
        f"【需求】{s['title']}\n"
        f"【背景】{d.get('背景', '')}\n"
        f"【要做的事】{d.get('要做的事', '')}\n"
        f"【预期结果】{d.get('交付物', '')}（验收：{d.get('验收标准', '')}）"
        + (f"\n【老黄补充】{s.get('review_note', '')}" if s.get("review_note") else "")
    )


# ---------- 阶段4：Codex/DSH 调度 + 自批阅 ----------

EXEC_SYSTEM = """你是执行评审员。对照需求的验收标准，检查执行产出是否合格。
只输出JSON：{"pass": true/false, "issues": ["具体问题1", ...], "summary": "一句话结论"}"""


def _find_cli():
    """找可用的执行 CLI：优先 Codex，其次 DSH"""
    for cli in ("codex", "dsh"):
        for d in os.environ.get("PATH", "").split(os.pathsep):
            p = os.path.join(d, cli + ".cmd")
            if os.path.exists(p):
                return cli, p
            p2 = os.path.join(d, cli + ".exe")
            if os.path.exists(p2):
                return cli, p2
    return None, None

CODEX_JS = r"D://Codex CLI//node_modules//@openai//codex//bin//codex.js"


DSH_BIN = r"D:\DSH\node_modules\@deepseek-ai\dsh\lib\bin.js"


def executor_available(executor):
    """指定执行器在本机是否真能干活；不能就别切，明说，不静默回退。

    _exec_cmd 有个历史行为：dsh 不存在时会悄悄退回 codex。若在这里不拦，
    老黄点名「用 DSH」会看到卡上写 DSH、实际却是 Codex 干的。
    """
    e = str(executor or "").lower()
    if e == "workbuddy":
        return True
    if e == "dsh":
        return os.path.exists(DSH_BIN)
    if e == "codex":
        return os.path.exists(CODEX_JS) or bool(_find_cli()[1])
    return False


def _exec_cmd(prompt, executor="codex"):
    """执行器路由：codex（默认，已验证）/ dsh（headless 模式，结果输出到 stdout）。
    workbuddy 不走外部 CLI，这里永远返回 None（出稿走 run_workbuddy_exec）。"""
    if executor == "workbuddy":
        return None
    if executor == "dsh" and os.path.exists(DSH_BIN):
        return ["node", DSH_BIN, "--profile", "headless", prompt]
    if os.path.exists(CODEX_JS):
        return ["node", CODEX_JS, "exec", "-s", "workspace-write",
                "--skip-git-repo-check", prompt]
    cli, cli_path = _find_cli()
    if cli_path:
        return [cli_path, "exec", "-s", "workspace-write",
                "--skip-git-repo-check", prompt]
    return None


def dispatch(s, executor="codex"):
    """自己做 → 后台线程调执行器 → 自批阅循环 → 达标推批阅（不阻塞心跳）"""
    s["status"] = "executing"
    s["executor"] = executor
    out_dir = output_dir_for(s)
    os.makedirs(out_dir, exist_ok=True)
    s["output_dir"] = out_dir
    # 逐条原文随任务一起落盘：以前产出目录是空的，执行 AI 只能凭需求稿摘述瞎写
    gap = write_material_files(s, out_dir)
    if gap:
        watcher.log(f"{s['id']} 派发时检测到附件缺口，已写入 _素材缺口.md")
    _save(s)
    # workbuddy 执行器不走外部 CLI：内置模型直接出稿，不需要本机装 codex/dsh
    if executor == "workbuddy":
        watcher.feishu_push(f"{s['id']} {s['title']} 已开始执行（workbuddy 内置模型直接出稿，完成会推送）")
        _start_worker(s["id"], out_dir, "exec")
        return s
    cmd = _exec_cmd(build_exec_prompt(s), executor)
    if not cmd:
        watcher.feishu_push(
            f"{s['id']} 本机没找到 codex/dsh CLI，无法自动干活。"
            f"需求稿在会话档案里，请人工处理或安装 CLI")
        s["status"] = "approved"
        _save(s)
        return s
    watcher.feishu_push(f"{s['id']} {s['title']} 已开始执行（{executor} 独立进程，完成会推送）")
    _start_worker(s["id"], out_dir, "exec")
    return s


def _start_worker(req_id, out_dir, mode="exec"):
    """独立进程拉起执行/自批阅：父进程（心跳或工作台）重启不会带走它。

    2026-11-07 修复：原先用 threading.Thread(daemon=True)，父进程一重启，
    正在跑的 codex 直接被杀，会话永远卡在 executing。
    """
    worker = os.path.join(BASE, "exec_worker.py")
    flags = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    return subprocess.Popen(
        [sys.executable, worker, req_id, mode],
        cwd=out_dir, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        close_fds=True, creationflags=flags)


def _dispatch_sync(req_id):
    s = _load(req_id)
    out_dir = s["output_dir"]
    try:
        if s.get("executor") == "workbuddy":
            run_workbuddy_exec(s)
        else:
            r = subprocess.run(_exec_cmd(build_exec_prompt(s), s.get("executor", "codex")),
                               capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=3600, cwd=out_dir,
                               stdin=subprocess.DEVNULL,
                               creationflags=0x08000000)
            with open(os.path.join(out_dir, "_执行日志.txt"), "w", encoding="utf-8") as f:
                f.write((r.stdout or "") + "\n" + (r.stderr or ""))
    except Exception as e:
        watcher.feishu_push(f"{s['id']} 执行失败：{e}")
        s["status"] = "approved"
        _save(s)
        return
    self_review(s)


# 2026-11-09 老黄：「我不是技术小哥，我是产品经理，产出物更多的是文档，而不是代码」。
# 以前执行器会把 .mjs/.json/测试日志/截图和报告一起平铺在产出目录，
# 批阅页再把它们全列成「验收文档」，老黄根本不知道该读哪份。
# 这里给所有外部 CLI 执行器定死交付形态：一份一页纸导读 + 文档分层 + 代码归拢。
DELIVERY_SHAPE = (
    "\n【交付形态·硬性要求｜验收人是产品经理，不是工程师】\n"
    "1. 产出目录根目录必须放一份 `★先看我_一页纸验收导读.md`，控制在 One Page 内，"
    "用大白话写清四件事：① 这次到底交了什么；② 上面「验收标准」逐条对照，做到没、"
    "在哪份文档里能看到；③ 哪些还没做、还缺什么授权或资料（必须照实写，不许包装成已完成）；"
    "④ 剩下那些文件分别是干嘛的、给谁看。老黄只读这一份就能决定通过还是重做。\n"
    "2. 给人看的报告放 `报告/`，调研表格放 `调研工具/`，出处与验证记录放 `证据/`，"
    "全部是 .md 文档，不要交代码当交付物。\n"
    "3. 确需附带的脚本、配置、测试日志、截图一律收进 `技术附件/` 子目录，"
    "不要散落在根目录；导读里用一句话写明「这些是给工程同事交接的，产品验收不用看」。\n"
    "4. 不要给老黄一份几十个文件平铺的清单；README.md 里的「阅读顺序」"
    "第一条必须就是那份 `★先看我_一页纸验收导读.md`。\n"
)


def build_exec_prompt(s):
    d = s.get("draft") or {}
    extra = (s.get("review_note") or "").strip()
    gap = s.get("material_gap") or material_gap(s.get("material", ""))
    prompt = (
        "【第一步·必做】先用工具读当前目录的 `_原始素材.md`，那是老黄发来的逐条原文全文"
        "（未经改写）。必须逐条读完再动手；下面的需求稿只是索引，严禁只凭摘述推断，"
        "更不许写「仅据摘述整理」「未核对原始聊天」「未读取PDF正文」这类免责声明。\n"
        + (f"【素材缺口】{gap}\n"
           f" `_素材缺口.md` 里列的附件只收到文件名，涉及它们的结论一律标"
           f"「未核实（附件正文未收到）」，不得凭文件名猜内容。\n" if gap else "")
        + f"\n背景：{d.get('背景', '')}\n任务：{d.get('要做的事', '')}\n"
          f"交付物：{d.get('交付物', '')}\n验收标准：{d.get('验收标准', '')}\n"
          f"请在当前目录完成产出。\n"
        + DELIVERY_SHAPE
        + (f"\n老黄评审补充（务必遵守）：{extra}" if extra else ""))
    # 会议纪要三块硬规格：按会话标记注入，历史已判 minutes 的单子不用改需求稿也生效
    if s.get("route") == "minutes" or s.get("minutes_spec"):
        prompt += meeting_minutes.exec_instructions()
    # 2026-11-09：老黄批阅时核实过的细节，重做时按核实口径写，别再让他问一遍
    vlog = []
    try:
        e = next((x for x in _read_pending_raw().get("items", [])
                  if x.get("id") == s.get("id")), None)
        if e:
            vlog = [x for x in (e.get("verify_log") or []) if isinstance(x, dict)][-5:]
    except Exception:
        vlog = []
    if vlog:
        prompt += ("\n【老黄批阅时核实过的细节（重做请照此口径，别写回旧说法）】\n"
                   + "\n".join(f"- 问：{x.get('q', '')}\n  答：{str(x.get('a', ''))[:300]}"
                               for x in vlog))
    # 2026-11-10：落笔边界放在最后，四条出稿路径口径一致
    prompt += "\n" + meeting_minutes.FIDELITY_RULES
    return prompt


WORKBUDDY_EXEC_SYSTEM = (
    "你是需求执行者（WorkBuddy 内置模型直接出稿）。用户给你的「逐条原文全文」是老黄发来的"
    "原件（未经改写），交付物只能依据它写；拿不准的照实标注，严禁编造出处。"
    "直接输出交付物的 Markdown 正文：不要开场白、不要解释过程、不要用 ``` 把整篇包起来。"
)


def run_workbuddy_exec(s, redo_note=""):
    """workbuddy 执行器：不走 codex/dsh 外部 CLI，内置模型按逐条原文直接出稿。

    2026-11-08 老黄要求：分工下拉在 codex/dsh 之外加「让 AI 做（workbuddy）」。
    外部 CLI 靠工具自己翻文件；这里是模型直出，所以把 _原始素材.md 全文塞进 prompt。
    产出写 out_dir/交付物.md（会议纪要写 会议纪要.md），自批阅照旧。
    redo_note：自批阅不达标/老黄批阅意见，带问题让模型重写。
    """
    out_dir = s["output_dir"]
    d = s.get("draft") or {}
    material = ""
    try:
        material = open(os.path.join(out_dir, "_原始素材.md"),
                        encoding="utf-8").read()[:60000]
    except OSError:
        material = (s.get("material") or "")[:60000]
    gap = s.get("material_gap") or ""
    extra = (s.get("review_note") or "").strip()
    prompt = (
        "【逐条原文全文（老黄发来的原件，未经改写）】\n" + (material or "（无）")
        + (f"\n【素材缺口】{gap}：涉及这些附件的结论一律标"
           f"「未核实（附件正文未收到）」，不得凭文件名猜。\n" if gap else "")
        + f"\n背景：{d.get('背景', '')}\n任务：{d.get('要做的事', '')}\n"
          f"交付物：{d.get('交付物', '')}\n验收标准：{d.get('验收标准', '')}\n"
        + (f"\n老黄评审补充（务必遵守）：{extra}" if extra else ""))
    is_minutes = s.get("route") == "minutes" or bool(s.get("minutes_spec"))
    if is_minutes:
        prompt += meeting_minutes.exec_instructions()
    prompt += "\n" + meeting_minutes.FIDELITY_RULES
    if redo_note:
        prompt += f"\n\n上一轮产出被认为不合格，请按下面意见修正后完整重写：\n{redo_note}"
    text = (_llm(WORKBUDDY_EXEC_SYSTEM, prompt, timeout=600) or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[A-Za-z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()
    name = "会议纪要.md" if is_minutes else "交付物.md"
    with open(os.path.join(out_dir, name), "w", encoding="utf-8") as f:
        f.write(text + "\n")
    with open(os.path.join(out_dir, "_执行日志.txt"), "w", encoding="utf-8") as f:
        f.write(f"workbuddy 内置模型直接出稿 → {name}（{len(text)} 字）\n")
    watcher.log(f"{s['id']} workbuddy 出稿完成：{name} {len(text)} 字")


REVIEW_SYSTEM = """你是执行评审员。对照验收标准和【原始素材】检查执行产出是否合格。
硬性否决项（命中任意一条必须 pass=false，不许放行）：
- 产出出现「仅据摘述整理」「未核对原始聊天」「未核对原表」「未读取/未复述PDF正文」
  「尚未核对」「目录为空」等免责声明，说明干活时没读老黄发来的逐条原文；
- 素材提到 PDF/图片等附件但正文没读到时，产出把附件内容当已知事实写、未标「未核实」；
- 关键结论在逐条原文里找不到出处，属于凭文件名、标题或常识推测。
其余按验收标准逐条核对，产出与原文冲突也算不合格。
只输出JSON：{"pass": true/false, "issues": ["具体问题"], "summary": "一句话"}""" \
    + "\n" + meeting_minutes.FIDELITY_RULES


def _list_outputs(out_dir):
    """产出目录里非日志文件清单"""
    try:
        return [f for f in os.listdir(out_dir)
                if not f.startswith("_") and os.path.isfile(os.path.join(out_dir, f))]
    except Exception:
        return []


def _push_outputs(s, out_dir):
    """产出物直接推飞书群：文本类贴内容（截断），其他上传文件消息"""
    try:
        files = [f for f in os.listdir(out_dir)
                 if not f.startswith("_") and os.path.isfile(os.path.join(out_dir, f))]
    except Exception:
        return
    for f in files[:5]:
        p = os.path.join(out_dir, f)
        ext = os.path.splitext(f)[1].lower()
        if ext in (".md", ".txt", ".csv", ".json"):
            try:
                content = open(p, encoding="utf-8", errors="replace").read()
            except Exception:
                continue
            # 会议纪要按三块结构保真截取：直接掐前 3000 字会把②待办表、③风险
            # 整块切掉，老黄在群里会以为只写了半份（他早就反馈过「看不到具体产物」）。
            if s.get("route") == "minutes" or s.get("minutes_spec"):
                body = meeting_minutes.preview_text(content, p)
            else:
                body = content[:3000] + ("\n…（内容过长已截断，完整文件随后私发/见本机）"
                                         if len(content) > 3000 else "")
            watcher.feishu_push(f"【产出内容】{s['id']}｜{f}\n{body}")
        else:
            watcher.feishu_push(f"【产出文件】{s['id']}｜{f}（见下一条文件消息）")
            watcher.feishu_push_file(p)


def self_review(s):
    """自批阅：评审 LLM 按验收标准打分，不达标打回重做（上限3轮）"""
    s["status"] = "self_review"
    s["self_review_round"] += 1
    _save(s)
    # 执行中页卡要能从「正在写产出」切到「正在自检第 N 轮」
    try:
        run_marker_touch(s["id"], stage=f"正在自检（第 {s['self_review_round']} 轮）")
    except Exception:
        pass
    out_dir = s["output_dir"]

    def _collect():
        got = []
        for root, dirs, fs in os.walk(out_dir):
            dirs[:] = [d for d in dirs if d not in OUTPUT_JUNK_DIRS]
            for f in fs:
                if f.startswith("_"):
                    continue
                p = os.path.join(root, f)
                try:
                    got.append(f"== {f} ==\n" + open(p, encoding="utf-8",
                                                     errors="replace").read()[:4000])
                except Exception:
                    pass
            if len(got) >= 60:
                break
        return got

    files = _collect()
    # 2026-11-08 老黄：待阅卡必须有真产出。执行器（dsh/codex）挂了不空转——
    # 0 产出自动切 workbuddy 内置模型补出稿一次；补救也失败就如实标「执行未产出」，
    # 不再假装「已干完并自检」混进待阅。
    if not files and s.get("executor") != "workbuddy" and not s.get("workbuddy_fallback"):
        s["workbuddy_fallback"] = True
        _save(s)
        watcher.log(f"{s['id']} 执行器没产出文件，自动切 workbuddy 内置模型补出稿")
        try:
            run_workbuddy_exec(s)
            watcher.feishu_push(
                f"{s['id']} 执行器没产出文件，已自动改用 workbuddy 内置模型补出稿，继续自检")
        except Exception as e:
            watcher.log(f"{s['id']} workbuddy 补出稿失败：{e}")
        files = _collect()
    if not files:
        s["status"] = "待批阅"
        s["exec_failed"] = True
        _save(s)
        watcher.feishu_push(
            f"⚠️ {s['id']} {s['title']} 执行器和 workbuddy 补救都没产出文件，"
            f"卡上已如实标「执行未产出」。可在工作台点「用 workbuddy 补出稿」再试，"
            f"或直接批阅意见重做。产出目录：{out_dir}")
        _sync_workbench(s, "approval", [])
        return s
    d = s.get("draft") or {}
    raw = ""
    try:
        raw = open(os.path.join(out_dir, "_原始素材.md"), encoding="utf-8").read()[:8000]
    except OSError:
        pass
    # 2026-11-07 老黄定的纪要三块硬规格：先做机器可判的结构预检（读完整产出，
    # 不用上面给模型看的 4000 字摘要，避免长纪要后半截被截掉而误判缺块）。
    is_minutes = s.get("route") == "minutes" or bool(s.get("minutes_spec"))
    hard_issues = []
    if is_minutes:
        # 2026-11-08：纪要预检只读**主文件**。原先把目录里所有 md/txt 拼一起喂 lint，
        # 多个产出文件会让篇幅检查算出假超标（老黄反馈"所有纪要都没法看"后重做）。
        full_text, src_len = "", 0
        main = os.path.join(out_dir, "会议纪要.md")
        if not os.path.isfile(main):
            cands = []
            for root, dirs, fs in os.walk(out_dir):
                dirs[:] = [d for d in dirs if d not in OUTPUT_JUNK_DIRS]
                for f in fs:
                    if f.startswith("_"):
                        continue
                    if os.path.splitext(f)[1].lower() != ".md":
                        continue
                    p = os.path.join(root, f)
                    try:
                        cands.append((os.path.getsize(p), p))
                    except OSError:
                        pass
            main = max(cands)[1] if cands else ""
        for p in (main, os.path.join(out_dir, "_原始素材.md")):
            if not p or not os.path.isfile(p):
                continue
            try:
                t = open(p, encoding="utf-8", errors="replace").read()
            except OSError:
                continue
            if p == main:
                full_text = t
            else:
                src_len = len(re.sub(r"\s", "", t))
        hard_issues = meeting_minutes.lint(full_text, src_len=src_len)
        if hard_issues:
            watcher.log(f"{s['id']} 纪要结构预检不达标：{'；'.join(hard_issues)[:120]}")
    system = REVIEW_SYSTEM + (meeting_minutes.review_checks() if is_minutes else "")
    user = (f"【需求】{s['title']}\n【验收标准】{d.get('验收标准', '')}\n"
            + (f"【原始素材·用于核对每一条结论的出处】\n{raw}\n" if raw else "")
            + f"【执行产出】\n" + ("\n".join(files) or "（无产出文件）"))
    # 2026-11-10：历轮被判问题带进本轮，逼着逐条复查旧毛病。
    # 但明确「已修正的别再判」，否则评审员照抄旧 issues 会形成打回死循环。
    prev_issues = list(s.get("review_issues_log") or [])
    if prev_issues:
        user += ("\n\n【历轮曾指出的问题·只用于核对是否已修正】\n"
                 + "\n".join(f"- {x}" for x in prev_issues[-12:])
                 + "\n已修正的不要再列为问题；只有仍未修正或本轮新出现的才写进 issues。")
    try:
        j = _extract_json(_llm(system, user))
    except Exception as e:
        hint = ("；结构预检还发现：" + "；".join(hard_issues)[:120]) if hard_issues else ""
        watcher.feishu_push(f"{s['id']} 自批阅调用失败：{e}｜产出在 {out_dir}，等你人工批阅{hint}")
        s["status"] = "待批阅"
        _save(s)
        _sync_workbench(s, "approval", _output_names(out_dir))
        return s
    if hard_issues:
        j["pass"] = False
        j["issues"] = hard_issues + list(j.get("issues") or [])
    if j.get("pass") or s["self_review_round"] >= MAX_SELF_REVIEW:
        s["status"] = "待批阅"
        _save(s)
        if j.get("pass"):
            tag = "自检未发现明显问题，请你批阅"
            summary = f"评审员意见：{j.get('summary', '')}"
        else:
            tag = f"自批阅{MAX_SELF_REVIEW}轮未达标，转人工处理"
            # 把具体问题带上（尤其纪要三块结构预检结果），别只给模型一句话摘要
            detail = "；".join(j.get("issues") or [])[:180]
            summary = (f"未解决问题：{j.get('summary', '')}"
                       + (f"｜具体问题：{detail}" if detail else ""))
        watcher.feishu_push(
            f"✅ {s['id']} {s['title']} {tag}。{summary}\n"
            f"产出在 {out_dir}（内容已随后推送）。"
            f"全文也可在智能工作台【待阅队列】直接看并批阅。"
            f"满意就回「{s['id']} 批阅可以」归档；不满意回「{s['id']} 批阅意见：…」我重做")
        _push_outputs(s, out_dir)
        # 17:14 老黄要四页卡：产出批阅回到工作台第④页「待阅队列」，
        # 因为 /api/req_output 已能在线看全文，当年「看不到内容」的理由不再成立。
        # 飞书群全文推送 + 手机备用批阅通道照旧保留。
        _sync_workbench(s, "approval", _output_names(out_dir))
        watcher.log(f"{s['id']} 自批阅第{s['self_review_round']}轮：{tag}")
        return s
    # 不达标 → 带问题打回重做（workbuddy 路径或外部 CLI 不可用时用内置模型重写）
    issues = "；".join(j.get("issues", []))
    # 2026-11-10：累积存档，别让每次重做都从零开始、同类错误反复犯
    cur = [str(x).strip() for x in (j.get("issues") or []) if str(x).strip()]
    hist = list(s.get("review_issues_log") or []) + cur
    s["review_issues_log"] = hist[-30:]
    _save(s)
    all_issues = "\n".join(f"- {x}" for x in hist[-12:])
    watcher.log(f"{s['id']} 自批阅不达标（{s['self_review_round']}轮）：{issues[:80]}")
    use_wb = (s.get("executor") == "workbuddy" or s.get("workbuddy_fallback")
              or not _exec_cmd(build_exec_prompt(s), s.get("executor", "codex")))
    if use_wb:
        try:
            run_workbuddy_exec(s, redo_note=all_issues)
            with open(os.path.join(out_dir, f"_执行日志_round{s['self_review_round']}.txt"),
                      "w", encoding="utf-8") as f:
                f.write("workbuddy 带问题重写（外部 CLI 不可用或已兜底）\n")
        except Exception as e:
            watcher.log(f"{s['id']} workbuddy 重做失败：{e}")
        return self_review(s)
    prompt = (build_exec_prompt(s)
              + "\n\n【历轮被判问题·请逐条修正，别只改最后一轮】\n" + all_issues
              + f"\n\n【本轮新增问题，优先修正】\n{issues}")
    try:
        r = subprocess.run(_exec_cmd(prompt, s.get("executor", "codex")),
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=3600, cwd=out_dir,
                       stdin=subprocess.DEVNULL,
                           creationflags=0x08000000)
        with open(os.path.join(out_dir, f"_执行日志_round{s['self_review_round']}.txt"),
                  "w", encoding="utf-8") as f:
            f.write((r.stdout or "") + "\n" + (r.stderr or ""))
    except Exception as e:
        watcher.log(f"{s['id']} 重做失败：{e}")
    return self_review(s)


# ---------- 批阅中「核实一个细节」（2026-11-09 老黄） ----------
# 老黄：写文章的产出，有些细节想再跟 AI 核实一下，既不是归档也不是重做，
# 核实清楚再继续。所以这不是第三种终态，而是批阅过程里的中间动作：
# 卡保持 pending 不动、状态机零变化，只把「问了什么 / AI 答了什么」留痕。
# 工作台、飞书、Claw 三条通道共用下面这个函数。
VERIFY_SYSTEM = (
    "你是「交付核实助手」。老黄是产品经理，正在批阅一份 AI 写好的文章/报告，"
    "想核实里面的细节（数字、出处、说法、措辞）之后再决定通过还是重做。\n"
    "写这份产出的可能是 Codex、DSH 或内置 AI，你不是它，也不掌握它当时的想法；"
    "不要假装文档是你写的，只按原文回答。\n"
    "硬规矩：\n"
    "1. 只依据下面给出的交付文档原文回答。不许凭常识补写，不许编数字、出处、时间、人名。\n"
    "2. 文档里写了的，就说「文档里写的是…」，能引就引一小句原文；"
    "文档里没写的，明确说「这份文档里没有」，并说清该去哪份材料或找谁核实。\n"
    "3. 如果那条说法只是推断、假设，或引用了尚未核实的外部资料，"
    "必须点破「这是方案/引用，不是已核实的事实」。\n"
    "4. 用大白话，3～6 句说完，别堆术语、别复述整篇文档、别写长表格。\n"
    "5. 结尾给一句可操作建议，例如「所以你可以照这个口径改」或"
    "「所以重做时让它补上出处」。"
)

# 代码/工程目录里的 README 不是给人验收看的，别塞进核实上下文
_VERIFY_SKIP_DIRS = {"工作台参考版", "技术附件", "agents", "lib", "offline",
                     "src", "tools", "tests", "test", "配置草案", "node_modules"}
_VERIFY_SKIP_NAMES = ("test", "check", "audit", "manifest", "results",
                      "package", "instance.lock", "执行日志")


def _verify_docs(out_dir, limit=26000):
    """收集给人看的产出文档正文。主交付文档优先，总长封顶防爆 prompt。"""
    if not out_dir or not os.path.isdir(out_dir):
        return "", []
    cands = []
    for root, dirs, names in os.walk(out_dir):
        dirs[:] = [d for d in dirs if not d.startswith("_") and d not in OUTPUT_JUNK_DIRS]
        for f in names:
            if f.startswith("_") or not f.lower().endswith((".md", ".txt")):
                continue
            rel = os.path.relpath(os.path.join(root, f), out_dir).replace("\\", "/")
            low = rel.lower()
            if any(k in low for k in _VERIFY_SKIP_NAMES):
                continue
            top = rel.split("/")[0] if "/" in rel else ""
            if top in _VERIFY_SKIP_DIRS:
                continue
            if "★先看我" in rel or "一页纸" in rel or "导读" in rel:
                score = 0
            elif "00_" in rel or "决策摘要" in rel or "验收总表" in rel:
                score = 1
            elif rel.startswith(("交付/", "报告/", "docs/")):
                score = 2
            elif rel in ("README.md", "CURRENT_PROGRESS.md"):
                score = 3
            else:
                score = 4
            cands.append((score, rel, os.path.join(root, f)))
    cands.sort(key=lambda x: (x[0], x[1]))
    chunks, used, picked = [], 0, []
    for _, rel, p in cands:
        room = limit - used
        if room <= 0:
            break
        try:
            t = open(p, encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        if not t.strip():
            continue
        if len(t) > room:
            t = t[:room] + "\n…（本文后续从略）"
        chunks.append(f"\n===== 文件：{rel} =====\n{t}")
        picked.append(rel)
        used += len(t)
    return "\n".join(chunks), picked


def verify_detail(req_id, question, source="workbench"):
    """批阅中核实一个细节：不归档、不重做、不改会话状态，问答记在待阅卡上。

    返回 {"q","a","at","source","files"}。问答同时是「以后重做时的口径」：
    build_exec_prompt 会把最近几条带进重做指令，避免同一个问题反复问。
    """
    q = (question or "").strip()
    if not q:
        raise ValueError("请写清楚要核实哪个细节")
    s = _load(req_id)
    if s.get("status") not in ("待批阅", "ready"):
        raise ValueError(f"该需求当前状态是「{s.get('status')}」，没有可核实的产出")
    docs, names = _verify_docs(s.get("output_dir") or "")
    if not docs:
        raise ValueError("这条需求还没有可读的产出文档，没法核实")

    # 上下文带上最近几轮核实，支持「接着上一个问题再问」
    recent = []
    try:
        e = next((x for x in _read_pending_raw().get("items", [])
                  if x.get("id") == req_id), None)
        if e:
            recent = [x for x in (e.get("verify_log") or []) if isinstance(x, dict)][-4:]
    except Exception:
        recent = []
    ctx = ""
    if recent:
        ctx = ("\n\n【之前核实过的问答（别重复回答，也别和之前说的不一致）】\n"
               + "\n".join(f"问：{x.get('q', '')}\n答：{str(x.get('a', ''))[:400]}"
                           for x in recent))
    ex = executor_of(s)
    ex_label = executor_label(s)
    cfg_model = main_model_name()
    model_name = cfg_model or "内置模型"
    user = (f"【这份产出由谁完成】{ex_label}（你不是它，只依据下面的原文回答）\n"
            f"【交付文档原文】\n{docs}{ctx}\n\n【老黄这次要核实】\n{q}\n\n"
            "请直接回答，不要开场白。")
    # 显式用主模型：_llm 默认会被 config.json 的 analysis_model（分析小模型）覆盖，
    # 那本来是给结构化 JSON 抽取用的，不该拿来答复老黄的核实提问。
    # 2026-11-10 修正口径：内置出稿（workbuddy）实际也走 analysis_model（glm-4-plus），
    # 答问用的是主模型（glm-5.3-flash），两者不是同一个模型，别说成「同源」。
    answer = (_llm(VERIFY_SYSTEM, user, timeout=180,
                   model=cfg_model or None) or "").strip()
    if not answer:
        raise RuntimeError("模型这次没返回答复，稍后再问一次即可（产出和队列都没动）")
    # 出稿模型未记入档案，无法证明同源；保守按「不同」写，别再冒充同一个 AI
    same_ai = False
    answer_who = (f"内置核实助手（{model_name}），只依据文档原文回答；"
                  f"不是写这份产出的 {ex_label}")
    rec = {"q": q, "a": answer, "at": _now(), "source": source,
           "files": names[:8], "executor": ex,
           "executor_label": ex_label, "answer_model": model_name,
           "answer_who": answer_who, "same_ai": same_ai}

    # 只写工作台台账：不动会话档案，避开与重做 worker 并发写同一份 JSON
    d = _read_pending_raw()
    hit = False
    for x in d.get("items", []):
        if x.get("id") == req_id and x.get("status") in ("pending", "redoing"):
            vl = x.get("verify_log")
            if not isinstance(vl, list):
                vl = []
                x["verify_log"] = vl
            vl.append(rec)
            hit = True
    if not hit:
        raise ValueError("这条产出已不在待阅队列，不能核实")
    _write_pending_raw(d)
    return rec


def apply_feedback(req_id, opinion, final_ok=False):
    """批阅意见到达：final_ok=True → 完成；否则带意见后台重做。
    意见里含终止意图（自己做完了/不用做了/归档）→ 直接归档，不重做"""
    s = _load(req_id)
    text = (opinion or "").strip()
    if not final_ok and re.search(
            r"((我|自己|本人).{0,3}已?经?(做完|完成|交付)了?|不用(给?AI)?做了|不需要.{0,6}做了|归档吧|归档$|到此为止|取消(这个|该)?需求)",
            text):
        final_ok = True
        watcher.log(f"{req_id} 批阅意见含终止意图，直接归档：{text[:50]}")
    if final_ok:
        s["status"] = "done"
        _save(s)
        _close_workbench(s, "approved", "批阅通过")
        watcher.feishu_push(f"{req_id} {s['title']} 批阅通过，状态已变更：已完成")
        return s
    s["history"].append(["u", f"批阅意见：{opinion}"])
    s["self_review_round"] = 0
    s["status"] = "executing"
    s["redo_opinion"] = text
    s["redo_at"] = _now()
    # 2026-11-09 老黄：意见里点名「用 Codex 重做」必须真的换执行器。
    # 以前这句话只进 prompt，executor 沿用旧值，DSH 做的还是 DSH 做。
    old_exec = executor_of(s) or "codex"
    target, snippet = parse_redo_executor(text)
    switch_note = ""
    if target and target != old_exec:
        if executor_available(target):
            s["executor"] = target
            if target != "workbuddy":
                # 不清掉的话 _redo_sync 会走内置出稿分支，换了也白换
                s.pop("workbuddy_fallback", None)
            switch_note = (f"按你的批阅意见，本次重做改由 {EXECUTOR_LABELS[target]} 执行"
                           f"（原来是 {EXECUTOR_LABELS.get(old_exec, old_exec)}）")
            watcher.log(f"{req_id} 重做换执行器 {old_exec} → {target}；意见片段：{snippet}")
        else:
            switch_note = (f"你要求用 {EXECUTOR_LABELS[target]} 重做，但本机没装这个执行器，"
                           f"本次仍由 {EXECUTOR_LABELS.get(old_exec, old_exec)} 执行")
            watcher.log(f"{req_id} 指定执行器 {target} 不可用，保持 {old_exec}")
    elif target:
        switch_note = f"按你的批阅意见，本次重做仍由 {EXECUTOR_LABELS[target]} 执行"
    s["redo_executor_from"] = old_exec
    s["redo_executor_to"] = executor_of(s) or old_exec
    s["redo_executor_note"] = switch_note
    s["redo_executor_at"] = _now()
    _save(s)
    # 2026-11-09 老黄：点「重做」后旧卡必须立刻退出待阅队列。工作台和飞书
    # 两条通道统一在这里销卡，别只改调用点；否则重做完成后 _sync_workbench
    # upsert 回同一张旧卡，旧评审意见还挂着，看起来就像「重做没生效」。
    _close_workbench(s, "redoing", text)
    push = f"{req_id} 已收到批阅意见，按意见重做中"
    if switch_note:
        push += f"（{switch_note}）"
    watcher.feishu_push(push + "，完成再推送")
    if (s.get("executor") != "workbuddy" and not s.get("workbuddy_fallback")
            and not _exec_cmd(build_exec_prompt(s), s.get("executor", "codex"))):
        watcher.feishu_push(f"{req_id} 未找到执行 CLI，意见已记录在会话档案")
        return s
    # 2026-11-09：重做原来用 daemon 线程挂在处理请求的进程里，工作台一重启
    # 就被带走、会话永远卡 executing。改走独立 worker（与 dispatch 同机制）。
    out_dir = output_dir_for(s)
    os.makedirs(out_dir, exist_ok=True)
    _start_worker(s["id"], out_dir, "redo")
    return s


def _redo_sync(req_id, opinion):
    s = _load(req_id)
    out_dir = output_dir_for(s)
    os.makedirs(out_dir, exist_ok=True)
    prompt = build_exec_prompt(s) + f"\n\n老黄批阅意见，请按此修正：\n{opinion}"
    try:
        if s.get("executor") == "workbuddy" or s.get("workbuddy_fallback"):
            run_workbuddy_exec(s, redo_note=f"老黄批阅意见，请按此修正：{opinion}")
        else:
            subprocess.run(_exec_cmd(prompt, s.get("executor", "codex")),
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=3600, cwd=out_dir,
                           stdin=subprocess.DEVNULL,
                               creationflags=0x08000000)
    except Exception as e:
        watcher.log(f"{req_id} 按意见重做失败：{e}")
    self_review(s)

