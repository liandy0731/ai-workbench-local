# -*- coding: utf-8 -*-
"""火山 Seed-ASR 2.0 转写链路（2026-11-10 需求方定：主路径换火山）

全打桩，不联网、不读真实密钥、不调 ffmpeg 真转码、不写真实日志。
校验：凭据读取（新版单 key / 旧版双值）、Header、本地音频直传、
submit+query 轮询与错误码、结果转文本、失败自动回退百炼不吞件。

用法：python test_volc_asr.py
"""
import base64
import io
import json
import os
import sys
import types

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
sys.path.insert(0, os.path.join(BASE, ".."))  # 仓库快照里源码在上一层 pipeline/
import watcher as w  # noqa: E402

PASS = [0]
FAIL = [0]


def ok(cond, msg):
    if cond:
        PASS[0] += 1
    else:
        FAIL[0] += 1
        print("FAIL:", msg)


class Resp:
    def __init__(self, code="20000000", body=None, msg="OK"):
        self.headers = {"X-Api-Status-Code": code, "X-Api-Message": msg}
        self._body = body if body is not None else {}
        self.status_code = 200

    def raise_for_status(self):
        pass

    def json(self):
        return self._body


print("=== 1. 常量与官方接口地址 ===")
ok(w.VOLC_ASR_SUBMIT ==
   "https://openspeech.bytedance.com/api/v3/auc/bigmodel/submit",
   "submit 地址")
ok(w.VOLC_ASR_QUERY ==
   "https://openspeech.bytedance.com/api/v3/auc/bigmodel/query",
   "query 地址")
ok(w.VOLC_ASR_RESOURCE == "volc.seedasr.auc", "资源 ID 是 2.0 版")
ok("m4a" in w.VOLC_SUPPORTED_FMT, "本机 m4a 录音在官方格式表里")
ok(issubclass(w.VolcNeedsPublicUrl, RuntimeError), "公网 URL 异常类型")

print("=== 2. 凭据读取：新版单 key / 旧版双值 / 未配置 ===")
tmpdir = os.path.join(BASE, "_测试临时_火山")
os.makedirs(tmpdir, exist_ok=True)
cfg_path = os.path.join(tmpdir, "cfg.json")
old_api_cfg = w._API_CFG
w._API_CFG = cfg_path
try:
    def setcfg(d):
        with io.open(cfg_path, "w", encoding="utf-8") as f:
            json.dump(d, f)

    setcfg({"volcengine_asr_key": "VOLC-NEW-KEY"})
    c = w.load_volc_asr_cfg()
    ok(c and c["key"] == "VOLC-NEW-KEY", "新版控制台一个 X-Api-Key 即可")
    setcfg({"volcengine_asr_app_id": "APP-ID",
            "volcengine_asr_access_key": "ACCESS-KEY"})
    c = w.load_volc_asr_cfg()
    ok(c and not c["key"] and c["app_id"] == "APP-ID",
       "旧版控制台两个值也能用")
    setcfg({"volcengine_asr_app_id": "APP-ID"})
    ok(w.load_volc_asr_cfg() is None, "旧版只填一半视为未配置")
    setcfg({})
    ok(w.load_volc_asr_cfg() is None, "全空视为未配置")
    w._API_CFG = os.path.join(tmpdir, "不存在.json")
    ok(w.load_volc_asr_cfg() is None, "配置文件读不到也不抛异常")
finally:
    w._API_CFG = old_api_cfg

print("=== 3. Header 按控制台版本切换，query 不带 Sequence ===")
new_cfg = {"key": "VOLC-NEW-KEY", "app_id": "", "access": ""}
old_cfg = {"key": "", "app_id": "APP-ID", "access": "ACCESS-KEY"}
h1 = w._volc_headers(new_cfg, "TASK-1")
ok(h1.get("X-Api-Key") == "VOLC-NEW-KEY", "新版用 X-Api-Key")
ok("X-Api-App-Key" not in h1, "新版不带旧版两个头")
ok(h1.get("X-Api-Resource-Id") == "volc.seedasr.auc", "资源 ID 头")
ok(h1.get("X-Api-Request-Id") == "TASK-1", "任务 ID 头")
ok(h1.get("X-Api-Sequence") == "-1", "submit 固定发包序号 -1")
h2 = w._volc_headers(old_cfg, "TASK-1")
ok(h2.get("X-Api-App-Key") == "APP-ID" and
   h2.get("X-Api-Access-Key") == "ACCESS-KEY", "旧版两个鉴权头")
h3 = w._volc_headers(new_cfg, "TASK-1", submit=False)
ok("X-Api-Sequence" not in h3, "query 不带 Sequence（按官方示例）")

print("=== 4. 本地音频直传：小文件 / 格式 / 大文件压缩 ===")
audio_path = os.path.join(tmpdir, "小录音.wav")
with io.open(audio_path, "wb") as f:
    f.write(b"RIFF-test-audio")


def prepare_small():
    return w._volc_prepare_audio(audio_path)


old_max = w.VOLC_INLINE_MAX_MB
w.VOLC_INLINE_MAX_MB = 999
try:
    audio, tmp = prepare_small()
    ok(tmp is None, "小文件不产生临时文件")
    ok(audio["format"] == "wav", "格式按后缀取")
    ok(base64.b64decode(audio["data"]) == b"RIFF-test-audio",
       "base64 内容与原文件一致")
    ok("url" not in audio, "直传时不填 url")
    ok("VOLC-NEW-KEY" not in str(audio), "音频体不含密钥")
finally:
    w.VOLC_INLINE_MAX_MB = old_max

# 大文件：打桩 ffmpeg，让它写出一个小 mp3，验证会走压缩并清理临时文件
big_path = os.path.join(tmpdir, "大录音.m4a")
with io.open(big_path, "wb") as f:
    f.write(b"X" * 1024)
old_max = w.VOLC_INLINE_MAX_MB
old_run = w.subprocess.run
made = []


class FakeProc:
    returncode = 0


def fake_run(cmd, **kw):
    made.append(cmd)
    with io.open(cmd[-1], "wb") as f:
        f.write(b"MP3-FAKE")
    return FakeProc()


w.VOLC_INLINE_MAX_MB = 0
w.subprocess.run = fake_run
try:
    audio, tmp = w._volc_prepare_audio(big_path)
    ok(bool(made), "超过阈值会调 ffmpeg 转码")
    ok("-b:a" in made[0] and "32k" in made[0], "压缩成 32k 单声道 mp3")
    ok(audio["format"] == "mp3", "压缩后格式改 mp3")
    ok(tmp and os.path.exists(tmp), "压缩产物存在")
    os.remove(tmp)

    def fail_run(cmd, **kw):
        raise RuntimeError("no ffmpeg")

    w.subprocess.run = fail_run
    try:
        w._volc_prepare_audio(big_path)
        ok(False, "ffmpeg 不可用时应抛 VolcNeedsPublicUrl")
    except w.VolcNeedsPublicUrl:
        ok(True, "ffmpeg 不可用时明确要公网 URL，不静默吞件")
finally:
    w.VOLC_INLINE_MAX_MB = old_max
    w.subprocess.run = old_run

print("=== 5. submit + query 轮询与错误码 ===")
w.VOLC_INLINE_MAX_MB = 999
old_post = w.requests.post
old_log = w.log
old_sleep = w.time.sleep
old_timeout = w.ASR_TIMEOUT
old_interval = w.ASR_POLL_INTERVAL
logs, calls = [], []
w.log = lambda m: logs.append(m)
w.time.sleep = lambda s: None
w.ASR_TIMEOUT = 30
w.ASR_POLL_INTERVAL = 0
final = {"result": {"text": "火山稿"}}
try:
    seq = [Resp("20000000"), Resp("20000001"), Resp("20000000", final)]

    def post(url, headers=None, json=None, timeout=None):
        calls.append((url, headers, json))
        return seq.pop(0)

    w.requests.post = post
    got = w._volc_transcribe(audio_path, new_cfg)
    ok(got == final, "轮询到 20000000 才返回")
    ok(len(calls) == 3, "submit 1 次 + query 2 次")
    ok(calls[0][0] == w.VOLC_ASR_SUBMIT and calls[1][0] == w.VOLC_ASR_QUERY,
       "提交/查询走各自接口")
    body = calls[0][2]
    ok(body["request"]["model_name"] == "bigmodel", "模型名 bigmodel")
    ok(body["request"]["enable_speaker_info"] is True and
       body["request"]["show_utterances"] is True, "说话人分离两个开关都开")
    ok(body["request"]["ssd_version"] == "300", "长会议用声纹匹配版")
    ok("VOLC-NEW-KEY" not in str(body), "请求体不含密钥")
    ok(all("VOLC-NEW-KEY" not in m for m in logs), "日志不打印密钥")
    ok(calls[2][2] == {}, "query 空 JSON body")

    # 服务端不认本地直传 → 明确要公网 URL
    w.requests.post = lambda url, headers=None, json=None, timeout=None: Resp("45000001")
    try:
        w._volc_transcribe(audio_path, new_cfg)
        ok(False, "45000001 应抛 VolcNeedsPublicUrl")
    except w.VolcNeedsPublicUrl:
        ok(True, "45000001 转成「需要公网音频 URL」")

    # 其它错误码 → 普通异常，带出错误码方便排障
    w.requests.post = lambda url, headers=None, json=None, timeout=None: Resp(
        "55000031", msg="服务繁忙")
    try:
        w._volc_transcribe(audio_path, new_cfg)
        ok(False, "55000031 应抛错")
    except RuntimeError as e:
        ok("55000031" in str(e), "错误信息带火山错误码")
finally:
    w.requests.post = old_post
    w.log = old_log
    w.time.sleep = old_sleep
    w.ASR_TIMEOUT = old_timeout
    w.ASR_POLL_INTERVAL = old_interval
    w.VOLC_INLINE_MAX_MB = old_max

print("=== 6. 结果 JSON → 带时间戳与说话人的文本 ===")
data = {"result": {"utterances": [
    {"text": "先说这个。", "start_time": 0,
     "additions": {"speaker": "1"}},
    {"text": "接着说。", "start_time": 1200,
     "additions": {"speaker": "1"}},
    {"text": "我补充。", "start_time": 65000,
     "additions": {"speaker": "2"}},
]}}
t = w._volc_result_to_text(data)
ok("[00:00] 说话人1：先说这个。接着说。" in t, "同一个人连续分句合并")
ok("[01:05] 说话人2：我补充。" in t, "换人另起一行，时间戳为分句起点")
ok(len(t.splitlines()) == 2, "输出两行")
ok(w._volc_result_to_text({"result": [{"text": "list 形态"}]}) == "list 形态",
   "result 是 list 时也能解析")
ok(w._volc_result_to_text({"result": {"text": "只有全文",
                                      "utterances": []}}) == "只有全文",
   "没有分句时回落全文")
ok(w._volc_result_to_text({}) == "", "空结果返回空串，由上层判空")
ok(w._volc_result_to_text({"result": {"utterances": [
    {"text": "A", "start_time": 0, "speaker": "3"}]}}).startswith("[00:00] 说话人3"),
   "speaker 在顶层而不是 additions 时也能读")

print("=== 7. transcribe_audio：主路径 + 自动回退，不吞件 ===")
old_provider = w.load_asr_provider
old_bkey = w.load_bailian_key
old_vcfg = w.load_volc_asr_cfg
old_vt = w._volc_transcribe
old_vr = w._volc_result_to_text
old_bt = w._bailian_transcribe
old_br = w._transcript_to_text
old_log = w.log
old_notify = w.notify
old_move = w._move_manual
old_cache = w.TRANSCRIPT_DIR
old_inbox = w.INBOX
logs, notices, moved = [], [], []
w.log = lambda m: logs.append(m)
w.notify = lambda *a: notices.append(a)
w._move_manual = lambda p, r: moved.append((p, r))
w.TRANSCRIPT_DIR = os.path.join(tmpdir, "缓存")
w.INBOX = tmpdir
os.makedirs(w.TRANSCRIPT_DIR, exist_ok=True)
w.load_asr_provider = lambda: "volcengine"
w.load_bailian_key = lambda: "BL-TEST-KEY"
w.load_volc_asr_cfg = lambda: new_cfg
w._volc_transcribe = lambda p, c: {"result": {"text": "火山稿"}}
w._volc_result_to_text = lambda d: d["result"]["text"]
w._bailian_transcribe = lambda p, k: {"transcripts": []}
w._transcript_to_text = lambda d: "百炼回退稿"
# 录音重发去重：注入假模块，避免读真实台账
fake_dedup = types.ModuleType("audio_dedup")
fake_dedup.cached_transcript = lambda p: None
sys.modules["audio_dedup"] = fake_dedup
try:
    p = os.path.join(tmpdir, "第1份.m4a")
    with io.open(p, "wb") as f:
        f.write(b"1")
    ok(w.transcribe_audio(p) == "火山稿", "有火山 key 时走火山")
    ok(any("火山 Seed-ASR 2.0" in m for m in logs), "日志写明走了火山")

    logs.clear()
    w._volc_transcribe = lambda p, c: (_ for _ in ()).throw(
        RuntimeError("火山挂了"))
    p2 = os.path.join(tmpdir, "第2份.m4a")
    with io.open(p2, "wb") as f:
        f.write(b"2")
    ok(w.transcribe_audio(p2) == "百炼回退稿", "火山失败自动回退百炼")
    ok(any("自动回退百炼" in m for m in logs), "日志写明回退原因")
    ok(not notices, "回退成功不弹失败通知")

    logs.clear()
    w.load_volc_asr_cfg = lambda: None
    p3 = os.path.join(tmpdir, "第3份.m4a")
    with io.open(p3, "wb") as f:
        f.write(b"3")
    ok(w.transcribe_audio(p3) == "百炼回退稿", "火山 key 未填自动回退百炼")
    ok(any("key 未配置" in m for m in logs), "日志写明 key 未配置")

    logs.clear()
    w.load_asr_provider = lambda: "bailian"
    p4 = os.path.join(tmpdir, "第4份.m4a")
    with io.open(p4, "wb") as f:
        f.write(b"4")
    ok(w.transcribe_audio(p4) == "百炼回退稿", "配置成 bailian 时直接走百炼")
finally:
    w.load_asr_provider = old_provider
    w.load_bailian_key = old_bkey
    w.load_volc_asr_cfg = old_vcfg
    w._volc_transcribe = old_vt
    w._volc_result_to_text = old_vr
    w._bailian_transcribe = old_bt
    w._transcript_to_text = old_br
    w.log = old_log
    w.notify = old_notify
    w._move_manual = old_move
    w.TRANSCRIPT_DIR = old_cache
    w.INBOX = old_inbox

# 清理测试临时目录
try:
    for fn in os.listdir(tmpdir):
        fp = os.path.join(tmpdir, fn)
        if os.path.isfile(fp):
            os.remove(fp)
        elif os.path.isdir(fp):
            for sub in os.listdir(fp):
                os.remove(os.path.join(fp, sub))
            os.rmdir(fp)
    os.rmdir(tmpdir)
except OSError:
    pass

print("\n全部通过：%d 项，失败 %d 项\n" % (PASS[0], FAIL[0]))
if FAIL[0]:
    sys.exit(1)
