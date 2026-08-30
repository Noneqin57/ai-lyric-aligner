# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

---

AutoKaraoke Refactored (REATK)：Whisper 逐字歌词生成器（PyQt6 + QFluentWidgets 桌面应用）。把**已有行时间轴**的歌词转换成**逐字时间轴**的 LRC。代码注释、文档、UI 文案统一中文；文件统一 `# -*- coding: utf-8 -*-`，核心模块带 `SPDX-License-Identifier: GPL-3.0-or-later`。

## 关键命令

> ⚠️ **跑应用和跑测试用的是两个不同的解释器。**

| 用途 | 命令 | 解释器 |
|---|---|---|
| 启动 GUI | `.venv/Scripts/python.exe main.py`（或根目录 `start.bat`） | `.venv` = Python 3.12.13，装了 PyQt6 / QFluentWidgets / torch |
| 跑测试 | `py -3.10 -m pytest tests` | 系统 Python 3.10 —— **`.venv` 里没装 pytest** |

Claude Code 的 bash 会话中 `.venv` 处于激活状态，`python` 指向 3.12（无 pytest），**必须显式用 `py -3.10`**。

```bash
py -3.10 -m pytest tests                                        # 全量（当前 114 用例全绿，约 3s）
py -3.10 -m pytest tests/test_lrc_aligner_basic.py              # 单文件
py -3.10 -m pytest "tests/test_lrc_parser.py::test_xxx"         # 单用例
py -3.10 -m pytest tests -k calibration                         # 按关键字
```

`pyproject.toml` 已设 `testpaths = ["tests"]`、`addopts = "-q"`，无需重复传 `-q`。

**新依赖必须装进 `.venv`**（`.venv/Scripts/python.exe -m pip install ...`），否则用户跑 `main.py` 直接 ModuleNotFoundError。

**端到端回归目前没有脚本。** 原先的 `batch_test.py` / `run_batch_test.bat` / `select_test_songs.py` / `test_songs.txt` 已被删除。这意味着**对齐质量没有任何量化指标** —— 换对齐引擎、调阈值都无法验证是否真的变好。若要重建，至少要产出「逐字起点平均绝对误差」和「误差 > 200ms 的字占比」，否则只能靠听感判断。

**CI**（[.github/workflows/backend.yml](.github/workflows/backend.yml)）：ubuntu + Python 3.10，只装 `requirements-test.txt`（pytest + requests，**不装 torch / PyQt6**）。push 仅在 `core/**`、`utils/**`、`config.py`、`tests/**`、`requirements*.txt`、`pyproject.toml` 变更时触发 —— 纯 `ui/` 改动不跑 CI。

## 架构

### 分层铁律

```
main.py → ui/      PyQt6 + QFluentWidgets，可整体替换
             ↓
          core/    纯 Python，与 Qt 解耦，核心资产
             ↓
          config.py + utils/    叶子层，不依赖任何内部模块
```

**`core/` 与 `utils/` 从不 import `ui/`**（已验证无任何反向引用）。这是这份代码最重要的约束：前端可以整个换掉，core 不能被破坏。

### 处理链路

```
歌词文件 ─► LrcParser ─► headers / lines_text / translations / lines_timestamps
                                    │
[主进程] main_window 构造 WorkerArgs ◄┘   task_queue.put(args)
             ▼
[子进程] worker_launcher.daemon_worker_entry     ← torch-free 跳板
             ▼  whisper_worker.daemon_worker     ← 常驻循环，"EXIT" 哨兵退出
          run_inference_task
             ├─(可选) VocalSeparator（audio-separator / RoFormer）→ 干声
             ├─ engine=="ctc" 且有底稿 → CTCAligner（TorchAudio MMS_FA）
             └─ 否则 → stable_whisper .align() / .transcribe()
                     两条路产出同构的 {"segments":[{..., "words":[...]}]}
             ▼
          LrcAligner.run()   ← 无条件执行
             ▼  result_queue.put(("success" | "error" | "aborted", data))
[主进程] QTimer 500ms 轮询 check_queue → 回填 UI → 可进编辑器精修
```

### 三个非显而易见的设计

**① 主进程绝不加载 torch。**
[ui/main_window.py](ui/main_window.py) 传给 `Process(target=...)` 的是 [core/worker_launcher.py](core/worker_launcher.py) 的 `daemon_worker_entry` —— 一个 17 行跳板，函数体内才 `from core.whisper_worker import daemon_worker`。Windows spawn 模式下 `Process(target=...)` 只序列化「模块路径 + 函数名」，torch 的真实加载因此发生在子进程。连 UI 侧探测 CUDA 都刻意用 `ctypes.CDLL("nvcuda.dll")`（[generate_page.py:92-102](ui/pages/generate_page.py#L92-L102)）而不 import torch。**别在 `worker_launcher.py` 顶层加任何 import。**

**② CTC 与 `LrcAligner` 是串联，不是并联。**
容易误以为「CTC 引擎 = 绕过 LrcAligner 的另一条路」。实际上 [whisper_worker.py:286-293](core/whisper_worker.py#L286-L293) **无条件**把 CTC / Whisper 的结果喂给 `LrcAligner.run()`。CTC 只负责产生词级时间戳，`LrcAligner` 负责与用户原文对齐并排版 —— CTC 的输出同样经历幻觉清洗、插值、强制校准、硬边界压缩。

**③ 两套并行的并发模型，写法别混用。**
推理走 `multiprocessing.Process` + 三条 Queue（task / result / progress）+ `stop_event` + QTimer 轮询（需隔离 torch/CUDA 并支持崩溃重建）；模型下载走 `QThread` + `moveToThread` + Qt 信号槽（纯 IO，[model_page.py:251](ui/pages/model_page.py#L251)）。

### IPC 协议要点

- 轮询间隔来自 `config.TIMEOUT_CHECK_INTERVAL = 0.5` → `QTimer` 500ms。
- `progress_queue` 混传两类字符串：`"PROGRESS:<int>"` 是进度数值，其余是状态文案。
- **`PROGRESS:` 的数值是跨模块拼出来的一条全局轴**（`whisper_worker` / `vocal_separator` / `ctc_aligner` / `lrc_aligner_v2` 各占一段，且人声分离开启与否用的是两套数字）。单独改任一处会造成 UI 进度回跳。
- 崩溃恢复决策集中在纯函数 [core/worker_policy.py](core/worker_policy.py) 的 `decide_worker_recovery(is_running_task, has_pending_args, retry_attempted) -> "retry" | "error" | "restart"`。**改恢复逻辑只动它。**

### 对齐流水线（`core/lrc_aligner_v2.py`）

`LrcAligner.run()` 顺序：输出 headers → 抽词 `ai_words_pool`（无词级时间戳则按段落均分）→ 无底稿则走 `_generate_raw_lrc` 早退 → 用户 / AI 序列 token 化 → `difflib.SequenceMatcher` 全局对齐（`equal` 直接拷时间并单调钳制，`replace` 走 `_match_replace_region` 局部重匹配）→ 逐行重组：幻觉清洗 → 时间戳插值 → 强制校准 → 重叠压缩 →（可选）平均分配 → 硬边界终检 → `_construct_line_string`。

主要阈值：`MIN_DURATION = 0.06s`（[config.py:14](config.py#L14)）、`calibration_threshold` 默认 `1.5s`（[config.py:17](config.py#L17)，UI 可调）、幻觉判定相邻间隔 `> 3.0s` 置 `None`、插值右吸附 `2.5s`、重叠保护 `0.1s`、终检余量 `0.05s`。**改对齐逻辑必须跑 `tests/test_lrc_aligner_basic.py`（25 用例）锁定行为。**

## 配置

`settings.json` 被 gitignore（用户本地配置），模板是 `settings.json.example`。

**新增一个配置项要同步三处**，漏掉任何一处该项都不会真正生效：
1. `config.py::ConfigManager._get_default_config()`
2. `settings.json.example`
3. `ui/pages/settings_page.py::save_settings()`（当前 12 个键）

`tests/test_config_consistency.py` 会强制这三处一致 —— 漏改哪一处，测试会直接点名缺失的键和该补的文件。

已有键：`ALIGNER_ENGINE` / `ENABLE_VOCAL_SEPARATION` / `VOCAL_MODEL` / `MODEL_SIZE` / `LANGUAGE` / `PROMPT` / `OFFSET` / `CALIBRATION_THRESHOLD` / `MODEL_DIR` / `OUTPUT_DIR` / `RELEASE_VRAM` / `THEME`。注意 `OFFSET` **以秒存储**（设置页 spinbox 是毫秒，保存时 `/1000.0`）。

`load()` 做的是 `{**defaults, **loaded}` 合并，所以老用户的 `settings.json` 缺新键时能拿到默认值；损坏的 JSON 静默回退默认配置。

模型下载源写死在 `core/model_manager.py`：Whisper 直连 openai CDN，人声模型直连 TRvlvr/model_repo（无 HuggingFace / 镜像）。下载先写 `.part`、校验完整性后再 `os.replace` 原子改名（有测试锁定，勿破坏）。

日志（`utils/logger_v2.py`）写 `%LOCALAPPDATA%\AutoKaraoke\logs`（回退 `./logs`），`AUTOKARAOKE_LOG_DIR` 可覆盖；目录不可写时降级为仅控制台，import 不应因此崩溃。

## 跨模块契约（改一端必须改另一端）

| 契约 | 两端 |
|---|---|
| **分词正则** | 已收敛为 `config.WORD_TOKEN_PATTERN`（预编译）。`lrc_aligner_v2` 与 `ctc_aligner` 都从这里取 —— **不要再在模块内内联字面量**，两者切分规则必须永远一致 |
| **逐字标签格式 `[mm:ss.mmm]`** | 生成端 `_construct_line_string`（[lrc_aligner_v2.py:535-568](core/lrc_aligner_v2.py#L535-L568)，标签在每个 token **之前**）↔ 编辑端 `parse_word_level_line` / `build_word_level_line`（[ui/word_editor.py:26-61](ui/word_editor.py#L26-L61)） |
| **编辑器行拆分** | `build_word_level_line` 的 `content` **刻意不含首字标签**（首字时间单独放表格第 0 列），`editor_dialog.save_lrc` 按 `f"{时间列}{内容列}"` 还原。改一端会产出双标签或丢首字时间 |
| **credits 过滤正则** | `lrc_parser.py:53-71`；[tests/test_lrc_parser.py](tests/test_lrc_parser.py) 是误杀红线（「唱 一首情歌」「词 不达意」必须保留），改前先跑它 |

## 已知坑

按被踩到的频率排序：

1. **去掉 `core/ctc_aligner.py` 或 `core/vocal_separator.py` 的 torch import 守卫** → CI（不装 torch）在导入期就红。`ctc_aligner.py:22-28` 还有个易被忽略的细节：`torch.inference_mode` 被当装饰器用在 `:234`，torch 缺席时必须留那个 no-op 装饰器 shim。
2. **在 `core/worker_launcher.py` 顶层加 import** → 破坏「主进程不加载 torch」。
3. **新增配置项只改了一两处**（见上「配置」三处同步）。`tests/test_config_consistency.py` 会挡住这个 —— 它用 AST 静态解析 `save_settings()`，不依赖 PyQt6，CI 上同样生效。
4. **往 [theme_manager.py](ui/styles/theme_manager.py) 那条 `from qfluentwidgets import ...` 里加名字** → 名字在当前 qfluentwidgets 版本不存在时，整块 Fluent 主题注入失效，只剩 QSS 生效，且 `is_dark()` 的 `"auto"` 分支退化为恒为暗色。曾因误写 `setCustomThemeColor` 长期如此。**现在 `except ImportError` 会打 warning 日志**，不再无声无息，但坑本身仍在：加名字前先确认它在装着的版本里存在。
5. **新增 UI 组件照抄「构造期内联 `setStyleSheet(f"...{theme_manager.get_color(...)}")`」** → 运行时切主题不刷新。全仓库只有 `ui/components/lrc_highlighter.py` 订阅了 `theme_manager.theme_changed` 信号；`waveform_widget` / `word_chip` 靠绘制时重读 token 隐式跟随。需要跟随主题就用这两种方式之一。
6. **改任一模块的 `PROGRESS:` 数值** → UI 进度回跳（见上「IPC 协议要点」）。
7. **`release_vram=True`（默认）时模型缓存永不写入** → `whisper_worker` 的跨任务模型缓存只在用户关闭该开关后才生效。
8. **翻译行靠「相邻行时间戳字符串完全相同」隐式识别** → 原歌词两行时间戳一致会被误判为翻译行。
9. **把 `os.replace` 重构成 pathlib** → `tests/test_model_manager.py` / `tests/test_config.py` 的 monkeypatch 打的是模块属性，会静默失去保护。
10. **逐字 LRC 时间精度敏感**：`format_ms` / `format_time` 统一四舍五入进位（`119.9999s → 02:00.000`），`tests/test_time_utils.py` 有专门边界测试。
11. **SRT 解析支持 1 小时以上**（`01:00:01,000 → 3601.0s`），且 SRT 路径不填充 `headers` / `translations`、不跑 credits 过滤。
12. ~~死常量~~ **已修**：`SEARCH_WINDOW` 已删除；`model_manager.py` 的 `MAX_DOWNLOAD_RETRIES` / `RETRY_BACKOFF_BASE` 已真正接入重试循环（5 次尝试 + 1/2/4/8s 指数退避，退避期间响应停止标志），行为由 `tests/test_model_manager.py::TestDownloadRetryPolicy` 锁定。

## 死代码与已删除模块

- **零引用死代码**：`ui/model_manager_dialog.py`、`ui/settings_dialog.py`（功能已被 `main_window` 的 `addSubInterface` 导航取代；接线启用会导致两份 `ConfigManager` 并存）。`ui/commands/lrc_commands.py::BatchTimeShiftCommand` 只被测试引用。
- **已删除，勿引用**：`core/lrc_aligner.py` → 用 `core/lrc_aligner_v2.py`；`utils/logger.py` → 用 `utils/logger_v2.py`。根目录 `README.md` 的「项目结构」一节仍列着这两个旧文件，已过时。

## 仓库约定

- **`.gitignore` 排除了 `docs/`、`plan/`、`tools/`、`AGENTS.md`、`settings.json`、`models/`、`output/`、`logs/`。** 本地存在的 `docs/modules/*.md`（六篇详细模块指南）与 `AGENTS.md` 不进版本库 —— 引用它们时要意识到别的 clone 上可能没有。
- 当前分支 `dev`，工作区**远领先于 HEAD**（多个 modified + untracked 未提交），git 历史 ≠ 当前代码，git 操作前先看 `git status`。
- 远端分支 `pyqt`、`web` 与 `main` 分歧大；`web`（FastAPI + Vue3）的 core 落后，仍 import 已删除的 `lrc_aligner`，直接 checkout 会 import 失败。
- 测试刻意轻量化：不硬依赖 torch / PyQt6，用 `pytest.importorskip` 守卫（`test_whisper_worker.py`、`test_ui_helpers.py`）；`tests/conftest.py` 给几个 logger 加 `NullHandler` 阻止测试写日志文件。新测试照 `tests/test_worker_types.py` 的风格写。
- **许可证 GPL v3**。依赖栈 PyQt6 / PyQt6-Fluent-Widgets 均为 GPLv3，项目作为组合作品只能 GPLv3；若要闭源/商用需换 PySide6（LGPL）等，属重构级改动。
