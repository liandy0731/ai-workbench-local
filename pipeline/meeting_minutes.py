# -*- coding: utf-8 -*-
"""会议纪要产出规格（v2，2026-11-08 重写）。

v1（11-07 老黄定）的三块结构方向没错，但把「条条可回溯」当成了最高价值，
执行模型交出来的是**带引用的证据台账**，不是给人看的纪要。实测三份：

  REQ-...155432  纪要 36490 字节 ≈ 转写原文 38145 字节，309 处 [mm:ss]，
                 90 处「说话人N」，17 个议题 17 个「本次未形成结论」；
  REQ-...154051  419 处时间戳，58 处「转写存疑」，19 个议题 10 个未定；
  REQ-...153021  原文 3578 字节（4 分半短会）→ 纪要 15738 字节，放大 4.4 倍。

v2 的核心反转：
  纪要是给**没参会的人 3 分钟看完**、知道「定了什么、谁做什么、什么时候」的文档；
  原文索引是附录，不是正文。**结论必须敢写**，不许把已经拍板的事降级成
  「本次未形成结论」——那不是谨慎，那是交白卷。

老黄原话（11-07）要求的三块仍然保留：纪要（议题—讨论—决定）、待办表、
未决事项和风险清单；v2 在其前面加「核心结论」，并把「决定」升级为带力度的
「已定 / 倾向 / 未定」，同时用篇幅、时间戳、说话人编号等硬指标堵死台账化。
"""
import re

SPEC_VERSION = "minutes-v2-20261108"

# —— 骨架（顺序、标题写死，执行 AI 不许改）——
S1 = "① 核心结论"
S2 = "② 议题"
S3 = "③ 待办"
S4 = "④ 未决事项与风险"
S5 = "⑤ 附：原文索引"

REQUIRED = (S1, S2, S3, S4)   # 四块缺一即不合格
OPTIONAL = (S5,)              # 长会才写

TODO_COLUMNS = ("事项", "负责人", "截止时间", "来源议题")
CONFIRM = "【待确认】"

VERDICTS = ("已定", "倾向", "未定")
_VERDICT_RE = re.compile(r"\*\*(已定|倾向|未定)\*\*")

# —— 硬指标：台账化的直接病灶 ——
BODY_HARD_MAX = 6000          # 正文（①—④，不含⑤附录）绝对上限，字
BODY_RATIO_MAX = 0.6          # 正文也不得超过转写原文的 60%
SHORT_MEETING_CHARS = 2500    # 原文短于此按短会算（放宽骨架、比例放到 80%）
TOPIC_MAX = 8                 # 议题归并上限
TOPIC_MAX_SHORT = 4           # 短会议题上限（4 分钟会 4 件事是合理的）
SHORT_SRC_CHARS = SHORT_MEETING_CHARS
TS_ALLOW_IN_BODY = 0          # 正文允许的 [mm:ss] 数
SPEAKER_ALLOW = 0             # 正文一律不许出现「说话人N」
DOUBT_ALLOW = 2               # 正文允许的「转写存疑」数
UNDECIDED_RATIO_MAX = 0.6     # 「未定」议题占比上限

DELIVERABLE = (
    "一份能给没参会的人直接看的会议纪要："
    "① 核心结论（3-6 条，本次到底定了什么，能直接转发）；"
    "② 议题（背景—讨论—结论，结论分「已定/倾向/未定」三种力度）；"
    "③ 待办（事项／负责人／截止时间／来源议题四列，没说清的标【待确认】）；"
    "④ 未决事项与风险（两者分开列）。"
    "正文 2500-4500 字；不挂时间戳、不写「说话人1/2/3」；"
    "原文索引只放⑤附录，没有就不写。"
)

TASK = (
    "先读完 `_原始素材.md` 全文，把散碎的发言**归并成 5-8 个主题**（不要按发言轮次切碎），"
    "再按「核心结论—议题—待办—未决」四块写。判断标准很简单："
    "一个没参会的人读 3 分钟，要能说清这次会定了什么、谁去做什么、什么时间。"
    "正文写实质内容和结论，不要逐句挂时间戳、不要带说话人编号、"
    "不要用「语义不清、不补全」的说明铺满全文。"
)

ACCEPTANCE_EXTRA = (
    "；结构硬检查：①核心结论有 3-6 条实质结论、②每个议题都给出「已定/倾向/未定」力度"
    "且未定占比不超过六成、③待办表四列齐全缺信息标【待确认】、④未决与风险分开列；"
    "正文不超过 4500 字（硬上限 6000）且不超过原文 60%；"
    "正文不出现 [mm:ss] 时间戳和「说话人N」；四块缺一或标题被改写即判不合格"
)

OUTLINE = """# 会议纪要｜<会议主题，取原文里的说法，不要自己拟一个更像样的>
> <时长/时间跨度，如 00:10–39:43>｜<参会角色，能识别才写>｜<一句话说清这次会最重要的结果>

## ① 核心结论
（3-6 条，放在最前面；短会 2-3 条。每条一句话，回答「定了什么 / 变了什么 / 接下来怎么走」，
 不写「讨论了什么」。要写成能直接转发到群里的句子。
 只写会议要做的事，**不写发言人的自我评价和吹牛**（「我们已经全国领先」不是结论）。
 这次会真的只对情况、没拍板，就写 2-3 条「本次只对齐了 X，未拍板的事项见④」。）

- …
- …
- …

## ② 议题
（按主题归并，最多 8 个；短会最多 4 个。
 议题名用业务语言（「人事应用落地的数据缺口」），不要「议题1」当名字。
 同一件事前后几轮聊的合成一个议题，不要按发言顺序切成碎片。
 不要给「公司能力」「市场定位」这类闲聊单独立议题。）

### 1. <议题名>
- **背景**：为什么要谈这件事（1-2 句，来自原文）
- **讨论**：3-5 条要点。写分歧和共识**本身**，不是复述谁说了哪句话；
  多个零碎发言合成一条。要引原话时只引那几个关键字，不堆引号链。
- **结论**：**已定**｜具体定了什么 / **倾向**｜方向清楚但没落定 / **未定**｜见④

### 2. <议题名>
…

## ③ 待办
（≤12 条，只登记原文里确实要有人去做的事。正文不写时间戳。）

| 事项 | 负责人 | 截止时间 | 来源议题 |
|---|---|---|---|
| <动词开头：写出新的网关> | <角色：技术侧/需求方/产品/老黄；原文点名才写名字；实在判断不了写【待确认】> | <照原话：明天/下周/培训前；没说写【待确认】> | <②的议题序号> |

## ④ 未决事项与风险

### 未决事项
| 事项 | 卡在哪 / 还缺什么 | 建议下一步 |
|---|---|---|
| … | … | … |

### 风险
| 风险 | 可能的影响 | 建议动作 |
|---|---|---|
| … | … | … |

## ⑤ 附：原文索引（可选，长会才写）
（给要回听的人用。正文已经写清楚的事不必在这里重复。）

| 议题 | 回听定位 | 需核实处 |
|---|---|---|
| 1. <议题名> | 00:13–02:47 | <听不清的关键句 + 疑为 X> |
"""

EXEC_RULES = """【会议纪要·硬规格 v2，逐条照做】
1. 四块 `## {S1}`、`## {S2}`、`## {S3}`、`## {S4}` 原样保留、顺序不变、不许改名或合并；
   `## {S5}` 可整节省略。只输出一个 Markdown 文件（`会议纪要.md`），不拆碎片文件。
2. **篇幅是硬指标**：正文（①②③④，不含⑤）合计 2500-4500 字；**短会（原文不足 2500 字，
   或时长 10 分钟以内）800-1200 字，按下面的短会降配写**。
   **不得超过 `_原始素材.md` 长度的 60%**（短会按 80% 算）。超了说明没做归并——
   回去合并碎发言、删掉解释性废话，**不要靠删结论来压字数**。
3. **正文不挂时间戳**：`[mm:ss]` 只允许出现在 ⑤ 附：原文索引里。①②③④ 出现时间戳即为不合格。
   纪要不是索引，读者不需要边读边对着录音核对。
4. **不写「说话人N」**：用角色或职能（负责平台的、需求方、产品、财务），
   原文明确点名才写名字。「说话人0」这类转写中间产物不进成品。
5. **议题必须归并**：按主题合并，最多 {topic_max} 个（短会最多 4 个）。
   一次 40 分钟的会不是 17 个议题；同一件事前后几轮聊的，合成一个。
   **短会同步降配**：① 结论 2-3 条、③ 待办不超过 5 条、④ 未决不超过 3 条、风险不超过 2 条。
   素材就那么多，硬撑骨架只会注水。
6. **结论必须给力度，而且敢写**。每个议题三选一：
   `**已定**` 明确拍板 / 达成一致 / 有人认领并给了时间；
   `**倾向**` 方向清楚但没落定；
   `**未定**` 真的议而未决，指到 ④。
   会议上有明确安排的就是「已定」，**严禁把已经拍板的事降级成「本次未形成结论」**——
   那不是谨慎，那是交白卷。全篇「未定」超过六成，整份纪要判不合格。
6b. **但「已定」有门槛**：原文要出现明确的拍板或认领才算——「就这么办」「我去做」「行，我去搞了」
   「定在周一」。只有「可以」「要不」「我觉得」「应该能」的，写 **倾向**。
   有人提过一个方案 ≠ 会议定了这个方案。宁可写倾向，也不要替会议拍板。
   **反过来也不能全都写未定**：两个极端都是废稿。
6c. **发言人的自评、吹牛、感慨不是会议信息，整段删掉**：「我们已经走到全国前面」「全国都顶尖」
   「走在腾讯前面」「这事是好事」这类自我评价/情绪，**不进 ①、不进「结论」、不单独立议题**。
   它们既不是待办也不是决定，写进纪要只会稀释真正的内容。**宁可少一个议题，也别写这种。**
6d. **不补全原文没有的清单和数字**：原文说「五个维度」但只念出三四个，就照原话写那几个，
   不要凑成整齐的五项；不要添加「激励机制」「考核标准」「数据治理方案」这类原文没说的内容。
   原文没说的具体做法、时间、人名，一律不写。
7. **「转写存疑」限额 {doubt} 处**，只标真正影响结论的听不清处，其余放 ⑤。
   不要逐句写「语义不清、不补全、照录」——那是机器校对报告，不是纪要。
   人名/数字按原文照录；明显同音错字可写「疑为 X」，不猜、不扩写。
8. **待办 ≤12 条，四列缺一不可**（事项/负责人/截止时间/来源议题）：动词开头；负责人优先写角色，
   能判断就别写 {confirm}；截止时间照原话，不换算成日期。
9. **不编造**：原文没有的事实、数字、人名、时间一律不写。拿不准宁可略过，
   也不要写「体现了团队对质量的重视」这类原文没有的空话。
10. **禁套话与免责声明**：不写「仅据摘述」「未核对原文」「本次会议意义重大」「与会人员一致认为」
    「为后续工作奠定了坚实基础」。没人这么说，写了就是凑字数。
"""

REVIEW_RULES = """【会议纪要专项否决项（route=minutes 时适用，命中任意一条 pass=false）】
- 缺 `① 核心结论`、`② 议题`、`③ 待办`、`④ 未决事项与风险` 任一块，或标题被改写、合并、换顺序；
- **①核心结论不是结论**：写成了「本次会议讨论了…」的流程复述，或不足 3 条实质结论；
- **台账化**：正文出现 [mm:ss] 时间戳、出现「说话人N」、或「转写存疑」超过 2 处，
  说明交的是校对报告不是纪要；
- **篇幅失控**：正文超过 4500 字，或超过转写原文的 60%，或把 40 分钟会议切成十几个碎片议题；
- **不敢下结论**：议题「未定」占比超过六成，或已明确拍板/有人认领的事项被写成「本次未形成结论」；
- ②议题的结论没有「已定/倾向/未定」力度标注；
- ③待办表缺「事项/负责人/截止时间/来源议题」任一列，或原文没说清的格子留空/擅自填人名时间；
- ④未决事项与风险没分开列，或整块是空话套话，或风险在原文里找不到依据；
- 结论、待办、风险在原文里找不到依据（编造）。
"""


def deliverable_spec(extra=""):
    """写进需求稿「交付物」的短规格（工作台需求确认卡会原样显示）。"""
    return DELIVERABLE + (f"；老黄补充：{extra}" if extra else "")


def task_spec():
    return TASK


def acceptance_spec():
    """保真验收 + 结构验收，写进需求稿「验收标准」，自批阅按此核对。"""
    return ("核心结论能一句话说清、每条内容都能回溯到原文；人名、数字、时间以原文为准；"
            "存疑处明确标注，不擅自推断；没读到的附件内容不得写成已读"
            + ACCEPTANCE_EXTRA)


def exec_instructions():
    """注入 build_exec_prompt 的完整模板 + 硬规则。"""
    rules = EXEC_RULES.format(
        S1=S1, S2=S2, S3=S3, S4=S4, S5=S5, confirm=CONFIRM,
        topic_max=TOPIC_MAX, topic_max_short=TOPIC_MAX_SHORT, doubt=DOUBT_ALLOW)
    head = ("\n\n【第一件事：先判断素材体量，不要用同一套骨架套所有会】\n"
            "通读 `_原始素材.md` 后先在心里数一遍：这份录音到底有几件**实质的事**？\n"
            "- 只有 2-3 件事（4-6 分钟的短会）→ 2-3 个议题，正文 800-1200 字，"
            "核心结论 2-3 条，待办 ≤3 条，风险 ≤2 条；\n"
            "- 有 4-6 件事 → 4-5 个议题，正文 2000-3000 字；\n"
            "- 一整场工作会议（30 分钟以上）→ 6-8 个议题，正文 3500-4500 字。\n"
            "**素材少就写短。为了把骨架填满而扩充、凑数，一律判不合格。**\n")
    return head + "\n【本次交付物：会议纪要】请严格按下面骨架产出：\n" + OUTLINE + "\n" + rules


def review_checks():
    """注入自批阅 system 的专项否决项。"""
    return "\n" + REVIEW_RULES


def _classify(title):
    """把章节归到 1(结论)/2(议题)/3(待办)/4(未决)/5(附录)/0(前言)，供群推保真截取。"""
    t = (title or "").strip()
    if not t:
        return 0
    if "⑤" in t or "索引" in t or t.startswith("附"):
        return 5
    if "①" in t or "核心结论" in t or "结论摘要" in t:
        return 1
    if "②" in t or "议题" in t:
        return 2
    if "③" in t or "待办" in t:
        return 3
    if "④" in t or "未决" in t or "风险" in t:
        return 4
    return 0


def split_sections(content):
    """按 `## ` 切成 [(标题, 正文, 归类)]；标题之前的前言单独作为第 0 块。"""
    lines = str(content or "").splitlines()
    marks = [(i, l) for i, l in enumerate(lines) if re.match(r"^##\s+", l)]
    out = []
    if not marks:
        return [("", "\n".join(lines), 0)]
    head = "\n".join(lines[:marks[0][0]]).strip()
    if head:
        out.append(("", head, 0))
    for j, (i, l) in enumerate(marks):
        end = marks[j + 1][0] if j + 1 < len(marks) else len(lines)
        title = re.sub(r"^##\s+", "", l).strip()
        out.append((title, "\n".join(lines[i:end]).rstrip(), _classify(title)))
    return out


_VAGUE_DECISION = re.compile(
    r"原则上(同意|通过|可以|定了)|基本定了|大致定了|差不多了|待推进|"
    r"再看看|回头再(说|定)|后续再(说|定)|下次再(说|定)")

_TS_RE = re.compile(r"\[\d{1,2}:\d{2}(?::\d{2})?\]")


def _body_cap(src_len):
    """正文（①—④）允许的字数上限：短会按 80%，长会按 60%，都不超过硬上限。"""
    if src_len < 800:      # 极短素材（2-3 分钟录音）：骨架本身就要 900 字左右，别硬压
        return 1000
    if src_len < SHORT_MEETING_CHARS:
        return max(1200, int(src_len * 0.8))
    return min(BODY_HARD_MAX, int(src_len * BODY_RATIO_MAX))
_SPEAKER_RE = re.compile(r"说话人\s*\d")
_BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+[.、)])\s+\S")


def lint(content, src_len=0):
    """机器可判的结构预检（比 LLM 自批阅更硬）：返回问题列表，空列表=结构过关。

    v2 除了老的三块/四列，重点是抓**台账化**指标：篇幅、时间戳、说话人编号、
    「转写存疑」刷屏、未定占比过高。这些都能一眼确认，不靠模型猜。
    src_len>0 时按原文长度校验 60% 上限。
    """
    text = str(content or "")
    issues = []
    parts = split_sections(text)
    kinds = {k for _, _, k in parts}
    for key, name in ((1, S1), (2, S2), (3, S3), (4, S4)):
        if key not in kinds:
            issues.append(f"缺「{name}」这一块，或标题被改写/合并（四块是硬要求）")

    body1 = "\n".join(b for _, b, k in parts if k == 1)
    body2 = "\n".join(b for _, b, k in parts if k == 2)
    body_main = "\n".join(b for _, b, k in parts if k in (1, 2, 3, 4))

    # ① 核心结论：要有实质条数，不能是一句"本次会议讨论了…"
    if body1:
        bullets = [l for l in body1.splitlines() if _BULLET_RE.match(l)]
        need = 3 if len(text) >= 3000 else 2   # 短会 2 条就够，硬凑反而注水
        if len(bullets) < need:
            issues.append(f"① 核心结论不足 {need} 条实质结论（写成流程复述/讨论了什么不算）")

    # ② 待办表四列
    m = re.search(r"^#{1,4}\s*[^\n]*③[^\n]*$", text, re.M)
    if m:
        nxt = re.search(r"^##\s+", text[m.end():], re.M)
        block = text[m.end(): m.end() + (nxt.start() if nxt else len(text))]
        header = next((l for l in block.splitlines()
                       if l.strip().startswith("|") and "---" not in l), "")
        missing = [c for c in TODO_COLUMNS if c not in header]
        if not header:
            issues.append("③ 待办没有用表格呈现（四列：事项/负责人/截止时间/来源议题）")
        elif missing:
            issues.append("③ 待办表缺列：" + "、".join(missing))

    # 「决定/结论」里不许出现含糊措辞
    for line in text.splitlines():
        if re.match(r"^\s*[-*]?\s*\*{0,2}(决定|结论)\*{0,2}\s*[:：]", line) \
                and _VAGUE_DECISION.search(line):
            issues.append("「结论」写了含糊措辞：" + line.strip()[:60]
                          + " —— 没拍板就写「未定」并指到④")
            break

    # 台账化三连：篇幅 / 时间戳 / 说话人编号 / 存疑刷屏
    body_len = len(re.sub(r"\s", "", body_main))
    if body_len > BODY_HARD_MAX:
        issues.append(f"正文 {body_len} 字，超过硬上限 {BODY_HARD_MAX} 字"
                      f"（归并议题、删解释性废话，不是删结论）")
    if src_len >= 4000 and body_len < 2000:
        issues.append(f"正文只有 {body_len} 字，原文 {src_len} 字——压缩过头，"
                      f"该保留的议题和结论被删掉了（长会正文至少 2000 字）")
    if src_len:
        cap = _body_cap(src_len)
        if body_len > cap:
            kind = "短会" if src_len < SHORT_SRC_CHARS else "原文"
            issues.append(f"正文 {body_len} 字，超过{kind} {src_len} 字的允许上限 "
                          f"{cap} 字——交的是台账不是纪要")
    ts = _TS_RE.findall(body_main)
    if len(ts) > TS_ALLOW_IN_BODY:
        issues.append(f"正文出现 {len(ts)} 处 [mm:ss] 时间戳，只允许放⑤附录"
                      f"（正文挂时间戳=索引化）")
    sp = _SPEAKER_RE.findall(body_main)
    if len(sp) > SPEAKER_ALLOW:
        issues.append(f"正文出现 {len(sp)} 处「说话人N」，要改成角色/职能")
    doubt = body_main.count("转写存疑")
    if doubt > DOUBT_ALLOW:
        issues.append(f"正文「转写存疑」{doubt} 处，上限 {DOUBT_ALLOW} 处"
                      f"（其余放⑤，满篇免责说明没法看）")

    # 短会却写了一堆议题 = 硬凑骨架
    topics = len(re.findall(r"^###\s+\S", body2, re.M))
    if src_len and src_len < SHORT_MEETING_CHARS and topics > TOPIC_MAX_SHORT:
        issues.append(f"原文才 {src_len} 字的短会，写了 {topics} 个议题（上限 {TOPIC_MAX_SHORT}）"
                      f"——素材没那么多事，别硬凑")

    # 结论格式：一个议题只给一个力度，分隔符用全角｜
    for m in re.finditer(r"^-\s*\*\*结论\*\*\s*[:：](.+)$", body2, re.M):
        seg = m.group(1)
        vs = _VERDICT_RE.findall(seg)
        if len(vs) > 1:
            issues.append("一个议题写了 " + str(len(vs)) + " 个结论力度（"
                          + "/".join(vs) + "），一个议题只能有一个结论")
        elif re.search(r"\*\*(已定|倾向|未定)\*\*\s*\|", seg):
            issues.append("结论力度的分隔符用了半角 |，要写全角 ｜（排版会乱）")

    # 结论力度：要有标注，且不能几乎全是「未定」
    marks = _VERDICT_RE.findall(body2)
    if body2 and not marks:
        issues.append("② 议题的结论没有「已定/倾向/未定」力度标注")
    elif marks:
        und = sum(1 for v in marks if v == "未定")
        if len(marks) >= 2 and und / len(marks) > UNDECIDED_RATIO_MAX:
            issues.append(f"「未定」占 {und}/{len(marks)}，超过六成"
                          f"——已拍板的事不许降级成没结论")
    return issues


def _clip(text, budget):
    """按行截取，不把一行切半截；返回 (文本, 省略字数)。"""
    if budget <= 0:
        return "", len(text)
    if len(text) <= budget:
        return text, 0
    kept, used = [], 0
    for line in text.splitlines():
        add = len(line) + 1
        if used + add > budget and kept:
            break
        kept.append(line)
        used += add
    out = "\n".join(kept)
    return out, max(0, len(text) - len(out))


def preview_text(content, full_path="", limit=3000):
    """飞书群贴纪要全文时**按结构保真截取**。

    老黄之前明确吐槽「群里看不到具体产物」；直接 content[:3000] 会把待办表和风险
    整块切掉，看起来像没做。这里给各块留预算，保证 结论/议题/待办/未决 都能看到。
    """
    text = str(content or "")
    if len(text) <= limit:
        return text
    parts = split_sections(text)
    if not any(p[2] in (1, 2, 3, 4) for p in parts):
        return text[:limit] + "\n…（内容过长已截断，完整文件见本机）"
    head = sum(len(p[1]) for p in parts if p[2] == 0)
    budget = max(600, limit - min(head, 320) - 120)
    quotas = {0: min(head, 320), 1: int(budget * 0.28),
              2: int(budget * 0.30), 3: int(budget * 0.24),
              4: int(budget * 0.18), 5: 0}
    chunks = []
    for title, body, kind in parts:
        q = quotas.get(kind, 0)
        seg, omitted = _clip(body, q)
        if not seg:
            continue
        chunks.append(seg)
        if omitted:
            chunks.append(f"…（本节省略约 {omitted} 字，完整内容见本机文件）")
    tail = f"\n\n—— 以上为结构保真节选，完整纪要：{full_path or '本机产出目录'}"
    return "\n".join(chunks) + tail
