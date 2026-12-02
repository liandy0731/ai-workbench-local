#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""需求分析 Agent · 状态机版（2026-11-06 阶段1-4）

每个需求一份会话档案（需求会话/REQ-xxx.json），跨天不断。
状态流：analyzing → asking →(回答)→ ready →(评审)→ approved → executing
        → self_review →(达标)→ 待批阅 →(需求方说可以)→ done；评审驳回 → rejected

交互通道：
  推送（机器→人）：飞书 webhook（复用 watcher.feishu_push）
  回答（人→机器）：claw 把需求方的回答落盘到 D:\WorkBuddy\Claw\需求答复\<REQ-ID>*.md，
                 watcher 扫到后调 apply_answer / apply_review
执行：自己做 → subprocess 调 Codex/DSH，产出落 执行产出/<REQ-ID>/；
      自批阅：评审 LLM 按验收标准打分，不达标带问题打回重做（上限3轮），达标才推需求方。
"""
import json
from identity import R  # 身份文案脱敏层
import os
import re
import base64
import contextvars
import subprocess
import sys
import shutil
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta

import requests

import material_brief
import material_time
import meeting_minutes
import model_router
# 2026-11-11 C2 打通：进门分流 / 项目主轴 / 需求→事项 / 执行追问
import intake_router
import project_bridge
import task_bridge
import exec_ask

def is_minutes_session(s):
    """纪要会话判定。

    2026-12-02：新流程进门一律 digest 路线，doc_kind=minutes；老单可能是
    route=minutes 或带 minutes_spec 标记。三套口径必须都认，否则会议纪要的
    正文规格和 lint 自检会被整条跳过（11-11 起纪要正文全是时间戳的根因）。
    """
    return (s.get("route") == "minutes" or bool(s.get("minutes_spec"))
            or s.get("doc_kind") == "minutes")


BASE = os.path.dirname(os.path.abspath(__file__))
SESSION_DIR = os.path.join(BASE, "需求会话")
ANSWER_DIR = r"D:\WorkBuddy\Claw\需求答复"
OUTPUT_DIR = r"D:\Codex CLI\执行产出"  # 2026-11-06 需求方指定：Codex 工作产物区
# 产出目录里的工程垃圾目录：自检/清单都不扫（真单子动辄 2 万文件，会把模型 prompt 撑爆）
OUTPUT_JUNK_DIRS = {"node_modules", ".git", "__pycache__", "dist", "build",
                    "target", ".venv", "venv", ".next", ".idea", ".vscode"}
MAX_ROUNDS = 3       # 追问最多 3 轮（需求方 17:37 定），第 4 轮强制出稿不再问
MAX_QUESTIONS = 5    # 每轮追问最多 5 个问题（需求方 17:37 定）
MAX_SELF_REVIEW = 3  # 自批阅轮数上限

# ---------- 素材保真（2026-11-07 需求方质疑「不看原文不看PDF怎么不是瞎猜」后补） ----------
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
    """只有附件名、没读到正文 → 返回一段必须让需求方看见的缺口说明；否则空串"""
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
import watcher  # 复用 feishu_push / notify / log（模型调用走 model_router）


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


# ---------- 四角色模型路由（2026-11-10 需求方定） ----------
# 用 contextvar 而不是给 _llm 加关键字参数：现有 15 套回归里大量把 _llm
# 打桩成 lambda system, user, timeout=120，加参数会把这些测试全打炸。
# 角色由调用处 with llm_role("writer"): 声明；打桩时作用域天然失效，互不影响。
# 型号 / 接口 / 密钥 / 关思考写法全部收在 model_router.py，不散在四个函数里。
_ROLE_CTX = contextvars.ContextVar("llm_role", default="analyst")


@contextmanager
def llm_role(role):
    """声明这一段代码里的 _llm 用哪个角色的模型。"""
    token = _ROLE_CTX.set(role)
    try:
        yield
    finally:
        _ROLE_CTX.reset(token)


def _llm(system, user, timeout=120, model=None):
    """按角色调用大模型。

    model 显式传入时（核实细节）走核实员配置并覆盖型号，保留 11-10 的口径：
    答问用主模型、不被分析模型替换。其余场合由 llm_role 声明的角色决定：
    默认分析员（追问/需求稿），出稿是写手，自检是评审员。
    重试与「思考吃掉输出」的报错统一收在 model_router.chat 里。
    """
    if model:
        return model_router.chat("verifier", system, user, timeout=timeout,
                                 model_override=model)
    return model_router.chat(_ROLE_CTX.get(), system, user, timeout=timeout)


def main_model_name():
    """核实员当前用的模型名；核实细节显示给需求方看「谁在答」。"""
    try:
        return (model_router.model_name("verifier") or "").strip()
    except Exception:
        return ""


EXECUTOR_LABELS = {
    "codex": "Codex",
    "dsh": "DSH",
    "workbuddy": "内置 AI（WorkBuddy）",
}

# ---------- 2026-11-09 需求方：批阅意见里点名「换谁重做」 ----------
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


# ---------- 运行台账（2026-11-09 需求方：后台到底有几个任务在跑，是 Codex 还是 DSH） ----------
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


# ---------- 产出目录命名（2026-11-08 需求方：纯 REQ 编号看不出内容，翻目录全靠猜） ----------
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
    """目录名＝时间_中文需求名，如 20261107-155432_AI工作台需求整理。

    时间取需求编号后半段（创建那一刻），所以按目录名排序＝按时间排序；
    中文名让需求方在资源管理器里一眼看出这单干什么，不用回头查编号。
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

ANALYST_SYSTEM = R("""你是[[owner]]的需求分析 agent。[[owner]]是[[company]]旗下「[[product]]」的产品经理，
他的老大是[[leader]]（[[leader_en]]，[[leader_full]]）。素材是[[leader]]的录音转写/聊天记录/批复文件/文字。
你的任务：把素材加工成一份机器可执行的完整需求稿，四要素缺一不可：
  1.背景：为什么做、关联什么项目
  2.要做的事：具体任务清单，可执行
  3.交付物：做成什么样才算交付
  4.验收标准：[[owner]]（或评审agent）据此判断合格
规则：
- 素材信息足够 → complete=true，四要素直接给完整稿
- 信息不足 → complete=false，**把所有拿不准的都列进 questions**（每轮最多5个，
  一般先问最关键的2-3个；别为凑数硬问）。别替[[owner]]假设、别自行补全、
  别为了少问就把不确定的写成确定。已经问过并有答案的不要重复问。
- 【追问预算·硬规则（2026-11-07 [[owner]]定）】整份素材**最多追问 3 轮**，
  每轮**最多 5 个问题**。用户消息里会写明现在是第几轮、还剩几轮。
  第 3 轮是最后一轮：把剩下最关键的问完，之后系统会强制出需求稿，
  不许再开第 4 轮。反复追问同一批细节＝为了追问而追问，忘了最初目的，
  所以宁可在第 2-3 轮就带着「未明确项」出稿，让[[owner]]在需求确认环节拍板。
- 【不替[[owner]]判类型·硬规则（2026-11-07 [[owner]]明确纠正）】
  这份素材到底要「提取成待办需求」「直接出一份会议纪要/内容总结」「直接归档不用做」
  还是别的处理方式，**只能由[[owner]]判定**。你不许替他选，也不许因为素材像会议录音
  就默认它只要一份纪要。系统会把「这份素材怎么处理」单独交给[[owner]]选，
  你不用再问类型，专注问内容本身哪些没说清。
- 【追问必须有出处·硬规则】每一个 question 都要在 brief.拿不准 里给出
  「依据原文」：原文里到底哪一句让你觉得必须问，必须是逐条原文里的连续片段，
  不许改写、不许编造、不许写「根据上下文推断」。找不到出处就宁可不问。
  系统会把对不上原文的依据标成「未核对」，[[owner]]据此判断这一问合不合理。
- 【不许越界追问·硬规则】不要问执行阶段才该由执行 AI 回答的问题：
  具体 API / 技术可行性 / 数据来源 / 系统实现方式 / 成本 / 优先级排序 / 指标口径。
  这些[[owner]]回答不了，也不该在需求确认阶段问。追问只围绕：
  ① 原文里哪件事到底做不做、范围到哪 ② 要什么形式的东西、给谁、什么时候要
  ③ 哪些关键信息原文确实没有、必须由[[owner]]补。
- [[leader]]的所有活儿都是[[owner]]的活儿；说话人编号不代表身份，结合内容判断
- 【素材保真·硬规则】四要素里的每一条事实都必须能在【原始素材】逐条原文里找到出处；
  原文没有的，不许补、不许推测、不许"合理补全"
- 【附件缺口·硬规则】若给出【素材缺口】（原文提到 PDF/图片但只有文件名、没读到正文）：
  ① 必须在 questions 里明确向[[owner]]索要原件，说明具体缺哪几个文件；
  ② 严禁写「不依赖PDF正文」「[[owner]]无法查看」「无需查看附件」「仅据摘述整理」这类
     把能力缺失合理化成任务边界的话，严禁据此降低验收标准；
  ③ 需求稿「背景」里要如实注明哪些信息因为附件缺失而尚未核实，把判断权交回[[owner]]
- 只输出JSON：{"complete": true/false, "title": "20字内", "project": "项目名",
  "draft": {"背景":"","要做的事":"","交付物":"","验收标准":""},
  "questions": ["问题1的纯文本", "问题2的纯文本"],
  "brief": {"内容概要":[{"部分":"① 开头在聊什么 / 背景",
                       "点":[{"点":"一句话归纳","原文":"逐条原文里的连续片段"}]}],
            "读到了什么":[{"点":"一句话归纳","原文":"逐条原文里的连续片段"}],
            "拿不准":[{"问题":"与 questions 里一致的问题文本","依据原文":"逐条原文里的连续片段"}]}}
- 【内容概要·硬规则（2026-11-07 [[owner]]定）】brief.内容概要 是给[[owner]]看的
  「我从原件里读到了什么」：分 3-4 个部分，每部分 2-3 个小点，
  每点用**一句话归纳**（不是抄整段原文），让人一眼认出这是哪份素材。
  但每个点必须附一条「原文」＝逐条原文里真实存在的连续片段，供系统核对；
  核对不上的点会被标「引句未核对」，整份核对不上系统会退回纯规则层。
  【补充后要更新】[[owner]]在第 2、3 轮回答里补充了新信息时，概要必须体现这些补充，
  不能还停留在第 1 轮的读法；用户消息里会列出【[[owner]]已补充的要点】。
  系统另外会把[[owner]]历轮回答单列成「你补充后新增/确认的要点」，你不用重复抄。
  【输出格式·硬规则】questions **只能是字符串数组**，每项就是问题文本本身；
  严禁写成 {"问题":"…","依据原文":"…"} 这样的对象，严禁数组嵌套、严禁把依据原文塞进
  questions——那样工作台会把问题显示成 [object Object]。依据原文一律放 brief.拿不准，
  用「问题」字段与 questions 的文本对齐。brief 里的「原文」必须真的出现在素材里，
  否则该条会被系统丢弃。""")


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
    """会话里的「每轮问了什么 / 需求方答了什么 / 判了什么类型」台账。

    2026-11-07 17:37 需求方：到第 2、3 轮要能看到上一轮问什么、自己怎么答的，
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
    """需求方回答后写台账，算出「上一轮选的类型」与「本轮是否变更」。"""
    rnd = int(s.get("round") or 1)
    rec = _ask_rec(s, rnd)
    prev = ""
    for x in _ask_hist(s):
        if not isinstance(x, dict) or int(x.get("round") or 0) >= rnd:
            continue
        if x.get("route"):
            prev = str(x["route"])
    picked = route or ""
    rec["answer"] = answer_text
    rec["route"] = picked
    rec["answer_at"] = _now()
    rec["source"] = source
    rec["route_prev"] = prev
    rec["route_changed"] = bool(prev and prev != picked)
    s["prev_answer_route"] = prev
    s["last_route_changed"] = rec["route_changed"]
    return rec


# ---------- 回答里贴的图片 / 上传的文件（需求方 2026-11-07 17:37 第 7 条） ----------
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
    """把回答里带的附件落盘 → 读正文 → 追加进会话素材；返回给需求方看的一句话摘要。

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
                             + R(f"\n\n===== 【[[owner]]第 {rnd} 轮补充附件：{name}】=====\n")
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

    kind 与工作台页卡对应：
      req_intake → ② 待审队列最上面的「进门判定」卡（2026-11-11 需求方：判定提前、不追问）
      req_ask    → ① 追问队列（需求追问；执行追问也复用这个 kind + ask_source）
      req_review → ② 待审队列
      approval   → ④ 待阅队列（产出全文 + 批阅）
      ③ 事项管理由工作台自己的 data.json 驱动，但批阅通过会由 task_bridge 落一条。
    """
    try:
        d = s.get("draft") or {}
        # 展示层单点兜底：无论模型/历史数据给的是字符串还是对象，工作台只收纯文本
        # 执行追问复用追问卡，但问题来自执行阶段的约定文件，不混进需求分析的问题台账
        if str(s.get("ask_source") or "") == "exec" and s.get("exec_question"):
            qs = [str(s["exec_question"])]
        else:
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
        # 17:37 需求方：轮次上限要看得见；第 2/3 轮要能翻上一轮问答和上次选的类型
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
        # 素材速览（2026-11-07 需求方：回答追问前要能快速回忆这条对应哪段原文）。
        # 会话里没有就现场按规则层算一份，历史追问卡也能立刻有速览，不必重跑模型。
        entry["material_brief"] = (s.get("material_brief")
                                   or material_brief.brief_for_session(s))
        entry["source_file"] = s.get("source_file", "") or entry.get("source_file", "")
        # 2026-11-08 需求方：卡头要一眼看到时间信息——录音给录音日期+时长(分钟)，
        # 微信转发给收到需求的日期时间；一律 年月日+时:分。
        entry["time_meta"] = material_time.time_meta(
            entry.get("source_file", ""),
            received_at=s.get("created_at") or entry.get("created_at") or "",
            span=(entry.get("material_brief") or {}).get("span", ""))
        # 2026-11-11 C2：项目主轴只认 data.json；会话没 project_id 时沿用旧值兼容存量，
        # 但不再无条件写死「需求流水线」（以前模型判的项目名就是在这里被丢掉的）。
        entry["project_id"] = s.get("project_id") or ""
        entry["project_name"] = project_bridge.display(s, entry)
        entry["intake"] = (s.get("intake_suggest") if kind == "req_intake"
                           else None)
        entry["intake_decided"] = s.get("intake_decision") or None
        # 2026-11-12 进门免判定：这张卡只剩「出纪要失败后一键重试」一个用途，
        # 失败原因要摆在卡面上，否则需求方不知道为什么要点重试。
        entry["intake_error"] = s.get("intake_error") or ""
        # 2026-11-11 需求方的顺序：先出纪要 → 再看哪些归档/落事项/转需求。
        # 分流卡要能直接读纪要、逐条勾去向，所以条目清单原样带到卡上。
        entry["dispatch"] = ({
            "doc_kind": s.get("doc_kind") or "",
            "doc_kind_label": intake_router.DOC_KIND_LABELS.get(
                s.get("doc_kind") or "", "内容纪要"),
            "file": os.path.basename(str(s.get("digest_path") or "")),
            "path": s.get("digest_path") or "",
            "items": [dict(x) for x in (s.get("digest_items") or [])],
            "labels": intake_router.ITEM_ROUTE_LABELS,
            "project_id": s.get("project_id") or "",
            "project_name": project_bridge.display(s, entry),
            "assignee_options": [list(x) for x in task_bridge.ASSIGNEE_OPTIONS],
        } if kind == "req_dispatch" else None)
        entry["ask_source"] = s.get("ask_source") or ("exec" if kind == "req_ask"
                                                      and s.get("exec_ask_at") else "req")
        entry["source_req"] = s.get("parent_id") or ""
        entry["draft"] = {
            "title": s.get("title", ""),
            "project": project_bridge.display(s, entry) or "未归属",
            "iu": "",
            "due": "",
            "requirement": ((f"〖已按批阅意见变更·第{(s.get('spec_override') or {}).get('version')}版〗"
                             f"交付形态＝{(s.get('spec_override') or {}).get('label', '')}；"
                             "旧交付物与旧验收标准已作废\n"
                             if s.get("spec_override") else "")
                            + (f"〖⚠️素材缺口〗{d.get('素材缺口', '')}\n"
                               if d.get("素材缺口") else "")
                            + f"〖背景〗{d.get('背景', '')}\n〖要做的事〗{d.get('要做的事', '')}\n"
                            f"〖交付物〗{d.get('交付物', '')}\n〖验收标准〗{d.get('验收标准', '')}"),
            "questions": qs,
        }
        entry["output_dir"] = s.get("output_dir")
        entry["output_files"] = output_files or []
        # 2026-11-10 需求方：产物多的时候要能看出「哪几份过了、哪几份没过」，
        # 不能整单一个结论把合格的也拖着重做。
        entry["artifact_review"] = [
            {"name": x.get("name"), "pass": bool(x.get("pass")),
             "issues": list(x.get("issues") or [])[:4]}
            for x in (s.get("artifact_review") or [])
            if isinstance(x, dict) and x.get("name")]
        entry["exec_failed"] = bool(s.get("exec_failed"))
        entry["workbuddy_fallback"] = bool(s.get("workbuddy_fallback"))
        # 2026-11-09 需求方问「核实细节回答我的是哪个 AI」：先把「这份产出谁写的」
        # 记到卡上，否则页面上连作者都看不到，身份自然对不上。
        entry["executor"] = executor_of(s)
        entry["executor_label"] = executor_label(s)
        # 2026-11-09：换没换执行器要写在新卡上，需求方一眼能看到「说了有没有用」
        entry["redo_executor_note"] = s.get("redo_executor_note") or ""
        entry["redo_executor_from"] = s.get("redo_executor_from") or ""
        entry["redo_executor_to"] = s.get("redo_executor_to") or ""
        entry["generated_at"] = _now()
        # 2026-11-09：重做完成后推回来的卡要能一眼认出是「新产出」，
        # 否则需求方会以为刚点的重做没生效、旧卡还赖在待阅队列里。
        if was_redoing and kind == "approval":
            entry["redo_finished_at"] = _now()
            entry["redo_note"] = s.get("redo_opinion") or ""
        # 17:14 需求方：「回答完一个追问，立马给我生成了一个待审的内容，会有点懵」。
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


def _patch_pending(req_id, fields):
    """给已有卡补字段（项目、自动事项编号等），不碰状态、不碰评审记录。"""
    try:
        d = _read_pending_raw()
        for x in d.get("items", []):
            if x.get("id") == req_id:
                x.update(fields)
                if isinstance(x.get("draft"), dict) and fields.get("project_name"):
                    x["draft"]["project"] = fields["project_name"]
                break
        _write_pending_raw(d)
    except Exception as e:
        watcher.log(f"{req_id} 卡片补字段失败：{e}")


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

    2026-11-07：需求方一次投 16 份录音，原来 new_session 同步调 LLM，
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


def new_session(source_file, material, async_round=True, skip_intake=False,
                parent_id="", segment_range="", project_id=""):
    """素材入库 → 建会话档案 → 自动出纪要（出稿走独立 worker，不堵心跳）。

    skip_intake=True 给分流卡「转需求」生成的子需求用：去向已经在分流时定过，
    不需要再问一次，直接进需求分析。
    2026-11-12 需求方：进门判定免了，素材进门直接出纪要，人只在分流卡出场；
    唯一例外是一句话纯派活（suggest 判 extract）自动短路、直接进分析。
    """
    os.makedirs(SESSION_DIR, exist_ok=True)
    dup = _recent_duplicate(source_file)
    if dup is not None:
        watcher.log(f"同素材已有需求 {dup['id']}，跳过重复建会话：{source_file}")
        # 心跳重扫不能抢跑：intake_pending=出纪要失败等重试，
        # dispatch_pending=出纪要中/等分流——这两种都不能替需求方跑需求分析。
        if (dup.get("status") == "analyzing" and not dup.get("draft")
                and not dup.get("intake_pending") and not dup.get("dispatch_pending")):
            _start_analysis_worker(dup["id"])
        return dup
    # 2026-11-11：编号只精确到秒，同秒建多条会话（一次投十几份录音、
    # 混合分片生成子需求）会撞号、_save 互相覆盖。撞号时把秒位顺延一格，
    # 仍保持 REQ-8位-6位 格式，飞书编号正则 / 产出目录规则都不用改。
    base = datetime.now().strftime("%Y%m%d-%H%M%S")
    req_id = "REQ-" + base
    n = 1
    while os.path.exists(os.path.join(SESSION_DIR, req_id + ".json")):
        shifted = datetime.strptime(base, "%Y%m%d-%H%M%S") + timedelta(seconds=n)
        req_id = "REQ-" + shifted.strftime("%Y%m%d-%H%M%S")
        n += 1
    # 素材全文保留，不再 2 万字硬截断（需求方 2026-11-07：截断等于「只看了半段就下结论」）
    gap = material_gap(material)
    s = {"id": req_id, "title": os.path.splitext(source_file)[0],
         "source_file": source_file, "material": material,
         "material_gap": gap, "attachments": scan_attachments(material),
         "round": 0, "history": [], "draft": {}, "questions": [],
         "status": "analyzing", "assignment": None, "doc_url": None,
         "output_dir": None, "self_review_round": 0,
         # 2026-11-12 需求方：进门判定免了，直接出纪要。intake_pending 只剩
         # 「出纪要失败后的兜底确认卡」在用；dispatch_pending 挡住心跳续跑分析。
         "intake_pending": False,
         "intake_suggest": (None if skip_intake else
                            intake_router.suggest_intake(source_file, material)),
         "parent_id": parent_id, "segment_range": segment_range,
         "project_id": project_id, "project": project_bridge.name_of(project_id),
         "created_at": _now(), "updated_at": _now()}
    if gap:
        watcher.log(R(f"{req_id} 素材含附件缺口，分析时须向[[owner]]索要原件：{gap[:100]}"))
    _save(s)
    # 录音台账回写：下次同一份录音重发，能实时查到这条需求的评审状态
    try:
        import audio_dedup
        audio_dedup.link_session(source_file, material, req_id)
    except Exception:
        pass  # 台账只做辅助，不能拖垮需求分析
    if skip_intake:
        watcher.log(f"子需求建立：{req_id}（父 {parent_id}，{segment_range}），直接分析")
        watcher.feishu_push(
            f"{parent_id} 的第 {segment_range or '?'} 条已转成子需求 {req_id}，"
            f"独立追问/派活/批阅；原文仍挂在主素材下。")
        if async_round and _start_analysis_worker(req_id):
            return s
        return _run_round(s)
    sug = s["intake_suggest"]
    # 2026-11-11 17:1x 铁律例外：≤300 字一句话纯派活自动短路，不为出纪要绕路
    if sug and sug.get("route") == "extract":
        s["intake_pending"] = False
        s["intake_decision"] = {"route": "extract", "doc_kind": "", "note": "",
                                "auto": "一句话纯派活，自动短路进分析",
                                "at": _now(), "source": "auto"}
        s["route"] = "extract"
        _save(s)
        watcher.log(f"{req_id} 一句话纯派活，自动短路直接进需求分析（铁律例外）")
        watcher.feishu_push(
            f"已收到素材：{source_file}（{req_id}）\n"
            "这句话是一件明确的活，按铁律例外直接进需求分析（不绕纪要）；"
            "有拿不准的会进【追问队列】。")
        if async_round and _start_analysis_worker(req_id):
            return s
        return _run_round(s)
    # 2026-11-12 需求方：进门判定免了——直接出纪要，人只在分流卡出场。
    doc_kind = (sug or {}).get("doc_kind") or intake_router.default_doc_kind(
        source_file, material)
    s["route"] = "digest"
    s["dispatch_pending"] = True   # 先落标记再拉 worker：出纪要期间不许跑需求分析
    _save(s)
    watcher.log(f"需求会话建立：{req_id}（来源：{source_file}），自动出纪要（进门判定已取消）")
    watcher.feishu_push(
        f"已收到素材：{source_file}（{req_id}）\n"
        "直接出纪要；出完给你一张分流卡，逐条选「只归档 / 落事项 / 转需求」。"
        "群里也可回「" + req_id + " 进门判定 <口径>」补充出稿口径。")
    if async_round and _start_analysis_worker(req_id):
        return s
    return auto_digest(req_id, doc_kind=doc_kind, source="auto")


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
    # 不能拿「文件名差不多」就把缺口抹掉（需求方：不许瞎猜）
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
    # 护栏：出纪要失败等重试 / 纪要已出等分流，都不能抢跑需求分析
    # （跑分析就绕过分流卡，等于替需求方决定哪些条目转需求）。
    if s.get("intake_pending") or s.get("dispatch_pending"):
        watcher.log(f"{s['id']} 等重试出纪要/等分流，不跑需求分析")
        return s
    s["round"] += 1
    hist = "\n".join(R(f"[{'agent' if h[0] == 'a' else '[[owner]]'}] {h[1][:800]}")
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
    # 需求方 17:37：补充回答后，概要要按他新增的信息更新，不能停在第 1 轮的读法
    updates = ((s.get("material_brief") or {}).get("updates")
               or material_brief.answer_updates(_ask_hist(s)))
    upd_txt = "\n".join(f"  · 第{u.get('round')}轮：{u.get('text', '')}"
                        for u in updates[:8])
    user = (f"【原始素材·逐条全文，未经改写，必须逐条读】\n{feed}{trunc}\n\n"
            + (f"【素材缺口】{gap}\n\n" if gap else "")
            + f"【已进行 {s['round']}/{MAX_ROUNDS} 轮】\n" + budget
            + (R(f"【[[owner]]已补充的要点·内容概要必须据此更新】\n{upd_txt}\n")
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
    # 2026-11-07 17:00 需求方截图：第二轮问题显示 [object Object]。模型把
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
    # 追问最多 3 轮（需求方 17:37 定）：第 4 轮起不再问，直接带着未明确项出稿，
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
        # 到 3 轮上限被强制收口时，别悄悄出稿：明确告诉需求方「不再问了，你来拍板」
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
        # 17:37 需求方：群里/卡片上给分部分概要即可，不再铺一堆原文摘句
        peek = "".join(
            f"  · {p.get('part', '')}："
            + "；".join(str(x.get("text", ""))[:34]
                       for x in (p.get("points") or [])[:2]) + "\n"
            for p in (b.get("outline") or [])[:3])
        upd_note = (f"概要已按你第 {b['outline_updated_round']} 轮补充更新。\n"
                    if b.get("outline_updated_round") else "")
        last_note = ("这是最后一轮追问，下一轮直接出需求稿。\n"
                     if s["round"] >= MAX_ROUNDS else "")
        # 2026-11-07 需求方定：追问主入口改到智能工作台（群里信息太杂、断句容易误发）。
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
            "——推荐到智能工作台【追问队列】一次答完（按第 1 轮 / 第 2 轮分组，"
            "能看逐条原文、写完再提交不会误发）；"
            f"不在电脑前就在本群回「{s['id']} 回答：…」")
        watcher.log(f"{s['id']} 第{s['round']}轮追问：{qs[:100]}")
        _sync_workbench(s, "req_ask")
    return s


def _archive_deliverable(s, doc_kind, material=None, segment_note="", extra="",
                         filename_suffix=""):
    """归档留存：内置模型直接出稿 → 写盘 → 不追问、不派活、不进自批阅。

    出稿失败也不丢素材：退回「原文照录」并在开头写明需人工整理，
    绝不交一份空稿还标成已完成。
    """
    out_dir = s.get("output_dir") or output_dir_for(s)
    os.makedirs(out_dir, exist_ok=True)
    write_material_files(s, out_dir)
    task, deliverable, acceptance = intake_router.deliverable_spec(doc_kind)
    src = s.get("material", "") if material is None else material
    gap = s.get("material_gap") or ""
    prompt = (f"【逐条原文全文，未经改写】\n{str(src)[:60000]}\n\n"
              + (f"【素材缺口】{gap}：涉及这些附件的结论一律标"
                 f"「未核实（附件正文未收到）」，不得凭文件名猜内容。\n" if gap else "")
              + f"【整理要求】{task}\n【交付形态】{deliverable}\n"
                f"【保真要求】{acceptance}\n"
              + (f"【本段范围】{segment_note}\n" if segment_note else "")
              + (R(f"【[[owner]]补充】{extra}\n") if extra else ""))
    try:
        with llm_role("writer"):
            text = (_llm(intake_router.digest_system(doc_kind), prompt,
                         timeout=600) or "").strip()
    except Exception as e:
        watcher.log(f"{s['id']} 归档出稿调用失败：{e}")
        text = ""
    if text.startswith("```"):
        text = re.sub(r"^```[A-Za-z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()
    if not text:
        text = ("> ⚠️ 模型出稿失败，以下是逐条原文照录，需人工整理；"
                "系统不会把这份当成整理稿交付。\n\n" + str(src)[:60000])
        watcher.feishu_push(f"{s['id']} 归档出稿失败，已改为原文照录，请人工整理")
    fn = intake_router.archive_filename(doc_kind, s.get("source_file", ""))
    if filename_suffix:
        stem, ext = os.path.splitext(fn)
        fn = f"{stem}_{filename_suffix}{ext}"
    path = intake_router.write_archive_doc(
        out_dir, fn, s.get("title", "归档稿"), text, doc_kind,
        s.get("source_file", ""), s["id"], segment_note)
    return path


def _dispatch_table_text(items):
    """「待分流条目」人可读表格（按事拆：事 + 名下待办）。"""
    tbl = ["## 待分流条目", "",
           "| 编号 | 事 | 建议去向 | 名下待办 | 原文出处 |",
           "| --- | --- | --- | --- | --- |"]
    for x in items:
        todos = "；".join(str(t) for t in (x.get("todos") or [])) or "—"
        tbl.append("| {no} | {t} | {r} | {td} | {q} |".format(
            no=x.get("no", ""), t=str(x.get("title", "")).replace("|", "／"),
            r=intake_router.ITEM_ROUTE_LABELS.get(x.get("route"), ""),
            td=todos.replace("|", "／"),
            q=str(x.get("quote", "")).replace("|", "／")[:80]))
    return "\n".join(tbl) + "\n"


def _run_digest(s, doc_kind, extra=""):
    """第一步：把素材整理成一份纪要（会议纪要 / 聊天汇总 / 内容总结）。

    这是需求方 2026-11-11 定的顺序：**先出纪要，再分流**。
    纪要本身就是共同产物——不管后面多少条转需求，需求方读的都是这一份事实稿，
    而不是转写原文。出稿同时让模型附一份机器可读的条目清单，供分流卡逐条拍板。
    返回 (纪要路径, 条目列表)。
    """
    out_dir = s.get("output_dir") or output_dir_for(s)
    os.makedirs(out_dir, exist_ok=True)
    write_material_files(s, out_dir)
    task, deliverable, acceptance = intake_router.deliverable_spec(doc_kind)
    src = str(s.get("material", ""))
    gap = s.get("material_gap") or ""
    prompt = (f"【逐条原文全文，未经改写】\n{src[:60000]}\n\n"
              + (f"【素材缺口】{gap}：涉及这些附件的结论一律标"
                 f"「未核实（附件正文未收到）」，不得凭文件名猜内容。\n" if gap else "")
              + f"【整理要求】{task}\n【交付形态】{deliverable}\n"
                f"【保真要求】{acceptance}\n"
              + (R(f"【[[owner]]补充】{extra}\n") if extra else ""))
    with llm_role("writer"):
        text = (_llm(intake_router.digest_system(doc_kind, with_dispatch=True),
                     prompt, timeout=900) or "").strip()
    clean, items = intake_router.parse_dispatch(text)
    if clean.startswith("```"):
        clean = re.sub(r"^```[A-Za-z]*\s*", "", clean)
        clean = re.sub(r"\s*```$", "", clean).strip()
    if not clean:
        # 出稿失败也不能丢素材：原文照录 + 明确标注需人工整理
        clean = ("> ⚠️ 模型出稿失败，以下是逐条原文照录，需人工整理。\n\n" + src[:60000])
        watcher.feishu_push(f"{s['id']} 纪要继续出稿失败，已改为原文照录，请人工整理")
    items = items or []
    # 2026-12-02：出纪要这一步也跑结构硬检（此前只在自批阅跑，且条件落空）。
    # 只记日志不自动重写——重写会再烧一次模型，按需求方意见决定要不要重出。
    if doc_kind == "minutes":
        try:
            _issues = meeting_minutes.lint(clean, src_len=len(re.sub(r"\s", "", src)))
            if _issues:
                watcher.log(f"{s['id']} 纪要出稿自检不达标：{'；'.join(_issues)[:160]}")
        except Exception as _e:
            watcher.log(f"{s['id']} 纪要出稿自检异常：{_e}")
    # 转需求的子需求要带上游上下文，但不能把整份纪要重复塞进每条子需求
    s["digest_excerpt"] = clean[:8000]
    # 纪要正文末尾附一条人可读的清单，需求方在文件里也能看到待分流条目（按事拆）
    if items:
        clean = clean.rstrip() + "\n\n" + _dispatch_table_text(items)
    fn = intake_router.archive_filename(doc_kind, s.get("source_file", ""))
    path = intake_router.write_archive_doc(
        out_dir, fn, s.get("title", "内容纪要"), clean, doc_kind,
        s.get("source_file", ""), s["id"])
    watcher.log(f"{s['id']} 纪要先出稿完成：{os.path.basename(path)}，"
                f"待分流条目 {len(items)} 条")
    return path, items


def _task_from_item(s, item, pick):
    """分流里「落事项」的条目 → 事项管理里的一条（不走出稿流水线）。"""
    pid = s.get("project_id") or ""
    pname = project_bridge.name_of(pid) if pid else ""
    today = datetime.now().date()
    due = pick.get("due") or ""
    if not due:
        due = (today + timedelta(days=7)).isoformat()
    t = task_bridge.create_from_item(
        {"title": item.get("title") or pick.get("title") or "未命名事项",
         "project": pid, "due": due, "assignee": pick.get("who") or "",
         "source_req": s["id"], "item_no": item.get("no", ""),
         "quote": item.get("quote", ""),
         "digest": os.path.basename(str(s.get("digest_path") or "")),
         "digest_dir": s.get("output_dir") or "",
         "project_name": pname})
    return t


def _spawn_req_from_item(s, item, pick):
    """分流里「转需求」的条目 → 子需求，带条目原话和纪要指针，独立走流水线。"""
    no = item.get("no") or ""
    todos = item.get("todos") or []
    lines = [
        f"【来源】内容纪要 {s['id']} 的条目 {no}",
        f"【条目】{item.get('title') or pick.get('title') or ''}",
    ]
    if item.get("context"):
        lines.append(f"【这件事的口径/背景】{item['context']}")
    if todos:
        lines.append("【名下待办（已同步进事项管理；出方案时是过程步骤，别遗漏）】")
        lines.extend(f"- {t}" for t in todos)
    lines += [
        f"【原文出处】{item.get('quote') or '（纪要未给原文，按条目描述执行）'}",
        f"【纪要文件】{s.get('digest_path') or ''}",
        f"【所属项目】{project_bridge.name_of(s.get('project_id')) or '未归属'}",
        "",
        "【上游上下文（纪要正文摘录）】",
        str(s.get("digest_excerpt") or "")[:6000],
    ]
    body = "\n".join(lines)
    child = new_session(
        f"{os.path.splitext(os.path.basename(str(s.get('source_file') or '素材')))[0]}"
        f"｜条目{no}.md",
        body, async_round=True, skip_intake=True,
        parent_id=s["id"], segment_range=f"条目 {no}",
        project_id=s.get("project_id") or "")
    child["child_label"] = f"{no} · {str(item.get('title') or '')[:40]}"
    if pick.get("who"):
        child["assignment"] = pick["who"]
    _save(child)
    watcher.log(f"{s['id']} 条目 {no} 转需求 → {child['id']}")
    return child


def apply_dispatch(req_id, picks, source="workbench"):
    """第二步：需求方在纪要上逐条拍板 —— 只归档 / 落事项 / 转需求。

    这是「同一份素材里，哪些事项要升级」的唯一入口。归档条目不产生任何动作，
    落事项的进事项管理，转需求的才进需求流水线（追问→评审→派活→批阅）。
    """
    s = _load(req_id)
    if not s.get("dispatch_pending"):
        raise ValueError("这条素材当前没有待分流的纪要，刷新工作台即可")
    clean = intake_router.validate_dispatch(picks)
    items = {str(x.get("no")): x for x in (s.get("digest_items") or [])}
    arch, tasks, children, rows = [], [], [], []
    for p in clean:
        it = items.get(p["no"]) or {"no": p["no"], "title": p.get("title", ""),
                                    "quote": p.get("quote", "")}
        row = {"no": p["no"], "route": p["route"],
               "title": it.get("title") or p.get("title") or "",
               "who": p.get("who") or "", "ref": "", "at": _now()}
        todos = it.get("todos") or []
        if p["route"] == "archive":
            # 只归档＝整条（含名下待办）留档不动，不派活不落事项
            arch.append(p["no"])
        elif p["route"] == "task":
            # 落事项：名下待办各建一条事项；没有待办才用主条目建一条
            made = []
            if todos:
                for i, td in enumerate(todos, 1):
                    sub = {"no": f"{p['no']}.{i}", "title": td,
                           "quote": f"{it.get('quote') or ''}｜所属要：{it.get('title') or ''}"}
                    made.append(_task_from_item(s, sub, p)["id"])
            else:
                made = [_task_from_item(s, it, p)["id"]]
            tasks.extend(made)
            row["ref"] = "、".join(made)
        else:
            c = _spawn_req_from_item(s, it, p)
            children.append(c["id"])
            row["ref"] = c["id"]
            # 名下待办同步进事项管理（开会/检索这类过程事，需求流水线不会代劳）
            for i, td in enumerate(todos, 1):
                sub = {"no": f"{p['no']}.{i}", "title": td,
                       "quote": f"{it.get('quote') or ''}｜所属要：{it.get('title') or ''}"}
                tasks.append(_task_from_item(s, sub, p)["id"])
        rows.append(row)
    s["dispatch_pending"] = False
    s["dispatch_result"] = rows
    s["dispatch_at"] = _now()
    s["status"] = "done"
    s["output_files"] = [os.path.basename(str(s.get("digest_path") or ""))]
    # 纪要末尾追加分流结果，文件本身就是最终档案，不用去翻会话
    try:
        with open(str(s.get("digest_path") or ""), "a", encoding="utf-8") as f:
            f.write(R("\n\n## 分流结果（[[owner]]拍板）\n\n"))
            f.write(f"> 拍板时间：{_now()}｜来源：{source}\n\n")
            f.write("| 编号 | 条目 | 去向 | 关联 |\n| --- | --- | --- | --- |\n")
            for r in rows:
                f.write("| {no} | {t} | {r} | {ref} |\n".format(
                    no=r["no"], t=str(r["title"]).replace("|", "／"),
                    r=intake_router.ITEM_ROUTE_LABELS.get(r["route"], r["route"]),
                    ref=r["ref"] or "—"))
    except Exception as e:
        watcher.log(f"{req_id} 分流结果追加失败：{e}")
    _save(s)
    _finalize_dispatch_card(s, rows, arch, tasks, children)
    watcher.log(f"{req_id} 分流完成：归档 {len(arch)} / 落事项 {len(tasks)} / "
                f"转需求 {len(children)}")
    watcher.feishu_push(
        f"{req_id} 纪要已逐条分流：\n"
        f"· 只归档 {len(arch)} 条（留在纪要里，不派活）\n"
        f"· 落事项 {len(tasks)} 条{'：' + '、'.join(tasks) if tasks else ''}\n"
        f"· 转需求 {len(children)} 条{'：' + '、'.join(children) if children else ''}\n"
        f"纪要全文：{s.get('digest_path')}")
    return s


def rebuild_dispatch_items(req_id, source="workbench"):
    """按「按事拆」口径重拆待分流条目（2026-11-11 需求方：一件事不许摊成十条）。

    纪要正文一个字不动，只重出末尾的「待分流条目」清单，并刷新工作台分流卡。
    """
    s = _load(req_id)
    if not s.get("dispatch_pending"):
        raise ValueError("这条素材当前没有待分流的纪要，刷新工作台即可")
    path = str(s.get("digest_path") or "")
    raw = ""
    if path and os.path.isfile(path):
        raw = open(path, encoding="utf-8").read()
    body = re.split(r"\n## 待分流条目\n", raw)[0]
    body = re.split(R(r"\n## 分流结果（[[owner]]拍板）\n"), body)[0].rstrip()
    if not body:
        body = str(s.get("digest_excerpt") or s.get("material") or "")
    prompt = (f"【纪要正文】\n{body[:60000]}\n\n"
              "只输出分流清单（机器可读块），不要输出别的。")
    with llm_role("writer"):
        text = (_llm(intake_router.rebuild_system(), prompt,
                     timeout=600) or "").strip()
    _, items = intake_router.parse_dispatch(text)
    if not items:
        raise ValueError("模型没拆出条目，纪要保持原样")
    s["digest_items"] = items
    # 纪要末尾的清单段跟着换成新版（正文不动）
    if path and os.path.isfile(path):
        try:
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.write(body + "\n\n" + _dispatch_table_text(items))
        except Exception as e:
            watcher.log(f"{req_id} 重拆后清单写回失败：{e}")
    _save(s)
    _sync_workbench(s, "req_dispatch")
    watcher.log(f"{req_id} 待分流条目已按「按事拆」重拆：{len(items)} 条")
    watcher.feishu_push(
        f"{req_id} 分流条目已重新归并成 {len(items)} 件事（纪要正文没动）：\n{path}\n"
        "到工作台【待审队列】的分流卡按新条目定去向；"
        "名下待办会自动进事项管理，只有「只归档」才什么都不动。")
    return s


def _finalize_dispatch_card(s, rows, arch, tasks, children):
    """分流卡进「已完成」：带纪要文件、分流结果、落下去的事项/需求编号。"""
    try:
        d = _read_pending_raw()
        for x in d.get("items", []):
            if x.get("id") != s["id"]:
                continue
            x["status"] = "archived"
            x["review"] = {"action": "dispatched", "at": _now(),
                           "note": (f"纪要分流：归档 {len(arch)} / 落事项 {len(tasks)} / "
                                    f"转需求 {len(children)}"),
                           "source": "intake"}
            x["output_dir"] = s.get("output_dir")
            x["output_files"] = [os.path.basename(str(s.get("digest_path") or ""))]
            x["doc_kind"] = s.get("doc_kind") or ""
            x["dispatch_result"] = rows
            x["dispatch_counts"] = {"archive": len(arch), "task": len(tasks),
                                    "req": len(children)}
            x["task_ids"] = tasks
            x["child_reqs"] = children
            break
        _write_pending_raw(d)
    except Exception as e:
        watcher.log(f"{s['id']} 分流卡同步失败：{e}")


def _finalize_intake_card(s, files, note):
    """归档留存的卡直接进「已完成」：带产出目录和文件，能在已完成页打开。"""
    try:
        d = _read_pending_raw()
        for x in d.get("items", []):
            if x.get("id") != s["id"]:
                continue
            x["status"] = "archived"
            x["review"] = {"action": "archived", "at": _now(), "note": note,
                           "source": "intake"}
            x["output_dir"] = s.get("output_dir")
            x["output_files"] = files
            x["doc_kind"] = s.get("doc_kind") or ""
            x["intake_decided"] = s.get("intake_decision") or None
            break
        _write_pending_raw(d)
    except Exception as e:
        watcher.log(f"{s['id']} 归档卡同步失败：{e}")


def _spawn_child_req(parent, seg, source="intake"):
    """混合处置里「转为需求」的那一段 → 子需求，parent_id 指回主素材。"""
    rid = parent["id"] + "-S" + str(seg["idx"])
    body = intake_router.segment_text(seg, parent.get("material", ""))
    child = new_session(
        f"{parent.get('source_file', '')}｜片段{seg['idx']}（{seg.get('span', '')}）",
        body, async_round=True, skip_intake=True,
        parent_id=parent["id"], segment_range=str(seg.get("span", "")),
        project_id=parent.get("project_id") or "")
    # new_session 自己生成 REQ-时间戳 编号；这里补上可读的父子关系，编号保持不变
    child["child_label"] = f"S{seg['idx']} · {seg.get('summary', '')[:40]}"
    _save(child)
    watcher.log(f"{parent['id']} 混合分片 → 子需求 {child['id']}（{seg.get('span', '')}）")
    return child


def auto_digest(req_id, doc_kind="", extra="", source="auto"):
    """自动出纪要 → 推分流卡。2026-11-12 需求方：进门判定免了，人只在分流卡出场。

    new_session 收到素材直接走这里；出稿失败兜底留「重试出纪要」确认卡，
    素材不丢。返回会话。
    """
    s = _load(req_id)
    if s.get("dispatch_pending") and s.get("digest_path"):
        raise ValueError("这条素材的纪要已经出了，到分流卡定去向即可")
    # 同一份素材只允许一路出稿在跑（worker 补跑/重试都可能进来）；
    # 超 20 分钟没出成才允许下一路接手。
    ra = s.get("digest_running_ts") or 0
    try:
        ra = float(ra)
    except (TypeError, ValueError):
        ra = 0
    if ra and time.time() - ra < 20 * 60 and source == "auto":
        watcher.log(f"{req_id} 出纪要已在进行中，跳过重复启动")
        return s
    if not doc_kind:
        doc_kind = ((s.get("intake_suggest") or {}).get("doc_kind")
                    or intake_router.default_doc_kind(
                        s.get("source_file", ""), s.get("material", "")))
    s["intake_pending"] = False
    s["intake_error"] = ""
    s["status"] = "analyzing"
    s["dispatch_pending"] = True
    s["route"] = "digest"
    s["doc_kind"] = doc_kind
    # 2026-12-02：补纪要标记。没有它，执行/自批阅的纪要规格与 lint 全被跳过。
    if doc_kind == "minutes":
        s["minutes_spec"] = meeting_minutes.SPEC_VERSION
    s["intake_decision"] = {"route": "digest", "doc_kind": doc_kind,
                            "note": extra or "", "segments": [],
                            "auto": "自动出纪要（进门判定已取消）",
                            "at": _now(), "source": source}
    s["digest_running_ts"] = time.time()
    s.setdefault("history", []).append(
        ["u", f"{_now()} {source} 出纪要（{intake_router.DOC_KIND_LABELS.get(doc_kind, doc_kind)}）"])
    _save(s)
    watcher.log(f"{req_id} 开始出纪要（{doc_kind}），出完推分流卡")
    try:
        path, items = _run_digest(s, doc_kind, extra=extra)
    except Exception as e:
        # 兜底：留一张「重试出纪要」确认卡，素材没丢、需求方能一键再点
        s["digest_running_ts"] = 0
        s["dispatch_pending"] = False
        s["intake_pending"] = True
        s["intake_error"] = f"纪要出稿失败：{e}"
        _save(s)
        _sync_workbench(s, "req_intake")
        watcher.feishu_push(f"{req_id} 自动出纪要失败：{e}（素材未丢，工作台可一键重试）")
        return s
    s["digest_running_ts"] = 0
    s["digest_path"] = path
    s["digest_items"] = items
    s["output_dir"] = s.get("output_dir") or output_dir_for(s)
    s["output_files"] = [os.path.basename(path)]
    s["digest_at"] = _now()
    _save(s)
    _sync_workbench(s, "req_dispatch")
    watcher.feishu_push(
        f"{req_id} 纪要出来了，共 {len(items)} 条待分流：\n{path}\n"
        "到工作台【待审队列】最上面的分流卡逐条选去向；"
        "选「只归档」的不派活，选「落事项」的进事项管理，"
        "选「转需求」的才进追问/评审/派活。")
    return s


def apply_intake(req_id, decision, source="workbench"):
    """确认/重试出纪要（旧「进门判定」入口）。2026-11-12 起进门免判定。

    素材进门默认自动出纪要；本入口只剩两个用途：
      1. 出稿失败后，需求方在兜底确认卡上点「重试出纪要」（可换出稿形态）；
      2. 飞书简码「REQ-xxx 进门判定」手动补触发、补口径。
    任何 route 都并回「先出纪要」——整份归档/转需求/按段处置的旁路早已取消，
    去向一律等分流卡逐条定。
    """
    s = _load(req_id)
    if s.get("dispatch_pending") and s.get("digest_path"):
        raise ValueError("这条素材的纪要已经出了，到分流卡定去向即可")
    d = intake_router.validate_decision(decision)
    if d["route"] != "digest":
        watcher.log(f"{req_id} 旧判定「{d['route']}」旁路已取消，一律改为「先出纪要」")
    if d["note"]:
        s["review_note"] = d["note"]
        _save(s)
    return auto_digest(req_id, doc_kind=d["doc_kind"], extra=d["note"],
                       source=source)


def reintake_as_digest(req_id, doc_kind="", source="workbench"):
    """把已走进追问/评审的会话拉回铁律主路：先出纪要 → 分流卡逐条定去向。

    2026-11-11 17:2x 需求方点名 REQ-20261111-143550 / 105509 转回纪要路线重跑。
    只回退「处理路线」：历史问答保留，追问卡就地销掉，素材原样进纪要。
    """
    s = _load(req_id)
    if s.get("status") in ("done", "rejected", "manual"):
        raise ValueError(f"{req_id} 已是终态「{s.get('status')}」，不能转回纪要路线")
    if not doc_kind:
        doc_kind = intake_router.default_doc_kind(
            s.get("source_file", ""), s.get("material", ""))
    s["intake_pending"] = False
    s["dispatch_pending"] = False
    s["questions"] = []
    # 强制重出纪要：旧纪要/旧分流状态清掉，不让「纪要已出」护栏挡住重跑
    s.pop("digest_path", None)
    s.pop("digest_items", None)
    s.pop("digest_running_ts", None)
    _mark_ask_answered(req_id, "[转回纪要路线] 停止追问，改先出纪要再分流", source)
    _save(s)
    watcher.log(f"{req_id} 转回纪要路线重跑（doc_kind={doc_kind}）")
    return auto_digest(req_id, doc_kind=doc_kind, source=source)


def apply_exec_answer(req_id, text, source="workbench"):
    """执行追问的回答到达 → 从中断处继续出稿，不回到需求分析。"""
    s = _load(req_id)
    out_dir = s.get("output_dir") or output_dir_for(s)
    if not s.get("exec_ask_at"):
        raise ValueError("这条需求当前没有待回答的执行追问")
    exec_ask.save_answer(out_dir, text)
    answer = exec_ask.consume_answer(out_dir)
    s.setdefault("history", []).append(["u", f"{_now()} {source} 执行追问回答：{answer}"])
    s["exec_ask_at"] = ""
    s["ask_source"] = "req"
    _save(s)
    _mark_ask_answered(req_id, answer, source)
    watcher.log(f"{req_id} 执行追问已回答，继续出稿")
    # 内置出稿带回答重跑；外部 CLI 的追问本版不启用，不会走到这里
    note = (f"【上一轮执行追问的回答】{answer}\n"
            "请据此完成产出；回答里没覆盖的部分仍按最保守口径标「未核实」。")
    try:
        run_workbuddy_exec(s, redo_note=note)
    except Exception as e:
        watcher.log(f"{req_id} 带回答续跑失败：{e}")
    return self_review(s)


def apply_answer(req_id, answer_text, source="claw", background=False, route="",
                 attachments=None):
    """需求方的回答到达 → 记入历史 → 销掉追问卡 → 继续分析。

    2026-11-11 17:1x 铁律后追问只收答案，不再在追问里改「素材怎么处理」——
    处理方式在进门（先出纪要）和分流卡（归档/事项/转需求）已经定过，
    每轮追问重复选类型、最后一轮覆盖的旧机制已删除。
    attachments：工作台回答里贴的图片/上传的文件（17:37 需求方第 7 条）。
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
    route = (route or "").strip()
    # 工作台回答里贴的图片 / 上传的文件：落盘、读正文、追加进会话素材，
    # 下一轮分析就能真的读到，不是只留个文件名（需求方 17:37 第 7 条）。
    att_note = ""
    if attachments:
        att_note = save_answer_attachments(s, attachments)
        if att_note:
            answer_text = ((answer_text or "").rstrip()
                           + f"\n\n【本次补充附件】{att_note}")
    # 记下「这次回答」的元信息，供后面生成待审/待阅卡时写清来龙去脉。
    # 需求方 17:14：回答完追问立刻冒出一张待审卡会懵，卡片必须能自证来路。
    s["answer_count"] = int(s.get("answer_count") or 0) + 1
    s["last_answer_at"] = _now()
    s["last_answer_route"] = route
    s["last_answer_round"] = int(s.get("round") or 1)
    s["last_answer_source"] = source
    record_answer(s, answer_text, route, source)
    # 铁律后无按类型改道：一切回答都继续把拿不准的问清楚
    s["history"].append(["u", f"{_now()} {source}：{answer_text}"])
    s["status"] = "analyzing"
    _save(s)
    _mark_ask_answered(req_id, answer_text, source)
    # 群只同步状态，不要求需求方再回一遍
    tail = ""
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


# ---------- 阶段2/3：评审 + 分工 + 交付包 ----------

def apply_review(req_id, verdict, assignment=None, note="", executor="codex",
                 project_id=""):
    """评审指令到达：verdict=通过/驳回；assignment=self 或 同事名。

    2026-11-11 C2：同一 id 的项目归属在评审这一刻拍板，会话 / 卡片 / 自动事项三处同写。
    群里没带项目就留空，回工作台一键补，不阻塞流程（需求方明确要求）。
    """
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
    # 项目归属：工作台传 project_id；飞书群里「归 GEO」这类写法转为名字再解析。
    # 名字不存在时不擅自新建项目（项目主数据要干净），留空让需求方回工作台一键补。
    pid, pname = project_bridge.assign_session(s, project_id)
    if not pid and not project_id and note:
        guessed = project_bridge.from_feishu(note)
        if guessed:
            pid, pname = project_bridge.assign_session(s, guessed)
    if note:
        s["review_note"] = note
        s.setdefault("history", []).append(["u", f"{_now()} 工作台评审补充：{note}"])
        watcher.log(f"{req_id} 评审补充：{note[:80]}")
    _save(s)
    _patch_pending(req_id, {"project_id": pid,
                            "project_name": pname or project_bridge.display(s),
                            "assignee": task_bridge.assignee_of(s)})
    _close_workbench(s, "approved",
                     f"分工：{s['assignment']}"
                     + (f"｜项目：{pname}" if pname else "｜项目：未归属，可在已完成页补")
                     + (f"；补充：{note}" if note else ""))
    # 分工四分类：ai|codex|dsh|workbuddy=派AI执行 / self|manual=需求方人工做（不派AI） / 其他=同事交付包
    # 2026-11-08 需求方：codex/dsh 之外加「让 AI 做（workbuddy）」，workbuddy=内置模型直接出稿。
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
    """同事交付包：背景+要做的事+预期结果，需求方直接复制转发"""
    d = s.get("draft") or {}
    return (
        f"——交付包（转发给 {colleague}）——\n"
        f"【需求】{s['title']}\n"
        f"【背景】{d.get('背景', '')}\n"
        f"【要做的事】{d.get('要做的事', '')}\n"
        f"【预期结果】{d.get('交付物', '')}（验收：{d.get('验收标准', '')}）"
        + (R(f"\n【[[owner]]补充】{s.get('review_note', '')}") if s.get("review_note") else "")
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
    需求方点名「用 DSH」会看到卡上写 DSH、实际却是 Codex 干的。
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


# 2026-11-09 需求方：「我不是技术小哥，我是产品经理，产出物更多的是文档，而不是代码」。
# 以前执行器会把 .mjs/.json/测试日志/截图和报告一起平铺在产出目录，
# 批阅页再把它们全列成「验收文档」，需求方根本不知道该读哪份。
# 这里给所有外部 CLI 执行器定死交付形态：一份一页纸导读 + 文档分层 + 代码归拢。
DELIVERY_SHAPE = (
    R("\n【交付形态·硬性要求｜验收人是产品经理，不是工程师】\n"
    "1. 产出目录根目录必须放一份 `★先看我_一页纸验收导读.md`，控制在 One Page 内，"
    "用大白话写清四件事：① 这次到底交了什么；② 上面「验收标准」逐条对照，做到没、"
    "在哪份文档里能看到；③ 哪些还没做、还缺什么授权或资料（必须照实写，不许包装成已完成）；"
    "④ 剩下那些文件分别是干嘛的、给谁看。[[owner]]只读这一份就能决定通过还是重做。\n"
    "2. 给人看的报告放 `报告/`，调研表格放 `调研工具/`，出处与验证记录放 `证据/`，"
    "全部是 .md 文档，不要交代码当交付物。\n"
    "3. 确需附带的脚本、配置、测试日志、截图一律收进 `技术附件/` 子目录，"
    "不要散落在根目录；导读里用一句话写明「这些是给工程同事交接的，产品验收不用看」。\n"
    "4. 不要给[[owner]]一份几十个文件平铺的清单；README.md 里的「阅读顺序」"
    "第一条必须就是那份 `★先看我_一页纸验收导读.md`。\n")
)

# 2026-11-10 需求方：批阅意见不是「补丁」，是需求变更。
# REQ-20261107-154627 已连说三遍「一个 Excel 表格就行了」，产出仍是整套 Agent 系统，
# 自批阅也照旧标准的 5 条逐条挑毛病。根因：意见只追加在旧需求后面，旧「交付物/验收标准」
# 继续生效，评审员打分口径没换。这里把「意见改需求」做成一次显式的需求变更：
# 旧交付物/旧验收标准整条作废 → 执行 prompt 与自批阅口径同步换成新版 → 旧标准判的问题清掉。
FORMAT_LABELS = {
    "xlsx": "一份 Excel 表格（.xlsx，单个文件）",
    "docx": "一份 Word 文档（.docx，单个文件）",
    "pptx": "一份 PPT（.pptx，单个文件）",
    "html": "一个能双击打开的 HTML 文件",
    "md": "一份 Markdown 文档（.md，单个文件）",
}
FORMAT_EXTS = {
    "xlsx": (".xlsx", ".xls", ".csv"),
    "docx": (".docx", ".doc"),
    "pptx": (".pptx",),
    "html": (".html", ".htm"),
    "md": (".md",),
}
# 顺序有意义：xlsx 先于 docx（「Excel 表格」里也含「表格」）
_FORMAT_PATTERNS = [
    ("xlsx", r"(xlsx|xls|excel|电子表格|表格)"),
    ("pptx", r"(pptx|ppt|幻灯片|演示文稿)"),
    ("docx", r"(docx|word)"),
    ("html", r"(html|网页)"),
    ("md", r"(markdown|\.md|\bmd\b|一页纸|纪要)"),
]
_NEG_WORDS = r"(不要|别给|别|不用|不需要|不是|而非|而不是|别再|无需)"
# 「重新出一份」「你搞这么复杂」是执行指令/情绪，不是需求内容
_OPINION_NOISE = re.compile(
    r"((直接|让|用|叫)\s*)?(codex|dsh|workbuddy|ai)\s*(重新|再|重)?\s*(出|做|跑|写)"
    r"|重新出(一份|一遍)|再出(一份|一遍)|重做|你搞(得)?(这么|太)复杂|搞复杂了")
DELIVERY_SHAPE_SINGLE = (
    R("\n【交付形态·硬性要求｜[[owner]]已明确只要一种文件】\n"
    "1. 产出目录里只放这一份主交付：{label}。别再铺 md 报告、一页纸导读、"
    "报告/证据/技术附件之类分层目录——他要的是一个文件，不是一套工程。\n"
    "2. 不附代码、脚本、测试日志、截图；执行记录写进 `_执行日志.txt`"
    "（下划线开头，不算交付，也不会被列成验收文档）。\n"
    "3. 文件里必须有实际内容：不留空 sheet、占位行、「待补充」当完成。\n")
)


def _negated_before(text, idx):
    """同一句（小句）里，形态词前面有没有「不要/别/不用」这类否定。

    「不用表格，写份纪要」：表格被否定，纪要没有——所以只能看本小句，不能看整段。
    """
    seg = re.split(r"[，。；！？,;!?\n]", text[:idx])[-1]
    return bool(re.search(_NEG_WORDS, seg[-8:]))


def detect_deliver_format(text):
    """从批阅意见里认「他要的到底是什么文件」。认不出返回 ""。

    「不要给我一堆文档」这类否定句里的形态不算数，否则会把「别给 md」认成要 md。
    """
    t = (text or "").lower()
    if not t.strip():
        return ""
    for fmt, pat in _FORMAT_PATTERNS:
        for m in re.finditer(pat, t):
            if _negated_before(t, m.start()):
                continue
            return fmt
    return ""


# 只讲形态、不含内容的小句（「一个Excel表格就行了」），不进「要做的事」
_FORMAT_ONLY = re.compile(
    r"^(就|只)?(要|需要|用|给|做)?(一|1)?(个|份|张)?\s*"
    r"(excel|xlsx|xls|表格|word|docx|ppt|pptx|html|md|markdown|文档|纪要|幻灯片)"
    r"\s*(表格|文档|文件)?\s*(就)?(行|好|可以|够)(了|啦)?[。！!]?$")
# 「我实际上，更希望看到的是……」这类口头铺垫去掉，只留需求内容
_OPINION_LEAD = re.compile(
    r"^(我(实际上|其实|觉得|认为)?[，,]?)?((更|最)?(希望|想|需要)(看到|要|得到)?的?(是|就是)?)")


def _opinion_core(text):
    """批阅意见去掉执行指令/情绪/口头铺垫后的需求内容，用于重写「要做的事」。"""
    segs = re.split(r"[。！？\n;；]", text or "")
    keep = []
    for x in segs:
        x = (x or "").strip(" ，,、")
        if not x or _OPINION_NOISE.search(x) or _FORMAT_ONLY.match(x):
            continue
        x = _OPINION_LEAD.sub("", x).strip(" ，,、")
        if x:
            keep.append(x)
    out = "；".join(keep)
    return out[:300]


def _accept_text(fmt, content):
    return (
        R(f"1. 交付形态：必须真的产出一个 {FORMAT_EXTS[fmt][0]} 文件，且只有这一份主交付；"
        "不得再用 md 报告、代码目录或整套系统冒充交付。\n"
        f"2. 内容范围（按[[owner]]最新批阅意见，此前验收标准整条作废）：{content}；\n"
        "3. 表内每一条结论都能在原始素材里找到出处，不编造、不凭常识推测；\n"
        "4. 不留空壳：空 sheet、占位行、「待补充」不算完成；缺什么照实写。")
    )


def rewrite_spec_by_opinion(s, opinion):
    """批阅意见若改变交付形态/范围 → 重写需求稿，返回变更说明；纯修正返回 ""。

    同时清掉「按旧验收标准」判出来的历轮问题，否则下一轮又会被拉回旧标准。
    """
    text = (opinion or "").strip()
    if not text:
        return ""
    fmt = detect_deliver_format(text)
    if not fmt:
        return ""
    d0 = dict(s.get("draft") or {})
    if not d0:
        return ""
    content = _opinion_core(text) or d0.get("要做的事", "")
    label = FORMAT_LABELS[fmt]
    prev_fmt = s.get("deliver_format") or ""
    ver = int(s.get("draft_version") or 1) + 1
    new = {
        "背景": d0.get("背景", ""),
        "要做的事": content,
        "交付物": f"{label}；内容：{content}",
        "验收标准": _accept_text(fmt, content),
    }
    if d0.get("素材缺口"):
        new["素材缺口"] = d0["素材缺口"]
    s.setdefault("draft_history", []).append({
        "at": _now(), "version": int(s.get("draft_version") or 1),
        "reason": "批阅意见变更需求", "opinion": text[:500], "draft": d0})
    s["draft"] = new
    s["draft_version"] = ver
    s["deliver_format"] = fmt
    s["spec_override"] = {"at": _now(), "version": ver, "format": fmt, "label": label,
                          "opinion": text[:500], "content": content,
                          "prev_format": prev_fmt}
    # 保真类问题（没读原文、编出处）仍然有效，只清「按验收标准」判的那几条
    s["review_issues_log"] = [x for x in (s.get("review_issues_log") or [])
                              if "验收标准" not in str(x) and "交付形态" not in str(x)]
    s["review_note"] = ""
    return f"第{ver}版：交付形态改为{label}，旧交付物与旧验收标准全部作废"


def spec_change_block(s):
    """执行/评审 prompt 开头的需求变更说明；没变更返回 ""。"""
    o = s.get("spec_override") or {}
    if not o:
        return ""
    return (R("\n【需求已按[[owner]]批阅意见变更｜本块是最新且唯一有效的口径】\n"
            f"- 变更时间：{o.get('at', '')}（第{o.get('version', '')}版）\n"
            f"- [[owner]]原话：{o.get('opinion', '')}\n"
            f"- 交付形态：{o.get('label', '')}，只交这一份，别的都不算交付。\n"
            "- 他此前那份需求稿里的「交付物」「验收标准」已整条作废；"
            "再按旧标准补交系统/文档/代码，一律判不合格。\n"
            "- 本块与下文旧描述冲突时，以本块为准。\n"))


def deliver_format_issue(s, out_dir):
    """交付形态机器校验：要求 xlsx 却只有 md/代码 → 直接判不合格，不靠评审员自由裁量。"""
    fmt = s.get("deliver_format") or ""
    if not fmt:
        return ""
    exts = FORMAT_EXTS.get(fmt) or ()
    for root, dirs, fs in os.walk(out_dir):
        dirs[:] = [d for d in dirs
                   if d not in OUTPUT_JUNK_DIRS and not d.startswith("_")]
        for f in fs:
            if f.startswith("_"):
                continue
            if os.path.splitext(f)[1].lower() in exts:
                return ""
    return (R(f"交付形态不符：[[owner]]批阅意见要求{FORMAT_LABELS.get(fmt, fmt)}，"
            f"产出目录里没有任何 {exts[0] if exts else fmt} 文件；"
            "旧标准下交的文档/代码不能算交付。"))


def build_exec_prompt(s):
    d = s.get("draft") or {}
    extra = (s.get("review_note") or "").strip()
    gap = s.get("material_gap") or material_gap(s.get("material", ""))
    # 需求变更后交付形态定死了，就不能再要求一页纸导读+分层目录（那本身就是多文件）
    o = s.get("spec_override") or {}
    shape = (DELIVERY_SHAPE_SINGLE.format(
                 label=o.get("label") or FORMAT_LABELS.get(s.get("deliver_format"), ""))
             if o else DELIVERY_SHAPE)
    prompt = (
        spec_change_block(s)
        + artifact_scope_block(s)
        + R("【第一步·必做】先用工具读当前目录的 `_原始素材.md`，那是[[owner]]发来的逐条原文全文"
        "（未经改写）。必须逐条读完再动手；下面的需求稿只是索引，严禁只凭摘述推断，"
        "更不许写「仅据摘述整理」「未核对原始聊天」「未读取PDF正文」这类免责声明。\n")
        + (f"【素材缺口】{gap}\n"
           f" `_素材缺口.md` 里列的附件只收到文件名，涉及它们的结论一律标"
           f"「未核实（附件正文未收到）」，不得凭文件名猜内容。\n" if gap else "")
        + f"\n背景：{d.get('背景', '')}\n任务：{d.get('要做的事', '')}\n"
          f"交付物：{d.get('交付物', '')}\n验收标准：{d.get('验收标准', '')}\n"
          f"请在当前目录完成产出。\n"
        + shape
        + (R(f"\n[[owner]]评审补充（务必遵守）：{extra}") if extra else ""))
    # 会议纪要三块硬规格：按会话标记注入，历史已判 minutes 的单子不用改需求稿也生效
    if is_minutes_session(s):
        prompt += meeting_minutes.exec_instructions()
    # 2026-11-09：需求方批阅时核实过的细节，重做时按核实口径写，别再让他问一遍
    vlog = []
    try:
        e = next((x for x in _read_pending_raw().get("items", [])
                  if x.get("id") == s.get("id")), None)
        if e:
            vlog = [x for x in (e.get("verify_log") or []) if isinstance(x, dict)][-5:]
    except Exception:
        vlog = []
    if vlog:
        prompt += (R("\n【[[owner]]批阅时核实过的细节（重做请照此口径，别写回旧说法）】\n")
                   + "\n".join(f"- 问：{x.get('q', '')}\n  答：{str(x.get('a', ''))[:300]}"
                               for x in vlog))
    # 2026-11-10：落笔边界放在最后，四条出稿路径口径一致
    prompt += "\n" + meeting_minutes.FIDELITY_RULES
    return prompt


WORKBUDDY_EXEC_SYSTEM = (
    R("你是需求执行者（WorkBuddy 内置模型直接出稿）。用户给你的「逐条原文全文」是[[owner]]发来的"
    "原件（未经改写），交付物只能依据它写；拿不准的照实标注，严禁编造出处。"
    "直接输出交付物的 Markdown 正文：不要开场白、不要解释过程、不要用 ``` 把整篇包起来。")
)


def run_workbuddy_exec(s, redo_note=""):
    """workbuddy 执行器：不走 codex/dsh 外部 CLI，内置模型按逐条原文直接出稿。

    2026-11-08 需求方要求：分工下拉在 codex/dsh 之外加「让 AI 做（workbuddy）」。
    外部 CLI 靠工具自己翻文件；这里是模型直出，所以把 _原始素材.md 全文塞进 prompt。
    产出写 out_dir/交付物.md（会议纪要写 会议纪要.md），自批阅照旧。
    redo_note：自批阅不达标/需求方批阅意见，带问题让模型重写。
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
    fmt = s.get("deliver_format") or ""
    prompt = (
        spec_change_block(s)
        + R("【逐条原文全文（[[owner]]发来的原件，未经改写）】\n") + (material or "（无）")
        + (f"\n【素材缺口】{gap}：涉及这些附件的结论一律标"
           f"「未核实（附件正文未收到）」，不得凭文件名猜。\n" if gap else "")
        + f"\n背景：{d.get('背景', '')}\n任务：{d.get('要做的事', '')}\n"
          f"交付物：{d.get('交付物', '')}\n验收标准：{d.get('验收标准', '')}\n"
        + (R(f"\n[[owner]]评审补充（务必遵守）：{extra}") if extra else "")
        + (_XLSX_HINT if fmt == "xlsx" else ""))
    is_minutes = is_minutes_session(s)
    if is_minutes:
        prompt += meeting_minutes.exec_instructions()
    prompt += "\n" + meeting_minutes.FIDELITY_RULES
    if redo_note:
        prompt += f"\n\n上一轮产出被认为不合格，请按下面意见修正后完整重写：\n{redo_note}"
    # 2026-11-11 执行追问：只有内置出稿能真暂停；外部 codex/dsh 是黑盒，不假装能问。
    can_ask = (not exec_ask.at_limit(s)) and not s.get("exec_ask_at")
    system = WORKBUDDY_EXEC_SYSTEM + (exec_ask.SYSTEM_SUFFIX if can_ask else "")
    # 写手：Qwen3.8-Max（中文长文稳、输出单价低），与评审员不同家族。
    with llm_role("writer"):
        text = (_llm(system, prompt, timeout=600) or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[A-Za-z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()
    if can_ask:
        q, rest = exec_ask.extract_question(text)
        if q:
            no = exec_ask.round_no(s)
            snap = exec_ask.context_snapshot(s, no)
            exec_ask.write_question(out_dir, q, snap)
            s["exec_ask_at"] = snap["at"]
            s["exec_ask_round"] = no
            s["exec_question"] = q
            s["ask_source"] = "exec"
            s["status"] = "executing"
            _save(s)
            _sync_workbench(s, "req_ask")
            watcher.log(R(f"{s['id']} 执行追问第 {no} 轮，等待[[owner]]回答：{q[:80]}"))
            watcher.feishu_push(
                f"【执行追问·第 {no}/{exec_ask.MAX_EXEC_ASKS} 轮】{s['id']} "
                f"{s.get('title', '')}\n"
                f"AI 写到一半卡住了，需要你拍板：{q}\n"
                f"回「{s['id']} 执行回答：…」，或到工作台【追问队列】点这张卡回答。\n"
                f"（{exec_ask.TIMEOUT_MIN} 分钟没答会按最保守口径继续，产出里标「未核实」）")
            # 不写交付物、不跑自批阅；回答到达后由 apply_exec_answer 从这里续跑
            return
        text = rest
    name = "会议纪要.md" if is_minutes else "交付物.md"
    sheets = []
    if fmt == "xlsx" and not is_minutes:
        # 要 Excel 就不能再落一个 .md 当交付；原始 markdown 存成下划线文件留档
        xlsx = "交付物.xlsx"
        sheets = md_tables_to_xlsx(text, os.path.join(out_dir, xlsx))
        if sheets:
            name = xlsx
            with open(os.path.join(out_dir, "_原始出稿.md"), "w", encoding="utf-8") as f:
                f.write(text + "\n")
    with open(os.path.join(out_dir, name), "w", encoding="utf-8") as f:
        if not name.endswith(".xlsx"):
            f.write(text + "\n")
    with open(os.path.join(out_dir, "_执行日志.txt"), "w", encoding="utf-8") as f:
        f.write(f"workbuddy 内置模型直接出稿 → {name}（{len(text)} 字）\n")
        if sheets:
            f.write(f"Markdown 表已转 xlsx：{len(sheets)} 个 sheet（{'、'.join(sheets)}）\n")
        elif fmt and fmt != "md":
            f.write(f"⚠️ 交付形态要求 {fmt}，但内置出稿只出了 md，自检会判不合格\n")
    watcher.log(f"{s['id']} workbuddy 出稿完成：{name} {len(text)} 字")


_XLSX_HINT = (
    "\n【本次交付形态：Excel 表格】\n"
    "用 Markdown 表格出稿，一个表对应一个 sheet：第一行是表头，"
    "每个表前面单独一行写 `## sheet名`。不要把说明文字塞进表格行里。\n"
)


def md_tables_to_xlsx(md, path):
    """把 Markdown 表格写成 xlsx（xlsxwriter）。返回写入的 sheet 名列表。

    2026-11-10：需求方要「一个 Excel 表格」时，内置出稿只会写 .md，等于又交了个 md。
    这里直接把模型出的 Markdown 表转成真 xlsx，交付形态才对得上。
    """
    try:
        import xlsxwriter
    except Exception:
        return []
    blocks, cur, title = [], [], "Sheet1"
    for line in (md or "").splitlines():
        t = line.strip()
        if t.startswith("|"):
            cur.append(t)
            continue
        if cur:
            blocks.append((title, cur))
            cur = []
        if t.startswith("##"):
            title = re.sub(r"^#+\s*", "", t).strip() or title
    if cur:
        blocks.append((title, cur))
    rows_by_sheet = []
    for name, tb in blocks:
        rows = []
        for line in tb:
            if re.match(r"^\|[\s:\-|]+\|$", line):
                continue
            rows.append([c.strip() for c in line.strip("|").split("|")])
        if rows:
            rows_by_sheet.append((name[:28] or "Sheet1", rows))
    if not rows_by_sheet:
        body = [(x.strip(),) for x in (md or "").splitlines() if x.strip()]
        if not body:
            return []
        rows_by_sheet = [("Sheet1", [list(r) for r in body])]
    wb = xlsxwriter.Workbook(path)
    head = wb.add_format({"bold": True, "bg_color": "#F2F2F2", "border": 1})
    cell = wb.add_format({"text_wrap": True, "valign": "top", "border": 1})
    names = []
    used = set()
    for name, rows in rows_by_sheet:
        base, i = name, 2
        while name in used:
            name = f"{base}{i}"
            i += 1
        used.add(name)
        ws = wb.add_worksheet(name)
        width = max(len(r) for r in rows)
        for ci in range(width):
            ws.set_column(ci, ci, 22)
        for ri, row in enumerate(rows):
            for ci, v in enumerate(row):
                ws.write(ri, ci, v, head if ri == 0 else cell)
        ws.freeze_panes(1, 0)
        names.append(name)
    wb.close()
    return names

REVIEW_SYSTEM = R("""你是执行评审员。对照验收标准和【原始素材】检查执行产出是否合格。
硬性否决项（命中任意一条必须 pass=false，不许放行）：
- 产出出现「仅据摘述整理」「未核对原始聊天」「未核对原表」「未读取/未复述PDF正文」
  「尚未核对」「目录为空」等免责声明，说明干活时没读[[owner]]发来的逐条原文；
- 素材提到 PDF/图片等附件但正文没读到时，产出把附件内容当已知事实写、未标「未核实」；
- 关键结论在逐条原文里找不到出处，属于凭文件名、标题或常识推测。
其余按验收标准逐条核对，产出与原文冲突也算不合格。
【逐份判定·必须做】产出里每份文件都单独判一次，不要因为某一份不合格就把全部判掉：
- 合格的 pass=true、issues 留空；不合格的写清这份具体哪里不行（能改的那种说法）；
- 整单 pass 只有当「每一份都 pass」且没有硬性否决项时才为 true。
只输出JSON：
{"pass": true/false,
 "files": [{"name": "文件名（带子目录就用 a/b.md）", "pass": true/false, "issues": ["这份的问题"]}],
 "issues": ["整单层面的问题，比如缺应交付的文件"], "summary": "一句话"}""") \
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
            # 整块切掉，需求方在群里会以为只写了半份（他早就反馈过「看不到具体产物」）。
            if is_minutes_session(s):
                body = meeting_minutes.preview_text(content, p)
            else:
                body = content[:3000] + ("\n…（内容过长已截断，完整文件随后私发/见本机）"
                                         if len(content) > 3000 else "")
            watcher.feishu_push(f"【产出内容】{s['id']}｜{f}\n{body}")
        else:
            watcher.feishu_push(f"【产出文件】{s['id']}｜{f}（见下一条文件消息）")
            watcher.feishu_push_file(p)


def xlsx_to_text(path, limit=20000):
    """把 .xlsx 读成可读文本（每行一条，单元格用 | 分隔），给评审员/核实用。

    2026-11-10：支持「只要一份 Excel」之后，评审员把 xlsx 当二进制读，读出一堆乱码
    就判「表格正文不可读」，白打回一轮。这里直接解 OOXML：不依赖 openpyxl，
    兼容 s（共享字符串）/inlineStr（内联字符串）/数字三种单元格，命名空间带不带 x: 都吃。
    """
    import zipfile
    import xml.etree.ElementTree as ET

    def tag(el):
        return el.tag.split("}")[-1]

    try:
        z = zipfile.ZipFile(path)
    except Exception:
        return ""
    try:
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            root = ET.fromstring(z.read("xl/sharedStrings.xml"))
            for si in root:
                if tag(si) != "si":
                    continue
                shared.append("".join(t.text or "" for t in si.iter()
                                      if tag(t) == "t"))
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        names = [s.get("name") for s in wb.iter() if tag(s) == "sheet"]
        out, total = [], 0
        sheets = sorted(n for n in z.namelist()
                        if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
        for idx, name in enumerate(sheets):
            title = names[idx] if idx < len(names) else os.path.basename(name)
            out.append(f"\n== sheet：{title} ==")
            total += len(out[-1])
            root = ET.fromstring(z.read(name))
            for row in root.iter():
                if tag(row) != "row":
                    continue
                cells = []
                for c in row:
                    if tag(c) != "c":
                        continue
                    t = c.get("t")
                    val = ""
                    for ch in c:
                        if tag(ch) == "v":
                            val = (ch.text or "")
                        elif tag(ch) == "is":
                            val = "".join(x.text or "" for x in ch.iter()
                                          if tag(x) == "t")
                    if t == "s":
                        try:
                            val = shared[int(val)]
                        except Exception:
                            pass
                    cells.append((val or "").replace("\n", " ").strip())
                line = "|".join(cells).strip("|")
                if not line.strip():
                    continue
                if total + len(line) > limit:
                    out.append("…（表格过长，已截断）")
                    return "\n".join(out)
                out.append(line)
                total += len(line) + 1
        return "\n".join(out)
    except Exception:
        return ""


def xlsx_to_sheets(path, max_rows=3000):
    """把 .xlsx 解成 [(sheet 名, [[单元格, ...], ...]), ...]，纯标准库。

    2026-11-10 需求方：「即便是 Excel 文档，也可以用 HTML 的形式展示出来吧」。
    工作台里 xlsx 原来只有「文件路径」一行字，点开看不到内容；这里先拿到结构化表格，
    渲染成网页版就不用装 Excel、也不加 openpyxl 依赖。
    """
    import zipfile
    import xml.etree.ElementTree as ET

    def tag(el):
        return el.tag.split("}")[-1]

    try:
        z = zipfile.ZipFile(path)
    except Exception:
        return []
    try:
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            root = ET.fromstring(z.read("xl/sharedStrings.xml"))
            for si in root:
                if tag(si) != "si":
                    continue
                shared.append("".join(t.text or "" for t in si.iter()
                                      if tag(t) == "t"))
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        names = [s.get("name") for s in wb.iter() if tag(s) == "sheet"]
        sheets = sorted(n for n in z.namelist()
                        if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
        out = []
        for idx, name in enumerate(sheets):
            title = names[idx] if idx < len(names) else os.path.basename(name)
            root = ET.fromstring(z.read(name))
            rows, width = [], 0
            for row in root.iter():
                if tag(row) != "row":
                    continue
                cells = []
                for c in row:
                    if tag(c) != "c":
                        continue
                    # 空列要占位，否则表格会整列左移、对不上表头
                    ref = c.get("r") or ""
                    letters = re.sub(r"[^A-Z]", "", ref.upper())
                    if letters:
                        ci = 0
                        for ch in letters:
                            ci = ci * 26 + (ord(ch) - 64)
                        while len(cells) < ci - 1:
                            cells.append("")
                    t = c.get("t")
                    val = ""
                    for ch in c:
                        if tag(ch) == "v":
                            val = (ch.text or "")
                        elif tag(ch) == "is":
                            val = "".join(x.text or "" for x in ch.iter()
                                          if tag(x) == "t")
                    if t == "s":
                        try:
                            val = shared[int(val)]
                        except Exception:
                            pass
                    cells.append((val or "").replace("\r\n", "\n").strip())
                if not any(x.strip() for x in cells):
                    continue
                width = max(width, len(cells))
                rows.append(cells)
                if len(rows) >= max_rows:
                    break
            for r in rows:
                while len(r) < width:
                    r.append("")
            out.append((title or f"Sheet{idx + 1}", rows))
        return out
    except Exception:
        return []


def _sheet_html_escape(v):
    return (str(v).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def _split_table_head(rows, probe=8):
    """把 sheet 拆成（表头前的标题/说明行, 表头行及其后数据）。

    2026-11-10：需求方的 Excel 交付常是「A1 大标题 + 一两行说明 + 第 3 行才是表头」，
    直接拿第一行当表头会渲染出 8 个空列、整张表挤在左边。这里在头 8 行里挑
    非空单元格最多的那行当表头（并列取最靠前的），其余前言行单独摆到表格上方。
    """
    n = min(len(rows), probe)
    best_i, best_n = 0, -1
    for i in range(n):
        c = sum(1 for x in rows[i] if str(x).strip())
        if c > best_n:
            best_n, best_i = c, i
    if best_n < 2:
        return [], rows
    return rows[:best_i], rows[best_i:]


def xlsx_summary(path):
    """表格规模（sheet 数 / 数据行数 / 列数），行数不算标题、说明和表头行。

    工作台卡片上要写「约 X 行 × Y 列」，直接数原始 rows 会把标题和说明算进去。
    """
    sheets = xlsx_to_sheets(path)
    rows, cols = 0, 0
    for _, r in sheets:
        if not r:
            continue
        _, rest = _split_table_head(r)
        rows += max(0, len(rest) - 1)
        cols = max(cols, len(rest[0]) if rest else len(r[0]))
    return len(sheets), rows, cols


def xlsx_to_html(path, title="", subtitle=""):
    """把 .xlsx 渲染成一页自包含 HTML（只用标准库，双击就能看）。

    2026-11-10 需求方：Excel 也应该能直接看，别逼人开 Excel。
    排版按需求方的硬规则来：单元格长文本自动换行、绝不出现横向滚动条、
    窄屏（≤860px）自动收字号；表头吸附在顶部，多 sheet 顶部给切换按钮。
    """
    sheets = xlsx_to_sheets(path)
    if not sheets:
        return ""
    name = title or os.path.splitext(os.path.basename(path))[0]
    tabs, panels = [], []
    for i, (sname, rows) in enumerate(sheets):
        sid = f"s{i}"
        tabs.append(f'<button class="tab{" on" if i == 0 else ""}" '
                    f'data-p="{sid}">{_sheet_html_escape(sname)}</button>')
        head, body, intro = "", "", ""
        if rows:
            pre, rest = _split_table_head(rows)
            # 表头之前的标题/说明：单独排版，别混进表格里当第一行
            if pre:
                lines, first = [], ""
                for r in pre:
                    txt = " · ".join(x for x in r if str(x).strip())
                    if not txt:
                        continue
                    if not first and len(txt) <= 40:
                        first = txt
                        continue
                    lines.append(txt)
                if lines:
                    intro = "".join(f'<p class="intro">{_sheet_html_escape(t)}</p>'
                                    for t in lines)
                if first:
                    intro = f'<p class="intro lead">{_sheet_html_escape(first)}</p>' + intro
            rows = rest
        if rows:
            hdr = rows[0]
            head = "<tr>" + "".join(
                f"<th>{_sheet_html_escape(c) or f'列{ci + 1}'}</th>"
                for ci, c in enumerate(hdr)) + "</tr>"
            for n, r in enumerate(rows[1:], start=2):
                tds = f'<tr><td class="rn">{n - 1}</td>'
                for ci, c in enumerate(r):
                    lab = (hdr[ci] if ci < len(hdr) else "") or f"列{ci + 1}"
                    tds += f'<td data-l="{_sheet_html_escape(lab)}">{_sheet_html_escape(c)}</td>'
                body += tds + "</tr>"
        panels.append(
            f'<section class="panel{" on" if i == 0 else ""}" id="{sid}">'
            f"{intro}"
            f'<div class="tbl-wrap"><table><thead>{head}</thead><tbody>{body}</tbody></table></div>'
            f'<div class="cnt">{len(rows) - 1 if rows else 0} 行 · {len(rows[0]) if rows else 0} 列</div>'
            f"</section>")
    sub = (f'<p class="sub">{_sheet_html_escape(subtitle)}</p>' if subtitle else "")
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_sheet_html_escape(name)}</title>
<style>
:root{{--bd:#e3e6ea;--tx:#1f2328;--tx2:#5b6470;--bg:#f6f7f9;--hd:#eef1f5;--hl:#2f6fed;}}
*{{box-sizing:border-box}}
html,body{{margin:0;padding:0;max-width:100%;overflow-x:hidden;background:var(--bg);color:var(--tx);
 font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif}}
body{{word-break:break-word;overflow-wrap:anywhere;font-size:14px;line-height:1.6;
 padding:22px clamp(12px,3vw,32px) 48px}}
h1{{font-size:19px;margin:0 0 4px;line-height:1.4}}
.sub{{margin:0 0 14px;color:var(--tx2);font-size:13px}}
.intro{{margin:0 0 8px;font-size:13px;color:var(--tx2);background:#fff;
 border:1px dashed var(--bd);border-radius:8px;padding:8px 12px}}
.intro.lead{{font-size:14.5px;color:var(--tx);font-weight:600;border-style:solid;
 margin-bottom:10px}}
.tabs{{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 12px}}
.tab{{border:1px solid var(--bd);background:#fff;color:var(--tx2);padding:6px 14px;border-radius:8px;
 font-size:13px;cursor:pointer;font-family:inherit;max-width:100%}}
.tab.on{{border-color:var(--hl);color:#fff;background:var(--hl)}}
.panel{{display:none}}
.panel.on{{display:block}}
.tbl-wrap{{background:#fff;border:1px solid var(--bd);border-radius:10px;overflow-x:hidden;
 overflow-y:auto;max-height:76vh}}
table{{width:100%;table-layout:auto;border-collapse:collapse;font-size:13px}}
thead th{{position:sticky;top:0;z-index:2;background:var(--hd);text-align:left;font-weight:600;
 padding:9px 10px;border-bottom:1px solid var(--bd);white-space:normal}}
tbody td{{padding:9px 10px;border-bottom:1px solid #f0f2f5;vertical-align:top;
 white-space:normal;word-break:break-word;overflow-wrap:anywhere}}
tbody tr:nth-child(even){{background:#fafbfc}}
td.rn{{color:#9aa3ad;font-size:12px;width:38px;text-align:right;padding-right:8px}}
.cnt{{color:var(--tx2);font-size:12px;margin-top:8px}}
@media(max-width:860px){{body{{font-size:13px;padding:14px 10px 32px}}
 table{{font-size:12px}}thead th,tbody td{{padding:7px 7px}}}}
/* 窄屏（手机/分栏）：表格改成「一列一条记录」的卡片式，比把 9 列压成 30px 好读得多 */
@media(max-width:700px){{
 .tbl-wrap{{max-height:none;background:transparent;border:0;overflow:visible}}
 table,tbody,tr,td{{display:block;width:auto}}
 thead{{position:absolute;left:-9999px}}
 tbody tr{{background:#fff!important;border:1px solid var(--bd);border-radius:10px;
  margin:0 0 10px;padding:8px 0}}
 tbody td{{border:0;padding:5px 12px 5px 104px;position:relative;min-height:26px}}
 tbody td:before{{content:attr(data-l);position:absolute;left:12px;top:5px;width:86px;
  color:var(--tx2);font-size:12px;line-height:1.5}}
 td.rn{{display:none}}
}}
@media print{{.tabs{{display:none}}.panel{{display:block!important}}
 .tbl-wrap{{max-height:none;border:0}}thead th{{position:static}}}}
</style></head><body>
<h1>{_sheet_html_escape(name)}</h1>{sub}
<div class="tabs">{''.join(tabs)}</div>
{''.join(panels)}
<script>
document.querySelectorAll('.tab').forEach(function(b){{
  b.addEventListener('click',function(){{
    document.querySelectorAll('.tab').forEach(function(x){{x.classList.remove('on')}});
    document.querySelectorAll('.panel').forEach(function(x){{x.classList.remove('on')}});
    b.classList.add('on');
    var p=document.getElementById(b.dataset.p); if(p) p.classList.add('on');
  }});
}});
</script></body></html>
"""


def export_sheets_preview(out_dir, note=""):
    """给产出目录里每个 .xlsx 生成 HTML 审阅版，返回 [(xlsx, html)]。

    放在 `_审阅版/` 下：工作台清单会跳过 `_` 开头的目录，交付物仍只有那份 Excel，
    但需求方想看的时候有一页现成的网页版可以直接打开/转发。
    """
    made = []
    try:
        names = [f for f in os.listdir(out_dir)
                 if f.lower().endswith((".xlsx", ".xlsm")) and not f.startswith("_")]
    except Exception:
        return made
    if not names:
        return made
    dst = os.path.join(out_dir, "_审阅版")
    for f in names:
        src = os.path.join(out_dir, f)
        try:
            html = xlsx_to_html(src, subtitle=note or f"网页版预览 · 原文件 {f}")
        except Exception:
            continue
        if not html:
            continue
        try:
            os.makedirs(dst, exist_ok=True)
            hp = os.path.join(dst, os.path.splitext(f)[0] + ".html")
            with open(hp, "w", encoding="utf-8") as fh:
                fh.write(html)
            made.append((f, hp))
        except Exception:
            continue
    return made


def _is_binary_doc(name):
    return os.path.splitext(name)[1].lower() in (
        ".xlsx", ".xls", ".docx", ".doc", ".pptx", ".ppt", ".zip",
        ".png", ".jpg", ".jpeg", ".pdf")


# ---------- 产物级评审（2026-11-10 需求方） ----------
# 需求方：一个需求里常常有好几个产物，有的能过、有的过不了。整单判「不合格」
# 会把已经合格的那几份一起打回重写——白折腾，还容易越改越差。
# 所以把判定落到每份文件上：过了的当场冻结，重做只碰没过的那些。
ARTIFACT_DOC_EXT = (".md", ".txt", ".docx", ".doc", ".xlsx", ".xlsm",
                    ".pptx", ".ppt", ".pdf", ".html", ".htm", ".csv")


def artifact_files(out_dir, limit=40):
    """需要逐份验收的产物（人读文档）。代码、脚本、日志不算一份「产物」。"""
    got = []
    if not out_dir or not os.path.isdir(out_dir):
        return got
    for root, dirs, fs in os.walk(out_dir):
        dirs[:] = [d for d in dirs
                   if d not in OUTPUT_JUNK_DIRS and not d.startswith("_")]
        for f in sorted(fs):
            if f.startswith("_"):
                continue
            if os.path.splitext(f)[1].lower() not in ARTIFACT_DOC_EXT:
                continue
            p = os.path.join(root, f)
            got.append(os.path.relpath(p, out_dir).replace("\\", "/"))
        if len(got) >= limit:
            break
    return got[:limit]


def _sha1(p):
    """产物快照指纹：重做后拿它判断「已通过的那份有没有被顺手改坏」。"""
    import hashlib
    h = hashlib.sha1()
    try:
        with open(p, "rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
    except OSError:
        return ""
    return h.hexdigest()


def artifact_review_list(s):
    """当前会话的逐份判定结果，按产物名索引。"""
    return {x.get("name"): x for x in (s.get("artifact_review") or [])
            if isinstance(x, dict) and x.get("name")}


def failed_artifacts(s):
    """自检判不合格的产物名（按目录里实际存在过滤，防止文件已改名）。"""
    out_dir = output_dir_for(s)
    alive = set(artifact_files(out_dir))
    return [n for n, x in artifact_review_list(s).items()
            if not x.get("pass") and (not alive or n in alive)]


def passed_artifacts(s):
    return [n for n, x in artifact_review_list(s).items() if x.get("pass")]


def freeze_passed(s, out_dir):
    """把已通过的产物存一份快照（`_已通过/`），重做时用它兜底。"""
    rev = artifact_review_list(s)
    frozen = dict(s.get("artifact_frozen") or {})
    for name, x in rev.items():
        if not x.get("pass"):
            continue
        src = os.path.join(out_dir, name.replace("/", os.sep))
        if not os.path.isfile(src):
            continue
        dst = os.path.join(out_dir, "_已通过", name.replace("/", os.sep))
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
            frozen[name] = {"sha1": _sha1(dst), "size": os.path.getsize(dst),
                            "at": _now()}
        except OSError:
            continue
    if frozen:
        s["artifact_frozen"] = frozen
    return frozen


def restore_frozen(s, out_dir):
    """重做完再查一遍：已通过的产物被改过/删了，就用快照还原。

    外部执行器（Codex/DSH）是整目录干活，让它「别动其它文件」只是口头约束；
    真正兜底靠这一步——好的那几份不能被拖着一起重写坏。
    """
    frozen = s.get("artifact_frozen") or {}
    fixed = []
    for name, meta in frozen.items():
        dst = os.path.join(out_dir, "_已通过", name.replace("/", os.sep))
        cur = os.path.join(out_dir, name.replace("/", os.sep))
        if not os.path.isfile(dst):
            continue
        if os.path.isfile(cur) and _sha1(cur) == meta.get("sha1"):
            continue
        try:
            os.makedirs(os.path.dirname(cur), exist_ok=True)
            shutil.copy2(dst, cur)
            fixed.append(name)
        except OSError:
            continue
    return fixed


def artifact_scope_block(s):
    """给执行器的硬范围：哪些已经过了不许动，这次只许重做哪几份。"""
    rev = artifact_review_list(s)
    scope = [n for n in (s.get("redo_scope") or []) if n]
    passed = [n for n, x in rev.items() if x.get("pass")]
    if not passed and not scope:
        return ""
    out = ["【产物级批阅·硬性范围】"]
    if passed:
        out.append("下面这些产物已经通过验收：原样保留，不许重写、不许删、不许改名。")
        out += [f"- {n}" for n in passed]
    if scope:
        out.append("本次只重做下面这些产物，其余文件一律保持现状：")
        for n in scope:
            why = "；".join((rev.get(n) or {}).get("issues") or [])[:160]
            out.append(f"- {n}" + (f"：{why}" if why else ""))
        out.append("不要为了让它们过而重写别的文件；已通过的文件会被快照校验，改了等于白改。")
    return "\n".join(out) + "\n\n"


def merge_artifact_review(s, per, out_dir):
    """把评审员的逐份判定并进会话；已冻结且文件没变过的，沿用「通过」。

    评审员每轮口味会有抖动，同一份没改过的文件被翻案会让需求方莫名其妙；
    只有文件真的变了（或原本就没过）才采信本轮结论。
    """
    frozen = s.get("artifact_frozen") or {}
    now = _now()
    rnd = int(s.get("self_review_round") or 0)
    merged = {}
    for x in per or []:
        name = str(x.get("name") or "").strip().replace("\\", "/")
        if not name:
            continue
        cur_p = os.path.join(out_dir, name.replace("/", os.sep))
        meta = frozen.get(name) or {}
        unchanged = bool(meta) and os.path.isfile(cur_p) and _sha1(cur_p) == meta.get("sha1")
        if unchanged:
            merged[name] = {"name": name, "pass": True, "issues": [],
                            "at": now, "round": rnd, "kept": True}
            continue
        okk = bool(x.get("pass"))
        merged[name] = {"name": name, "pass": okk,
                        "issues": [str(i).strip() for i in (x.get("issues") or [])
                                   if str(i).strip()][:6],
                        "at": now, "round": rnd}
    if merged:
        s["artifact_review"] = list(merged.values())
    return merged


def scope_from_opinion(s, text):
    """批阅意见里点名了某几份产物 → 本次只重做这几份。

    需求方常在飞书里直接说「第二份规划太空」「总览里那个数字不对」。
    点名了哪份就只返工哪份，别把没提到的也一起重写。
    """
    text = text or ""
    if len(text) < 2:
        return []
    out_dir = output_dir_for(s)
    names = list(artifact_review_list(s)) or artifact_files(out_dir)
    if len(names) < 2:
        return []
    hit = []
    for n in names:
        stem = os.path.splitext(os.path.basename(n))[0]
        if (n and n in text) or (stem and len(stem) >= 2 and stem in text):
            hit.append(n)
    # 全被点名等于整单重做，没必要限定范围
    return hit if 0 < len(hit) < len(names) else []


def self_review(s):
    """自批阅：评审 LLM 按验收标准打分，不达标打回重做（上限3轮）"""
    # 2026-11-11：正在等执行追问的回答，没出稿就不评审，避免把半成品判不合格
    # 或把单子推回需求分析。回答到达由 apply_exec_answer 续跑并重新调用这里。
    if s.get("exec_ask_at"):
        watcher.log(f"{s['id']} 执行追问待回答，暂不自批阅")
        return s
    s["status"] = "self_review"
    s["self_review_round"] += 1
    _save(s)
    # 执行中页卡要能从「正在写产出」切到「正在自检第 N 轮」
    try:
        run_marker_touch(s["id"], stage=f"正在自检（第 {s['self_review_round']} 轮）")
    except Exception:
        pass
    out_dir = s["output_dir"]
    # 2026-11-10 需求方：Excel 也要能直接看。产出里只要有 xlsx，就顺手生成一份
    # 网页版（放 `_审阅版/`，不进交付清单），工作台和飞书都能直接打开看。
    try:
        for xf, hp in export_sheets_preview(out_dir, note=f"{s['id']} · {s.get('title', '')}"):
            watcher.log(f"{s['id']} 已生成表格网页版：{os.path.basename(hp)}")
    except Exception as e:
        watcher.log(f"{s['id']} 表格网页版生成失败（不影响交付）：{e}")

    def _collect():
        got = []
        for root, dirs, fs in os.walk(out_dir):
            dirs[:] = [d for d in dirs
                       if d not in OUTPUT_JUNK_DIRS and not d.startswith("_")]
            for f in fs:
                if f.startswith("_"):
                    continue
                p = os.path.join(root, f)
                try:
                    if f.lower().endswith(".xlsx"):
                        # 表格类交付要解成文本给评审员看，不能喂二进制（会读成乱码）
                        body = xlsx_to_text(p) or "（表格解析为空）"
                        got.append(f"== {f} ==\n{body[:8000]}")
                        continue
                    if _is_binary_doc(f):
                        got.append(f"== {f} ==\n（二进制文件 {os.path.splitext(f)[1]}，"
                                   f"{os.path.getsize(p)} 字节，正文未在此展开）")
                        continue
                    got.append(f"== {f} ==\n" + open(p, encoding="utf-8",
                                                     errors="replace").read()[:4000])
                except Exception:
                    pass
            if len(got) >= 60:
                break
        return got

    files = _collect()
    # 2026-11-08 需求方：待阅卡必须有真产出。执行器（dsh/codex）挂了不空转——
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
    # 2026-11-07 需求方定的纪要三块硬规格：先做机器可判的结构预检（读完整产出，
    # 不用上面给模型看的 4000 字摘要，避免长纪要后半截被截掉而误判缺块）。
    is_minutes = is_minutes_session(s)
    hard_issues = []
    if is_minutes:
        # 2026-11-08：纪要预检只读**主文件**。原先把目录里所有 md/txt 拼一起喂 lint，
        # 多个产出文件会让篇幅检查算出假超标（需求方反馈"所有纪要都没法看"后重做）。
        full_text, src_len = "", 0
        main = os.path.join(out_dir, "会议纪要.md")
        if not os.path.isfile(main):
            cands = []
            for root, dirs, fs in os.walk(out_dir):
                dirs[:] = [d for d in dirs
                           if d not in OUTPUT_JUNK_DIRS and not d.startswith("_")]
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
    # 2026-11-10：交付形态机器校验——需求方说了要 Excel，目录里没有 xlsx 就是不合格，
    # 不让评审员按旧标准「系统跑起来了」放行。
    fmt_issue = deliver_format_issue(s, out_dir)
    if fmt_issue:
        hard_issues = list(hard_issues) + [fmt_issue]
    system = REVIEW_SYSTEM + (meeting_minutes.review_checks() if is_minutes else "")
    user = (f"【需求】{s['title']}\n【验收标准】{d.get('验收标准', '')}\n"
            + (f"【原始素材·用于核对每一条结论的出处】\n{raw}\n" if raw else "")
            + f"【执行产出】\n" + ("\n".join(files) or "（无产出文件）"))
    if s.get("spec_override"):
        user += (R("\n\n【本轮验收口径·已按[[owner]]批阅意见变更】"
                 f"第{(s.get('spec_override') or {}).get('version')}版，"
                 f"只认 {FORMAT_LABELS.get(s.get('deliver_format'), s.get('deliver_format'))}；"
                 "此前验收标准作废，不得再按旧标准（覆盖全流程/系统能跑/演示获认可）判合格。"))
    # 2026-11-10：历轮被判问题带进本轮，逼着逐条复查旧毛病。
    # 但明确「已修正的别再判」，否则评审员照抄旧 issues 会形成打回死循环。
    prev_issues = list(s.get("review_issues_log") or [])
    if prev_issues:
        user += ("\n\n【历轮曾指出的问题·只用于核对是否已修正】\n"
                 + "\n".join(f"- {x}" for x in prev_issues[-12:])
                 + "\n已修正的不要再列为问题；只有仍未修正或本轮新出现的才写进 issues。")
    try:
        # 评审员：Kimi K3.1 Pro（思考常开，router 用 reasoning_effort=low 压低）。
        # key 没填时 router 自动降级到百炼 qwen3.8-flash 并在日志写明。
        with llm_role("reviewer"):
            j = _extract_json(_llm(system, user))
    except Exception as e:
        hint = ("；结构预检还发现：" + "；".join(hard_issues)[:120]) if hard_issues else ""
        watcher.feishu_push(f"{s['id']} 自批阅调用失败：{e}｜产出在 {out_dir}，等你人工批阅{hint}")
        s["status"] = "待批阅"
        _save(s)
        _sync_workbench(s, "approval", _output_names(out_dir))
        return s
    # 2026-11-10 需求方：一份需求多份产物时，要能「这份过、那份不过」。
    # 逐份判定落库；已冻结且文件没变过的，沿用「通过」，避免评审员换口味翻案。
    per = [x for x in (j.get("files") or [])
           if isinstance(x, dict) and x.get("name")]
    merged = merge_artifact_review(s, per, out_dir)
    failed = [n for n, x in merged.items() if not x.get("pass")]
    if merged:
        if failed:
            file_issues = [f"{n}：{i}" for n in failed
                           for i in ((merged[n] or {}).get("issues") or [])]
            j["issues"] = file_issues + list(j.get("issues") or [])
        j["pass"] = (not failed) and not hard_issues
    if hard_issues:
        j["pass"] = False
        j["issues"] = hard_issues + list(j.get("issues") or [])
    # 只重做没通过的那几份；已通过的当场冻结（重做后按快照兜底还原）
    if failed:
        s["redo_scope"] = failed
        freeze_passed(s, out_dir)
        watcher.log(f"{s['id']} 逐份判定：通过 {len(merged) - len(failed)} 份、"
                    f"未通过 {len(failed)} 份（{', '.join(failed)[:80]}）")
    else:
        s.pop("redo_scope", None)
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
        # 17:14 需求方要四页卡：产出批阅回到工作台第④页「待阅队列」，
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
        # 内置出稿是「整篇重写」，做不了「只改某几份」。要改的那份已经通过了，
        # 硬重写只会把好的覆盖掉（还会被快照还原，来回死循环）→ 直接转人工。
        tgt = ("会议纪要.md" if is_minutes
               else ("交付物.xlsx" if s.get("deliver_format") == "xlsx" else "交付物.md"))
        if tgt in set(passed_artifacts(s)):
            s.pop("redo_scope", None)
            s["status"] = "待批阅"
            _save(s)
            watcher.feishu_push(
                f"⚠️ {s['id']} 自检只卡在个别文件上，但内置出稿只能整篇重写，"
                f"会覆盖已通过的 {tgt}。已转人工：请在工作台只勾未通过的那些重做，"
                f"或指定用 Codex 重做。")
            _sync_workbench(s, "approval", _output_names(out_dir))
            watcher.log(f"{s['id']} 内置出稿无法局部重做（{tgt} 已通过），转人工")
            return s
        try:
            run_workbuddy_exec(s, redo_note=all_issues)
            with open(os.path.join(out_dir, f"_执行日志_round{s['self_review_round']}.txt"),
                      "w", encoding="utf-8") as f:
                f.write("workbuddy 带问题重写（外部 CLI 不可用或已兜底）\n")
        except Exception as e:
            watcher.log(f"{s['id']} workbuddy 重做失败：{e}")
        back = restore_frozen(s, out_dir)
        if back:
            watcher.log(f"{s['id']} 重做动了已通过的产物，已按快照还原：{', '.join(back)[:100]}")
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
    back = restore_frozen(s, out_dir)
    if back:
        watcher.log(f"{s['id']} 重做动了已通过的产物，已按快照还原：{', '.join(back)[:100]}")
    return self_review(s)


# ---------- 批阅中「核实一个细节」（2026-11-09 需求方） ----------
# 需求方：写文章的产出，有些细节想再跟 AI 核实一下，既不是归档也不是重做，
# 核实清楚再继续。所以这不是第三种终态，而是批阅过程里的中间动作：
# 卡保持 pending 不动、状态机零变化，只把「问了什么 / AI 答了什么」留痕。
# 工作台、飞书、Claw 三条通道共用下面这个函数。
VERIFY_SYSTEM = (
    R("你是「交付核实助手」。[[owner]]是产品经理，正在批阅一份 AI 写好的文章/报告，"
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
    "「所以重做时让它补上出处」。")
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
            if f.startswith("_"):
                continue
            low_f = f.lower()
            if not low_f.endswith((".md", ".txt", ".xlsx")):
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
            if p.lower().endswith(".xlsx"):
                t = xlsx_to_text(p, limit=room) or ""
            else:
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
    user = (R(f"【这份产出由谁完成】{ex_label}（你不是它，只依据下面的原文回答）\n"
            f"【交付文档原文】\n{docs}{ctx}\n\n【[[owner]]这次要核实】\n{q}\n\n"
            "请直接回答，不要开场白。"))
    # 显式用主模型：_llm 默认会被 config.json 的 analysis_model（分析小模型）覆盖，
    # 那本来是给结构化 JSON 抽取用的，不该拿来答复需求方的核实提问。
    # 2026-11-10 修正口径：内置出稿（workbuddy）实际也走 analysis_model（glm-4-plus），
    # 答问用的是主模型（glm-5.3-flash），两者不是同一个模型，别说成「同源」。
    answer = (_llm(VERIFY_SYSTEM, user, timeout=180,
                   model=cfg_model or None) or "").strip()
    if not answer:
        raise RuntimeError("模型这次没返回答复，稍后再问一次即可（产出和队列都没动）")
    # 出稿模型未记入档案，无法证明同源；保守按「不同」写，别再冒充同一个 AI
    same_ai = False
    answer_who = (f"内置核实助手（{model_name}），只依据文档原文回答；"
                  "主模型余额不足时自动改用备用模型；"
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


def apply_feedback(req_id, opinion, final_ok=False, only_failed=False):
    """批阅意见到达：final_ok=True → 完成；否则带意见后台重做。
    意见里含终止意图（自己做完了/不用做了/归档）→ 直接归档，不重做。

    only_failed=True（需求方 2026-11-10）：只重做自检没通过的那几份，已通过的冻结保留。
    """
    s = _load(req_id)
    text = (opinion or "").strip()
    scope = []
    if only_failed and not final_ok:
        scope = failed_artifacts(s)
        if scope:
            out_dir = output_dir_for(s)
            os.makedirs(out_dir, exist_ok=True)
            # 冻结已通过的：重做后若被改动，按快照还原
            freeze_passed(s, out_dir)
            s["redo_scope"] = scope
            text = text or ("只重做这几份未通过的产物，已通过的原样保留："
                            + "、".join(scope))
            watcher.log(f"{req_id} 产物级重做，范围：{', '.join(scope)[:120]}")
    elif text and not final_ok:
        # 飞书里直接点名某几份（「第二份规划太空」）→ 只返工点到的那些
        named = scope_from_opinion(s, text)
        if named:
            out_dir = output_dir_for(s)
            os.makedirs(out_dir, exist_ok=True)
            # 点名的记为「要重做」，其余保持原状（已通过的照旧冻结保护）
            for x in (s.get("artifact_review") or []):
                if x.get("name") in named:
                    x["pass"] = False
            freeze_passed(s, out_dir)
            s["redo_scope"] = named
            scope = named
            watcher.log(f"{req_id} 意见点名了 {', '.join(named)}，只重做这几份")
    if not final_ok and re.search(
            r"((我|自己|本人).{0,3}已?经?(做完|完成|交付)了?|不用(给?AI)?做了|不需要.{0,6}做了|归档吧|归档$|到此为止|取消(这个|该)?需求)",
            text):
        final_ok = True
        watcher.log(f"{req_id} 批阅意见含终止意图，直接归档：{text[:50]}")
    if final_ok:
        s["status"] = "done"
        _save(s)
        # 2026-11-11 C2：接回 register_from_draft 那座断桥。批阅通过 = 需求跑完，
        # 自动落一条事项作为「落地跟进」的起点；同 id 幂等，可一键撤销。
        # 事项写失败绝不能把批阅通过卡住，只记日志。
        task_note = ""
        try:
            t, msg = task_bridge.create_from_req(s)
            if t:
                task_note = (f"；已自动登记事项「{t['title'][:24]}」"
                             f"（截止 {t.get('due') or '未设'}，可在事项卡撤销）")
                _patch_pending(req_id, {"auto_task_id": t["id"],
                                        "auto_task_due": t.get("due", "")})
                watcher.log(f"{req_id} 批阅通过自动落事项 {t['id']}：{msg}")
            else:
                watcher.log(f"{req_id} 自动落事项未执行：{msg}")
        except Exception as e:
            watcher.log(f"{req_id} 自动落事项失败（不影响批阅）：{e}")
        _close_workbench(s, "approved", "批阅通过" + task_note)
        watcher.feishu_push(
            f"{req_id} {s['title']} 批阅通过，状态已变更：已完成{task_note}")
        return s
    s["history"].append(["u", f"批阅意见：{opinion}"])
    s["self_review_round"] = 0
    s["status"] = "executing"
    s["redo_opinion"] = text
    s["redo_at"] = _now()
    # 2026-11-10 需求方：批阅意见改的是需求本身（「一个 Excel 表格就行了」），
    # 就当需求变更：重写交付物/验收标准，旧标准作废。不能只当补丁贴在旧需求后面，
    # 否则执行器和评审员都会回到旧验收标准（REQ-20261107-154627 连栽三次）。
    change_note = rewrite_spec_by_opinion(s, text)
    if change_note:
        watcher.log(f"{req_id} 批阅意见升级为需求变更：{change_note}")
    # 2026-11-09 需求方：意见里点名「用 Codex 重做」必须真的换执行器。
    # 以前这句话只进 prompt，executor 沿用旧值，DSH 做的还是 DSH 做。
    old_exec = executor_of(s) or "codex"
    target, snippet = parse_redo_executor(text)
    switch_note = ""
    # 要求的是 xlsx/pptx 这类二进制交付，内置出稿只能出 md/xlsx（xlsx 有转换器，
    # pptx/docx 没有）；没点名的前提下优先换到能出文件的 CLI，别又交一份 md。
    if (not target and (s.get("deliver_format") in ("pptx", "docx", "html"))
            and (s.get("executor") == "workbuddy" or s.get("workbuddy_fallback"))
            and executor_available("codex")):
        target = "codex"
        snippet = f"交付形态要求 {s.get('deliver_format')}"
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
    # 2026-11-09 需求方：点「重做」后旧卡必须立刻退出待阅队列。工作台和飞书
    # 两条通道统一在这里销卡，别只改调用点；否则重做完成后 _sync_workbench
    # upsert 回同一张旧卡，旧评审意见还挂着，看起来就像「重做没生效」。
    _close_workbench(s, "redoing", text)
    push = f"{req_id} 已收到批阅意见，按意见重做中"
    if switch_note:
        push += f"（{switch_note}）"
    if scope:
        keep = passed_artifacts(s)
        push += (f"｜只重做未通过的 {len(scope)} 份（{'、'.join(scope)[:60]}）"
                 + (f"，已通过的 {len(keep)} 份原样保留" if keep else ""))
    if change_note:
        push += (f"\n这条意见改的是需求本身，已按变更后的口径重做：{change_note}。"
                 f"\n新交付物：{(s.get('draft') or {}).get('交付物', '')[:120]}")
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
    # 2026-11-10：意见已升级为需求变更时，别再把它写成「修正补丁」——
    # 补丁式措辞会让执行器一边看新口径、一边照旧交付物交货，两头讨好等于没改。
    if s.get("spec_override"):
        tail = (R("\n\n[[owner]]的原话（已并入开头的最新需求口径，照它做；"
                "不要按上一版的交付物/验收标准补交任何东西）：\n") + opinion)
    else:
        tail = R(f"\n\n[[owner]]批阅意见，请按此修正：\n{opinion}")
    prompt = build_exec_prompt(s) + tail
    try:
        if s.get("executor") == "workbuddy" or s.get("workbuddy_fallback"):
            run_workbuddy_exec(s, redo_note=tail.strip())
        else:
            subprocess.run(_exec_cmd(prompt, s.get("executor", "codex")),
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=3600, cwd=out_dir,
                           stdin=subprocess.DEVNULL,
                               creationflags=0x08000000)
    except Exception as e:
        watcher.log(f"{req_id} 按意见重做失败：{e}")
    back = restore_frozen(s, out_dir)
    if back:
        watcher.log(f"{req_id} 重做动了已通过的产物，已按快照还原：{', '.join(back)[:100]}")
    self_review(s)

