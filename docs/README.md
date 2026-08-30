# AutoKaraoke Refactored 开发文档

Whisper 逐字歌词生成器（Python 桌面应用，PyQt6 + QFluentWidgets）。把**已有行时间轴的歌词**转换成**逐字时间轴的 LRC**。

本目录是面向开发者的模块指南。用户向的使用说明见根目录 [README.md](../README.md)，AI 协作约定见 [AGENTS.md](../AGENTS.md)。

---

## 模块指南索引

| 文档 | 覆盖范围 |
|---|---|
| **[modules/core.md](modules/core.md)** | 处理链路与进程模型 —— `worker_types` `worker_launcher` `worker_policy` `whisper_worker` `vocal_separator` `model_manager` |
| **[modules/core-alignment.md](modules/core-alignment.md)** | 歌词解析与对齐算法 —— `lrc_parser` `lrc_aligner_v2` `ctc_aligner` |
| **[modules/ui.md](modules/ui.md)** | PyQt6 + QFluentWidgets 前端 —— 主窗口、三个页面、两个编辑器、组件、主题 |
| **[modules/utils.md](modules/utils.md)** | 日志、时间格式化、波形提取 |
| **[modules/config.md](modules/config.md)** | 配置常量、`ConfigManager`、`settings.json`、入口初始化顺序 |
| **[modules/tests.md](modules/tests.md)** | 测试策略、mock 手法、CI、本地批量回归脚本 |

---

## 快速定位：我要改 X，该看哪儿

| 我想改… | 看这里 |
|---|---|
| 逐字时间戳算得不准 | [core-alignment.md §2.4](modules/core-alignment.md)（15 阶段流水线）+ §2.5（阈值速查） |
| 歌词文件解析不对（LRC/SRT/翻译行/制作人信息） | [core-alignment.md §一](modules/core-alignment.md) |
| 加一个对齐引擎 | [core.md §9](modules/core.md)（引擎选择机制） |
| 后台任务卡住 / 崩溃恢复 | [core.md §3](modules/core.md)（IPC 协议）+ §6（恢复决策） |
| 模型下载 / 断点续传 | [core.md §10](modules/core.md) |
| 人声分离 | [core.md §8](modules/core.md) |
| 加一个页面或控件 | [ui.md §2](modules/ui.md)（导航）+ §7（组件） |
| 编辑器的打轴交互 | [ui.md §6](modules/ui.md) |
| 撤销/重做 | [ui.md §6.4](modules/ui.md) |
| 主题颜色不跟随切换 | [ui.md §8](modules/ui.md)（三种消费方式）+ §9.1 |
| 加一个配置项 | [config.md §6](modules/config.md)（要同步三处） |
| 时间戳格式/进位 | [utils.md §2](modules/utils.md) |
| 写测试 | [tests.md §7](modules/tests.md) |

---

## 架构

### 分层

```
main.py
   ↓
ui/          PyQt6 + QFluentWidgets，可整体替换
   ↓
core/        纯 Python，与 Qt 解耦，不能被破坏
   ↓
config.py + utils/        叶子层，不依赖任何内部模块
```

**`core/` 从不 import `ui/`。** 这是这份代码最重要的一条约束——`core/` 是核心资产，前端可以换掉。

### 处理链路

```
歌词文件 ──► LrcParser ──► headers / lines_text / translations / lines_timestamps
                                          │
[主进程] main_window 构造 WorkerArgs ◄────┘
             │  task_queue.put(args)
             ▼
[子进程] worker_launcher.daemon_worker_entry      ← torch-free 跳板
             ▼
          whisper_worker.daemon_worker            ← 常驻循环
             ▼
          run_inference_task
             ├─(可选) VocalSeparator ── audio-separator / RoFormer ── 干声
             ├─ engine=="ctc" 且有底稿 → CTCAligner       (TorchAudio MMS_FA)
             └─ 否则 → stable_whisper.align() / .transcribe()
                      两条路产出同构的 {"segments":[{..., "words":[...]}]}
             ▼
          LrcAligner.run()                        ← 无条件执行
             │  difflib 对齐 → 幻觉清洗 → 插值 → 强制校准 → 硬边界压缩
             ▼
          result_queue.put(("success", 逐字LRC))
             ▼
[主进程] QTimer 500ms 轮询 → 回填 UI → 可进编辑器精修
```

### 三个非显而易见的设计

**① 主进程绝不加载 torch。**
`ui/main_window.py` 拿到的推理入口是 `core.worker_launcher.daemon_worker_entry`——一个 17 行的跳板，函数体内才 `import whisper_worker`。Windows spawn 模式下 `Process(target=...)` 只序列化「模块路径 + 函数名」，torch 的真实加载因此发生在子进程里。连 UI 侧探测 CUDA 都刻意用 ctypes 查 `nvcuda.dll` 而不 import torch。

**② CTC 与 `LrcAligner` 是串联，不是并联。**
容易误以为「CTC 引擎 = 绕过 LrcAligner 的另一条路」。实际上 `whisper_worker.py:286-293` **无条件**把 CTC/Whisper 的结果喂给 `LrcAligner.run()`。CTC 负责产生词级时间戳，`LrcAligner` 负责与用户原文对齐并排版——CTC 的输出同样会经历幻觉清洗、插值、强制校准、硬边界压缩。

**③ 两套并行的并发模型。**
推理走 `multiprocessing.Process` + 三条 Queue + QTimer 轮询（需要隔离 torch/CUDA 并支持崩溃重建）；模型下载走 `QThread` + `moveToThread` + Qt 信号槽（纯 IO）。别把两者的写法混用。

---

## 开发环境

> ⚠️ **跑应用和跑测试用的是两个不同的解释器。**

| 用途 | 解释器 |
|---|---|
| 运行 GUI：`python main.py` | `.venv/Scripts/python.exe`（Python 3.12.13，装了 PyQt6 / QFluentWidgets / torch） |
| 跑测试：`python -m pytest tests -q` | 系统 `python`（PATH 中，Python 3.10.10，pytest 9.0.2）—— **`.venv` 里没装 pytest** |

**新依赖必须装进 `.venv`**，否则用户跑 `main.py` 直接 ModuleNotFoundError。

测试不需要 torch 也不需要 PyQt6，靠 import 守卫和 `importorskip` 实现。CI（`.github/workflows/backend.yml`）在 ubuntu + Python 3.10 上只装 pytest + requests。

也可以直接用根目录的 `start.bat`（封装了 `.venv` 校验 + 启动 GUI）。

---

## 常见陷阱速查

按被踩到的频率排序：

| # | 陷阱 |
|---|---|
| 1 | **改 `core/ctc_aligner.py` 或 `core/vocal_separator.py` 时去掉 torch import 守卫** → CI 在导入期就红 |
| 2 | **在 `core/worker_launcher.py` 顶层加 import** → 破坏「主进程不加载 torch」 |
| 3 | **新增配置项只改了一两处** → 需要同步 `config.py::_get_default_config()`、`settings.json.example`、`settings_page.py::save_settings()` |
| 4 | **往 `theme_manager.py` 顶部那条 `from qfluentwidgets import ...` 里加名字** → 名字在当前版本不存在时整块 Fluent 主题注入静默失效（曾因误写 `setCustomThemeColor` 长期如此），只剩 QSS 生效 |
| 5 | **改分词正则只改了一处** → `lrc_aligner_v2.py:418` 与 `ctc_aligner.py:141` 字面重复，必须一致 |
| 6 | **改逐字标签位置** → `_construct_line_string` ↔ `ui/word_editor.py` 的 `parse_word_level_line`/`build_word_level_line` 是跨模块契约，改一端会产出双标签或丢首字时间 |
| 7 | **改 credits 过滤正则** → `tests/test_lrc_parser.py:113` 是误杀红线（「唱 一首情歌」「词 不达意」必须保留），先跑它 |
| 8 | **重构 `os.replace` 为 pathlib** → `test_model_manager.py` / `test_config.py` 的 monkeypatch 打的是模块属性，会静默失去保护 |
| 9 | **翻译行靠「相邻行时间戳字符串完全相同」隐式识别** → 原歌词两行时间戳一致会被误判为翻译行 |
| 10 | **新增 UI 组件照抄构造期内联 `setStyleSheet`** → 运行时切主题不生效，需要用 `theme_manager.get_color()` 在绘制/更新时读取 |
| 11 | **改任一模块的 `PROGRESS:` 数值** → 进度是跨模块拼出来的全局轴，会造成 UI 进度回跳 |
| 12 | **`release_vram=True`（默认）时模型缓存永不写入** → 跨任务缓存只在用户关闭该开关后生效 |
| 13 | **`SEARCH_WINDOW` / `HF_MIRROR` / `MAX_DOWNLOAD_RETRIES` 是死键** → 改它们不会有任何效果 |
| 14 | **`ModelManagerDialog` / `SettingsDialog` 是无引用的死代码** → 接线启用会导致两份 `ConfigManager` 并存 |
| 15 | **`web` 远端分支的 core 落后**，仍 import 已删除的 `lrc_aligner`，直接 checkout 会 import 失败 |

---

## 已删除的模块，勿引用

| 旧 | 新 |
|---|---|
| `core/lrc_aligner.py` | `core/lrc_aligner_v2.py` |
| `utils/logger.py` | `utils/logger_v2.py` |

---

## 许可证

**GPL v3。** 依赖栈 PyQt6 / PyQt6-Fluent-Widgets 均为 GPLv3，故项目作为组合作品只能 GPLv3。若要闭源/商用需换 PySide6（LGPL）等，属重构级改动。`config.py` 与核心模块带 `SPDX-License-Identifier: GPL-3.0-or-later`。
