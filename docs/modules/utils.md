# utils/ —— 日志、时间、波形

> 面向要改这份代码的开发者。只描述现状，不含改进建议。
> 相关：[core.md](core.md) · [core-alignment.md](core-alignment.md) · [ui.md](ui.md) · [config.md](config.md)

`utils/` 是**依赖图的最底层**：三个模块都不 import 项目内的任何其他模块（不依赖 `config`、`core`、`ui`）。它们被 core 和 ui 双向消费，改动的爆炸半径最大。

| 文件 | 行数 | 职责 |
|---|---|---|
| `logger_v2.py` | 79 | 全局日志器工厂，文件写入失败时降级为仅控制台 |
| `time_utils.py` | 104 | 毫秒/秒 ↔ `mm:ss.mmm` 双向转换 |
| `waveform_extractor.py` | 208 | 为 UI 波形绘制提取归一化振幅峰值 |

> **旧模块已删除，勿引用**：`utils/logger.py` → 用 `utils/logger_v2.py`。

---

## 1. `logger_v2.py`

设计目标写在模块 docstring 里：**绝不让日志系统导致应用崩溃**。

```python
def setup_logger(name="AutoKaraoke", level=logging.INFO)   # -> logging.Logger
def get_logger(name="AutoKaraoke")                         # 纯 getLogger 薄封装，不做任何配置
def _get_default_log_dir() -> str
def _ensure_log_dir(log_dir: str) -> str
```

### 1.1 日志目录决策链

| 优先级 | 来源 | 说明 |
|---|---|---|
| 1 | 环境变量 `AUTOKARAOKE_LOG_DIR` | **只要非空就直接返回**，不做存在性/可写性检查 |
| 2 | Windows | `%LOCALAPPDATA%\AutoKaraoke\logs`；变量为空时退化为 `~\AutoKaraoke\logs` |
| 3 | 其他平台 | `~/.autokaraoke/logs` |

创建回退链（`_ensure_log_dir`）：依次尝试 `(传入的 log_dir, <cwd>/logs)`，第一个 `makedirs` 成功的胜出；两个都失败时再执行一次**无 try 包裹**的 `makedirs`，让 `OSError` 抛给 `setup_logger` 捕获。

### 1.2 幂等守卫 —— 测试体系依赖它

```python
if logger.handlers:
    return logger        # ← 已有任何 handler（包括 NullHandler）就原样返回
```

`tests/conftest.py` 正是利用这一点：在收集测试前先给几个 logger 名塞 `NullHandler`，之后的 `setup_logger` 调用就会提前返回，从而**测试期间不落盘日志**。详见 [tests.md](tests.md)。

### 1.3 Handler 配置

| | Console | File |
|---|---|---|
| 类型 | `StreamHandler(sys.stdout)` | `RotatingFileHandler` |
| level | 入参 `level`（默认 INFO） | `DEBUG` |
| format | `%(levelname)s: %(message)s`（无时间戳） | `%(asctime)s - %(name)s - [%(levelname)s] - %(funcName)s:%(lineno)d - %(message)s` |
| 轮转 | — | 单文件 10 MB，保留 5 个备份 |

logger 本身 `setLevel(DEBUG)` + `propagate = False`。净效果：**文件记 DEBUG 及以上，控制台记 INFO 及以上**。

**文件名由 logger name 决定**，不同 name 写不同文件。当前实际会产生的日志文件：

| `setup_logger(name)` | 调用位置 |
|---|---|
| `"ModelCache"` / `"WorkerDaemon"` / `"Worker"` | `core/whisper_worker.py` |
| `"Worker"` | `core/lrc_aligner_v2.py`（模块导入期） |
| `"CTCAligner"` | `core/ctc_aligner.py`（模块导入期） |
| `"VocalSeparator"` | `core/vocal_separator.py`（模块导入期） |

### 1.4 降级行为

文件 handler 的整个构建块包在 `try/except OSError` 中。捕获后向 `sys.stderr` 写一行 `Warning: failed to create log file handler: ...`，然后**正常返回只含 console handler 的 logger**。

> 只捕获 `OSError`。其他异常类型会向上抛出。

---

## 2. `time_utils.py`

```python
def _format_total_ms(total_ms: int) -> str                              # 唯一的格式化内核
def format_ms(ms: float) -> str
def parse_time_tag(tag: str) -> int                                     # 返回【毫秒】
@lru_cache(maxsize=1024)
def format_time(seconds: float, time_offset: float = 0) -> str          # 接受【秒】
def seconds_to_ms(seconds: float) -> int
def ms_to_seconds(milliseconds: int) -> float
```

> **单位约定要记牢**：`parse_time_tag` 返回**毫秒**，`format_time` 接受**秒**，`LrcParser.lines_timestamps` 存的是**秒**。

### 2.1 `_format_total_ms` —— 所有输出格式的单点来源

```python
total_ms = max(0, total_ms)
minutes, remainder = divmod(total_ms, 60000)
seconds, milliseconds = divmod(remainder, 1000)
return f"{minutes:02d}:{seconds:02d}.{milliseconds:03d}"
```

- 负值一律钳到 0
- **分钟位不封顶、不进位到小时**：`format_time(3600.0)` → `"60:00.000"`；超过 99 分钟时字段自然变宽
- 秒/毫秒通过 `divmod` 天然进位，不会出现 `00:60.000`
- 输出格式恒为 `mm:ss.mmm`（3 位毫秒）

### 2.2 取整规则：两个方向不一样 ⚠️

| 函数 | 取整方式 | 实测例子 |
|---|---|---|
| `parse_time_tag` | **`int()` 截断向零** | `"[00:00.9999]"` → `999`（不是 1000） |
| `format_ms` / `format_time` / `seconds_to_ms` | **`round()`，banker's rounding**（四舍六入五取偶） | `format_ms(0.5)` → `00:00.000`；`format_ms(1.5)` → `00:00.002`；`format_ms(2.5)` → `00:00.002` |

`format_time` 的其他实测边界：

```
format_time(-1.0, 0.5)  == "00:00.000"     # 先加偏移再钳零
format_time(119.9999)   == "02:00.000"     # 进位
format_time(59.9996)    == "01:00.000"
```

> 逐字 LRC 的时间精度对这套进位规则敏感，`tests/test_time_utils.py` 有专门的边界测试。

### 2.3 `parse_time_tag` 的解析规则

| 输入 | 输出 | 说明 |
|---|---|---|
| 空串 / `None` / 非字符串 | `-1` | `AttributeError` 也被捕获 |
| `"01:23.45"` | `83450` | `strip("[]")` 只剥两端方括号，**无括号也能解析** |
| `"[00:01.00.00]"` | `-1` | 按 `:` 切分后段数必须为 2 或 3 |
| `"[00:01:50]"` | `1500` | 3 段拼成 `"01.50"`，**冒号等价于小数点** |
| `"[-01:00.00]"` | `0` | 末尾 `max(0, ...)` |
| `"[00:60.00]"` | `60000` | **不做取值范围校验** |
| `"[1:2.3]"` | `62300` | 分钟位不限位宽 |

失败统一返回 `-1`（捕获 `ValueError` / `IndexError` / `AttributeError`）。

### 2.4 `seconds_to_ms` / `ms_to_seconds`

- `seconds_to_ms = int(round(seconds * 1000))` —— 仍是 banker's rounding，且**不钳零**，负数原样返回（`seconds_to_ms(-1.0005)` → `-1000`）
- `ms_to_seconds = milliseconds / 1000.0` —— 纯除法，无钳制
- `ms_to_seconds` 目前**没有测试覆盖**

### 2.5 消费方

| 函数 | 消费方 |
|---|---|
| `parse_time_tag` | `core/lrc_parser.py`、`ui/editor_dialog.py`、`ui/word_editor.py` |
| `format_time` | `core/lrc_aligner_v2.py` |
| `format_ms` | `ui/editor_dialog.py`、`ui/word_editor.py`、`ui/components/clickable_slider.py`、`ui/components/waveform_widget.py`、`ui/components/word_chip.py` |

---

## 3. `waveform_extractor.py`

```python
def extract_waveform_peaks(audio_path: str, samples_per_second: int = 100) -> Tuple[np.ndarray, float]
def _extract_via_av(audio_path: str, samples_per_second: int)   -> Tuple[Optional[np.ndarray], float]
def _extract_via_wave(audio_path: str, samples_per_second: int) -> Tuple[Optional[np.ndarray], float]
```

返回 `(peaks, duration_seconds)`：`peaks` 是 `shape (N,)` 的 `float32` ndarray，取值 `[0.0, 1.0]`，`N ≈ duration * samples_per_second`。

**唯一调用点**：`ui/components/waveform_widget.py:46`，用默认 `samples_per_second=100`。

> 本模块用的是标准 `logging.getLogger(__name__)`，**不走 `logger_v2`**。

### 3.1 主入口流程

```
路径为空或不存在 → 立即返回 (zeros(0), 0.0)，不写缓存
        ↓
缓存键 = (abspath, mtime, samples_per_second)      # getmtime 失败时 mtime = 0.0
        ↓ 命中 → 先 pop 再重新插入（维持插入序 LRU）
        ↓ 未命中
_extract_via_av()      ← 首选，PyAV
        ↓ 返回 None 或空数组
_extract_via_wave()    ← 降级，纯标准库
        ↓ 仍为 None → (zeros(0), 0.0)
写入缓存，while len(_CACHE) > 8: 淘汰最早插入项
```

> **一个链式副作用**：`_extract_via_wave` 对不支持的位宽（如 24-bit，`sampwidth == 3`）返回 `(None, duration)`。回到主入口后 `if peaks is None` 分支会把 `duration` 一并覆盖为 `0.0`。

### 3.2 AV 路径（首选）

- `import av` 放在**函数内部**，`ImportError` → 返回 `(None, 0.0)`。因此 **PyAV 是软依赖**。
- `hop_size = max(1, int(sample_rate / samples_per_second))` —— 默认 100 时约 441 或 480 个样本一格（约 10 ms）
- 逐帧 `to_ndarray()`；`ndim == 2` 时 `mean(axis=0)` 降单声道
- dtype 归一化：`int16 / 32768.0`、`int32 / 2147483648.0`、`uint8 → (x-128)/128`，然后取绝对值
- **缓冲策略**：帧数据 append 到 list，累计 ≥ `hop_size * 50` 时才 `concatenate` 一次，`reshape(num_chunks, hop_size).max(axis=1)` 向量化求峰值，余数留回缓冲
- **全局自适应归一化**：`max_val = peaks.max()`，`> 1e-4` 时整体除以它，再 `clip(0, 1)`
- 任意异常 → `logger.warning(...)` + 返回 `(None, 0.0)`
- `finally` 中无条件 `container.close()`（再套一层 try/except），注释说明是为避免文件句柄泄漏

### 3.3 wave 路径（降级）

- 纯标准库 `wave` 模块
- **一次性 `readframes(nframes)` 把整个文件读进内存**
- 位宽支持 2 字节（int16）、1 字节（uint8）、4 字节（int32）；**其他位宽返回 `(None, duration)`**
- 多声道 `reshape(-1, channels).mean(axis=1)`
- 同样做全局归一化 + clip
- 任意异常 → **静默返回 `(None, 0.0)`，此路径不记日志**

### 3.4 性能特征

- AV 路径是单遍解码 + 分批向量化，峰值内存约 `hop_size * 50` 个样本；wave 路径是全量载入
- 默认参数下 3 分钟歌曲输出约 18,000 个 float32（约 72 KB）
- **缓存 8 条槽位**，按 `路径 + mtime + 采样密度` 区分，切歌不会无限增长
- **调用是同步阻塞的**，UI 侧在对话框构造期直接跑（`editor_dialog.py:280`、`word_editor.py:144`），首次打开长音频会卡住 UI 线程

### 3.5 依赖声明现状

- **`av`（PyAV）未出现在 `requirements.txt` 或 `pyproject.toml`** 中，但它是首选后端。本机 `.venv` 里实际装有 `av 18.1.0`（可能由 `audio-separator` 等传递引入）。未装 PyAV 时会静默降级到 wave 路径，只能处理 WAV。
- `requirements.txt` 声明的 `audioread>=3.0.0` 在 Python 代码中**仅出现在 `core/vocal_separator.py:106` 的一句报错文案里**，无实际 import。

---

## 4. 改动前请注意

1. **`utils/` 是最底层，改动爆炸半径最大。** `format_ms` 被 5 个 UI 组件消费，`parse_time_tag` 被解析器和两个编辑器消费。

2. **两个方向的取整规则不同**（截断 vs banker's rounding），且都有测试锁定。统一它们会同时挂掉 `tests/test_time_utils.py` 和 `tests/test_lrc_aligner_basic.py` 里锁定输出字符串的用例。

3. **`_format_total_ms` 是所有时间字符串输出的单点来源**，改它会影响 LRC 文件内容、UI 时间标签、字卡显示三处。分钟不进位到小时是既定行为（`60:01.000`），有测试锁定。

4. **`setup_logger` 的幂等守卫是测试基础设施的一部分**，改掉 `if logger.handlers: return` 会让测试开始往磁盘写日志。

5. **`waveform_extractor` 的测试覆盖非常薄**：只有一个「不存在文件返回空数组 + 0.0」的断言。AV/wave 两条解码路径、缓存与 LRU 淘汰均无测试，改动时没有回归保护。

6. **PyAV 未声明为依赖**，不要假设它一定存在。
