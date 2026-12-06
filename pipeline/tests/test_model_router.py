# -*- coding: utf-8 -*-
"""四角色模型路由（2026-11-10 需求方定，14:2x 再调整）

校验：四个角色各自对位哪家的哪个模型（评审员换 Kimi K3.1 Pro）、
关思考参数按平台/型号差异下发、DeepSeek/Kimi 走自有 key 不走百炼、
**DeepSeek 不再回退读电竞化酒店改造那份旧 key**、缺 key 自动降级不中断、
型号可配置不写死、录音转写主路径换火山、型号可一行切换。

默认全打桩，不联网、不读真实密钥、不写真实日志。
带 --live 参数时才用本机真实 key 发四角色各一次最小连通性小测。
用法：python test_model_router.py [--live]
"""
import io
from identity import R  # 身份文案脱敏层（真名从本地 config.json 读）
import json
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import model_router as mr  # noqa: E402

PASS = [0]
FAIL = [0]


def ok(cond, msg):
    if cond:
        PASS[0] += 1
    else:
        FAIL[0] += 1
        print("FAIL:", msg)


def fake_cfg(**kw):
    """全假密钥，绝不使用 config.json 里的真 key。"""
    d = {
        "api_url": "https://open.bigmodel.cn/api/paas/v4/chat/completions",
        "api_key": "ZHIPU-TEST-KEY",
        "model": "glm-5.3-flash",
        "deepseek_api_key": "DS-TEST-KEY",
        "kimi_api_key": "KIMI-TEST-KEY",
        "bailian_api_key": "BL-TEST-KEY",
        "model_roles": {},
        "asr_provider": "volcengine",
        "asr_model": "fun-asr",
    }
    d.update(kw)
    return d


C = fake_cfg()

print("=== 1. 四角色默认对位 ===")
expect = {
    "analyst": ("deepseek", "deepseek-flash"),
    "reviewer": ("moonshot", "kimi-k3.1-pro"),
    "writer": ("bailian", "qwen3.8-max"),
    "verifier": ("zhipu", "glm-5.3-flash"),
}
for role, (plat, model) in expect.items():
    s = mr.resolve(role, cfg=C)
    ok(s["platform"] == plat, f"{role} 平台应为 {plat}")
    ok(s["model"] == model, f"{role} 型号应为 {model}")
    ok(s["label"] == mr.ROLE_DEFAULTS[role]["label"], f"{role} 角色名")
    ok(not s["degraded"], f"{role} 四把 key 齐时不该降级")

print("=== 2. 各家接口地址与关思考写法 ===")
urls = {
    "analyst": "https://api.deepseek.com/chat/completions",
    "reviewer": "https://api.moonshot.cn/v1/chat/completions",
    "writer": "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
    "verifier": C["api_url"],
}
for role, url in urls.items():
    ok(mr.resolve(role, cfg=C)["url"] == url, f"{role} 接口地址")
ok(mr.resolve("analyst", cfg=C)["extra"] == {"thinking": {"type": "disabled"}},
   "DeepSeek 显式关思考")
ok(mr.resolve("reviewer", cfg=C)["extra"] == {"reasoning_effort": "low"},
   "Kimi K3.1 Pro 只能用 reasoning_effort，不能传 thinking")
ok("thinking" not in mr.resolve("reviewer", cfg=C)["extra"],
   "K3.1 Pro 官方写明传 thinking 会报错，必须不下发")
ok(mr.resolve("reviewer", cfg=C)["min_timeout"] >= 300,
   "K3.1 Pro 是思考模型，超时下限抬高")
ok(mr.resolve("reviewer", cfg=C)["url"] ==
   "https://api.moonshot.cn/v1/chat/completions", "默认走 Moonshot 国内站")
ok(mr.resolve("reviewer", cfg=fake_cfg(
    kimi_api_url="https://api.moonshot.ai/v1/chat/completions"))["url"]
   == "https://api.moonshot.ai/v1/chat/completions",
   "国际站可用 kimi_api_url 一行覆盖")
ok(mr.resolve("writer", cfg=C)["extra"] == {"enable_thinking": False},
   "Qwen3.8-Max 显式非思考")
ok(mr.resolve("verifier", cfg=C)["extra"] == {},
   "GLM-5.3-Flash 思考关不掉，不传任何开关")
ok(mr.resolve("reviewer", cfg=C)["temperature"] is False,
   "Kimi 官方说不传 temperature")
ok(mr.resolve("analyst", cfg=C)["temperature"] is True,
   "DeepSeek 保留 temperature")

print(R("=== 3. [[owner]]的两条硬要求：DeepSeek / Kimi 不走百炼 ==="))
a = mr.resolve("analyst", cfg=C)
r = mr.resolve("reviewer", cfg=C)
w = mr.resolve("writer", cfg=C)
ok(a["key"] == C["deepseek_api_key"], "分析员用 DeepSeek 官方 key")
ok(r["key"] == C["kimi_api_key"], "评审员用 Moonshot 官方 key")
ok(w["key"] == C["bailian_api_key"], "写手用百炼 key")
ok(a["platform"] != "bailian" and r["platform"] != "bailian",
   "DeepSeek / Kimi 都不经百炼")
ok(r["platform"] != w["platform"], "评审员和写手不同家族，避免自己评自己")

print("=== 4. DeepSeek key 留空：绝不再读电竞化酒店改造那份 ===")
mrsrc = next((io.open(p, encoding="utf-8").read()
             for p in (os.path.join(BASE, "model_router.py"),
                       os.path.join(BASE, "..", "model_router.py"))
             if os.path.exists(p)), "")
ok("DEEPSEEK_FALLBACK_CFG" not in mrsrc, "旧的回退常量已彻底删除")
ok("电竞化酒店改造\\config.json" not in mrsrc, "router 不再引用那份旧配置文件")
ok('get("llm_api_key")' not in mrsrc, "不再从别的项目 config 取 llm_api_key")
wsrc_early = next((io.open(p, encoding="utf-8").read()
                    for p in (os.path.join(BASE, "watcher.py"),
                              os.path.join(BASE, "..", "watcher.py"))
                    if os.path.exists(p)), "")
ok("_FALLBACK_CFG" not in wsrc_early and
   "电竞化酒店改造\\config.json" not in wsrc_early,
   "watcher 里另一处跨项目备用 key 回退也已删除")
ok('get("llm_api_key")' not in wsrc_early, "watcher 也不再从别的项目取 llm_api_key")
ok("model_router.model_name('analyst')" in wsrc_early,
   "分析报告的模型名改由四角色路由提供，不再显示旧主模型")
s = mr.resolve("analyst", cfg=fake_cfg(deepseek_api_key=""))
ok(s["degraded"] is True and s["platform"] == "bailian",
   "留空只降级到百炼，链路不断")
ok(s["key"] == C["bailian_api_key"], "降级用的是本 config 里的百炼 key")
ok("未配置" in s["note"], "降级日志写明原因")
ok(all(v["platform"] == "bailian" for v in mr.ROLE_FALLBACK.values()),
   "智谱 key 已余额不足，兜底不能再用智谱")

print("=== 5. Kimi key 未填：自动降级，链路不断 ===")
s = mr.resolve("reviewer", cfg=fake_cfg(kimi_api_key=""))
ok(s["degraded"] is True, "标记已降级")
ok(s["platform"] == "bailian" and s["model"] == "qwen3.8-flash",
   "降级到已验证可用的百炼 qwen3.8-flash")
ok("未配置" in s["note"] and "TEST-KEY" not in s["note"],
   "降级说明讲清原因且不带密钥")
ok(s["model"] != mr.resolve("writer", cfg=C)["model"],
   "降级期间至少与写手不同型号（同家族只是临时兜底）")
ok(s["extra"] == {"enable_thinking": False}, "降级后按百炼口径关思考")
ok(mr.ROLE_FALLBACK["reviewer"]["platform"] == "bailian",
   "评审员兜底不落在余额不足的智谱上")
ok(mr.resolve("reviewer", cfg=fake_cfg(kimi_api_key="kim-xxx"))["degraded"] is False,
   "填上 key 后自动切回 Kimi，不用改代码")

print("=== 6. 型号可配置，不写死在代码里 ===")
c2 = fake_cfg(model_roles={"analyst": {"model": "deepseek-v4-pro"},
                           "writer": {"model": "qwen3.8-flash"}})
ok(mr.resolve("analyst", cfg=c2)["model"] == "deepseek-v4-pro",
   "model_roles 能单独改分析员型号")
ok(mr.resolve("writer", cfg=c2)["model"] == "qwen3.8-flash",
   "model_roles 能单独改写手型号")
ok(mr.resolve("reviewer", cfg=c2)["model"] == "kimi-k3.1-pro",
   "没改的角色保持 K3.1 Pro 默认")
ok(mr.resolve("reviewer", cfg=fake_cfg(model_roles={
    "reviewer": {"model": "kimi-k2.6"}}))["extra"]
   == {"thinking": {"type": "disabled"}},
   "换回 K2.6 时自动恢复 thinking=disabled 写法")
c3 = fake_cfg(model_roles={"reviewer": {"platform": "zhipu",
                                        "model": "glm-4-plus"}})
ok(mr.resolve("reviewer", cfg=c3)["platform"] == "zhipu",
   "model_roles 也能整家换平台")
ok(mr.resolve("verifier", cfg=C, model_override="glm-test-main")["model"]
   == "glm-test-main", "核实细节的 model_override 口径保留")

print("=== 7. chat：参数下发 / 空回答 / 重试 / 不泄密 ===")
calls = []
logs = []


class Resp:
    status_code = 200
    body = {"choices": [{"message": {"content": "收到"}}]}

    def raise_for_status(self):
        pass

    def json(self):
        return self.body


old_post = mr.requests.post
old_log = mr.log
old_sleep = mr.time.sleep
old_load = mr.load_cfg
mr.requests.post = lambda url, headers=None, json=None, timeout=None: (
    calls.append((url, headers, json, timeout)) or Resp())
mr.log = lambda m: logs.append(m)
mr.time.sleep = lambda s: None
mr.load_cfg = lambda: fake_cfg()   # 连通性打桩期间不碰真实 config
try:
    out = mr.chat("analyst", "SYS", "USR", timeout=12)
    ok(out == "收到", "正常返回正文")
    url, headers, payload, tmo = calls[-1]
    ok(tmo == 12, "超时参数透传")
    ok(headers["Authorization"] == "Bearer DS-TEST-KEY", "Authorization 头")
    ok(payload["thinking"] == {"type": "disabled"}, "请求体带关思考")
    ok(payload["temperature"] == 0.3, "请求体带 temperature")
    ok(payload["messages"] == [{"role": "system", "content": "SYS"},
                               {"role": "user", "content": "USR"}], "消息结构")

    calls.clear()
    mr.chat("reviewer", "S", "U")
    ok("temperature" not in calls[-1][2], "Kimi 请求体不带 temperature")
    ok(calls[-1][2]["reasoning_effort"] == "low", "K3.1 Pro 下发低思考量")
    ok("thinking" not in calls[-1][2], "K3.1 Pro 不下发会报错的 thinking")
    ok(calls[-1][3] >= 300, "K3.1 Pro 超时下限生效")
    calls.clear()
    mr.chat("writer", "S", "U")
    ok(calls[-1][2]["enable_thinking"] is False, "Qwen 请求体带非思考")

    ok(all("TEST-KEY" not in m for m in logs), "日志不打印密钥")
    ok(any("降级" not in m for m in logs) and len(logs) >= 3, "日志逐次记录角色")

    class EmptyThink(Resp):
        body = {"choices": [{"message": {"content": "",
                                         "reasoning_content": "想了很久"}}]}

    calls.clear()
    mr.requests.post = lambda url, headers=None, json=None, timeout=None: (
        calls.append((url, headers, json, timeout)) or EmptyThink())
    try:
        mr.chat("analyst", "S", "U")
        ok(False, "思考吃掉输出时应抛错")
    except RuntimeError as e:
        ok("思考" in str(e), "明确报「思考吃掉输出」，不再傻等超时")
    ok(len(calls) == 2, "失败重试 2 次后放弃")

    class Boom(Resp):
        def raise_for_status(self):
            raise RuntimeError("boom")

    calls.clear()
    mr.requests.post = lambda url, headers=None, json=None, timeout=None: (
        calls.append((url, headers, json, timeout)) or Boom())
    try:
        mr.chat("analyst", "S", "U")
        ok(False, "连续失败应抛错")
    except RuntimeError as e:
        ok(str(e) == "boom", "抛出最后一次真实异常")
    ok(len(calls) == 2, "网络失败也重试 2 次")

    # 运行时兜底：核实员主平台（智谱）余额不足 → 本次临时改走百炼，配置不动
    calls.clear()
    logs.clear()
    state = {"n": 0}

    def zhipu_then_bailian(url, headers=None, json=None, timeout=None):
        state["n"] += 1
        calls.append((url, headers, json, timeout))
        if state["n"] == 1:
            raise mr.requests.HTTPError("429 Client Error: Too Many Requests")
        return Resp()

    mr.requests.post = zhipu_then_bailian
    ok(mr.chat("verifier", "S", "U", retries=1) == "收到",
       "智谱余额不足时核实员自动兜底成功")
    ok(len(calls) == 2, "先打智谱失败、再打兜底，共两次")
    ok("open.bigmodel.cn" in calls[0][0], "第一次仍按默认走智谱")
    ok("dashscope" in calls[1][0] and
       calls[1][2]["model"] == "qwen3.8-flash",
       "第二次临时切百炼 qwen3.8-flash")
    ok(any("余额不足" in m for m in logs), "日志写明兜底原因")
    ok(mr.resolve("verifier", cfg=fake_cfg())["platform"] == "zhipu",
       "运行时兜底不改默认配置")
    ok(mr._no_balance(RuntimeError("1113 余额不足或无可用资源包")),
       "余额不足错误可识别")
    ok(not mr._no_balance(RuntimeError("boom")), "普通错误不会触发兜底")
    fb_spec = mr.resolve("verifier", cfg=fake_cfg(),
                         model_override="glm-5.3-flash", force_fallback=True)
    ok(fb_spec["platform"] == "bailian" and
       fb_spec["model"] == "qwen3.8-flash",
       "兜底时型号跟着平台走，不沿用显式指定的智谱型号")
    ok(mr.resolve("verifier", cfg=fake_cfg(),
                  model_override="glm-5.3-flash")["model"] == "glm-5.3-flash",
       "不降级时核实细节仍用显式主模型名")

    calls.clear()
    state["n"] = 0
    mr.requests.post = zhipu_then_bailian
    ok(mr.chat("verifier", "S", "U", retries=1,
               model_override="glm-5.3-flash") == "收到",
       "核实细节带主模型名时兜底也能成功")
    ok(calls[1][2]["model"] == "qwen3.8-flash",
       "兜底请求发的是百炼型号，不是智谱型号")
finally:
    mr.requests.post = old_post
    mr.log = old_log
    mr.time.sleep = old_sleep
    mr.load_cfg = old_load

print("=== 8. 型号名显示与全局描述不泄密 ===")
_mn = mr.model_name("analyst")
ok(isinstance(_mn, str) and "TEST-KEY" not in _mn,
   "model_name 返回型号字符串或空串（缺 key 时会降级），且不含密钥")
desc = mr.describe()
ok(all(k not in desc for k in ("DS-TEST-KEY", "ZHIPU-TEST-KEY",
                               "KIMI-TEST-KEY", "BL-TEST-KEY")),
   "describe 不含任何密钥")
ok(all(role in desc for role in mr.ROLE_ORDER), "describe 覆盖四角色")

print("=== 9. 转写主路径与回退型号都可一行切换 ===")
ok(mr.asr_model.__doc__ and "fun-asr" in mr.asr_model.__doc__,
   "文档写明 fun-asr 备选")
ok(mr.asr_provider.__doc__ and "volcengine" in mr.asr_provider.__doc__,
   "文档写明主路径是火山")
old_load = mr.load_cfg
mr.load_cfg = lambda: {"asr_model": "fun-asr", "asr_provider": "volcengine"}
try:
    ok(mr.asr_provider() == "volcengine", "默认主路径是火山 Seed-ASR 2.0")
    ok(mr.asr_model() == "fun-asr", "回退通道改成 fun-asr 就能切")
    mr.load_cfg = lambda: {"asr_provider": "bailian"}
    ok(mr.asr_provider() == "bailian", "一行切回百炼")
    mr.load_cfg = lambda: {"asr_provider": "乱填"}
    ok(mr.asr_provider() == "volcengine", "非法值回落火山")
    mr.load_cfg = lambda: {}
    ok(mr.asr_model() == "paraformer-v2", "没填时回落默认 paraformer-v2")
finally:
    mr.load_cfg = old_load

print("=== 10. 四处调用点确实挂上了角色 ===")
def source(name):
    """生产目录里源码与测试同级；仓库快照里源码在上一层 pipeline/。"""
    for p in (os.path.join(BASE, name), os.path.join(BASE, "..", name)):
        if os.path.exists(p):
            return io.open(p, encoding="utf-8").read()
    return ""


da = source("demand_agent.py")
wsrc = source("watcher.py")
ok('contextvars.ContextVar("llm_role", default="analyst")' in da,
   "默认角色是分析员")
ok('with llm_role("writer"):' in da, "内置出稿声明写手")
ok('with llm_role("reviewer"):' in da, "按标准自检声明评审员")
ok('model_router.chat("verifier"' in da, "核实细节走核实员")
ok("model=cfg_model or None" in da, "核实答问仍用主模型、不被分析模型替换")
ok("def _llm(system, user, timeout=120, model=None):" in da,
   "_llm 签名不变，旧测试打桩继续有效")
ok("analysis_model" not in da.split("def _llm(")[1].split("def main_model_name")[0],
   "_llm 不再硬读 analysis_model")
ok('model_router.chat("analyst", SYSTEM_PROMPT' in wsrc,
   "watcher 素材归类走分析员")
ok(wsrc.count("load_asr_model()") >= 2, "上传凭证与转写任务用同一个可配型号")
ok("volc.seedasr.auc" in wsrc, "火山资源 ID 是 Seed-ASR 2.0")
ok("def _volc_transcribe(" in wsrc, "火山 submit+query 链路存在")
ok("def _volc_result_to_text(" in wsrc, "火山结果转文本函数存在")
ok("自动回退百炼" in wsrc, "火山失败自动回退百炼，不吞件")
ok("load_asr_provider()" in wsrc, "转写主路径由配置决定")

print("=== 11. 配置结构（只读字段名，不打印值） ===")
# 生产目录（负责人需求/）和仓库快照（ai-workbench-local/pipeline/tests/）都能找到模板
example = next(
    (p for p in (
        os.path.join(BASE, "..", "..", "ai-workbench-local", "pipeline",
                     "config.example.json"),
        os.path.join(BASE, "..", "config.example.json"),
        os.path.join(BASE, "config.example.json"),
    ) if os.path.exists(p)), "")
cfg_path = os.path.join(BASE, "config.json")
if not os.path.exists(cfg_path) and example:
    cfg_path = example      # 仓库快照里没有真 config.json，拿空模板代替
real = json.load(io.open(cfg_path, encoding="utf-8"))
for field in ("deepseek_api_key", "kimi_api_key", "kimi_api_url",
              "volcengine_asr_key", "volcengine_asr_app_id",
              "volcengine_asr_access_key", "model_roles",
              "asr_provider", "asr_model"):
    ok(field in real, "config.json 含字段 " + field)
ok(set(real["model_roles"]) == set(mr.ROLE_ORDER),
   "config.json 四角色配置齐全")
ok(real["model_roles"]["reviewer"]["model"] == "kimi-k3.1-pro",
   "评审员已是 K3.1 Pro")
ok(real.get("asr_provider") == "volcengine",
   "转写主路径已切火山")
ok(real.get("asr_model") == "fun-asr",
   "回退通道用更准的 fun-asr，不再是 paraformer-v2")
if example:
    ex = json.load(io.open(example, encoding="utf-8"))
    ok(all(not ex.get(k) for k in ("api_key", "bailian_api_key",
                                   "deepseek_api_key", "kimi_api_key",
                                   "volcengine_asr_key",
                                   "volcengine_asr_app_id",
                                   "volcengine_asr_access_key")),
       "仓库模板所有 key 全为空，不泄密")
    ok(all(k in ex for k in ("model_roles", "asr_provider", "asr_model",
                             "kimi_api_url", "volcengine_asr_key")),
       "仓库模板同步新字段")

if "--live" in sys.argv:
    print("=== 12. 真实连通性小测（--live） ===")
    for role in mr.ROLE_ORDER:
        try:
            s = mr.resolve(role)
            text = mr.chat(role, "你是一个测试助手", "只回复两个字：收到",
                           timeout=40, retries=1)
            print(f"  {role:9s} {s['platform_label']}/{s['model']}"
                  f"{'（降级）' if s['degraded'] else ''} → {text[:20]}")
        except Exception as e:
            print(f"  {role:9s} 失败：{type(e).__name__}: {str(e)[:120]}")
    print("  （以上是初始配置；主平台余额不足时本次自动兜底，实际以 watcher.log 为准）")

print("\n全部通过：%d 项，失败 %d 项\n" % (PASS[0], FAIL[0]))
if FAIL[0]:
    sys.exit(1)
