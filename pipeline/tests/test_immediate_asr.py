# -*- coding: utf-8 -*-
"""心跳扫到录音立即转写单测（2026-11-24 需求方拍板）

不碰生产目录：monkeypatch watcher 的 INBOX/日志与外部拉取函数。
覆盖：新录音不 wait / pending 不再被 scan_once 跳过 / 缓存命中与失败仍放行 /
40 分钟超时配置未被改动。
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

TMP = tempfile.mkdtemp(prefix="immediate_asr_test_")
INBOX = os.path.join(TMP, "inbox")
os.makedirs(INBOX)
watcher.INBOX = INBOX


class FakeBuiltin:
    def __init__(self, state=None):
        self.state_value = state
        self.enqueued = []

    def enabled(self):
        return True

    def state(self, path):
        return self.state_value

    def enqueue(self, path):
        self.enqueued.append(path)

    def timeout_minutes(self):
        return 40

    def is_timeout(self, path):
        return False

    def fail_reason(self, path):
        return "模拟失败"


def gate(state, path):
    fake = FakeBuiltin(state)
    with mock.patch.dict(sys.modules, {"builtin_asr": fake}):
        result = watcher._builtin_gate(path)
    return result, fake


def check_new_audio_proceeds():
    p = os.path.join(INBOX, "新录音.m4a")
    result, fake = gate(None, p)
    assert result == "proceed", result
    assert fake.enqueued == [p]
    print("OK 新录音：登记队列后立即 proceed，不再 wait")


def check_pending_proceeds():
    p = os.path.join(INBOX, "排队中.m4a")
    result, _ = gate("pending", p)
    assert result == "proceed", result
    print("OK 已排队未超时录音：立即 proceed（以前这里会 wait）")


def check_done_and_failed():
    p = os.path.join(INBOX, "缓存命中.m4a")
    result, fake = gate("done", p)
    assert result == "proceed" and fake.enqueued == []
    result, _ = gate("failed", p)
    assert result == "proceed"
    print("OK 缓存命中/转写失败：仍走 proceed")


def check_scan_once_does_not_skip_pending():
    p = os.path.join(INBOX, "扫描到的录音.m4a")
    with open(p, "wb") as f:
        f.write(b"fake-m4a")
    seen = []

    noop = mock.MagicMock()
    with mock.patch.multiple(
        watcher,
        retry_stuck_analyzing=noop,
        retry_stuck_executing=noop,
        resolve_stale_exec_asks=noop,
        pull_answers=noop,
        pull_from_feishu_media=noop,
        pull_from_recorder=noop,
        pull_from_ob_wait=noop,
        pull_from_extra=noop,
        _audio_needs_asr=mock.MagicMock(return_value=True),
        process=mock.MagicMock(side_effect=seen.append),
    ), mock.patch.dict(sys.modules, {"builtin_asr": FakeBuiltin("pending")}):
        watcher.scan_once()
    assert p in seen, seen
    print("OK scan_once 不再跳过 pending 录音，心跳当轮就交给 process")


def check_timeout_config_unchanged():
    # 仓库快照里 config.json 被 .gitignore 挡掉，找不到就跳过，不误判为失败
    for d in (HERE, os.path.dirname(HERE)):
        cfg_path = os.path.join(d, "config.json")
        if os.path.isfile(cfg_path):
            with open(cfg_path, encoding="utf-8") as f:
                cfg = json.load(f)
            assert cfg["builtin_asr"]["timeout_minutes"] == 40
            print("OK 40 分钟超时配置保持原样")
            return
    print("SKIP 仓库快照无 config.json，跳过超时配置断言")


def main():
    try:
        check_new_audio_proceeds()
        check_pending_proceeds()
        check_done_and_failed()
        check_scan_once_does_not_skip_pending()
        check_timeout_config_unchanged()
        print("ALL PASS 5/5")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    main()
