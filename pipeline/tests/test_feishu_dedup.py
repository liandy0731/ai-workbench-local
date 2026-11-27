# -*- coding: utf-8 -*-
"""飞书收件录音内容去重单测（2026-11-24 需求方要求）

不碰生产目录：monkeypatch feishu_link 的落盘目录与指纹台账到临时目录。
覆盖：相同内容换名重发拦截 / 不落盘 / 不同内容照常收 / 非音频不受影响 /
台账损坏不吞件。
"""
import json
import os
import shutil
import sys
import tempfile
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
for _d in (HERE, os.path.dirname(HERE)):
    if os.path.isfile(os.path.join(_d, "watcher.py")):
        sys.path.insert(0, _d)
        break
import watcher  # noqa: E402

watcher.log = lambda *a, **k: None
import feishu_link  # noqa: E402

TMP = tempfile.mkdtemp(prefix="feishu_dedup_test_")
RAW = os.path.join(TMP, "_原始")
os.makedirs(RAW)
feishu_link.CLAW_RAW_INBOX = RAW
LEDGER = os.path.join(TMP, "ledger.json")
feishu_link.AUDIO_FP_LEDGER = LEDGER


def fake_download(data, name, message_id="msg-1"):
    resp = mock.MagicMock()
    resp.success.return_value = True
    resp.code = 0
    resp.msg = ""
    resp.file_name = name
    resp.file.read.return_value = data
    api = mock.MagicMock()
    api.im.v1.message_resource.get.return_value = resp
    with mock.patch.object(feishu_link, "_api", return_value=api), \
            mock.patch("lark_oapi.api.im.v1.GetMessageResourceRequest"):
        return feishu_link._download_resource(message_id, "file-key", "file", name)


def ledger():
    with open(LEDGER, encoding="utf-8") as f:
        return json.load(f)


def check_first_audio():
    path, err, dup = fake_download(b"same-audio-bytes", "a.m4a")
    assert path and not err and dup is None, (path, err, dup)
    assert os.path.isfile(path)
    assert len(ledger()) == 1
    assert ledger()[list(ledger())[0]]["name"] == "a.m4a"
    print("OK 首次录音落盘并登记指纹")


def check_same_content_renamed():
    before = len(os.listdir(RAW))
    path, err, dup = fake_download(b"same-audio-bytes", "完全不一样的名字.m4a", "msg-2")
    assert path is None and err == "" and dup, (path, err, dup)
    assert len(os.listdir(RAW)) == before, "重复录音不应落盘"
    assert dup["message_id"] == "msg-1" and dup["name"] == "a.m4a"
    assert len(ledger()) == 1
    print("OK 内容相同换名重发：拦截，不落盘，回执带首次信息")


def check_different_content():
    before = len(os.listdir(RAW))
    path, err, dup = fake_download(b"other-audio-bytes", "b.m4a", "msg-3")
    assert path and not err and dup is None
    assert len(os.listdir(RAW)) == before + 1
    assert len(ledger()) == 2
    print("OK 不同内容照常落盘入库")


def check_same_name_different_content():
    before = len(os.listdir(RAW))
    path, err, dup = fake_download(b"third-audio-bytes", "a.m4a", "msg-4")
    assert path and dup is None
    assert len(os.listdir(RAW)) == before + 1
    print("OK 同名不同内容不误拦（按内容判定，不看文件名）")


def check_non_audio():
    before = len(os.listdir(RAW))
    path, err, dup = fake_download(b"same-audio-bytes", "a.pdf", "msg-5")
    assert path and dup is None
    assert len(os.listdir(RAW)) == before + 1
    assert len(ledger()) == 3
    print("OK 非音频（PDF）不受去重影响")


def check_broken_ledger():
    with open(LEDGER, "w", encoding="utf-8") as f:
        f.write("{坏掉的 json")
    before = len(os.listdir(RAW))
    path, err, dup = fake_download(b"brand-new-audio", "c.m4a", "msg-6")
    assert path and dup is None, "台账坏了也必须放行，不吞件"
    assert len(os.listdir(RAW)) == before + 1
    print("OK 台账损坏时按新录音放行，不吞件")


def main():
    try:
        check_first_audio()
        check_same_content_renamed()
        check_different_content()
        check_same_name_different_content()
        check_non_audio()
        check_broken_ledger()
        print("ALL PASS 6/6")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    main()
