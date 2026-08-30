# ui/ —— PyQt6 + QFluentWidgets 前端

> 面向要改这份代码的开发者。只描述现状，不含改进建议。
> 相关：[core.md](core.md) · [config.md](config.md) · [utils.md](utils.md)

---

## 1. 这一层负责什么

`ui/` 是**可整体替换的表现层**。它单向依赖 `core/`、`utils/`、`config`，`core/` 从不反向 import `ui/`。所有 Qt 相关的东西都关在这一层里，`core/` 保持纯 Python。

一条硬约束：**主进程绝不加载 torch**。`main_window` 拿到的推理入口是 `core.worker_launcher.daemon_worker_entry`（一个 17 行的跳板），而不是 `core.whisper_worker`。torch 的真实导入发生在子进程执行函数体的那一刻。在 `worker_launcher` 顶层加任何 import 都可能破坏这一点。

---

## 2. 结构总览

```
main.py :: main()
└── QApplication
    └── LyricsGenApp (FluentWindow)                      ui/main_window.py
        │  持有 ConfigManager / LrcParser
        │  持有 task_queue / result_queue / progress_queue / stop_event
        │  持有 worker_process (Process, daemon) / check_timer (QTimer 500ms)
        │
        ├─ 导航 TOP
        │   ├── GeneratePage   objectName="GeneratePage"   FIF.MUSIC        「开始生成」
        │   └── ModelPage      objectName="ModelPage"      FIF.APPLICATION  「模型管理」
        ├─ 导航 BOTTOM
        │   └── SettingsPage   objectName="SettingsPage"   FIF.SETTING      「系统设置」
        │
        └─ 模态对话框（不进导航栈）
            └── LrcEditorDialog                            ui/editor_dialog.py
                └── WordLevelEditor                        ui/word_editor.py
```

页面切换完全交给 QFluentWidgets 的 `addSubInterface(widget, icon, text, position)`（`ui/main_window.py:85-106`）。

> **路由键是 widget 的 `objectName`。** 三个页面都在自己的 `__init__` 里调了 `setObjectName(...)`——删掉会导致 FluentWindow 路由异常。新增页面必须照做。

页面之间互不引用，所有跨页协调集中在 `LyricsGenApp.connect_signals()`（`ui/main_window.py:108-113`）。

### 目录职责速查

| 路径 | 内容 |
|---|---|
| `ui/main_window.py` | 主窗口 + 全局编排者（子进程生命周期、队列轮询、结果分发） |
| `ui/pages/` | 三个导航页：`generate_page` / `model_page` / `settings_page` |
| `ui/editor_dialog.py` | 行级校准对话框 |
| `ui/word_editor.py` | 字级（逐字）打轴编辑器 |
| `ui/components/` | 可复用控件：`word_chip` / `waveform_widget` / `clickable_slider` / `lrc_highlighter` |
| `ui/commands/` | `QUndoCommand` 子类，撤销/重做 |
| `ui/styles/` | `tokens.py`（两套颜色 dict）+ `theme_manager.py`（全局单例） |
| `ui/model_manager_dialog.py`<br>`ui/settings_dialog.py` | 页面的弹窗包装器，**当前无任何调用点** |

---

## 3. 两套并行的并发模型

这是理解本层最重要的一件事：推理和下载走的是**完全不同**的两条路。

| | 推理任务 | 模型下载 |
|---|---|---|
| 机制 | `multiprocessing.Process`（常驻 daemon） | `QThread` + `moveToThread` |
| 通信 | 3 条 `multiprocessing.Queue` + 1 个 `Event` | Qt signal/slot |
| 触达 UI | `QTimer` 500ms **轮询** | 跨线程队列连接，直接投递 |
| 代码位置 | `main_window.py:50-55, 115-124, 239-286` | `model_page.py:25-49, 238-311` |

推理必须用进程而非线程，因为要隔离 torch/CUDA 并支持崩溃后重建。下载是纯 IO，线程足够。

---

## 4. 推理任务的完整链路

### 4.1 启动

```
GeneratePage._on_run_clicked  (generate_page.py:421)
  │  校验 audio_path → 组装 task_data dict → set_running_state(True)
  ▼ start_requested(dict)
LyricsGenApp.start_task       (main_window.py:130)
  │  ① 幂等守卫 is_running_task
  │  ② 从 config_manager 补齐 PROMPT / RELEASE_VRAM / CALIBRATION_THRESHOLD（这三项不在页面上）
  │  ③ 解析参考歌词时间轴（见下）
  │  ④ 打包 lrc_parser_data = {headers, lines_text, translations}
  │  ⑤ stop_event.clear() + 排空 result_queue / progress_queue 残留
  │  ⑥ 构造 WorkerArgs（__post_init__ 内做参数兜底）
  │  ⑦ pending_retry_args = args; retry_attempted = False
  │  ⑧ init_worker() → task_queue.put(args)
  │  ⑨ 重建 check_timer（先停旧的，防孤儿）并 start(500ms)
  ▼
[子进程] worker_launcher.daemon_worker_entry → whisper_worker.daemon_worker
```

`start_requested` 载荷字典的确定键集（`generate_page.py:444-456`）：

```
audio_path, aligner_engine, enable_vocal_separation, vocal_model,
model_size, language, offset, force_cali, avg_dist, ref_text, raw_lrc_content
```

**参考歌词时间轴的复用逻辑**（`main_window.py:159-176`）：若 `raw_lrc_content` 存在且去空白后与 `ref_text` 一致，复用已有 `LrcParser` 及其 `lines_timestamps`；否则重新 `parse(ref_text, ".lrc")`。用户在文本框里手改过歌词就会走重新解析这条路。

### 4.2 进度与结果回传

**`progress_queue`** 承载纯字符串，两种形态：

| 形态 | 处理 |
|---|---|
| `"PROGRESS:<int>"` | `msg.split(":")[1]` 取整 → `generate_page.update_progress(val)` |
| 其他任意字符串 | 直接 `generate_page.status_lbl.setText(msg)` |

**`result_queue`** 承载**二元组** `(result_type, result_data)`，主进程用 `result_type, result_data = get_nowait()` 解包——**任何非二元组消息都会抛异常**：

| 元组 | 处理 |
|---|---|
| `("success", lrc_content: str)` | `on_done` |
| `("error", msg: str)` | `on_error` |
| `("aborted", None)` | `on_aborted` |

每次 `check_queue` 只 `get_nowait()` 一次；取到后立即 `cleanup_worker()` 停表。

### 4.3 停止与崩溃自愈

**停止**：`stop_task` 只做 `stop_event.set()`，子进程在各检查点自行落地 `("aborted", None)`。

**崩溃自愈**（`main_window.py:241-257`）：`check_queue` 开头先查 `worker_process.is_alive()`，不存活则调纯函数 `core.worker_policy.decide_worker_recovery(is_running_task, has_pending_args, retry_attempted)`：

| 返回 | 主进程动作 |
|---|---|
| `"retry"` | `retry_attempted = True` → `init_worker()` → 重投同一 `WorkerArgs` → **保留 timer 继续轮询** |
| `"error"` | `on_error("后台推理进程意外退出...")` → 落入公共尾部 |
| `"restart"` | 静默 → 落入公共尾部 |

公共尾部 = `cleanup_worker()` + `init_worker()`。因为 `start_task` 每次都重置 `retry_attempted = False`，**每个任务最多自动重试一次**。

**退出**：`closeEvent` 运行中会弹确认框；`_shutdown_worker(timeout=3.0)` 走三级降级 `put("EXIT")` → `join(3s)` → `terminate()+join(1)` → `kill()+join(1)`。

### 4.4 定时器清单

| 定时器 | 周期 | 位置 | 用途 |
|---|---|---|---|
| `LyricsGenApp.check_timer` | 500ms (`TIMEOUT_CHECK_INTERVAL`) | `main_window.py:222-224` | 轮询队列 + 进程健康检查 |
| `LrcEditorDialog.timer` | 50ms | `editor_dialog.py:75-78` | 播放进度/行高亮/预览 |
| `WordLevelEditor.timer` | 40ms | `word_editor.py:95-98` | 25fps 逐字高亮/波形游标/循环回卷 |

---

## 5. 各页面

### 5.1 `GeneratePage`（`ui/pages/generate_page.py`）

主工作区：音频选择/拖拽、歌词底稿导入、双栏对比编辑、参数配置、启停、进度、保存入口。

```python
class GeneratePage(QWidget):
    start_requested       = pyqtSignal(dict)       # task_data
    stop_requested        = pyqtSignal()
    open_editor_requested = pyqtSignal(str, str)   # (audio_path, lrc_text)
    save_requested        = pyqtSignal(str, str)   # (content, encoding)

    def __init__(self, config_manager: ConfigManager, parent=None)
```

值得注意的实现：

- **`_is_cuda_available()`（`@staticmethod`）刻意不 import torch**，改用 ctypes 探测 `nvcuda.dll`（Windows）或 `find_library("cuda")`。这是「主进程不碰 torch」约束在 UI 侧的体现。
- **拖拽**：`dropEvent` 按扩展名分流，`.mp3/.wav/.flac/.m4a/.ogg` → `set_audio_file`；`.lrc/.txt/.srt` → `import_lrc_file`。
- **导入编码**：`import_lrc_file` 按 `utf-8 → gbk → utf-8-sig → big5` 轮询试解码。
- **模式副标题**：`_on_input_text_changed` 根据底稿是否为空，在「强制对齐」与「语音识别」之间切换文案。

主窗口会**直接访问**这些成员，改名会静默打断功能：`status_lbl`、`audio_path`、`out_txt`、`progress_bar`、`set_running_state`、`set_result_text`、`update_progress`。

### 5.2 `ModelPage`（`ui/pages/model_page.py`）

模型下载管理。当前按 `ModelType` 分成「ASR 语音识别模型」和「人声分离模型」两个 Pivot 标签页，各一张 4 列表（模型名称 / 本地状态 / 下载进度 / 操作）。

```python
class DownloadWorker(QObject):
    progress = pyqtSignal(int, str)     # (percent, msg)
    finished = pyqtSignal(bool, str)    # (success, msg)

class ModelPage(QWidget):
    _ROUTE_ASR   = "asr"
    _ROUTE_VOCAL = "vocal"
    def __init__(self, parent=None)     # 注意：自己 new ConfigManager()，不接收注入
```

下载状态容器 `download_threads: Dict[str, Tuple[QThread, DownloadWorker]]`，**键是 `model.key` 而非行号**——这样表格重排不会丢状态。行号靠 `_find_row(table, models, key)` 动态反查。

进度回调的第一个参数有三种语义（来自 `core.model_manager`）：`0..100` 正常百分比、`-1` 终止/错误、`-2` 总长未知的不确定进度。`_update_row_progress` 目前把三者一律透传给 `pbar.setValue()`。

### 5.3 `SettingsPage`（`ui/pages/settings_page.py`）

```python
class SettingsPage(QWidget):
    theme_applied = pyqtSignal(str)     # 'dark' | 'light' | 'auto'
    def __init__(self, config_manager: ConfigManager, parent=None)
```

`save_settings()` 写 12 个键：`ALIGNER_ENGINE, ENABLE_VOCAL_SEPARATION, VOCAL_MODEL, MODEL_SIZE, LANGUAGE, PROMPT, OFFSET, CALIBRATION_THRESHOLD, MODEL_DIR, OUTPUT_DIR, RELEASE_VRAM, THEME`。注意 **OFFSET 以秒存储，UI 上以毫秒显示**。

---

## 6. 编辑器：行级 → 字级

### 6.1 协作拓扑

```
LrcEditorDialog（行级 · QTableWidget 两列：时间戳 / 内容）
  ├── QMediaPlayer + QAudioOutput ── QTimer(50ms) ── update_progress()
  │     ├─ slider.setValue / waveform.set_position
  │     ├─ highlight_current_line(pos) ──→ waveform.set_highlight_region
  │     └─ update_line_preview(pos)    ──→ render_karaoke_html(...)
  ├── waveform.seek_requested(int) ──────→ set_position
  ├── slider.sliderMoved / clicked_position ─→ set_position
  ├── table.cellPressed       ──→ pause_on_click
  └── table.cellDoubleClicked ──→ seek_to_row(row, col)
        │  start_ms = 本行时间戳
        │  end_ms   = 下一条「更大的」时间戳，否则 player.duration()
        ▼
      WordLevelEditor（字级 · exec() 模态）
        ├── tokens = parse_word_level_line(text, start_ms)
        ├── waveform.set_zoom_range(base-1000, end+1000) / set_word_markers([...])
        ├── WordChipRow.set_tokens(tokens) → N × WordChip
        ├── QTimer(40ms) → sync_highlight() → active_idx → 预览 + 字卡高亮
        └── save_and_close() → build_word_level_line()
              ▲ 回传三个属性：result_text / result_lrc_content / result_start_time
                → 写回表格两列 → cache_timestamps() → refresh_playback_view()
```

结果不走 signal，走**属性回传**：`LrcEditorDialog.result_lrc`（`None` = 未保存）、`WordLevelEditor.result_text / result_lrc_content / result_start_time`。

### 6.2 逐字标签格式：跨模块契约

```python
# ui/word_editor.py，模块级函数，可脱离 GUI 单测
def parse_word_level_line(text: str, default_start: int) -> list
    # -> [{'char': str, 'time': int, 'edited': bool}, ...]

def build_word_level_line(tokens: list, base_time: int) -> tuple
    # -> (full_line, content, start_tag)
    #    full_line = "[t1]字1[t2]字2"
    #    content   = "字1[t2]字2"     ← 不含行首标签
    #    start_tag = "[t1]"
```

两条约定，改任一端都会产出双标签或丢首字时间：

1. **标签在字之前**（`[t1]字1[t2]字2`），与 `core/lrc_aligner_v2._construct_line_string` 一致。
2. **首字时间由表格的时间戳列承载**，`content` 不含行首标签。`LrcEditorDialog.save_lrc` 直接做 `f"{时间戳列}{内容列}"` 拼接。

### 6.3 编辑交互

**没有拖拽字卡的实现。** 字级时间戳只有三条修改途径：

1. **鼠标**：单击字卡 → seek 到该字时间（只定位不改值）；**双击字卡 → 把当前播放位置写为该字时间**。
2. **键盘**（`WordLevelEditor.keyPressEvent`，`word_editor.py:361-431`）：

   | 按键 | 行为 |
   |---|---|
   | `Space` | 播放/暂停 |
   | `Enter` | 对当前字打点，然后跳下一字 |
   | `←` `→` | 选前/后一字并 seek |
   | `↑` `↓` | 当前字 **±50ms** 微调 |
   | `J` `L` | 播放位置 ∓500ms |
   | `R` | 重播本句 |
   | `Ctrl+Z` / `Ctrl+Shift+Z` / `Ctrl+Y` | 撤销 / 重做 |
   | `Ctrl+S` | 保存并关闭 |

3. **波形拖拽**：按住左键横向拖动持续 `seek_requested`，配合 `Enter` 打点用（拖的是播放头，不是字）。

行级编辑器的键盘处理挂在表格上，方式是**猴补丁**：`self.table.keyPressEvent = self.table_key_event`（`editor_dialog.py:274`）。

| 按键 | 行为 |
|---|---|
| `Space` | 播放/暂停 |
| `Enter` | `stamp_current_time()` 智能同步写入 + 自动选中下一行 |
| `Ctrl+←/→` | 当前行 ∓100ms |
| `J` `L` | 播放位置 ∓1000ms |
| `Ctrl+Z` / `Ctrl+Y` / `Ctrl+Shift+Z` | 撤销 / 重做 |
| `Ctrl+S` | 保存并应用 |
| 其他 | 透传 `QTableWidget.keyPressEvent` |

另有鼠标端的**时间轴偏移工具条**：作用域（全部 / 当前行至末尾 / 仅选中行）× 快捷按钮 `±50/±200ms` 或 SpinBox 自定义（±30000ms，步进 50）。

### 6.4 撤销/重做：Command + 回调注入

`ui/commands/lrc_commands.py` 里的三个类**不引用任何 Qt 控件**，只存快照 + `Callable` 回调——这正是它们能被 `tests/test_ui_helpers.py` 脱离 GUI 单测的原因。新增 Command 请照这个写法。

```python
class WordTimestampCommand(QUndoCommand):
    def __init__(self, token_index: int, old_time_ms: int, new_time_ms: int,
                 update_callback: Callable[[int, int], None],
                 description: str = "修改时间戳")

class BatchTimeShiftCommand(QUndoCommand):
    def __init__(self, tokens_backup: List[Dict[str, Any]], delta_ms: int,
                 apply_callback: Callable[[int], None],
                 description: str = "批量时间平移")

class BatchLineShiftCommand(QUndoCommand):
    def __init__(self, old_data: List[Tuple[int, str, str]],    # [(row, time_str, text)]
                 new_data: List[Tuple[int, str, str]],
                 apply_callback: Callable[[List[Tuple[int, str, str]]], None],
                 description: str = "批量时间偏移")
```

使用现状：

- `WordTimestampCommand` → `word_editor.py`（3 处），回调统一是 `_apply_token_time_update`
- `BatchLineShiftCommand` → `editor_dialog.py:499`，回调是就地定义的闭包
- `BatchTimeShiftCommand` → **仅被 `tests/test_ui_helpers.py` 使用，无生产调用点**
- `LineStampCommand` 是**例外**：定义在 `ui/editor_dialog.py:22`，构造时直接持有 `dialog` 引用，`redo/undo` 里直接操作 `dialog.table`

两个编辑器各持有**独立的 `QUndoStack`**，互不连通。字级编辑器 `accept()` 后其历史随对话框销毁，回到行级只剩「一次性替换单元格」这一步，无法逐字回退。

---

## 7. 可复用控件（`ui/components/`）

### `WaveformWidget`

```python
class WaveformWidget(QWidget):
    seek_requested = pyqtSignal(int)          # 目标时间 ms
```

主要方法：`load_audio(path, duration_ms=0)`、`set_duration` / `set_position`、`set_highlight_region(start_ms, end_ms)`（`(-1,-1)` 清除）、`set_zoom_range(start, end)`（字级编辑器用）、`set_word_markers(List[int])`。

`paintEvent` 分 5 层绘制：底板+中轴虚线 → 选区高亮 → 声波条（step=3px，已播用 accent、未播用 text_secondary）→ 字级标记（虚点线）→ 播放头 + 上下三角把手。**每帧都读 `theme_manager`**，所以它能跟随主题变化。

> `load_audio` 是**同步阻塞**调用，在对话框构造期直接跑。`utils/waveform_extractor` 有 8 条 LRU 缓存兜底，但首次打开长音频会卡 UI 线程。

### `WordChip` / `WordChipRow`

```python
class WordChip(QFrame):                       # 固定 64×64
    clicked        = pyqtSignal(int)          # token_index
    double_clicked = pyqtSignal(int)

class WordChipRow(QScrollArea):               # 固定高 96，横向滚动
    chip_clicked        = pyqtSignal(int)
    chip_double_clicked = pyqtSignal(int)
```

`WordChipRow.set_tokens(tokens)` 会清空旧字卡（`deleteLater`）后重建，子 chip 信号直接 `connect(self.chip_clicked.emit)` 转发。`highlight_index(i)` 会 `ensureWidgetVisible(chip, 100, 0)` 自动滚动居中。

`WordChip.update_style()` 只在样式**变更时**才重绘，因此需要 `set_active` / `set_time_ms` 触发才会跟上主题。

### `ClickableSlider`

```python
class ClickableSlider(QSlider):
    clicked_position = pyqtSignal(int)
```

> `mousePressEvent` 里**同时**发 `sliderMoved` 和 `clicked_position`，而两个编辑器把两者都连到 `set_position`（`editor_dialog.py:147-148`、`word_editor.py:187-188`）——单击一次会触发两次 seek。在 `set_position` 里加副作用时会被执行两遍。

### `EnhancedLrcHighlighter`

`QSyntaxHighlighter` 子类，三套格式：行级时间戳（accent 加粗）、逐字时间戳（绿色 Medium）、元数据（橙色斜体）。`highlightBlock` 里第 0 个且起点为 0 的方括号判为行级，其余判为字级。

**这是全项目唯一订阅 `theme_manager.theme_changed` 的组件**（`lrc_highlighter.py:15`）。

---

## 8. 主题与样式（`ui/styles/`）

### 提供什么

`tokens.py` 导出两个纯 dict：`DARK_THEME_TOKENS` / `LIGHT_THEME_TOKENS`，键完全对称，分 6 组 + `shadow_color`：

| 组 | 示例键 |
|---|---|
| 背景与表面 | `bg_window` `bg_card` `bg_card_head` `bg_input` `bg_output` `bg_hover` `bg_table_alt` `bg_preview` |
| 描边 | `border_light` `border_normal` `border_hover` `border_focus` |
| 文本阶梯 | `text_primary` `text_regular` `text_secondary` `text_placeholder` `text_output` |
| 品牌主色 | `accent_primary` `_hover` `_active` `_disabled` `accent_tint` |
| 功能状态色 | `accent_success` `_warning` `_danger` `_info`（各含 `_hover`） |
| 打轴高亮 | `highlight_active_row` `highlight_active_text` `karaoke_played` `karaoke_active` `karaoke_unplayed` |

`theme_manager.py` 提供全局单例：

```python
class ThemeManager(QObject):
    theme_changed = pyqtSignal(str)           # 'dark' | 'light' | 'auto'

    current_theme -> str        (property)
    accent_color  -> str        (property)    # 恒为 "#F25378"，硬编码
    is_dark()     -> bool
    get_tokens()  -> dict
    get_color(token_name, fallback="#F25378")  -> str
    get_qcolor(token_name, fallback="#F25378") -> QColor
    set_theme(theme_name)
    apply_to_app()
    generate_stylesheet() -> str

theme_manager = ThemeManager()                # 模块末尾的全局单例
```

`HAS_FLUENT` 是 import 保护标志，qfluentwidgets 缺失时降级为纯 QSS。

### 三种消费方式（并存）

| 方式 | 例子 | 能否跟随主题切换 |
|---|---|---|
| ① 全局 QSS | `apply_to_app()` → `QApplication.setStyleSheet(generate_stylesheet())` | ✅ |
| ② 构造期内联 `setStyleSheet` | `generate_page.py:77` 等十余处 | ❌ 颜色在构造那一刻固化 |
| ③ 运行时读取 | `WaveformWidget.paintEvent`、`WordChip.update_style`、`editor_dialog.set_row_highlight`、`word_editor.update_preview_display` | ✅ |

### 切换流程

```
SettingsPage.theme_combo.currentIndexChanged
  → SettingsPage._on_theme_changed()
      ├─ theme_manager.set_theme(code)                      ← 第 1 次
      │     ├─ setThemeColor(accent)
      │     ├─ setTheme(Theme.DARK/LIGHT/AUTO)
      │     ├─ QApplication.setStyleSheet(generate_stylesheet())
      │     └─ theme_changed.emit(code) → Highlighter.rehighlight()
      └─ theme_applied.emit(code)
            → LyricsGenApp.on_theme_applied → theme_manager.set_theme(code)   ← 第 2 次（重复）
```

启动路径在页面构造**之前**完成：`LyricsGenApp.__init__` 读 `config["THEME"]`（默认 `"dark"`）→ `theme_manager.set_theme(...)`（`main_window.py:47-48`，早于 `:63-65`）。

---

## 9. 改动前请注意

按影响面从大到小：

1. **主题切换只对少数组件生效。** `theme_changed` 全项目仅一处订阅。所有走「构造期内联 `setStyleSheet`」的标签在运行时切主题后保持旧色。**新增组件时若照抄内联写法，会继续扩大这个不一致面**——需要跟随主题就用方式 ③。

2. **`HAS_FLUENT` 是个易碎的开关。** `theme_manager.py` 顶部用一条 `from qfluentwidgets import ...` 的 try/except 决定整个 Fluent 主题注入块跑不跑。**只要其中任何一个名字在当前 qfluentwidgets 版本里不存在，整块就静默失效**，主题只剩 QSS 那一层，Fluent 控件不跟随。
   这里踩过一次：代码曾 import `setCustomThemeColor`（该 API 在 qfluentwidgets 1.11.x 中根本不存在，正确的是 `setThemeColor`），导致 `HAS_FLUENT` 长期恒为 False。现在这条 import 只保留真正用到的 4 个符号，且有 `tests/test_ui_helpers.py::test_fluent_theme_engine_is_wired` 守着。**往这条 import 里加名字前先确认它在目标版本存在。**

3. **`is_dark()` 对 `auto` 走系统解析。** `apply_to_app()` 给 qfluentwidgets 的是真正的 `Theme.AUTO`，而 `setTheme(Theme.AUTO)` 会把 `qconfig.theme` 解析成实际的 LIGHT/DARK；`is_dark()` 复用 `isDarkTheme()` 的结果，保证自绘部分与 Fluent 控件看到的是同一个值。
   没有 qfluentwidgets 时无从判断系统色，退回 dark。改这里要保持两边一致，否则浅色系统下会出现「Fluent 控件是亮的、波形/行高亮/字卡是暗的」。

4. **不要写 `import ui.styles.theme_manager as m`。** `ui/styles/__init__.py:2` 导出了同名单例 `theme_manager`，它作为 `ui.styles` 的属性**遮蔽了子模块**；Python 3.7 起 `import a.b as c` 走 `getattr` 优先，拿到的会是 `ThemeManager` **实例**而不是模块。需要模块对象（例如测试里 monkeypatch 模块属性）请用 `sys.modules["ui.styles.theme_manager"]`。

3. **全局 QSS 与 QFluentWidgets 相互覆盖。** `generate_stylesheet()` 里的 `QWidget{...}` / `QPushButton{...}` / `QTextEdit{...}` 是无选择器限定的宽泛规则，而 `PrimaryPushButton`、`TableWidget` 等 Fluent 控件都是它们的子类。改这段 QSS 会波及所有 Fluent 控件；升级 qfluentwidgets 也可能被它压住。
   顺带：`editor_dialog.py` 里给按钮设的 `objectName` `warning`/`info`/`success`/`secondary` **在当前 QSS 中没有对应规则**（只定义了 `#primary`）。

4. **主窗口与 GeneratePage 双向穿透耦合。** `main_window` 多处直接读写页面内部控件（`status_lbl` 在 `:236, 249, 271, 298, 312, 325`，`audio_path` 在 `:353`）。重命名会静默打断进度显示与保存路径推导。

5. **`ModelPage` 自建 `ConfigManager`**（`model_page.py:62`），且 `ModelManager(model_dir)` 在 `__init__` 里就固化了目录。用户改完 `MODEL_DIR` 保存后，已存在的 `ModelPage` 仍指向旧目录（`refresh_list()` 不重读配置）；同一进程同时存在两份 `ConfigManager`，后写者覆盖前者。

6. **下载线程无关闭清理。** `download_threads` 只在 `_on_finished` 中移除；`ModelPage` 没有 `closeEvent`，`LyricsGenApp.closeEvent` 只处理推理子进程。下载中退出应用时 `QThread` 不会被 `quit/wait`。另外 `_on_finished` 在 GUI 线程里 `thread.wait()`，是一次同步阻塞。

7. **时间戳正则在四处独立重复**，均写死 2 位分钟 + 2~3 位小数：`editor_dialog.py`（多处）、`word_editor.py:32/38`、`lrc_highlighter.py:50/55`，以及间接经 `LrcParser`。不支持小时或 1 位小数；扩展格式需同步改全部位置。

8. **token 单调性无保护。** `sync_highlight` 用 `if pos >= t['time']: active_idx = i else: break` 求当前字，隐含要求 tokens 时间递增；而 `_apply_token_time_update` 只改单值不排序不钳制（`↑/↓` 微调、双击打点都可能造成逆序）。逆序后高亮会提前 `break`。

9. **翻译行识别依赖「相邻行时间戳字符串完全相同」**（`editor_dialog.py:306-307`），且 `load_lrc_data` 只在构造时跑一次。批量偏移后若两行时间戳不再相同，`translation_rows` 不会重算。

10. **`LineStampCommand` 用 `setItem` 整体替换单元格**，新 item 不带 background/foreground；而 `highlight_current_line` 靠 `target_row != last_highlight_row` 去重，撤销/重做发生在当前高亮行时不会重新着色，该行会失去高亮直到播放头移到别处。

11. **两个编辑器的清理不对称。** `LrcEditorDialog` 三个出口（`accept`/`reject`/`closeEvent`）都做了 `stop_and_release()`；`WordLevelEditor` **没有覆写 `reject()`**，点「取消」时 40ms timer 与 player 仍短暂运行，依赖上层 `deleteLater()` 兜底。

12. **猴补丁 `self.table.keyPressEvent = self.table_key_event`**（`editor_dialog.py:274`）替换的是实例方法而非子类化。把 `QTableWidget` 换成 Fluent 的 `TableWidget` 或引入委托时，事件路径容易失效且不易察觉。

13. **死代码**：`ModelManagerDialog` / `SettingsDialog` 无任何调用点。若后续接线启用前者，会与导航里的 `ModelPage` 同时存在两个实例、两套 `download_threads` 和两个 `ConfigManager`。`BatchTimeShiftCommand` 仅被测试引用，改它不影响运行时但会挂掉 `tests/test_ui_helpers.py`。

---

## 10. UI 依赖的 core/utils 符号

改 `core/` 时，以下是 UI 侧的实际契约面：

| 来源 | 符号 |
|---|---|
| `config` | `ConfigManager, LANGUAGES, ALIGNER_ENGINES, VOCAL_MODELS, DEFAULT_VOCAL_MODEL, PROMPT_DEFAULTS, TIMEOUT_CHECK_INTERVAL` |
| `core.lrc_parser` | `LrcParser.parse(content, ext) -> str`；属性 `headers / lines_text / translations / lines_timestamps` |
| `core.worker_types` | `WorkerArgs` |
| `core.worker_launcher` | `daemon_worker_entry` |
| `core.worker_policy` | `decide_worker_recovery` |
| `core.model_manager` | `ModelManager, ModelInfo, ModelDownloader, ModelType, DownloadStopped` |
| `utils.time_utils` | `format_ms(ms) -> "mm:ss.mmm"`、`parse_time_tag(tag) -> int`（失败返回 `-1`） |
| `utils.waveform_extractor` | `extract_waveform_peaks(path, samples_per_second=100) -> (np.ndarray, float)` |

---

## 11. 相关测试

`tests/test_ui_helpers.py` 是唯一覆盖 UI 层的测试，且**不 import PyQt6 的窗口部件**，只测能脱离 GUI 的纯逻辑：`ui.commands.lrc_commands` 三个 Command、`ui.components.word_chip` 的时间格式化、`ui.styles.theme_manager` / `tokens`、以及 `utils` 侧的两个函数。

新增 UI 逻辑时，把可测的纯函数（如 `parse_word_level_line` / `build_word_level_line` 那样的模块级函数）与控件分开，是本项目既有的可测性策略。
