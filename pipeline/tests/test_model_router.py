# -*- coding: utf-8 -*-
"""四角色模型路由（2026-11-10 老黄定）

校验：四个角色各自对位哪家的哪个模型、关思考参数按平台差异下发、
DeepSeek/Kimi 走自有 key 不走百炼、缺 key 自动降级不中断、
型号可配置不写死、录音转写型号可一行切换。

默认全打桩，不联网、不读真实密钥、不写真实日志。
带 --live 参数时才用本机真实 key 发四角色各一次最小连通性小测。
用法：python test_model_router.py [--live]
"""
import io
import json
import os
import sys
import tempfile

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
        "asr_model": "paraformer-v2",
    }
    d.update(kw)
    return d


C = fake_cfg()

print("=== 1. 四角色默认对位 ===")
expect = {
    "analyst": ("deepseek", "deepseek-flash"),
    "reviewer": ("moonshot", "kimi-k2.6"),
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
ok(mr.resolve("reviewer", cfg=C)["extra"] == {"thinking": {"type": "disabled"}},
   "Kimi K2.6 显式关思考")
ok(mr.resolve("writer", cfg=C)["extra"] == {"enable_thinking": False},
   "Qwen3.8-Max 显式非思考")
ok(mr.resolve("verifier", cfg=C)["extra"] == {},
   "GLM-5.3-Flash 思考关不掉，不传任何开关")
ok(mr.resolve("reviewer", cfg=C)["temperature"] is False,
   "Kimi 官方说不传 temperature")
ok(mr.resolve("analyst", cfg=C)["temperature"] is True,
   "DeepSeek 保留 temperature")

print("=== 3. 老黄的两条硬要求：DeepSeek / Kimi 不走百炼 ===")
a = mr.resolve("analyst", cfg=C)
r = mr.resolve("reviewer", cfg=C)
w = mr.resolve("writer", cfg=C)
ok(a["key"] == C["deepseek_api_key"], "分析员用 DeepSeek 官方 key")
ok(r["key"] == C["kimi_api_key"], "评审员用 Moonshot 官方 key")
ok(w["key"] == C["bailian_api_key"], "写手用百炼 key")
ok(a["platform"] != "bailian" and r["platform"] != "bailian",
   "DeepSeek / Kimi 都不经百炼")
ok(r["platform"] != w["platform"], "评审员和写手不同家族，避免自己评自己")

print("=== 4. DeepSeek key 留空时自动读电竞酒店那份 ===")
fd, path = tempfile.mkstemp(suffix=".json", text=True)
with os.fdopen(fd, "w", encoding="utf-8") as f:
    json.dump({"llm_api_key": "FALLBACK-TEST-KEY"}, f)
old_fallback = mr.DEEPSEEK_FALLBACK_CFG
mr.DEEPSEEK_FALLBACK_CFG = path
try:
    s = mr.resolve("analyst", cfg=fake_cfg(deepseek_api_key=""))
    ok(s["key"] == "FALLBACK-TEST-KEY", "留空自动回退到本机已有的 DeepSeek 官方 key")
    ok(not s["degraded"], "回退不算降级")
finally:
    mr.DEEPSEEK_FALLBACK_CFG = old_fallback
    os.unlink(path)

print("=== 5. Kimi key 未填：自动降级，链路不断 ===")
s = mr.resolve("reviewer", cfg=fake_cfg(kimi_api_key=""))
ok(s["degraded"] is True, "标记已降级")
ok(s["platform"] == "zhipu" and s["model"] == "glm-4-plus",
   "降级到智谱 glm-4-plus（现状口径）")
ok("未配置" in s["note"] and "TEST-KEY" not in s["note"],
   "降级说明讲清原因且不带密钥")
ok(s["platform"] != mr.resolve("writer", cfg=C)["platform"],
   "降级后评审员仍与写手不同家族")
ok(s["extra"] == {}, "降级到智谱后不再下发关思考参数")
ok(mr.resolve("reviewer", cfg=fake_cfg(kimi_api_key="kim-xxx"))["degraded"] is False,
   "填上 key 后自动切回 Kimi，不用改代码")

print("=== 6. 型号可配置，不写死在代码里 ===")
c2 = fake_cfg(model_roles={"analyst": {"model": "deepseek-v4-pro"},
                           "writer": {"model": "qwen3.8-flash"}})
ok(mr.resolve("analyst", cfg=c2)["model"] == "deepseek-v4-pro",
   "model_roles 能单独改分析员型号")
ok(mr.resolve("writer", cfg=c2)["model"] == "qwen3.8-flash",
   "model_roles 能单独改写手型号")
ok(mr.resolve("reviewer", cfg=c2)["model"] == "kimi-k2.6",
   "没改的角色保持默认")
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
    ok(calls[-1][2]["thinking"] == {"type": "disabled"}, "Kimi 请求体带关思考")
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
finally:
    mr.requests.post = old_post
    mr.log = old_log
    mr.time.sleep = old_sleep
    mr.load_cfg = old_load

print("=== 8. 型号名显示与全局描述不泄密 ===")
ok(mr.model_name("analyst") == "deepseek-flash" or
   mr.model_name("analyst") == "", "model_name 返回型号或空串")
desc = mr.describe()
ok(all(k not in desc for k in ("DS-TEST-KEY", "ZHIPU-TEST-KEY",
                               "KIMI-TEST-KEY", "BL-TEST-KEY")),
   "describe 不含任何密钥")
ok(all(role in desc for role in mr.ROLE_ORDER), "describe 覆盖四角色")

print("=== 9. 录音转写型号可一行切换 ===")
ok(mr.asr_model.__doc__ and "fun-asr" in mr.asr_model.__doc__,
   "文档写明 fun-asr 备选")
old_load = mr.load_cfg
mr.load_cfg = lambda: {"asr_model": "fun-asr"}
try:
    ok(mr.asr_model() == "fun-asr", "config 改成 fun-asr 就能切")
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

print("=== 11. 配置结构（只读字段名，不打印值） ===")
# 生产目录（超哥需求/）和仓库快照（ai-workbench-local/pipeline/tests/）都能找到模板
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
for field in ("deepseek_api_key", "kimi_api_key", "model_roles", "asr_model"):
    ok(field in real, "config.json 含字段 " + field)
ok(set(real["model_roles"]) == set(mr.ROLE_ORDER),
   "config.json 四角色配置齐全")
ok(real.get("asr_model") == "paraformer-v2",
   "转写默认仍是 paraformer-v2，等老黄点头再切")
if example:
    ex = json.load(io.open(example, encoding="utf-8"))
    ok(all(not ex.get(k) for k in ("api_key", "bailian_api_key",
                                   "deepseek_api_key", "kimi_api_key")),
       "仓库模板四把 key 全为空，不泄密")
    ok("model_roles" in ex and "asr_model" in ex, "仓库模板同步新字段")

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

print("\n全部通过：%d 项，失败 %d 项\n" % (PASS[0], FAIL[0]))
if FAIL[0]:
    sys.exit(1)
