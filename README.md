# ai-workbench-local

本机运行的「智能工作台」**全量代码快照**。私有仓库。快照时间：2026-11-09。

## 这是什么

一个跑在 Windows 本机的需求 / 任务工作台。大致流程：

**群聊、录音、文档进 inbox → AI 分析成需求并追问 → 分配 Codex / DSH / 内置 AI 执行 → 产出回到工作台等人批阅 → 通过后可推飞书 / Obsidian / WeKnora**

页面入口 `http://127.0.0.1:8765/`，共五个页卡：① 追问队列 ② 待审队列 ③ 事项管理 ④ 待阅队列（产出批阅）⑤ 执行中。飞书群是不在电脑前时的备用通道，两边驱动同一套状态。

> **这个仓库是代码快照，不是运行目录。** 生产环境仍在原来的两个文件夹（`D:\WorkBuddy\个人工作台\workbench` 和 `D:\WorkBuddy\老黄专享\超哥需求`）。clone 下来不能直接覆盖，要按下面「换机器怎么跑」先改路径。

## 目录结构

```
ai-workbench-local/
├── README.md                 本文件
├── requirements.txt          第三方依赖
├── .gitignore                挡住密钥和业务数据
├── docs/
│   ├── 架构说明.md            两部分怎么配合、状态机、五页卡
│   └── 路径配置说明.md         clone 到新机器必须改的硬编码路径
├── workbench/                 ① 网页工作台（生产目录：个人工作台\workbench）
│   ├── serve.py                HTTP 服务，端口 8765，所有 API 在这里
│   ├── dashboard.html          主页面，五个页卡（含内联 JS/CSS）
│   ├── preview.html            产出在线预览（Markdown 渲染）
│   ├── review.html            评审页
│   ├── add_task.py 等 8 个脚本  任务登记、提醒、推送、看板生成等
│   ├── legacy/                 历史原型页，仅存档，不参与运行
│   ├── config.example.json      → 复制成 config.json
│   ├── pipeline_config.example.json → 复制成 pipeline_config.json
│   └── *.example.json           data / projects / tasks / pending_review 的空骨架
└── pipeline/                  ② 需求流水线（生产目录：老黄专享\超哥需求）
    ├── demand_agent.py         核心：分析、追问、派单、批阅、核实、销卡
    ├── watcher.py              心跳守护：扫 inbox、录音转写、调度执行（47823）
    ├── exec_worker.py          独立执行进程（exec / review / redo 三模式）
    ├── feishu_link.py          飞书长连接通道
    ├── material_*.py / meeting_minutes.py / audio_dedup.py 等  素材处理
    ├── 启动心跳.bat             一键起 watcher
    ├── config.example.json     → 复制成 config.json，填自己的密钥
    └── tests/                  15 套回归测试（unittest）
```

## 仓库里没有什么，为什么

- **6 处真密钥**：`pipeline/config.json` 的智谱 API key、百炼转写 key、飞书 `app_id` / `app_secret` / `webhook`，以及 `pipeline_config.json` 的 WeKnora `apikey`。全部换成 `*.example.json` 里的空值。
- **业务数据**：`data.json`（项目/任务）、`pending_review.json`（待阅台账、核实问答）、需求会话档案、录音与转写稿（原目录 584MB）、聊天记录、台账 jsonl。全部由 `.gitignore` 挡掉。
- **交接文档 `CURRENT_PROGRESS.md`**：含内部业务流水、人员、飞书应用 URL，未上传。
- **备份 `.bak`、日志、截图、录音**：体积大且没有版本价值。

页面刚 clone 下来是空的，这是预期行为——把 `*.example.json` 复制成正式文件名后即可启动。

## 换机器怎么跑

1. **装依赖**：Python 3.11+（本机是 3.13），`pip install -r requirements.txt`。OCR / PDF / 飞书相关包按需装，import 失败只影响对应功能。
2. **生成配置**：把 6 个 `*.example.json` 复制成同名正式文件；`pipeline/config.json` 填入自己的模型 key 与飞书凭据。
3. **改路径**（**最容易被忽略的一步**）：代码里写死了本机 Windows 绝对路径，逐项见 `docs/路径配置说明.md`。至少改 `demand_agent.py` 的 `OUTPUT_DIR` / `WORKBENCH_PENDING`、`watcher.py` 的 inbox 与工作台目录、`serve.py` 的流水线目录。`启动心跳.bat` 里有 `pythonw.exe` 的本机路径，找不到会自动回退到系统 `python`，不影响启动。
4. **起服务**：

```bash
python workbench/serve.py --no-browser     # 网页工作台，端口 8765
pipeline\启动心跳.bat                      # 需求流水线 watcher，端口 47823
python pipeline/feishu_link.py             # 飞书通道，可选
```

浏览器打开 `http://127.0.0.1:8765/`。心跳和网页服务是**两个独立进程**，只起一个页面会没有数据。

## 跑测试

```bash
python -m unittest discover -s pipeline/tests -p "test_*.py"
```

测试里有一部分是静态断言（检查前后端接口契约、页面元素 id），不依赖真实密钥与业务数据。

## 保留的真实信息（重要）

代码里的**提示词、注释、测试用例保留了真实人名和项目名**（「超哥」「老黄」「尔康」「资金申报」等）。这些不是脏数据：识别录音里谁在说话、把需求归到哪个项目，都依赖这些词，改成占位符会直接破坏功能。`pipeline/material_time.py` 文档注释里出现过的一处手机号已脱敏为 `13XXXXXXXXX`。

**因此本仓库设为私有。若以后要转公开，必须先做一轮完整脱敏**（人名、项目名、内部目录名、示例文本、测试素材），并重新检查所有 `example.json` 与提交历史。

## 快照对应的版本

对应 2026-11-10 生产版本，含 11-09 的 7 轮优化（批阅重做销卡、验收导读只留 1 份必读、新增「核实细节」中间动作、第⑤页卡「执行中」、标明回答的是哪个 AI、核实结果弹窗、批阅意见点名执行器），以及 11-10 第 8 轮：把「什么叫保真」写成四方共用的【落笔边界】、历轮返工问题累积进下一轮、自检改称预筛、核实助手标明独立模型。全套回归 15 套 705 项全绿。更细的变更记录在生产目录的交接文档里（未上传）。
