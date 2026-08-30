# tests/ —— 测试策略与本地回归

> 面向要改这份代码的开发者。只描述现状，不含改进建议。
> 相关：[core.md](core.md) · [core-alignment.md](core-alignment.md) · [ui.md](ui.md) · [utils.md](utils.md)

---

## 1. 怎么跑

> ⚠️ **跑应用和跑测试用的是两个不同的解释器。**

| 用途 | 解释器 | 说明 |
|---|---|---|
| 运行 GUI | `.venv/Scripts/python.exe`（Python 3.12.13） | 装了 PyQt6 / QFluentWidgets / torch。**新依赖必须装进 `.venv`**，否则用户跑 `main.py` 直接 ModuleNotFoundError |
| 跑测试 | 系统 `python`（PATH 中，Python 3.10.10，pytest 9.0.2） | **`.venv` 里没装 pytest** |

```bash
# 跑全部测试
python -m pytest tests -q

# 跑单个文件
python -m pytest tests/test_lrc_aligner_basic.py -q
```

> **必须用 `python -m pytest` 而不是裸 `pytest`。** `pyproject.toml` 里**没有配 `pythonpath`，仓库也没有根目录 `conftest.py`**，`import config` / `import core.*` 完全依赖 `python -m` 会把 CWD 加入 `sys.path` 这一行为。CI 正是这么调的。

测试**不需要 torch，也不需要 PyQt6**——见 §3 的规避策略。

pytest 配置在 `pyproject.toml` 的 `[tool.pytest.ini_options]`：`testpaths=["tests"]`、`python_files=["test_*.py"]`、`addopts="-q"`。

---

## 2. 组织方式

单层扁平目录，**无 `__init__.py`**，1 个 `conftest.py` + 11 个 `test_*.py`。

风格是混合的：`test_time_utils.py` 用 class 分组（`TestParseTimeTag` / `TestFormatTime` / `TestFormatMs`）+ 模块级函数；`test_model_manager.py` 用一个 class + 模块级函数；其余全部是模块级函数。

> **新测试照 `tests/test_worker_types.py` 的风格写**（模块级函数、直接断言、无自定义 fixture）。

### `conftest.py` —— 只有一个 hook，没有 fixture

```python
def pytest_configure(config):
    for name in ("Worker", "WorkerDaemon", "ModelCache", "AutoKaraoke"):
        logger = logging.getLogger(name)
        if not logger.handlers:
            logger.addHandler(logging.NullHandler())
```

机制：在收集测试模块**之前**先给这 4 个 logger 名塞一个 `NullHandler`，于是之后任何 `setup_logger("Worker")` 都会命中 `if logger.handlers: return logger` 的幂等守卫而提前返回，**不创建 RotatingFileHandler，测试期间不落盘日志**。

> **名单里没有 `"CTCAligner"` 和 `"VocalSeparator"`。** 这两个 logger 在各自模块的**导入期**就调用 `setup_logger(...)`，因此 `test_ctc_aligner.py` / `test_vocal_separator.py` 触发导入时仍会正常创建日志文件 handler。

所有 fixture 都是 pytest 内置的：`monkeypatch`、`tmp_path`。辅助能力用 `pytest.approx`、`pytest.raises`、`pytest.importorskip`。

---

## 3. Mock 策略：如何规避重依赖

这是本测试体系最重要的一部分——**新增 core 模块时必须遵守同样的约定**。

### 3.1 规避 torch —— 依赖生产代码里的 import 守卫

| 模块 | 守卫写法 |
|---|---|
| `core/ctc_aligner.py` | `try: import torch, torchaudio / except ImportError: torch = torchaudio = None`；`torch is None` 时把 `_inference_mode` 降级为 no-op 装饰器工厂，保证模块**可导入** |
| `core/vocal_separator.py` | 同样 `torch = None` 守卫；`from audio_separator.separator import Separator` 包在 `try/except Exception`，失败置 `AUDIO_SEPARATOR_AVAILABLE = False` |
| `core/whisper_worker.py` | **顶层无守卫地 import torch / stable_whisper** —— 所以测试集**刻意完全不 import 它** |

`CTCAligner.__init__` 在 `torch is None` 时抛 `ImportError`，测试用 `try/except ImportError: pass` 吞掉。

`test_vocal_separator.py` 用运行时分支让同一测试在有/无依赖两种环境都通过：

```python
if separator.is_available(): ...
else: pytest.raises(RuntimeError, match="audio-separator")
```

> **这就是为什么对齐逻辑的可测部分被拆到了 `lrc_aligner_v2.py` / `worker_types.py` / `worker_policy.py`** —— 让不可测的 torch 部分尽量薄。新增 core 逻辑时，把能脱离 torch 的部分抽出去。

### 3.2 规避 PyQt6 —— 模块级 skip

`tests/test_ui_helpers.py` 第 10 行，位于所有 `ui.*` import **之前**：

```python
pytest.importorskip("PyQt6")
```

注释写明「CI 轻量环境不装 PyQt6：整个文件跳过而非收集失败」。

### 3.3 规避文件系统 —— monkeypatch 模块属性

- `test_config.py`：monkeypatch `config_mod.os.path.exists/dirname`、`os.makedirs/replace/rename/remove`；`builtins.open` 换成自定义 `_FakeFile`（只实现 `__enter__/__exit__/write`）或 `io.StringIO`；用 `ConfigManager.__new__(...)` **绕开 `__init__` 里的 `load()`** 直接构造被测实例
- `test_model_manager.py`：monkeypatch `mm.os.path.join/dirname/exists/getsize`、`mm.os.makedirs/remove/replace`，`builtins.open` 换成 `FakeFile`
- `test_vocal_separator.py`：**唯一使用真实文件系统的测试文件**，用 `tmp_path`

> ⚠️ **monkeypatch 打的是模块属性**（`mm.os.replace` 而非 `os.replace`）。任何把 `os.replace` / `os.path.exists` 改为局部别名或换成 `pathlib` 的重构，都会让这些测试**静默失去保护**（不是报错，是不再验证真正的代码路径）。

### 3.4 规避网络 —— 替换 `requests.get`

`test_model_manager.py` 用四个手写的假响应类覆盖不同分支：

| 类 | 覆盖的分支 |
|---|---|
| `FakeStreamResponse` | 带 content-length，验证 Range 断点续传头 `{"Range": "bytes=2048-"}` |
| `Fake416` | HTTP 416 应抛 RuntimeError 且不 `os.replace` |
| `StopResponse` | 迭代中途置 `stop_flag=True`，验证 `.part` 清理与 `DownloadStopped` |
| `NoLengthResponse` | 无 content-length，验证 `pct == -2` 的不确定进度上报 |

### 3.5 规避 multiprocessing 开销

- `multiprocessing.Event()` 用真实对象（轻量）
- `multiprocessing.Queue` 用 `test_lrc_aligner_basic.py` 里的 `_DummyQueue` 替代，内部只把消息 append 进 list。注释说明「对齐逻辑仅调用 `put()`」

因此 `LrcAligner.run()` / `CTCAligner.align()` 的 `stop_event` / `progress_queue` 参数**只需鸭子类型**（有 `.is_set()` / `.put()` 即可），改签名时保持这一点。

---

## 4. 覆盖现状

### 4.1 有覆盖的模块

| 测试文件 | 被测目标 | 重点 |
|---|---|---|
| `test_config.py` | `config.ConfigManager` | 缺文件默认值、原子保存、正常加载、损坏 JSON 回落 |
| `test_logger.py` | `utils.logger_v2` | `_ensure_log_dir` 抛 OSError 时降级为单 StreamHandler 且 stderr 有告警 |
| `test_time_utils.py` | `utils.time_utils` | `parse_time_tag` / `format_time` / `format_ms` / `seconds_to_ms`（**`ms_to_seconds` 未覆盖**） |
| `test_lrc_parser.py` | `core.lrc_parser` | LRC/TXT/SRT 解析、BOM/HTML 清洗、重解析重置、credits 过滤、**误杀防护**、NFKC 康熙部首 |
| `test_lrc_aligner_basic.py` | `core.lrc_aligner_v2` | **最大的一个（500 行）**：逐字对齐、中英日混排、校准阈值、硬边界、平均分配、插值、幻觉清理、多个私有方法 |
| `test_ctc_aligner.py` | `core.ctc_aligner` | 音素化分词、`CTCModelCache`、`_fallback_even_distribution`（torch 条件跳过） |
| `test_vocal_separator.py` | `core.vocal_separator` | 别名解析、路径初始化、stop 早退、`release()` 幂等、librosa 补丁 |
| `test_model_manager.py` | `core.model_manager` | `.part` 完整性判定、续传/416/中断/未知大小四条下载路径 |
| `test_worker_policy.py` | `core.worker_policy` | 4 条 restart/retry/error 分支 |
| `test_worker_types.py` | `core.worker_types` | 默认值 + 全部兜底分支 |
| `test_whisper_worker.py` | `core.whisper_worker` | **仅终结消息协议**（异常 → aborted/error 分流）。顶层硬依赖 torch/stable_whisper，靠 `importorskip` 在 CI 跳过 |
| `test_ui_helpers.py` | `ui.styles` / `ui.commands` / `ui.components.word_chip` / `utils.waveform_extractor` | 只测能脱离 GUI 的纯逻辑 |

各文件锁定的**具体行为清单**见 [core-alignment.md §4](core-alignment.md)（解析与对齐）和 [core.md §12](core.md)（进程与下载）。

### 4.2 完全无覆盖

| 模块 | 原因 |
|---|---|
| `core/worker_launcher.py` | — |
| `main.py` | — |
| `ui/main_window.py`、`ui/editor_dialog.py`、`ui/word_editor.py` | 需要 Qt 事件循环 |
| `ui/pages/*.py`（3 个） | 同上 |
| `ui/components/clickable_slider.py`、`lrc_highlighter.py`、`waveform_widget.py` | 同上 |
| `ui/settings_dialog.py`、`ui/model_manager_dialog.py` | 这两个本身也无人引用 |
| `batch_test.py`、`select_test_songs.py` | 本地脚本 |

### 4.3 覆盖非常薄

- **`utils/waveform_extractor.py`**：只有 1 个断言「不存在文件返回空数组 + 0.0」。AV/wave 两条解码路径、缓存与 LRU 淘汰均无测试。
- **`ui/components/word_chip.py`**：只测了 `_format_chip_time` 一个静态方法。

---

## 5. CI（`.github/workflows/backend.yml`）

```yaml
name: backend-tests
on:
  push:
    paths: [ "core/**", "utils/**", "config.py", "tests/**", "requirements*.txt", "pyproject.toml" ]
  pull_request:
```

| 项 | 值 |
|---|---|
| Runner | `ubuntu-latest`，单 job `backend` |
| Python | `3.10` |
| 依赖 | `pip install -r requirements-test.txt` —— **只有 `pytest>=7.0` 和 `requests>=2.28`** |
| 命令 | `python -m pytest tests -q --color=no` |
| 无 | 缓存、矩阵、覆盖率上报、lint |

**触发规则的不对称**：

- **push 有 paths 过滤** —— 改 `ui/`、`main.py`、根目录脚本的 push **不会触发 CI**
- **pull_request 无 paths 过滤** —— 任何 PR 都会跑，也未限制目标分支

### CI 环境的实际后果

| 测试 | 在 CI 里的行为 |
|---|---|
| `test_ui_helpers.py` | 整文件 skip（无 PyQt6） |
| `test_whisper_worker.py` | 整文件 skip（无 torch / stable_whisper） |
| `test_ctc_aligner.py::test_fallback_even_distribution_mock` | 走 `except ImportError: pass` 空转 |
| `test_vocal_separator.py` | 走 `is_available() == False` 分支 |
| `test_ctc_aligner.py` 的拼音断言 | 无 `pypinyin` 时依然成立（只断言长度，不断言拼音内容） |

> **CI 不装 torch。** `requirements-test.txt` 的头部注释明确写道：依赖 `core/ctc_aligner.py`、`core/vocal_separator.py` 的 torch import 守卫才能在不含 torch 的环境中正常导入并测试。**去掉守卫会直接让 CI 红**。

---

## 6. 本地批量回归（根目录脚本）

这些是**未提交的本地开发脚本**，不在 CI 里跑，需要完整 torch 环境。

### 6.1 `batch_test.py`

后端批量回归：读取歌曲清单，对每首歌走「人声分离 + CTC 对齐」全链路，输出逐字 LRC。

**没有命令行参数**（无 argparse / sys.argv 解析）。所有配置都是模块顶部的常量，改参数要改源码：

| 常量 | 值 |
|---|---|
| `AUDIO_DIR` | `<root>/music` |
| `OUTPUT_DIR` | `<root>/output/batch_test` |
| `SONG_LIST_FILE` | `<root>/test_songs.txt` |
| `MODEL_SIZE` / `LANGUAGE` | `"small"` / `"zh"` |
| `ALIGNER_ENGINE` | `"ctc"` |
| `ENABLE_VOCAL_SEPARATION` | `True` |
| `CALIBRATION_THRESHOLD` | `1.5` |

**关键：它是第二条调用路径。** `process_single_song` **在当前进程内直接调用 `run_inference_task(...)`**，不起子进程、绕过 daemon 循环。它同样按 `(status, result)` 解包并过滤 `PROGRESS:` 前缀消息，且用 `release_vram=False`（注释：批量处理时保留模型）。

> **改 `run_inference_task` 的签名或结果协议时要一并考虑它。**

输出到 `<root>/output/batch_test/<音频文件名 stem>_ctc.lrc`（UTF-8）。

⚠️ **当前跑不起来**：`AUDIO_DIR = <root>/music` 这个目录在仓库中并不存在（也不在 `.gitignore` 里）。直接运行会因所有 `audio_path.exists()` 为假而得到空列表，打印 `[ERROR] 未找到可处理的歌曲` 后退出。

⚠️ 它 `from core.whisper_worker import run_inference_task`，会连带 import torch 与 stable_whisper（该模块顶层无守卫），**必须在 `.venv` 里跑**。

### 6.2 `select_test_songs.py`

扫描本地音乐库，按语言与是否有 LRC 挑 100 首，生成 `test_songs.txt` 供 `batch_test.py` 消费。

**没有命令行参数**，路径硬编码：`MUSIC_DIR = D:\12698\Music`（**单层扫描，不递归**）、`OUTPUT_FILE` 是绝对路径。

语言判定很朴素——按文件名 stem 里是否含 CJK / 假名区间字符。配额式挑选：有 LRC 的中文歌前 50 → 有 LRC 的日文歌前 30 → 无 LRC 的中文歌补足 → 有 LRC 的混合语言补足，最后截断到 100。

输出格式决定了 `batch_test.py` 正则的形状：

```
  1. -物理 - 枯萎（feat.诗岸）
     文件: -物理 - 枯萎（feat.诗岸）.flac
     语言: 中文 | LRC: ✓ 有LRC
```

> **两个脚本的路径不连通**：`select_test_songs.py` 扫的是 `D:\12698\Music`，而 `batch_test.py` 从 `<root>/music` 取音频。清单里记录的只是**文件名**，所以这些音频需要出现在项目 `music/` 目录下才能匹配到。

### 6.3 两个 `.bat`

| 文件 | 封装的命令 | 差异 |
|---|---|---|
| `start.bat` | `.venv\Scripts\python.exe main.py` | 校验 `.venv` 与 `main.py` 存在；`.venv` 缺失时提示 `python -m venv .venv` + `pip install`；**仅在非零退出码时 `pause`** |
| `run_batch_test.bat` | `.venv\Scripts\python.exe batch_test.py` | 运行前打印输入/输出目录；**结尾无条件 `pause`**（不检查 errorlevel） |

两者都先 `chcp 65001`（UTF-8 代码页）+ `cd /d "%~dp0"`。

---

## 7. 写新测试时

1. **照 `tests/test_worker_types.py` 的风格**：模块级函数、直接断言、不写自定义 fixture。
2. **不要 import torch 或 PyQt6**。需要碰 Qt 就在文件头加 `pytest.importorskip("PyQt6")`；需要碰 torch 就用 `try/except ImportError` 或运行时 `is_available()` 分支。
3. **新增 core 模块若引入重依赖，必须加 import 守卫**，否则 CI 会在导入期就红。
4. **monkeypatch 要打模块属性**（`mymod.os.replace`），不要打全局 `os.replace`。
5. **新增 `setup_logger(name)` 且会在测试中被导入的，考虑把 name 加进 `conftest.py` 的 NullHandler 名单**（目前 `CTCAligner` / `VocalSeparator` 就没加，测试会落盘日志）。
6. **改对齐逻辑必须先跑 `tests/test_lrc_aligner*` 和 `tests/test_ctc_aligner.py`** —— 那里锁定了大量精确到毫秒的输出字符串。
