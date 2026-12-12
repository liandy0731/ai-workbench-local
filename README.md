# ai-workbench-local

本机运行的「智能工作台」**全量代码快照**。公开仓库。当前版本：`v2026.12.12-1938`（快照时间：2026-12-12 19:38）。

> **第一次拿到这套仓库？** 先看 `docs/新人上手指南.md`：30 秒搞懂结构 → 建环境 → 填配置 → 改路径 → 起服务 → 日常怎么用。其余文档是深入阅读用。

> **版本号规则**：`v年.月.日-时分`，例如 `v2026.11.24-1828`。每次同步打一个同名 Git tag；同一天多次提交靠时分区分，不会重号。README 这行随每次同步更新。

## 这是什么

一个跑在 Windows 本机的需求 / 任务工作台。大致流程：

**群聊、录音、文档进 inbox → AI 分析成需求并追问 → 分配 Codex / DSH / 内置 AI 执行 → 产出回到工作台等人批阅 → 通过后可推飞书 / Obsidian / WeKnora**

页面入口 `http://127.0.0.1:8765/`，共七个页卡：① 今天 ② 追问队列 ③ 待审队列 ④ 事项管理 ⑤ 待阅队列（产出批阅）⑥ 执行中 ⑦ 已完成（只读归档）。飞书群是不在电脑前时的备用通道，两边驱动同一套状态。

> **这个仓库是代码快照，不是运行目录。** 生产环境仍在原来的两个文件夹（`D:\WorkBuddy\个人工作台\workbench` 和 `D:\WorkBuddy\需求方专享\负责人需求`）。clone 下来不能直接覆盖，要按下面「换机器怎么跑」先改路径。

## 目录结构

```
ai-workbench-local/
├── README.md                 本文件
├── requirements.txt          第三方依赖
├── .gitignore                挡住密钥和业务数据
├── docs/
│   ├── 新人上手指南.md         新人入口：从零跑到能用，按顺序跟做
│   ├── 架构说明.md            两部分怎么配合、状态机、七页卡
│   ├── 模型Key配置说明.md      四角色模型 key 填哪里、转写配置
│   └── 路径配置说明.md         clone 到新机器必须改的硬编码路径
├── workbench/                 ① 网页工作台（生产目录：个人工作台\workbench）
│   ├── serve.py                HTTP 服务，端口 8765，所有 API 在这里
│   ├── dashboard.html          主页面，七个页卡（含内联 JS/CSS）；纪要弹窗左右并排，右侧可登记错词纠错
│   ├── preview.html            产出在线预览（Markdown 渲染）
│   ├── review.html            评审页
│   ├── add_task.py 等 8 个脚本  任务登记、提醒、推送、看板生成等
│   ├── test_agent_chat.py        39 项回归：跟 agent 当面聊（与 serve.py 同目录，可直接跑）
│   ├── 启动工作台看板.bat         一键起看板（先轮询 /api/ping 就绪再开浏览器）
│   ├── legacy/                 历史原型页，仅存档，不参与运行
│   ├── config.example.json      → 复制成 config.json
│   ├── pipeline_config.example.json → 复制成 pipeline_config.json
│   └── *.example.json           data / projects / tasks / pending_review 的空骨架
└── pipeline/                  ② 需求流水线（生产目录：需求方专享\负责人需求）
    ├── demand_agent.py         核心：分析、追问、派单、批阅、核实、销卡
    ├── watcher.py              心跳守护：扫 inbox 与素材入口、录音转写、调度执行（47823）
    ├── model_router.py         四角色模型路由：型号 / 密钥 / 关思考写法 / 运行时兜底
    ├── test_volc_asr.py 等    火山转写打桩测试（仓库快照在 tests/ 下）
    ├── exec_worker.py          独立执行进程（exec / review / redo 三模式）
    ├── feishu_link.py          飞书长连接通道
    ├── material_*.py / meeting_minutes.py / audio_dedup.py 等  素材处理
    ├── sync_ob_transcript.py   历史纠错补同步回 Obsidian 转写存档（默认干跑，--apply 才写）
    ├── 启动心跳.bat             一键起 watcher
    ├── config.example.json     → 复制成 config.json，填自己的密钥
    └── tests/                  27 套回归测试（脚本式断言，含 test_audio_dedup_regression.py 录音去重、test_minutes_intake_spec.py 纪要规格注入、test_rollback.py 回退一步、test_minutes_correct.py 纪要纠错与 OB 同步）
```

## 仓库里没有什么，为什么

- **6 处真密钥**：`pipeline/config.json` 的智谱 API key、百炼转写 key、飞书 `app_id` / `app_secret` / `webhook`，以及 `pipeline_config.json` 的 WeKnora `apikey`。全部换成 `*.example.json` 里的空值。
- **业务数据**：`data.json`（项目/任务）、`pending_review.json`（待阅台账、核实问答）、需求会话档案、录音与转写稿（原目录 584MB）、聊天记录、台账 jsonl。全部由 `.gitignore` 挡掉。
- **交接文档 `CURRENT_PROGRESS.md`**：含内部业务流水、人员、飞书应用 URL，未上传。
- **备份 `.bak`、日志、截图、录音**：体积大且没有版本价值。

页面刚 clone 下来是空的，这是预期行为——把 `*.example.json` 复制成正式文件名后即可启动。

## 换机器怎么跑

1. **建独立 venv 装依赖**（不要装进共用的内置 Python）：
   ```bash
   python -m venv C:\Users\<你>\.workbuddy\binaries\python\envs\pipeline-watcher
   ...\envs\pipeline-watcher\Scripts\python.exe -m pip install -r requirements.txt
   ...\envs\pipeline-watcher\Scripts\python.exe -c "import watcher, demand_agent, feishu_link, model_router"
   ```
   为什么必须隔离：2026-11-16 有人往共用的 `versions\3.13.12` 里装 faster-whisper，把这套依赖清掉了。`watcher.py` 第 37 行 `import requests` 直接失败，而 `pythonw` 没有控制台、traceback 无处输出——日志没有一行异常、不弹窗、端口不监听，整条流水线**静默停摆三天**才被发现。依赖装在专用 venv 里，别的 skill 怎么折腾都碰不到它。
2. **生成配置**：把 6 个 `*.example.json` 复制成同名正式文件；`pipeline/config.json` 填入自己的模型 key 与飞书凭据。四角色模型路由见 `pipeline/model_router.py`：`deepseek_api_key`（分析员）/ `kimi_api_key`（评审员 K3.1 Pro）分别填两家官方 key（**不走百炼**）；`volcengine_asr_key` 是火山录音转写主路径的新版控制台 API Key（老版用 `volcengine_asr_app_id` + `volcengine_asr_access_key`）；`bailian_api_key` 给 Qwen 写手和转写回退通道；`api_key` 是智谱核实员。`kimi_api_url` 只在用国际站时填。`model_roles` 可逐角色改型号，`asr_provider` 默认 `volcengine`（可切回 `bailian`），`asr_model` 控制百炼回退型号。任一 key 缺失会自动降级并写日志，不会把流水线挂死。
3. **改路径**（**最容易被忽略的一步**）：代码里写死了本机 Windows 绝对路径，逐项见 `docs/路径配置说明.md`。至少改 `demand_agent.py` 的 `OUTPUT_DIR` / `WORKBENCH_PENDING`、`watcher.py` 的 inbox 与工作台目录、`serve.py` 的流水线目录。`启动心跳.bat` 里的 `PYW` 指向上面那个专用 venv 的 `pythonw.exe`（本机路径），venv 不存在时会自动回退到系统 `python`。
4. **起服务**：

```bash
python workbench/serve.py --no-browser     # 网页工作台，端口 8765
workbench\启动工作台看板.bat               # 一键重启看板（等端口就绪再开浏览器）
pipeline\启动心跳.bat                      # 需求流水线 watcher，端口 47823
python pipeline/feishu_link.py             # 飞书通道，可选
```

浏览器打开 `http://127.0.0.1:8765/`。心跳和网页服务是**两个独立进程**，只起一个页面会没有数据。

## 跑测试

这些测试是**脚本式**的（顶层直接执行断言并打印「全部通过：N 项」），不是 unittest 用例，
所以 `unittest discover` 不适用。最省事是在**生产目录**里跑，那里测试与源码同级：

```bash
cd D:\WorkBuddy\需求方专享\负责人需求
python test_model_router.py                 # 单套，123 项逻辑断言（全打桩、不联网）
python test_volc_asr.py                    # 火山转写链路，53 项打桩断言
python test_model_router.py --live          # 额外用真 key 给四角色各发一次最小请求
```

全套 **27 套**逐个跑 `for %f in (test_*.py) do python %f`（cmd）即可；各套输出自带断言计数，不再写死总数。
测试里有一部分是静态断言（检查前后端接口契约、页面元素 id），不依赖真实密钥与业务数据。

> **仓库快照里直接跑会红**：`pipeline/tests/` 比 `pipeline/` 低一层，而多数测试写死了
> 「源码与测试同目录」的相对路径，克隆后直接跑会有 8 套因找不到源码而报
> `FileNotFoundError`，**不是代码坏了**。要在快照里跑，先把 `pipeline/tests/*.py`
> 复制到 `pipeline/` 同级再执行，或改各测试里的 `BASE`。新增的
> `test_model_router.py` 已做双路径兼容，单独跑没问题。

## 身份文案与脱敏（重要）

代码、提示词、注释、测试用例、文档里**一律不含真实人名/公司名**，统一用占位符 `[[key]]`（如 `[[owner]]` / `[[leader]]` / `[[company]]`）。运行时由 `identity.py` 的 `R()` 从本地 `config.json` 的 `identity` 段读取并填回真实值；未配置时回落到通用称谓（需求方 / 负责人 / 本公司 / AI工作台），clone 出来不填任何真实信息也能正常跑。

**为什么用占位符而不是直接删**：真实姓名是**功能依赖**——录音转写里判断谁在说话、AI 判断「谁派活给谁」、需求归到哪个项目，都靠这些词。占位符 + 本地配置填回，功能与原来逐字一致，同时快照里看不到真实身份。

配置方法：复制 `pipeline/config.example.json` 为 `config.json`，在 `identity` 段填自己的值；该文件已被 `.gitignore` 排除，不会进仓库。`workbench/` 同理（自带 `identity.py`）。`pipeline/` 与 `workbench/` 各有一份 `identity.py`，内容一致，分别给同目录代码用。

手机号等其它敏感信息已脱敏为 `13XXXXXXXXX`。`docs/` 与 `README.md` 里的示例均为通用称谓。

**仓库已公开（2026-12-05）**：可见性由私有改为公开，提交历史未重写，早期提交仍可能残留真实身份等信息。

**后续提交务必自查**：真实姓名、手机号、个人邮箱、API key、本机绝对路径、业务数据等私有信息一律不入库；用户身份与配置走被 `.gitignore` 排除的 `config.json` / `.env`，示例一律用占位符。提交前用 `git status` 与 `git diff` 复核。

## 快照对应的版本

对应 2026-11-17 生产版本（基线为 11-10 生产版本），含 11-09 的 7 轮优化（批阅重做销卡、验收导读只留 1 份必读、新增「核实细节」中间动作、第⑤页卡「执行中」、标明回答的是哪个 AI、核实结果弹窗、批阅意见点名执行器），11-10 第 8 轮：把「什么叫保真」写成四方共用的【落笔边界】、历轮返工问题累积进下一轮、自检改称预筛、核实助手标明独立模型；以及 11-10 第 9 轮：**四角色国产模型平替**（分析员 DeepSeek V4.1 Flash / 评审员 Kimi K2.6 / 写手 Qwen3.8-Max / 核实员 GLM-5.3-Flash），DeepSeek 与 Kimi 各走官方 key 不经百炼，新增 `model_router.py` 统一管型号、密钥与关思考写法，缺 key 自动降级；录音转写型号改成可配置（默认仍是 `paraformer-v2`，可一行切 `fun-asr`）。以及 11-10 第 10 轮：**录音转写主路径换火山 Seed-ASR 2.0**（百炼 `fun-asr` 留作自动回退）、**评审员升 Kimi K3.1 Pro**（思考关不掉，改 `reasoning_effort=low`）、**DeepSeek 不再复用电竞酒店那份旧 key**、智谱余额不足时的运行时兜底。全套回归 **18 套 933 项全绿**。更细的变更记录在生产目录的交接文档里（未上传）。

**11-11 ~ 11-13 补记**：流水线「进门直出纪要」改造落地——进门判定取消（需求方 11-12 拍板，只留 ≤300 字纯派活短路直接进需求分析），一切素材进门自动出纪要再逐条定去向；新增 `builtin_asr.py`（WorkBuddy 内置转写优先，排队超 40 分钟或失败落豆包兜底）、`material_brief.py`、`task_bridge.py` 等模块；`model_router.py` 支持 `custom` 平台（ccSwitch 等 OpenAI 兼容代理接 Claude/GPT，`custom_api_url` + `custom_api_key` 配，缺地址直接报错不乱打门）。

**11-17 补记**：**依赖隔离**——流水线改用专用 venv `envs\pipeline-watcher`，`启动心跳.bat` 与注册表自启项一并切换。原因是 11-16 往共用的 `versions\3.13.12` 装 faster-whisper 把 requests / openai / python-docx / mutagen / lark-oapi / xlsxwriter 清掉了，watcher 启动即死且不留日志，静默停摆三天。详见 `requirements.txt` 顶部说明。

**11-18 ~ 11-21 补记**：飞书 Claw 语音自动接管（心跳扫 `Temp\feishu-media` 复制进录音投递，首次不翻旧账、超 24h 不碰）；「今天」页卡只读卡改可点跳事项管理并高亮。11-21 **纪要纠错**：纪要全文弹窗改左右并排（左读正文、右登记「错词 → 正确写法」，边读边改）；执行前预览三处命中数，确认后一次同步会议纪要 md / 逐字转写稿 `_原始素材.md` / Q1..Qn 分流卡的标题、原文引用、上下文、待办、要点（结构字段不动、其他卡不动）；写前备份到产出目录 `_纠错备份\<时间戳>\`，可一键精确退回。后端新增 `/api/correct_preview|history|apply|undo` 四个接口。`pipeline/tests/test_minutes_correct.py` 5 项回归覆盖预览零写入、三处同步、字段保护、退回、非法规则拦截，生产与仓库两种目录布局均可跑。

**11-25 补记**：**跟干活的 agent 当面聊**——待阅卡新增「🗣 直接跟 agent 聊」按钮，原批阅四按钮（核实 / 只重做未通过 / 通过归档 / 批阅意见重做）全保留。`serve.py` 新增 `/api/agent_chat` / `open` / `submit`：用 `wt.exe -d <产出目录> powershell -NoExit` 在产出目录里开交互式 Codex CLI / Claude Code CLI 终端（没装 Windows Terminal 退到独立 PowerShell）；开聊前存全量文件快照，点「收新产出」只认本轮新增 / 真改过的文件，写回同一张待阅卡并显示徽标，**不改需求状态机**。`dashboard.html` 同步加按钮、浅色弹窗（选 agent / 看目录 / 复制上下文）与卡顶徽标。`workbench/test_agent_chat.py` 39 项回归（临时目录 + 打桩，不碰生产数据、不开真终端）。本次按仓库约定**补丁式同步**，保留工作台显示名「需求流水线」与 74 处 `data-page-node-id`，未整文件覆盖。

**11-27 补记**：新增 `workbench/启动工作台看板.bat`（此前只在桌面、未入快照）。修复双击后浏览器先于服务打开导致 `ERR_CONNECTION_REFUSED`、必须手动刷新才出界面的问题：原脚本 `timeout /t 3` 固定等待常不够（`data.json` 加载偏慢），且给 `serve.py` 传 `--no-browser` 禁用了它自带的就绪等待；新脚本改为轮询 `/api/ping` 最多 40 秒，返回 200 才打开看板，超时给出排查提示。桌面生产脚本已同步修复；仓库版按惯例改用 `%~dp0` 相对定位、UTF-8 BOM + CRLF。

**12-05 补记**：**素材入口可在设置页配置**（同机解耦）。原实现把「额外扫描目录」写死成 Claw 一个常量，想接别的系统只能改代码。现在 `watcher.py` 的 `EXTRA_INBOXES` 改为 `DEFAULT_EXTRA_INBOXES`（仅兜底），新增 `extra_inboxes()` 每轮心跳重读 `pipeline/config.json` 的 `extra_inboxes`，只返回「启用且目录真实存在」的入口，配过就严格按配置执行（停用/失效不扫，也不会偷偷回落默认）。`serve.py` 新增 `pipeline_inboxes_view()`，`/api/pipeline_config` 支持读写入口列表（去重、丢空路径、尾斜杠归一；**只在请求带 `inboxes` 时才覆盖**，保存其它设置不会清空入口）。`dashboard.html` 设置面板新增「素材入口」一节：启用勾选 / 别名 / 路径 / 删除 / 目录是否存在，窄屏折行无横向滚动。**注意：入口只解决「文件送到」**，目录仍是 `<入口>\<项目>\_原始\`，只认 txt/md/docx/pdf/图片/音视频；送进来的内容要本身是可读文本才有分析价值。

**12-06 补记（本次快照，补齐 11-22 ~ 12-06 未同步的累积改动）**：

- **纪要纠错同步回写 Obsidian 转写存档（选 A）**：纠错原先只改 `执行产出/<REQ>/` 的纪要、`_原始素材.md`、Q 卡，OB 权威存档不跟着变，两边越走越远。`serve.py` 新增 `OB_TRANSCRIPT_DIR` 与 `_ob_find_transcript / _ob_split / _ob_stamp / _ob_sync_transcript`：改完转写即回写 OB，写前备份到该卡 `_纠错备份/<时间戳>/ob_transcript.md`，frontmatter 追加 `corrected_at / corrected_req / corrected_mode`（`date / source / type` 原样保留）；`correct_undo` 一并还原。护栏：相似度门槛 `0.90` 且用**纠正前**的转写备份比对（短稿不会被误判成异版）；同版整份覆盖，异版只按词替换（0 命中即跳过），已最新则跳过，重复跑幂等。前端提示追加「／OB 存档同步 N 处」或「／OB 未同步：原因」。
- **历史补同步工具** `pipeline/sync_ob_transcript.py`：扫 `_纠错备份/*/meta.json` 取替换规则回放，默认干跑、`--apply` 才写，并补写 meta.json 使「退回上次」也能还原 OB。
- **各 agent 关口留痕**：结果页新增 `_agent_trace` / `.agent-trace` 折叠区，只报档案里真留下证据的关口，写清判定与依据（逐份通过的份数、未通过原因），没跑过就明说没跑。
- **交付形态为 HTML 时根目录主 HTML 当正文**：`_output_bucket / _pick_must_read` 增加 `spec_format` 参数，`spec_format=html` 时根目录那份 HTML 归「给人看」并优先必读，子目录/技术附件里的 HTML 仍归技术附件。
- **测试**：`pipeline/tests/` 补齐到 **27 套**；`test_minutes_correct.py` 从 5 项扩到 **9 项**（新增 OB 同版整份同步、异版按词替换、OB 缺文件跳过、退回一并还原），仓库布局下直接跑全 PASS。
- 顺手脱敏一处漏网手机号示例（`material_time.py` 文档字符串 → `13XXXXXXXXX`）。

**12-12 补记（本次快照）**：

- **聊天纪要也不再逐条挂时间**：`chat_digest`（微信聊天 · 内容汇总与精髓提炼）原沿用「每条要点都要标出处（聊天给说话人和时间）」，一条 26 项要点的聊天纪要会挂 20 个时点 + 23 个日期，与会议纪要「正文不挂时间戳」的口径互相打架。现给 `chat_digest` 单开分支（`intake_router.default_digest`）：条目内不写「（出处：某人，某日某时）」「（核对时间）」「[mm:ss]」这类尾巴，出处统一收进文末新增的 `## 素材范围` 一节（参与人、消息时间跨度、附件与外部核对来源）；`deliverable_spec("chat_digest")` 的任务 / 交付形态 / 保真要求三段同步改口径。会议纪要分支一行未动。
- **新增 `pipeline/prompts.py`（提示词注册表）**：登记每个环节的提示词键、分组、用途与「必守片段」，`prompt_of()` 优先读 `config.json` 的 `prompts` 段，没配或读坏一律回落代码默认；`save/reset` 做必守校验（不能为空、默认里的 `[[变量]]` 必须保留、结构性片段不许删）。`intake_router` 的 `digest_system()` 与 `dispatch_block_spec()` 改为优先取设置里的覆盖版，取不到回落 `default_digest()` / `default_dispatch_block_spec()`。
- **本快照的边界**：工作台侧的「设置 · 提示词」界面在 `workbench/serve.py`（该文件另有 12-09 起的累计改动待同步），本次只同步流水线侧代码；`prompts.py` 缺失时 `digest_system()` 会自动回落默认，不影响出稿。
- **回归**：`pipeline/tests/test_c2_bridge.py` 220 项、`test_minutes_intake_spec.py` 12 项、`test_meeting_minutes.py` 65 项全绿（仓库布局下把测试副本放 `pipeline/` 根目录跑，绕开同目录依赖）。

> ✅ 火山转写已在 2026-11-10 用真 key 端到端跑通：`audio.data` 本地 base64 直传被接口接受（官方文档虽只列 `audio.url`），不需要 TOS / IAM AK-SK；2.26MB / 约 2.5 分钟会议 10.7 秒出稿。key 必须是豆包语音新版控制台的 **UUID**，火山方舟的 `ark-` key 会报 `401 Invalid X-Api-Key`。详见 `docs/架构说明.md`。
