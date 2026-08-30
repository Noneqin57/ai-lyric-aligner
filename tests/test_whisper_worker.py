# -*- coding: utf-8 -*-
"""run_inference_task 的终结消息协议测试。

不变量：每个任务必须且只能向 result_queue 回一条二元组。漏发会让主进程的
QTimer 空转（子进程还活着，decide_worker_recovery 不会触发，is_running_task
保持 True 挡住下一次 start_task），UI 卡在"运行中"直到重启。

core/whisper_worker.py 顶层硬 import torch / stable_whisper 且无守卫，
CI 不装这两个包，因此整个文件跳过而非收集失败。
"""
import pytest

pytest.importorskip("torch")
pytest.importorskip("stable_whisper")

from core.whisper_worker import run_inference_task
from core.worker_types import WorkerArgs


class _Queue:
    """multiprocessing.Queue 替身：被测代码只调用 put()。"""

    def __init__(self):
        self.items = []

    def put(self, item):
        self.items.append(item)


class _Event:
    """multiprocessing.Event 替身：被测代码只调用 is_set()。"""

    def __init__(self, is_set=False):
        self._set = is_set

    def is_set(self):
        return self._set


def _make_args():
    return WorkerArgs(
        audio_path="nonexistent.mp3",
        model_size="tiny",
        language="zh",
        ref_text="",
        lrc_parser_data={"headers": [], "lines_text": [], "translations": {}},
        time_offset=0.0,
        initial_prompt_input="",
    )


@pytest.fixture
def failing_makedirs(monkeypatch):
    """让 run_inference_task 在产出任何结果之前抛异常。"""
    import core.whisper_worker as ww

    def _boom(*args, **kwargs):
        raise OSError("disk gone")

    monkeypatch.setattr(ww.os, "makedirs", _boom)


def test_exception_during_stop_still_emits_terminal_message(failing_makedirs):
    """停止期间抛出的异常也必须回一条终结消息，否则 UI 永久卡死。"""
    result_q, progress_q = _Queue(), _Queue()

    run_inference_task(_make_args(), result_q, progress_q, _Event(is_set=True))

    assert result_q.items == [("aborted", None)]


def test_exception_without_stop_emits_error(failing_makedirs):
    """非停止状态下的异常照常回 error，并带上原始异常信息。"""
    result_q, progress_q = _Queue(), _Queue()

    run_inference_task(_make_args(), result_q, progress_q, _Event(is_set=False))

    assert len(result_q.items) == 1
    kind, payload = result_q.items[0]
    assert kind == "error"
    assert "disk gone" in payload
