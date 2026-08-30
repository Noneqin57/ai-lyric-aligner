# AGENTS.md

AutoKaraoke Refactored (REATK)：Whisper 逐字歌词生成器（Python 桌面应用）。README / PROJECT.md / 代码注释均为中文；代码统一 UTF-8（`# -*- coding: utf-8 -*-`）。

## 关键命令

- 运行 GUI（PyQt6 + **QFluentWidgets** Fluent 设计）：`python main.py` —— 必须用 `.venv`（`.venv/Scripts/python.exe`，Python 3.12.13，已装 PyQt6/QFluentWidgets/torch）。
- 后端测试：`python -m pytest tests`（约 97 用例全绿，**不需要** torch/PyQt6；新模块 `ctc_aligner`/`vocal_separator` 的 torch import 已 try/except 守卫，导入即不崩）。注意 `.venv` 未装 pytest，用系统 Python 3.10（PATH 中的 `python`）跑。
- CI（`.github/workflows/backend.yml`）：`pip install -r requirements-test.txt`（pytest/requests，**该文件此前缺失会导致安装步骤失败，已补**），Python 3.10，跑同一套测试。push 只对 `core/**`、`utils/**`、`config.py`、`tests/**`、`requirements*.txt`、`pyproject.toml` 生效；纯 UI 改动（`ui/`）不触发 CI。注意：CI **不装 torch**，依赖新 core 模块的 torch import 守卫才能通过导入。

## 架构（不显而易见的）

- **单一前端复用 `core/` 后端**：`ui/`（入口 `main.py`，基于 PyQt6 + **QFluentWidgets** Fluent 设计）。`core/` 是纯 Python、与 Qt 解耦的核心资产，前端可整体替换，core 不能破坏。torch 的实际加载只在推理子进程内发生：`whisper_worker.py` 是原始设计里唯一直接 import `torch`/`stable_whisper` 的入口；`ctc_aligner.py`、`vocal_separator.py` 也在模块顶层 `import torch`（**try/except 守卫**）——导入时不崩，但会拖慢无 torch 环境的 import；UI 主进程经 `worker_launcher.py` 延迟导入以避开 torch。
- **旧模块已删除，勿引用**：`core/lrc_aligner.py` → 用 `core/lrc_aligner_v2.py`；`utils/logger.py` → 用 `utils/logger_v2.py`。
- **新增核心模块（本段原未记载）**：`core/vocal_separator.py`（audio-separator / MSST·RoFormer 人声分离，提升对齐精度）、`core/ctc_aligner.py`（TorchAudio MMS_FA 的 CTC 强制对齐，专攻长拖音/颤音，含 pypinyin/pykakasi 多语种）、`core/worker_launcher.py`（torch-free daemon 启动跳板，仅做延迟导入，避免主进程加载 torch）。
- 处理链路（已扩展）：`main_window` 构造 `WorkerArgs`（`core/worker_types.py`，轻量 dataclass）→ 常驻 daemon 子进程（经 `worker_launcher.py` 入口，**multiprocessing**，task/result/progress 队列 + stop_event）→ **可选人声分离** `VocalSeparator`（audio-separator / RoFormer，产出干声）→ `run_inference_task`（stable-ts 加载**原版 OpenAI Whisper**，transcribe）→ 逐字对齐（`LrcAligner.run()` 的 difflib 对齐，或 `CTCAligner` 的 CTC 强制对齐，由 `ALIGNER_ENGINES` 选择）→ 逐字 LRC。worker 崩溃恢复策略是 `core/worker_policy.py` 的纯函数 `decide_worker_recovery`，改恢复逻辑只动它。
- 对齐核心：默认 `lrc_aligner_v2.py`（difflib 全局 token 对齐：CJK 逐字、英文/数字整词 → 幻觉清洗（相邻间隔 >3s 置 None）→ 时间戳插值 → 强制校准（`CALIBRATION_THRESHOLD`，默认 1.5s）→ 硬边界压缩）；长拖音/颤音可切 `ctc_aligner.py` 的 CTC 强制对齐（TorchAudio MMS_FA）。改对齐逻辑必须跑测试锁定行为（`tests/test_lrc_aligner*`、`tests/test_ctc_aligner.py`）。
- 测试刻意轻量化：不 import torch/PyQt6；`tests/conftest.py` 给 logger 加 NullHandler 阻止测试写日志文件。新测试照 `tests/test_worker_types.py` 的风格写。

## 环境与配置

- 运行与装依赖一律用 `.venv`（Python 3.12.13）。**新依赖必须装进 `.venv`**，否则用户跑 `main.py` 直接 ModuleNotFoundError。
- `settings.json` 被 gitignore（用户本地配置），模板是 `settings.json.example`；改配置键两处都要同步。键：`MODEL_DIR`/`OUTPUT_DIR`/`MODEL_SIZE`/`LANGUAGE`/`PROMPT`/`OFFSET`/`CALIBRATION_THRESHOLD`/`RELEASE_VRAM`。
- 模型下载：仅原版 OpenAI Whisper（`core/model_manager.py`，URL 直连 openai CDN，无 HuggingFace/镜像）。下载先写 `.part` 再原子 `os.replace`（有测试锁定，勿破坏）。损坏的 `settings.json` 会静默回退默认配置。
- 日志（`utils/logger_v2.py`）：写 `%LOCALAPPDATA%\AutoKaraoke\logs`（回退 `./logs`），`AUTOKARAOKE_LOG_DIR` 可覆盖；目录不可写时降级为仅控制台，import 不应因此崩溃。

## Git 注意

- **工作区远领先于 HEAD（a433f077）**：除上述后端加固外，`core/ctc_aligner.py`、`core/vocal_separator.py`、`core/worker_launcher.py` 三个新核心模块与 `tests/test_ctc_aligner.py`、`tests/test_vocal_separator.py` 均新增未跟踪；`config.py` 等 15 个文件 modified 未提交；且 `requirements-test.txt` 此前缺失已补。git 历史 ≠ 当前代码，git 操作前先看 `git status`。
- 远端分支 `pyqt`、`web` 与 `main` 分歧大；`web`（FastAPI + Vue3 完整 Web 版）的 core 落后，仍 import 已删除的 `lrc_aligner`，直接 checkout 会 import 失败。

## 已知坑

- 许可证：**统一为 GPL v3**。README 已声明 GPL v3，根目录有 `LICENSE`（GPLv3 全文），`config.py` 与核心模块带 `SPDX-License-Identifier: GPL-3.0-or-later`。依赖栈 PyQt6 / PyQt6-Fluent-Widgets 均为 GPLv3，故项目作为组合作品只能 GPLv3——若要闭源/商用需换 PySide6（LGPL）等，属重构级改动。（旧记"README 写 MIT"已过时，README 实际一直写 GPLv3。）
- 翻译行靠"相同时间戳的连续行"隐式识别：原歌词两行时间戳完全一致会被误判为翻译行。
- SRT 解析支持 1 小时以上时长（`01:00:01,000` → 3601.0s），改解析器注意小时级边界。
- 逐字 LRC 时间精度敏感：`format_ms`/`format_time` 统一四舍五入进位（`119.9999s → 02:00.000`），有专门边界测试。
