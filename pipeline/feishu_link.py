#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""飞书长连接守护（阶段2 双向通道的「进」方向）

接收老黄在飞书群 @机器人 / 机器人单聊里发的消息，落进需求答复通道：
  D:\WorkBuddy\Claw\需求答复\feishu_<时间戳>.md，第一行「REQ编号|动作|内容」

解析规则（自然语言兼容）：
  - 消息含 REQ-xxxxxxxx-xxxxxx 编号：
      含「驳回」→ 评审驳回；含「批阅」→ 批阅意见 / 批阅可以；
      含「通过」→ 评审通过（含「自己」→self，含 dsh/codex/workbuddy → 指定执行器）；否则 → 回答
  - 消息不含编号 → 自动挂到最近一个「asking」状态的会话，作为回答
由 watcher.py 以守护线程拉起，随心跳共存亡；本文件也可单独运行调试。
"""
import hashlib
import json
import os
import re
import sys
import threading
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import watcher
SESSION_DIR = os.path.join(BASE, "需求会话")
ANSWER_DIR = r"D:\WorkBuddy\Claw\需求答复"

import lark_oapi as lark
from lark_oapi.api.im.v1 import P2ImMessageReceiveV1


def _cfg():
    with open(os.path.join(BASE, "config.json"), encoding="utf-8") as f:
        return json.load(f)

def _latest_asking():
    best = None
    if not os.path.isdir(SESSION_DIR):
        return None
    for fn in os.listdir(SESSION_DIR):
        if not fn.endswith(".json"):
            continue
        try:
            s = json.load(open(os.path.join(SESSION_DIR, fn), encoding="utf-8"))
        except Exception:
            continue
        if s.get("status") == "asking":
            if best is None or s.get("updated_at", "") > best.get("updated_at", ""):
                best = s
    return best


def _all_sessions():
    out = []
    if not os.path.isdir(SESSION_DIR):
        return out
    for fn in os.listdir(SESSION_DIR):
        if not fn.endswith(".json"):
            continue
        try:
            out.append(json.load(open(os.path.join(SESSION_DIR, fn), encoding="utf-8")))
        except Exception:
            continue
    return out


def _session_title(req_id):
    for s in _all_sessions():
        if s.get("id") == req_id:
            return s.get("title") or ""
    return ""


def _drop(req_id, action, content):
    """落一条指令进需求答复通道，watcher 下一轮扫描接管"""
    os.makedirs(ANSWER_DIR, exist_ok=True)
    name = f"feishu_{datetime.now().strftime('%Y%m%d%H%M%S')}.md"
    with open(os.path.join(ANSWER_DIR, name), "w", encoding="utf-8") as f:
        f.write(f"{req_id}|{action}|{content}\n")


_api_client = None

CHAT_ID_FILE = os.path.join(BASE, "last_group_chat_id.txt")
# 工作台待办卡片（只读，用于「在吗」等无指令消息的在线回执）
WORKBENCH_PENDING = r"D:\WorkBuddy\个人工作台\workbench\pending_review.json"


def _remember_chat(chat_id):
    """记下需求群 chat_id，供文件推送用（webhook 发不了文件，得走应用 bot）"""
    if not chat_id:
        return
    try:
        cur = last_group_chat_id()
        if cur != chat_id:
            with open(CHAT_ID_FILE, "w", encoding="utf-8") as f:
                f.write(chat_id)
    except Exception:
        pass


def last_group_chat_id():
    try:
        return open(CHAT_ID_FILE, encoding="utf-8").read().strip()
    except Exception:
        return ""


def _ensure_chat_id():
    """优先用记住的 chat_id；没有就按群名「需求管家」查一次"""
    cid = last_group_chat_id()
    if cid:
        return cid
    try:
        from lark_oapi.api.im.v1 import ListChatRequest
        resp = _api().im.v1.chat.list(
            ListChatRequest.builder().page_size(50).build())
        if resp.success():
            for item in (resp.data.items or []):
                if "需求管家" in (item.name or ""):
                    _remember_chat(item.chat_id)
                    return item.chat_id
        else:
            watcher.log(f"[feishu_link] 查群列表失败：{resp.code} {resp.msg}")
    except Exception as e:
        watcher.log(f"[feishu_link] 查群列表异常：{e}")
    return ""


def push_file(filepath):
    """把本地文件上传飞书并发到需求群。返回 True/False"""
    try:
        from lark_oapi.api.im.v1 import (CreateFileRequest, CreateFileRequestBody,
                                         CreateMessageRequest,
                                         CreateMessageRequestBody)
        if not os.path.isfile(filepath):
            return False
        chat_id = _ensure_chat_id()
        if not chat_id:
            watcher.log("[feishu_link] 文件推送失败：没找到需求群 chat_id")
            return False
        up = _api().im.v1.file.create(
            CreateFileRequest.builder()
            .request_body(CreateFileRequestBody.builder()
                          .file_type("stream")
                          .file_name(os.path.basename(filepath))
                          .file(open(filepath, "rb"))
                          .build())
            .build())
        if not (up.success() and up.data and up.data.file_key):
            watcher.log(f"[feishu_link] 文件上传失败：{up.code} {up.msg}")
            return False
        msg = _api().im.v1.message.create(
            CreateMessageRequest.builder()
            .receive_id_type("chat_id")
            .request_body(CreateMessageRequestBody.builder()
                          .receive_id(chat_id)
                          .msg_type("file")
                          .content(json.dumps({"file_key": up.data.file_key}))
                          .build())
            .build())
        if not msg.success():
            watcher.log(f"[feishu_link] 文件消息发送失败：{msg.code} {msg.msg}")
            return False
        return True
    except Exception as e:
        watcher.log(f"[feishu_link] 文件推送异常：{e}")
        return False


def _api():
    """飞书 API 客户端（发回复消息用，懒加载）"""
    global _api_client
    if _api_client is None:
        cfg = _cfg()
        _api_client = (lark.Client.builder()
                       .app_id(cfg["feishu_app_id"])
                       .app_secret(cfg["feishu_app_secret"])
                       .build())
    return _api_client


# 飞书收到的文件/图片，落到微信 claw 共用的 _原始 目录，
# watcher.pull_from_extra 下一轮会自动 read_text（PDF 抽正文 / 图片 OCR）并入库。
CLAW_RAW_INBOX = r"D:\WorkBuddy\Claw\inbox\待归属\_原始"

# 录音内容指纹台账（2026-11-24 老黄要求）：完全相同的录音不重复落盘、不进转写队列。
# 按内容 MD5 判定，与文件名无关；只对音频生效，PDF/图片仍按原逻辑处理。
AUDIO_FP_LEDGER = os.path.join(BASE, "_飞书录音指纹.json")
_fp_lock = threading.Lock()


def _load_audio_ledger():
    try:
        with open(AUDIO_FP_LEDGER, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_audio_ledger(ledger):
    tmp = AUDIO_FP_LEDGER + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(ledger, f, ensure_ascii=False, indent=2)
    os.replace(tmp, AUDIO_FP_LEDGER)


def _dup_audio(data, safe, message_id):
    """返回重复记录 dict（已发过）；新音频顺手登记并返回 None。台账异常一律放行，不吞件。"""
    if not str(safe).lower().endswith(watcher.AUDIO_EXT):
        return None
    try:
        md5 = hashlib.md5(data).hexdigest()
        with _fp_lock:
            ledger = _load_audio_ledger()
            hit = ledger.get(md5)
            if hit:
                return hit
            ledger[md5] = {
                "name": safe,
                "first_seen": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "message_id": message_id or "",
            }
            _save_audio_ledger(ledger)
    except Exception as e:
        watcher.log(f"[feishu_link] 录音指纹台账异常（按新录音放行）：{e}")
    return None


def _download_resource(message_id, file_key, rtype, filename):
    """下载飞书消息里的文件/图片 → 素材库 _原始 目录。返回 (落盘路径, 错误, 重复记录)"""
    from lark_oapi.api.im.v1 import GetMessageResourceRequest
    try:
        req = (GetMessageResourceRequest.builder()
               .message_id(message_id).file_key(file_key).type(rtype).build())
        resp = _api().im.v1.message_resource.get(req)
        if not resp.success():
            return None, f"{resp.code} {resp.msg}"[:200], None
        data = None
        if getattr(resp, "file", None) is not None:
            try:
                data = resp.file.read()
            except Exception:
                data = None
        if not data:
            data = getattr(getattr(resp, "raw", None), "content", None)
        if not data:
            return None, "接口返回空文件", None
        name = getattr(resp, "file_name", None) or filename or "附件"
        safe = re.sub(r'[\\/:*?"<>|\r\n]', "_", os.path.basename(str(name)))[:120]
        # 图片消息常没有文件名；没有可识别后缀会被 read_text 当二进制丢进 _待人工
        if not safe.lower().endswith(watcher.SUPPORTED_EXT):
            safe += ".jpg" if rtype == "image" else ".pdf"
        dup = _dup_audio(data, safe, message_id)
        if dup:
            watcher.log(f"[feishu_link] 重复录音已拦截（不落盘/不排队）：{safe}｜"
                        f"首次 {dup.get('first_seen')}｜首次消息 {dup.get('message_id')}")
            return None, "", dup
        os.makedirs(CLAW_RAW_INBOX, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        path = os.path.join(CLAW_RAW_INBOX, f"{stamp}_{safe}")
        # 同一秒收到同名但内容不同的附件，不能互相覆盖
        if os.path.exists(path):
            n = 2
            while os.path.exists(os.path.join(CLAW_RAW_INBOX, f"{stamp}_{n}_{safe}")):
                n += 1
            path = os.path.join(CLAW_RAW_INBOX, f"{stamp}_{n}_{safe}")
        with open(path, "wb") as f:
            f.write(data)
        watcher.log(f"[feishu_link] 飞书附件已落盘：{os.path.basename(path)}（{len(data)} 字节）")
        return path, "", None
    except Exception as e:
        return None, str(e)[:200], None


def _reply(text, chat_type="p2p", chat_id=None, open_id=None):
    """回执：群消息回群里，私聊回私聊（从哪来回哪去）"""
    try:
        from lark_oapi.api.im.v1 import CreateMessageRequest, CreateMessageRequestBody
        if chat_type == "group" and chat_id:
            rid_type, rid = "chat_id", chat_id
            _remember_chat(chat_id)
        elif open_id:
            rid_type, rid = "open_id", open_id
        else:
            return
        req = (CreateMessageRequest.builder()
               .receive_id_type(rid_type)
               .request_body(CreateMessageRequestBody.builder()
                             .receive_id(rid)
                             .msg_type("text")
                             .content(json.dumps({"text": text}, ensure_ascii=False))
                             .build())
               .build())
        resp = _api().im.v1.message.create(req)
        if not resp.success():
            watcher.log(f"[feishu_link] 回复失败：{resp.code} {resp.msg}")
    except Exception as e:
        watcher.log(f"[feishu_link] 回复异常：{e}")


def _classify(text):
    """把自然语言消息解析成 (req_id, action, content)"""
    m = re.search(r"REQ-\d{8}-\d{6}", text)
    if m:
        req_id = m.group(0)
        rest = text.replace(req_id, "").strip()
        rest = re.sub(r"^(评审通过|评审驳回|批阅可以|批阅意见|回答)[:：,，、\s]*", "", rest).strip()
        low = text.lower()
        # 2026-11-11 两段式分流：进门判定 / 执行追问回答，必须在「回答」兜底之前截住，
        # 否则会被当成普通回答喂回需求分析（之前出过「批阅两字被喂给无关需求」的事故）。
        if re.match(r"^\s*执行(?:追问)?(?:的)?回答\s*[:：,，]?", rest):
            body = re.sub(r"^\s*执行(?:追问)?(?:的)?回答\s*[:：,，]?\s*", "", rest)
            return req_id, "执行回答", body
        # 2026-11-11 17:1x 铁律：一切素材先出纪要再分流。
        # 旧简码「归档出纪要 / 转需求 / 直接归档」都并回「先出纪要」，
        # 转需求/归档/落事项在分流卡上逐条定；出稿形态按用词猜（总结/摘要→summary）。
        if re.search(r"(出纪要|只要纪要|归档留存|直接归档|出份?总结|归档)", rest):
            doc = "summary" if re.search(r"(总结|摘要)", rest) else "minutes"
            return req_id, "进门判定", f"digest|{doc}"
        if re.search(r"(转需求|转为需求|提取需求|要做需求|按需求处理)", rest):
            return req_id, "进门判定", "digest|minutes"
        if "驳回" in text:
            return req_id, "评审驳回", ""
        if "批阅" in text:
            if re.search(r"批阅.{0,6}(可以|通过|没问题)", text):
                return req_id, "批阅可以", ""
            return req_id, "批阅意见", rest
        if "通过" in text:
            # 分工四分类：自己(人工) / AI(codex|dsh|workbuddy) / 分给X(同事)
            if re.search(r"(自己|本人|人工|手工|self)", text):
                assign = "self"
            elif re.search(r"(ai做|让ai|用ai|codex|dsh|workbuddy|\bai\b)", low):
                assign = "ai"
            else:
                mm = re.search(r"分给?([\u4e00-\u9fa5A-Za-z0-9]{2,6})", rest)
                assign = mm.group(1) if mm else None
            executor = ("workbuddy" if "workbuddy" in low
                        else "dsh" if "dsh" in low else "codex")
            # 「通过，让AI做，归 GEO」→ 项目名随指令带下来；没带就留空，
            # 回工作台一键补，不阻塞流程（老黄 2026-11-11 要求）。
            try:
                import project_bridge
                proj = project_bridge.from_feishu(rest)
            except Exception:
                proj = ""
            return req_id, "评审通过", f"{assign or '待定'}|{executor}|{proj}"
        return req_id, "回答", rest
    # 疑问/吐槽拦截：明显在问流程的消息（如「怎么评审」「去哪看产出」）
    # 不是回答，不挂到追问会话，直接答疑，避免被 agent 当回答吃掉
    if re.search(r"(怎么|如何|去哪|在哪|哪里).{0,10}(评审|看|找|审)|"
                 r"(产出物|需求稿|交付).{0,6}(在哪|去哪|怎么.{0,4}看)|"
                 r"怎么评审|如何评审|怎么批阅", text):
        _reply("评审不用去别处：需求稿就绪时会把全文直接推到本群，"
               "看完在群里回复「REQ编号 通过，让AI做（codex/dsh/workbuddy） / 我自己做 / 分给某人」即可。"
               "执行完成后产出文件路径也会推到群里。", chat_type, chat_id, open_id)
        watcher.log(f"[feishu_link] 疑问消息已答疑，不转 agent：{text[:50]}")
        return
    # 动作词拦截：纯「批阅/评审/通过」类短消息（无编号）多半是想批阅某条需求，
    # 绝不能当回答喂给最近追问的会话（实测「批阅」两字被喂给无关需求）
    if re.fullmatch(r"(批阅|评审|审核|验收|通过|驳回|不行)[可以呢啊呀！!]{0,2}",
                    text.strip()):
        ready = [s for s in _all_sessions() if s.get("status") in ("待批阅", "ready")]
        lines = "\n".join(f"{s['id']}｜{s.get('title', '')}（{s.get('status')}）"
                          for s in ready[:8])
        _reply(f"你想批阅/评审哪条？请带编号发，如「REQ-xxx 批阅可以」或「REQ-xxx 批阅意见：…」。\n"
               f"当前待处理：\n{lines or '（无）'}", chat_type, chat_id, open_id)
        watcher.log(f"[feishu_link] 纯动作词消息已反问，不转 agent：{text[:30]}")
        return
    s = _latest_asking()
    if s:
        return s["id"], "回答", text
    return None, None, None


def _status_reply():
    """无指令消息（如「在吗」）的在线回执：一眼看出长连接通没通 + 当前待办。

    只读，不写台账、不落指令；数据读不到就如实说明，绝不编数字。
    文本带「【流水线】」前缀，会被回声过滤拦住，机器人不会对自己的回执再回一次。
    """
    now = datetime.now().strftime("%m-%d %H:%M")
    lines = [f"【流水线】✅ 在线｜飞书长连接正常｜{now}"]
    # 口径同工作台 dashboard.html 的 tabOf：req_ask=追问 / approval=待阅 / 其余=待审
    try:
        with open(WORKBENCH_PENDING, encoding="utf-8") as f:
            items = (json.load(f).get("items") or [])
        pend = [x for x in items if x.get("status") == "pending"]
        ask = sum(1 for x in pend if x.get("kind") == "req_ask")
        read = sum(1 for x in pend if x.get("kind") == "approval")
        review = len(pend) - ask - read
        lines.append(f"当前待办 {len(pend)} 条：追问 {ask} / 待审 {review} / 待阅 {read}")
    except Exception as e:
        lines.append(f"当前待办：工作台数据暂不可读（{type(e).__name__}）")
    # 工作台卡片批阅后会销卡，需求会话仍可能留在流程中；两个口径分开列，不混算
    try:
        active = [s for s in _all_sessions()
                  if s.get("status") in ("asking", "ready", "待批阅",
                                        "executing", "self_review")]
        if active:
            by = {}
            for s in active:
                k = s.get("status") or "未知"
                by[k] = by.get(k, 0) + 1
            lines.append(f"需求流程中 {len(active)} 条：" +
                         " / ".join(f"{k} {v}" for k, v in sorted(by.items())))
    except Exception:
        pass
    lines.append("发「REQ编号 通过，让AI做」或把素材丢进来；纯闲聊不转给需求 agent。")
    return "\n".join(lines)


def _handle_text(text, open_id=None, sender_type="user", chat_type="p2p", chat_id=None):
    text = re.sub(r"@_user_\d+", "", text).strip()  # 去掉群@占位符
    if not text:
        return
    # 回声过滤：流水线自己的推送（webhook 机器人）绝不能被当成用户回复
    # 注意：实测回声消息里【流水线】不一定在开头（前面可能带@残留等），必须全文匹配
    if "【流水线】" in text or sender_type != "user":
        return
    # 同一批素材人工归拢：「合并 REQ-A REQ-B REQ-C」（第一个为主需求）
    if re.match(r"^\s*(合并|归拢|并到|并进)", text):
        ids = re.findall(r"REQ-\d{8}-\d{6}", text)
        if len(ids) < 2:
            _reply("合并要带至少两个 REQ 编号，第一个为主需求，如：\n"
                   "合并 REQ-20261106-124641 REQ-20261106-124345",
                   chat_type, chat_id, open_id)
            return
        try:
            import material_batch
            r = material_batch.merge_sessions(ids[0], ids[1:],
                                              why="老黄在飞书群指定合并")
            ok = sum(1 for x in r["merged"] if x.get("ok"))
            _reply(f"已把 {ok} 条需求的原始素材归拢到 {ids[0]}（批次 {r['batch_id']}）。\n"
                   f"可核对配对 {r['report']['paired']} 处；"
                   f"仍有 {r['report']['unpaired_placeholders']} 个附件占位符"
                   f"无法确认对应关系，没替你猜。\n"
                   + (f"剩余缺口：{r['new_gap'][:180]}" if r.get("new_gap")
                      else "素材缺口已全部销账。")
                   + "\n主需求已开工/待批阅，新素材只归档不改本次产出；"
                     "如需重做请发「REQ编号 批阅意见：…」。",
                   chat_type, chat_id, open_id)
        except Exception as e:
            _reply(f"合并失败：{e}", chat_type, chat_id, open_id)
            watcher.log(f"[feishu_link] 合并指令失败：{e}")
        return
    # 查询待评审清单：「哪些要评审 / 评审列表 / 待审」
    if re.search(r"(哪些.{0,6}(评审|需求)|评审列表|待审列表|要评审的)", text) and "REQ-" not in text:
        ready = [s for s in _all_sessions() if s.get("status") == "ready"]
        if ready:
            lines = "\n".join(f"{i + 1}. {s['id']}｜{s.get('title', '')}"
                              for i, s in enumerate(ready))
            _reply(open_id, f"待评审 {len(ready)} 条：\n{lines}\n\n"
                            f"回复示例：{ready[0]['id']} 通过，我自己做")
        else:
            _reply(open_id, "当前没有待评审的需求")
        watcher.log(f"[feishu_link] 已回复待评审清单（{len(ready)} 条）")
        return
    req_id, action, content = _classify(text)
    if not req_id:
        watcher.log(f"[feishu_link] 无指令消息，回在线状态：{text[:50]}")
        _reply(_status_reply(), chat_type, chat_id, open_id)
        return
    if action == "评审通过" and content.startswith("待定|"):
        _reply(f"收到 {req_id} 的通过。请说明分工：自己做 / 让AI做（codex/dsh/workbuddy） / 分给谁", chat_type, chat_id, open_id)
        return
    _drop(req_id, action, content)
    title = _session_title(req_id)
    watcher.log(f"[feishu_link] 已落指令：{req_id}|{action}|{content[:60]}")
    _reply(f"已收到，转达给需求 agent ✅\n{req_id}｜{action}\n需求：{title}",
           chat_type, chat_id, open_id)


def _on_event(data: P2ImMessageReceiveV1):
    try:
        watcher.log("[feishu_link] 收到飞书消息事件")
        msg = data.event.message
        open_id = (data.event.sender.sender_id.open_id
                   if data.event.sender and data.event.sender.sender_id else None)
        sender_type = (data.event.sender.sender_type
                       if data.event.sender else "user")
        if msg.message_type != "text":
            # 2026-11-07：以前文件/图片消息直接丢弃，老黄群里发 PDF 机器人当没看见。
            # 现在直接下载到素材库 _原始，交给 watcher 自动解析入库。
            if sender_type != "user":
                return
            try:
                c = json.loads(msg.content or "{}")
                is_img = msg.message_type == "image"
                key = c.get("image_key") if is_img else c.get("file_key")
                fname = (c.get("file_name")
                         or (f"飞书图片_{str(msg.message_id)[-8:]}.jpg" if is_img else "附件"))
                path, err, dup = "", "", None
                if key and msg.message_id:
                    path, err, dup = _download_resource(
                        msg.message_id, key, "image" if is_img else "file", fname)
                if dup:
                    _reply(
                        f"这份录音已经发过了，内容完全一样，就不再重复落盘和转写了。\n"
                        f"文件名：{dup.get('name') or fname}\n"
                        f"首次收到：{dup.get('first_seen') or '—'}\n"
                        f"若确实要重新处理，回我一句说明就行。",
                        chat_type=msg.chat_type, chat_id=msg.chat_id, open_id=open_id)
                elif path:
                    watcher.log(f"[feishu_link] 附件接入成功：{fname} → {os.path.basename(path)}")
                    _reply(
                        f"已收到「{fname}」并存进素材库。\n"
                        f"录音：先排队等内置转写，回填后自动出纪要；排队超时会自动转兜底引擎，不会丢件"
                        f"（不是心跳 5 分钟内就出结果）。\n"
                        f"PDF/图片：下一轮心跳（5 分钟内）自动解析。\n"
                        f"注意：它会单独建一条需求，暂时不会自动并到已有需求上"
                        f"（要合并跟我说一声，我来挂）。",
                        chat_type=msg.chat_type, chat_id=msg.chat_id, open_id=open_id)
                else:
                    watcher.log(f"[feishu_link] 附件未接住（{msg.message_type}）{fname}：{err}")
                    _reply(
                        f"收到「{fname}」，但这次没能把文件取下来（{err or '该消息类型暂不支持下载'}），"
                        f"正文我读不到，不会猜。可以改用微信 claw 直接发图片，或把原件放到 "
                        f"D:\\WorkBuddy\\Claw\\inbox\\<项目>\\_原始\\ 下。",
                        chat_type=msg.chat_type, chat_id=msg.chat_id, open_id=open_id)
            except Exception as e:
                watcher.log(f"[feishu_link] 附件消息处理失败：{e}")
            return
        content = json.loads(msg.content or "{}")
        text = content.get("text", "")
        _handle_text(text, open_id, sender_type, msg.chat_type, msg.chat_id)
    except Exception as e:
        watcher.log(f"[feishu_link] 事件处理异常：{e}")


def start():
    watcher.log("[feishu_link] 正在建立飞书长连接…")
    cfg = _cfg()
    # 本版本 SDK 的 ws.Client 要求传 EventDispatcherHandler 对象（不能直接传函数）
    handler = lark.EventDispatcherHandler.builder("", "") \
        .register_p2_im_message_receive_v1(_on_event) \
        .build()
    client = lark.ws.Client(cfg["feishu_app_id"], cfg["feishu_app_secret"],
                            event_handler=handler,
                            log_level=lark.LogLevel.INFO)
    client.start()  # 阻塞式长连接


if __name__ == "__main__":
    print("[feishu_link] 独立调试模式启动（Ctrl+C 退出）")
    start()

