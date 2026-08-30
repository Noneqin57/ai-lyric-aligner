# config.py —— 配置与 settings.json

> 面向要改这份代码的开发者。只描述现状，不含改进建议。
> 相关：[core.md](core.md) · [ui.md](ui.md) · [utils.md](utils.md)

`config.py` 是**除 `utils/` 之外的最底层**：它不 import 任何项目内模块，被 `core/` 和 `ui/` 双向依赖。文件里有两类东西——**编译期常量/注册表**（改代码才能改）和 **`ConfigManager`**（管理用户可改的 `settings.json`）。

---

## 1. 常量与注册表

### 1.1 标量常量

| 名称 | 值 | 用途 | 实际引用处 |
|---|---|---|---|
| `MIN_DURATION` | `0.06` | 最小时间间隔（秒） | `core/lrc_aligner_v2.py:529, 547` |
| `TIMEOUT_CHECK_INTERVAL` | `0.5` | 队列轮询间隔（秒） | `ui/main_window.py:224`（QTimer = 500 ms） |
| `CALIBRATION_THRESHOLD` | `1.5` | 强制校准触发阈值（秒） | `core/worker_types.py` 的 `WorkerArgs` 默认值与兜底值 |
| `SEARCH_WINDOW` | `20` | 搜索窗口大小 | **全仓库无任何引用** —— 被清理掉的贪心窗口搜索的遗留 |

> ⚠️ **`CALIBRATION_THRESHOLD` 有两个独立来源。** `WorkerArgs.calibration_threshold` 的默认值取自这里，但 `LrcAligner.__init__` **自己硬编码了同一个 `1.5`**（`lrc_aligner_v2.py:29`）。改 config 不会改到后者。

### 1.2 `ALIGNER_ENGINES`

```python
ALIGNER_ENGINES = {
    "whisper": "Whisper 引擎 (标准/转写)",
    "ctc": "CTC 强制对齐 (歌声高精)",
}
```

纯「code → 显示名」映射，**只被 UI 用来填下拉框**，不含任何工厂/分派逻辑。真正的分派在 `core/whisper_worker.py:200-222`，白名单校验在 `WorkerArgs.__post_init__`。详见 [core.md §9](core.md)。

### 1.3 `VOCAL_MODEL_REGISTRY` —— 单一数据源

键即 `settings.json` 中 `VOCAL_MODEL` 的存储值；每项含 `filename` / `label` / `url` / `size_mb`。

| 键（存储值） | filename（真实权重文件名） | size_mb |
|---|---|---|
| `mel_band_roformer_vocals.ckpt` | `model_mel_band_roformer_ep_3005_sdr_11.4360.ckpt` | 820.0 |
| `BS-Roformer-Viperx-1297.ckpt` | `model_bs_roformer_ep_317_sdr_12.9755.ckpt` | 640.0 |
| `UVR-MDX-NET-Inst_HQ_3.onnx` | `UVR-MDX-NET-Inst_HQ_3.onnx` | 60.0 |

URL 均指向 `github.com/TRvlvr/model_repo/releases/download/all_public_uvr_models/`。

**三个下游派生方 —— 增删条目要同时确认这三处**：

```
VOCAL_MODEL_REGISTRY
    ├─► config.VOCAL_MODELS                    {key: label}，供 UI 下拉框
    ├─► core/model_manager.MSST_VOCAL_MODELS   {key: {filename,url,size_mb}}，供下载
    └─► core/vocal_separator.MODEL_ALIASES     {key/别名: filename}，运行时解析
              └─ 额外叠加 4 个历史简写：mel_band_roformer / mel_band_roformer_vocals / bs_roformer / mdx_net
```

`DEFAULT_VOCAL_MODEL = "mel_band_roformer_vocals.ckpt"`。

> ⚠️ `core/vocal_separator.py:57` 在**模块导入期**就索引 `VOCAL_MODEL_REGISTRY[DEFAULT_VOCAL_MODEL]`。从注册表移除该键会导致 import 期 KeyError，进而拖垮整个 worker 子进程。
> ⚠️ `MODEL_ALIASES` 的合并顺序是「注册表键在前、历史别名在后」。新增注册表键若与那 4 个历史别名同名会被后者覆盖。

### 1.4 `LANGUAGES` / `PROMPT_DEFAULTS`

- `LANGUAGES`：20 个语种 —— `zh en ja ko yue fr de es ru it pt nl tr pl sv id vi th ms hi`
- `PROMPT_DEFAULTS`：6 个键 `zh / ja / en / yue / ko / default`，用于按语言填 prompt 输入框的 placeholder

---

## 2. `ConfigManager`

```python
class ConfigManager:
    def __init__(self, config_file="settings.json")   # 构造末尾立即调用 self.load()
    def load(self)
    def save(self)
    def get(self, key: str, default: Any = None) -> Any
    def set(self, key: str, value: Any)
    def update(self, updates: dict)
    def _get_default_config(self) -> dict
```

全部方法体包在 `with self._lock:`（`threading.Lock`）中。

> **`config_file` 默认是相对路径 `"settings.json"`，实际落点取决于进程 CWD。**

### 2.1 加载流程

```
文件不存在   → config = defaults
文件存在     → json.load()
               捕获 (JSONDecodeError, IOError, UnicodeDecodeError) → 回落 defaults
               顶层不是 JSON 对象（如数组）        → 回落 defaults
               否则 → config = {**defaults, **loaded}
```

两个关键性质：

1. **与默认值合并：文件里的值优先，缺失的键由默认值补齐。** 因此新增配置键对老用户的 `settings.json` 也能读到默认值，不会是 `None`。仍**没有 schema 校验和类型校验**——文件里写 `"OFFSET": "abc"` 会原样读出来。
2. **损坏文件只在内存中被默认值替换，不会自动覆写磁盘**，除非之后有人调用 `save()`。

> UI 代码里那些 `or "whisper"` / `or 1.5` 的兜底是合并行为引入之前留下的，现在是双保险而非必需。

### 2.2 保存流程（原子写）

```
① temp_file = config_file + '.tmp'      ← 在 try 之前绑定
② directory = dirname(config_file) or "."，makedirs(exist_ok=True)
③ 写 temp_file，json.dump(indent=4, ensure_ascii=False)
④ 目标已存在 → os.replace(temp, target)；否则 os.rename(temp, target)
⑤ except Exception → logger.error(...) → 尝试 os.remove(temp_file)
```

> `temp_file` 必须在 `try` **之前**绑定。它曾经在 try 内部第 3 行才赋值，`os.makedirs` 抛错时 `except` 分支会因未绑定而抛 `NameError`，把一条本该被记录的错误变成向上冒泡的崩溃。回归测试：`tests/test_config.py::test_save_survives_makedirs_failure`。

### 2.3 默认配置（12 键）

```python
ALIGNER_ENGINE          = "whisper"
ENABLE_VOCAL_SEPARATION = False
VOCAL_MODEL             = DEFAULT_VOCAL_MODEL     # "mel_band_roformer_vocals.ckpt"
MODEL_SIZE              = "large-v2"
LANGUAGE                = "ja"
PROMPT                  = ""
OFFSET                  = 0                       # 【秒】
CALIBRATION_THRESHOLD   = 1.5                     # 秒
RELEASE_VRAM            = True
MODEL_DIR               = "./models"
OUTPUT_DIR              = ""
THEME                   = "dark"
```

---

## 3. `settings.json`

`settings.json` 被 `.gitignore` 忽略（用户本地配置），模板是 `settings.json.example`。

> **改配置键时两处都要同步。**

### 3.1 与 `settings.json.example` 的差异

**键集合完全一致**（双方都是同样的 12 个键）。差异只在取值：

| 键 | `config.py` 默认 | `settings.json.example` |
|---|---|---|
| `OUTPUT_DIR` | `""` | `"./LRC"` |
| `PROMPT` | `""` | `"这是一首日语歌曲，包含汉字和假名，有长音。"` |

其余 10 键取值相同。

### 3.2 已知的漂移

本机实际的 `settings.json` 有 10 个键，与默认集合对比：

- **缺失 3 键**：`ALIGNER_ENGINE`、`ENABLE_VOCAL_SEPARATION`、`VOCAL_MODEL`。`load()` 会用默认值补齐，读出来是 `"whisper"` / `False` / `DEFAULT_VOCAL_MODEL`。（在合并行为引入之前，这三个键读出来是 `None`。）
- **多出 1 键**：`HF_MIRROR = "https://hf-mirror.com"` —— **全仓库 Python 代码中无任何读取处**。`config.py` 顶部有一句 `# 镜像源配置` 注释，但下方并无对应实现。模型下载走的是 openai CDN 与 GitHub Release 直链，无 HuggingFace 路径。

这是老配置文件遗留下来的，不是当前设计的一部分。

---

## 4. UI 里哪些配置可改

**唯一的持久化写入点**是 `ui/pages/settings_page.py::save_settings()`（`:293-306`），它 `set()` 全部 12 个键后调用 `config_manager.save()`。

| 键 | 控件 | 备注 |
|---|---|---|
| `ALIGNER_ENGINE` | `engine_combo`（源自 `ALIGNER_ENGINES`） | |
| `ENABLE_VOCAL_SEPARATION` | `sw_vocal_sep` SwitchButton | 关闭时联动禁用模型下拉 |
| `VOCAL_MODEL` | `vocal_model_combo`（源自 `VOCAL_MODELS`） | 空值兜底 `DEFAULT_VOCAL_MODEL` |
| `MODEL_SIZE` | `model_combo`，固定项 `tiny/base/small/medium/large-v2/large-v3` | 存 `currentText()` |
| `LANGUAGE` | `lang_combo`（源自 `LANGUAGES`） | 切换时把 `PROMPT_DEFAULTS` 写进 placeholder |
| `PROMPT` | `prompt_edit` | `.strip()` |
| `OFFSET` | `offset_spin`，范围 `-10000~10000`，步进 50 | **UI 用毫秒，落盘除以 1000 存秒** |
| `CALIBRATION_THRESHOLD` | `calibration_spin`，`0.1~10.0`，步进 0.1 | 秒 |
| `MODEL_DIR` / `OUTPUT_DIR` | LineEdit + 目录选择对话框 | |
| `RELEASE_VRAM` | `sw_release_vram` SwitchButton | 注意它与模型缓存的反直觉交互，见 [core.md §7.4](core.md) |
| `THEME` | `theme_combo`：`dark` / `light` / `auto` | 切换即时生效并 emit `theme_applied` |

`reset_defaults()` 把控件复位后**直接调用 `save_settings()` 落盘**。

### 4.1 只读不写的地方

| 位置 | 读取的键 |
|---|---|
| `ui/pages/generate_page.py::load_config_defaults()` | `ALIGNER_ENGINE` `ENABLE_VOCAL_SEPARATION` `VOCAL_MODEL` `MODEL_SIZE` `LANGUAGE` `OFFSET` |
| `ui/pages/model_page.py:64` | `MODEL_DIR` |
| `ui/main_window.py` | `THEME` `PROMPT` `RELEASE_VRAM` `CALIBRATION_THRESHOLD` `MODEL_DIR` `OUTPUT_DIR` |

**生成页上的改动只进 `task_data` 单次生效，不写回 `settings.json`。**

### 4.2 没有持久化键的运行时参数

生成页的「强制校准」`force_cali` 与「平均分配」`avg_dist` 两个开关**没有对应的配置键**，纯运行时参数，每次启动都回到默认值（`enable_force_calibration=True`、`enable_avg_distribution=False`）。

---

## 5. 入口 `main.py` 与初始化顺序

`main.py` 只有 26 行，做四件事：

```python
def main():
    multiprocessing.freeze_support()      # PyInstaller + Windows spawn 兼容
    app = QApplication(sys.argv)
    window = LyricsGenApp()
    window.show()
    return app.exec()
```

**它不设主题、不做日志配置、不做高 DPI 设置**（全仓库 grep `HighDpi` / `AA_Enable` / `QT_SCALE_FACTOR` 零命中——PyQt6/Qt6 默认已启用高 DPI 缩放）。

真正的初始化顺序在 `LyricsGenApp.__init__`（`ui/main_window.py:38-75`）：

| # | 动作 |
|---|---|
| 1 | `FluentWindow.__init__` → 标题 → `resize(1180, 880)` |
| 2 | `ConfigManager()`（**此时读取 CWD 下的 `settings.json`**）、`LrcParser()` |
| 3 | **应用主题**：读 `THEME`（默认 `dark`）→ `theme_manager.set_theme(...)` → `setThemeColor` + `setTheme` + 注入全局 QSS |
| 4 | 多进程状态：3 条 `Queue` + `Event` + `check_timer=None` + 三个状态标志 |
| 5 | 构造三个页面 |
| 6 | `init_navigation()` + `connect_signals()` |
| 7 | `init_worker()`：启动 daemon 子进程（经 `worker_launcher` 跳板） |
| 8 | `_center_window()` |

第 3 步能生效是因为 `QApplication` 已在 `main.py` 中先建好，`QApplication.instance()` 非空。

日志器是**惰性建立**的：`core/*` 模块被导入时由 `setup_logger(...)` 触发。主进程只会因导入链触发 `lrc_parser` / `worker_types` / `worker_policy`，真正的 torch 相关 logger 在子进程内建立。

---

## 6. 改动前请注意

1. **改配置键必须同步三处**：`config.py::_get_default_config()`、`settings.json.example`、`ui/pages/settings_page.py::save_settings()`。少改一处会出现「UI 能设置但不持久化」或「读出来永远是 default」。

2. **`load()` 与默认值合并，但不做类型校验**。新增配置键会自动补默认值，不必再担心老用户读到 `None`；但文件里写了错误类型（`"OFFSET": "abc"`）仍会原样读出，需要在使用处防御。

3. **`VOCAL_MODEL_REGISTRY` 是单一数据源**，三个下游派生方见 §1.3。移除 `DEFAULT_VOCAL_MODEL` 指向的键会导致 worker 子进程 import 期崩溃。

4. **`CALIBRATION_THRESHOLD` 在 `LrcAligner` 里被独立硬编码**，改 config 不影响它。

5. **`save()` 里 `temp_file` 必须在 `try` 之前绑定**，否则 `makedirs` 抛错时 `except` 分支会抛 `NameError`。有回归测试守着。

6. **`SEARCH_WINDOW` 和 `HF_MIRROR` 是死键**，前者在 `config.py` 里无引用，后者只存在于本机 `settings.json`。

7. **测试用 `ConfigManager.__new__(...)` 绕开 `__init__` 里的 `load()`** 来构造被测实例（`tests/test_config.py`）。改 `__init__` 的结构会影响这些测试。
