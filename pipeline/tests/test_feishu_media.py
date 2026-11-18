# -*- coding: utf-8 -*-
"""飞书 Claw 语音缓存接管单测（2026-11-18）

不碰生产目录：monkeypatch watcher 的缓存/投递/台账三个常量到临时目录。
覆盖：首次运行不翻旧账 / 新音频自动接管 / 不重复搬 / 超期不碰 / 非音频忽略。
"""
import json
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
# 生产目录 watcher.py 与本脚本同级；仓库快照里本脚本在 tests/ 下、watcher.py 在上一级
for _d in (HERE, os.path.dirname(HERE)):
    if os.path.isfile(os.path.join(_d, "watcher.py")):
        sys.path.insert(0, _d)
        break
import watcher  # noqa: E402

watcher.log = lambda *a, **k: None  # 不写生产 watcher.log

TMP = tempfile.mkdtemp(prefix="feishu_media_test_")
MEDIA = os.path.join(TMP, "feishu-media")
REC = os.path.join(TMP, "录音投递")
LEDGER = os.path.join(TMP, "ledger.json")
os.makedirs(MEDIA)
os.makedirs(REC)
watcher.FEISHU_MEDIA_DIR = MEDIA
watcher.FEISHU_MEDIA_LEDGER = LEDGER
watcher.RECORDER_INBOX = REC


def touch(name, age_sec=0, content=b"fake-m4a"):
    p = os.path.join(MEDIA, name)
    with open(p, "wb") as f:
        f.write(content)
    t = time.time() - age_sec
    os.utime(p, (t, t))
    return p


def run():
    watcher.pull_from_feishu_media()


def ledger():
    return json.load(open(LEDGER, encoding="utf-8")) if os.path.isfile(LEDGER) else {}


try:
    # 1) 首次运行：现存文件只登记，不搬运（不翻 09:35 那种旧账）
    touch("old.m4a", age_sec=3 * 3600)
    touch("notes.txt")
    run()
    assert not os.listdir(REC), "首次运行不该把现存音频搬进录音投递"
    assert len(ledger()) == 1, f"只登记音频，txt 不算：{ledger()}"
    assert not any("notes.txt" in k for k in ledger()), "非音频文件不该进台账"

    # 2) 重复运行：老文件不重复登记，也不搬
    run()
    assert not os.listdir(REC), "重复运行不该搬老文件"
    assert len(ledger()) == 1, "重复运行不该改台账"

    # 3) 新音频：自动接管到录音投递，原件保留
    touch("new.m4a")
    run()
    got = os.listdir(REC)
    assert len(got) == 1 and got[0].startswith("飞书_") and got[0].endswith("new.m4a"), \
        f"新音频没被接管：{got}"
    assert os.path.isfile(os.path.join(MEDIA, "new.m4a")), "原件不该删除"

    # 4) 再跑一次：同一份不重复搬
    run()
    assert len(os.listdir(REC)) == 1, "同一份音频被重复接管了"

    # 5) 超期音频：只标记跳过，不接管
    touch("tooold.m4a", age_sec=48 * 3600)
    run()
    assert len(os.listdir(REC)) == 1, "超过 24h 的缓存不该接管"
    assert any("tooold.m4a" in k and "skipped" in str(v) for k, v in ledger().items()), \
        "超期文件应留痕说明为什么没接管"

    print("FEISHU_MEDIA_OK：首次不翻旧账 / 新音频接管 / 去重 / 超期跳过 / 非音频忽略")
finally:
    shutil.rmtree(TMP, ignore_errors=True)
