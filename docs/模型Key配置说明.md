# 模型 Key 配置说明（超哥需求流水线）

## 2026-11-10 14:2x 最新：三把新 key 填哪里（先看这里）

**一个文件全部搞定**：`D:\WorkBuddy\老黄专享\超哥需求\config.json`。
用记事本打开，把下面三个字段的引号里填上，**保存即可**。不用发对话框、不用发给我。
这个文件已被 `.gitignore` 排除，GitHub 仓库里只有空模板 `config.example.json`。

- **`volcengine_asr_key`**：火山新版豆包语音控制台的 API Key（UUID 格式，一个值就够）→ 录音转写主路径
- **`kimi_api_key`**：Moonshot 开放平台 key → 评审员 Kimi K3.1 Pro
- **`deepseek_api_key`**：老黄重新申请的 DeepSeek 官方 key → 分析员。**不再复用电竞化酒店改造那把**

**火山 key 从哪拿**：`console.volcengine.com/speech/new` →「语音识别」→ 开通「录音文件识别 2.0」→ 右上角「API 调用」→「获取 API Key」→ 创建。
老版控制台给的是两个值（APP ID + Access Token），改填 `volcengine_asr_app_id` + `volcengine_asr_access_key`，`volcengine_asr_key` 留空。
Kimi 用国际站才填 `kimi_api_url`；国内站留空。K3.1 Pro 需账户有过充值（官方写最低 $1）才解锁。

**保存即生效**：密钥每轮心跳重读，不用重启。但这批改了代码，**双击 `启动心跳.bat` 重启一次心跳**新代码才全量加载。

### 2026-11-10 15:0x 三把 key 验证结果（已全部通过）

| 项 | 结果 |
| --- | --- |
| DeepSeek `deepseek-flash` | 200，「收到」 |
| Kimi `kimi-k3.1-pro` | 200，「收到」 |
| 火山 `volc.seedasr.auc` | `20000000 / OK` |

- **火山踩过的坑**：第一次填的是 `ark-` 开头 46 位的**火山方舟** key，被拒 `401 / 45000010 Invalid X-Api-Key`。
  豆包语音要的是 **UUID（36 位带横线）**，只能从 `console.volcengine.com/speech/new/` 拿，**方舟控制台的 key 不通用**。
- **本地音频直传已被接受**：`audio.data` base64 直传虽未写进官方文档，实测接口收，
  所以**不需要补 TOS 通道、也不需要 IAM AK/SK**。
- **真实录音实测**：2.26MB / 约 2.5 分钟会议 → **10.7 秒**出 995 字，说话人分离与时间戳正常；
  同一份录音的旧 paraformer 稿把「MES 系统」听成「卖14种」、「四个 agent」听成「四个挨着」，新稿全对。
- 心跳**我没能替你拉起来**：`pythonw watcher.py` 起的进程被会话沙箱回收（日志有「心跳启动」但十几秒后
  47823 不再监听、进程消失）。请**双击 `启动心跳.bat`** 启动——常驻进程不要从 AI 会话里拉。
- **大文件上限已修正（15:1x）**：火山官方限制是 **512MB / 5 小时**，不是 40MB；实测 45MB、100MB
  的 base64 请求体都返回 `20000000 OK`（100MB 体 7.5 秒传完）。旧 `VOLC_INLINE_HARD_MB=40` 已上调 **90**
  （≈6.4 小时压缩音频，超过火山 5 小时上限），**正常录音不会再退回百炼**。
  压缩阈值仍是原文件 24MB（32k 单声道 mp3 实测 **14MB/小时**，压完缩到约 1/4）。

## 四角色模型路由（14:2x 调整后）

型号和密钥统一由 `model_router.py` 解析，**改型号不用改代码**。

- **① 分析员**（追问、需求稿、素材归类）：DeepSeek 官方 `deepseek-flash`，key 填 `deepseek_api_key`。
  留空时自动降级到百炼 `qwen3.8-flash`，日志写明「降级」；填上就自动切回 DeepSeek。
- **② 评审员**（按验收标准自检）：Moonshot `kimi-k3.1-pro`，key 填 `kimi_api_key`。
  **这个型号思考关不掉**，官方明确说传 `thinking` 参数会报错，所以改传顶层 `reasoning_effort=low`、
  不传 `temperature`、超时下限抬到 300 秒。它比 K2.6 慢且贵（输入 13 元/百万 token 未命中缓存、
  输出 68 元/百万 token），自检是高频环节，**留意账单**。
- **③ 写手**（内置出稿、重写）：百炼 `qwen3.8-max`，key 复用 `bailian_api_key`。
- **④ 核实员**（核实细节）：智谱 `glm-5.3-flash` **默认不动**（老黄 11-10 要求原样保留）。
  但 14:30 实测智谱 key 返回 429「余额不足或无可用资源包」，所以加了运行时兜底：
  只在报余额不足时**本次**临时改走百炼 `qwen3.8-flash`，日志写明，配置不改。
  副作用：卡片仍显示原型号，属临时口径误差；给智谱充值或换 verifier 平台后消失。

**降级兜底为什么改到百炼**：智谱 key 已余额不足，原来「缺 key 降级到智谱」这条路走不通。
代价是降级期间评审员与写手同属阿里家族，只是临时状态，填上新 key 即恢复跨家族对位。

**型号怎么改**：`config.json` 的 `model_roles` 里逐角色写 `{"platform": "...", "model": "..."}`，
平台可选 `deepseek` / `moonshot` / `bailian` / `zhipu`。

**一键验活**：全套 **18 套 933 项全绿**（其中 `test_model_router.py` 126 项、
`test_volc_asr.py` 53 项）；`python test_model_router.py --live` 额外用真 key 给四角色各发一次最小请求。

> 下面的旧章节是 11-05 之前写的单模型时代说明，留作历史参考；
> 其中「`analysis_model: glm-4-plus` 是分析专用模型」已被上面的四角色路由取代。

## 录音转写：主路径已换火山（2026-11-10 14:2x 老黄定）

**主路径**：火山豆包录音文件识别 2.0（`volc.seedasr.auc`），**0.8 元/小时**，key 填 `volcengine_asr_key`。
**回退通道**：阿里云百炼 `fun-asr`（0.792 元/小时），火山 key 未填或火山失败时自动接管，不吞件。
`asr_provider` 改成 `bailian` 可整条切回百炼；`asr_model` 控制百炼型号。

> ✅ **已端到端跑通（2026-11-10 15:08）**：官方 submit 文档只列 `audio.url`，但实测
> `audio.data` 本地 base64 直传**被接口接受**，不需要公网 URL、不需要 TOS、不需要 IAM AK/SK。
> 真实会议录音 2.26MB / 约 2.5 分钟 → 10.7 秒出 995 字，说话人分离、时间戳均正常。
> 大文件：火山官方上限是 512MB / 5 小时；本机压成 32k mp3 约 14MB/小时，硬上限设 90MB（≈6.4 小时），
> 正常录音不会再触发 `VolcNeedsPublicUrl` 回退百炼。

### 百炼 key（回退通道，2026-11-05 历史说明）

录音/视频文件丢进 inbox 后，watcher 会调百炼转写（带说话人分离），再进正常需求分析。
现在是回退通道，型号由 `asr_model` 指定（当前 `fun-asr`）。

**key 填哪**：还是 `config.json`，加一个字段（老黄自己填，勿发给任何人/任何对话）：

```json
{
  "api_url": "...",
  "api_key": "...",
  "model": "glm-5.3-flash",
  "bailian_api_key": "<sk- 开头的百炼 key>"
}
```

**key 从哪来**：`bailian.console.aliyun.com` → 开通百炼模型服务 → 右上角头像 → API-KEY 管理 → 创建。

- **保存即生效**，和 LLM key 一样不用重启（代码改动除外）
- **价格**：`paraformer-v2` 约 0.288 元/小时、`fun-asr` 约 0.792 元/小时；火山 Seed-ASR 2.0 为 0.8 元/小时
- **两边 key 都没配时**：录音自动移入 `inbox\_待人工\` 并弹窗提醒，不会吞件
- **转写稿缓存**：`_转写缓存\` 目录，LLM 分析失败重试时不重复转写计费
- 说话人分离输出「说话人1/说话人2」，是声纹编号不是真实身份，由分析模型结合内容判断谁是超哥谁是老黄

## 怎么换成你的 glm-5.3-flash key

打开同目录的 **`config.json`**，把三个引号填上：

```json
{
  "api_url": "https://xxx.xxx/v1/chat/completions",
  "api_key": "<你的key，已填入config.json，勿再写文档里>",
  "model": "glm-5.3-flash"
}
```

- **api_url**：接口地址，OpenAI 兼容格式，一般以 `/v1/chat/completions` 结尾
  - 如果是中转站（如 token.youtaihua.com）：`https://token.youtaihua.com/v1/chat/completions`
  - 如果是智谱官方：`https://open.bigmodel.cn/api/paas/v4/chat/completions`
- **api_key**：你的密钥
- **model**：模型名，以服务商后台写的为准

**保存即生效**——脚本每轮分析前都会重新读一遍配置，改完最多等 5 分钟下一轮心跳就用新 key，不用重启脚本。

## 当前状态（2026-11-10 14:3x 实测，覆盖 10-30 的旧表）

- **智谱官方 key**（`api_key`）：❌ **余额不足**，429 / 错误码 1113。核实员靠运行时兜底临时走百炼。
- **电竞化酒店改造那把 DeepSeek key**：🚫 老黄明确不再使用，代码里已彻底移除读取逻辑。
- **阿里云百炼 key**（`bailian_api_key`）：✅ 可用，`qwen3.8-max` / `qwen3.8-flash` 实测 200。
- **火山 / Moonshot / DeepSeek 三把新 key**：⏳ 等老黄填，字段已备好。
- `token.youtaihua.com` 两把 relay key：❌ 早已欠费，别再配。

**优先级**：`config.json` 填了 key 就用它；留空自动降级到百炼 `qwen3.8-flash` 并在日志写明，流水线不断。

## key 从哪来（glm-5.3-flash 两种常见渠道）

1. **智谱官方**：open.bigmodel.cn → API Keys 页面创建
2. **你的中转站**：token.youtaihua.com 充值后用 relay key

填好之后跟我说一声「key 配好了」，我跑一条测试消息验证全链路。

## 成本预估（按 glm-5.3-flash 官方输入 0.8 元/百万 token 算）

一条需求分析约消耗：输入 ~1500 token + 输出 ~500 token ≈ **每条 0.002 元左右**，一个月 100 条需求也就几毛钱，放心用。

## 录音转写能不能更准（2026-11-10 查证结论）

**结论：有更好的，而且只差一行配置。** 现在用的 `paraformer-v2` 是百炼最老也最便宜的一代
（约 **0.288 元/小时**），你觉得转出来不准是合理的。

- **推荐 `fun-asr`**：新一代大模型 ASR，支持七大方言、20+ 地区口音、标点与数字/金额归一化、30 语种；
  公开会议录音实测错字率约 **13.5%**，明显低于 paraformer 系；约 **0.792 元/小时**（一小时多花 5 毛钱）。
  **同一个异步转写接口，说话人分离参数原样有效**，把 `config.json` 的 `asr_model` 从
  `paraformer-v2` 改成 `fun-asr` 就能切，不用改代码、不用重启。
- 备选 `qwen3-asr-flash-filetrans`：同价、方言和专名更强，但第三方实测说话人分离只分
  「对话 / 歌唱」两大类，**会分不清超哥和老黄**，当前场景不建议。
- 更准的还有火山 `seedasr` 标准版（错字率约 **11.4%**）→ **老黄 14:2x 已拍板换它**。
  价格 **0.8 元/小时**（新版控制台按量后付费），跟 `fun-asr` 的 0.792 几乎一样，
  之前没推荐它不是因为贵，而是要换平台、换 key、改接入。
- 零成本附加招：给 ASR 传热词表（尔康、超哥、GMP、GEO、Codex 这类专名），专名错字会明显变少。

**状态（14:2x 更新）**：主路径已切火山 Seed-ASR 2.0（`asr_provider=volcengine`），
百炼 `fun-asr` 留作自动回退。代码与 `test_volc_asr.py` 的 53 项打桩测试已就绪，
**但没拿真 key 做过端到端转写**——音频直传通道待验证，见上面「录音转写」章节的警示。
准确率数字来自 2026-09～11 的公开评测，**没拿老黄自己的录音做 A/B 实测**；
填完 key 后建议先拿一份老录音比一比。
