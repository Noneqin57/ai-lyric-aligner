# core/ —— 处理链路与进程模型

> 面向要改这份代码的开发者。只描述现状，不含改进建议。
> 对齐算法（`lrc_parser` / `lrc_aligner_v2` / `ctc_aligner`）另见 **[core-alignment.md](core-alignment.md)**。
> 相关：[ui.md](ui.md) · [config.md](config.md) · [utils.md](utils.md)

---

## 1. 这一层负责什么

`core/` 是**与 Qt 完全解耦的纯 Python 核心资产**。它只依赖 `config` 和 `utils/`，从不 import `ui/`。前端可以整体替换，core 不能被破坏。

一条贯穿全层的约束：**主进程绝不加载 torch**。真实的 torch 导入只发生在推理子进程内。三个模块各自用不同手段维持这一点：

| 模块 | 手段 |
|---|---|
| `worker_launcher.py` | 函数体内延迟 import（**主进程唯一的入口**） |
| `whisper_worker.py` | 顶层硬 import torch/stable_whisper —— 靠上面那层保证它只在子进程被导入 |
| `vocal_separator.py` | `try/except ImportError: torch = None` |
| `ctc_aligner.py` | `try/except` 守卫 + `torch is None` 时抛 ImportError |

守卫的直接动机是 CI：`requirements-test.txt` 只装 pytest + requests，**CI 不装 torch**，靠守卫这些模块才能被导入并测试。

---

## 2. 完整处理链路

```
[主进程]  main_window 构造 WorkerArgs
             │  task_queue.put(args)
             ▼
[子进程]  worker_launcher.daemon_worker_entry   ← torch-free 跳板
             │  函数体内才 import whisper_worker
             ▼
          whisper_worker.daemon_worker           ← 常驻循环，阻塞 get()
             │
             ▼
          run_inference_task
             │
             ├─(可选) VocalSeparator.separate()  ── audio-separator / RoFormer
             │         产出干声 WAV，替换 align_target_audio
             │
             ├─ 引擎分派
             │   ├─ engine=="ctc" 且有底稿 → CTCAligner.align()      (TorchAudio MMS_FA)
             │   └─ 否则 → stable_whisper.load_model()
             │                ├─ 有底稿 → model.align()
             │                └─ 无底稿 → model.transcribe()
             │      两条路都产出同构的 {"segments":[{..., "words":[...]}]}
             ▼
          LrcAligner.run(result, ...)            ← 无条件执行，见 core-alignment.md
             │  difflib 对齐 → 幻觉清洗 → 插值 → 强制校准 → 硬边界压缩
             ▼
          result_queue.put(("success", 逐字LRC文本))
```

> **关键：CTC 与 Whisper 是并联的，但它们与 `LrcAligner` 是串联的。**
> `whisper_worker.py:286-293` 无条件把 `result` 喂给 `LrcAligner.run()`。CTC 的输出同样会经历幻觉清洗、插值、强制校准、硬边界压缩。把 CTC 当成「绕过 LrcAligner 的另一条路」是错的。

### 文件职责速查

| 文件 | 行数 | 职责 |
|---|---|---|
| `worker_types.py` | 42 | `WorkerArgs` dataclass —— 主↔子进程唯一的参数载体 |
| `worker_launcher.py` | 16 | torch-free 跳板，只做延迟导入 |
| `worker_policy.py` | 17 | `decide_worker_recovery` 纯函数 —— 子进程崩溃后怎么办 |
| `whisper_worker.py` | 313 | 常驻子进程主体：任务循环、引擎分派、模型缓存 |
| `vocal_separator.py` | 186 | audio-separator 封装，产出干声轨 |
| `model_manager.py` | 262 | 模型枚举/删除/断点续传下载 |
| `lrc_parser.py` | 190 | LRC/TXT/SRT 解析 → 见 [core-alignment.md](core-alignment.md) |
| `lrc_aligner_v2.py` | 587 | difflib 对齐流水线 → 见 [core-alignment.md](core-alignment.md) |
| `ctc_aligner.py` | 433 | TorchAudio MMS_FA 强制对齐 → 见 [core-alignment.md](core-alignment.md) |

> **旧模块已删除，勿引用**：`core/lrc_aligner.py` → 用 `lrc_aligner_v2.py`；`utils/logger.py` → 用 `utils/logger_v2.py`。远端 `web` 分支的 core 仍 import 已删除的 `lrc_aligner`，直接 checkout 会 import 失败。

---

## 3. 进程模型与 IPC 协议

主进程创建 3 条 `multiprocessing.Queue` + 1 个 `Event`（`ui/main_window.py:52-55`），随 `Process(args=...)` 传入。

### 3.1 `task_queue`（主 → 子；worker 侧形参名为 `input_queue`）

| 消息 | 类型 | 子进程处理 |
|---|---|---|
| `"EXIT"` | `str` 字面量 | 清模型缓存 → `break` 退出循环 → 进程结束 |
| `WorkerArgs` 实例 | dataclass | 执行一次 `run_inference_task` |
| 其他 | 任意 | **静默丢弃，无任何回应**（`whisper_worker.py:99` 无 else 分支） |

### 3.2 `progress_queue`（子 → 主）

纯 `str`，两种形态：

| 形态 | 主进程处理 |
|---|---|
| `"PROGRESS:<int>"` | 取整 → `generate_page.update_progress(val)`；`ValueError/IndexError` 静默忽略 |
| 其他任意字符串 | 直接 `status_lbl.setText(msg)`，如 `"运行设备: CUDA"` |

**进度值是一条跨模块拼出来的全局轴**，改一处会造成进度回跳：

| 阶段 | 未启用人声分离 | 启用人声分离 |
|---|---|---|
| VocalSeparator 各步 | — | 5 → 10 → 15 → 25 |
| CTC 分支入口 | 15 | 35 |
| Whisper 模型加载 | 10 | 40 |
| 开始对齐 | 30 | 55 |
| CTCAligner 内部 | 35 | 35 |
| 合成结果 | 90 | 90 |
| 完成 | 100 | 100 |

### 3.3 `result_queue`（子 → 主）

**统一为二元组 `(str, payload)`**，主进程用 `result_type, result_data = get_nowait()` 解包——**任何非二元组消息都会抛异常**。

| 元组 | payload | 产生位置 |
|---|---|---|
| `("success", lrc_content)` | `LrcAligner` 生成的完整 LRC 文本 | `whisper_worker.py:298` |
| `("aborted", None)` | 恒为 `None` | `whisper_worker.py:191, 258, 280, 296`（4 处） |
| `("error", msg)` | 中文错误文案 | `:118`（daemon 级）、`:304`（OOM）、`:309`（通用） |

> **每个任务必须且只能产出一条结果。** 漏发会让 UI 的 QTimer 空转；多发会让下一个任务读到脏消息。
> `run_inference_task` 的 `except Exception` 分支按 `stop_event` 分流：已置位 → `("aborted", None)`，未置位 → `("error", ...)`。**两条都必须发**——早先的版本在 stop 期间抛异常时什么都不发，子进程还活着所以崩溃恢复不触发，`is_running_task` 保持 True 挡住下一次 `start_task`，UI 会一直卡在「运行中」直到重启。回归测试：`tests/test_whisper_worker.py`。

### 3.4 `stop_event`

主进程 `stop_task` 时 `set()`，`start_task` 开头 `clear()`；子进程取到任务时也 `clear()` 一次。同一个 Event 透传给 `VocalSeparator.separate` / `CTCAligner.align` / `LrcAligner.run`。

`run_inference_task` 里有 **5 个检查点**：分离后（`:190`）、加载模型前（`:241`）、`:257`、`:279`、`:295`。

---

## 4. `worker_types.py` —— WorkerArgs

主↔子进程之间**唯一**的参数载体。刻意不 import torch，因此可在无 GPU 环境直接构造并单测。

```python
@dataclass
class WorkerArgs:
    # ── 必填（位置参数）
    audio_path: str
    model_size: str
    language: str
    ref_text: str
    lrc_parser_data: Dict[str, Any]       # 仅 headers / lines_text / translations，不含时间戳
    time_offset: float
    initial_prompt_input: str
    # ── 可选
    model_dir: str = None                 # 标注 str 但默认 None
    release_vram: bool = True
    lrc_timestamps: List[float] = field(default_factory=list)   # 行级时间戳走这里
    enable_force_calibration: bool = True
    enable_avg_distribution: bool = False
    calibration_threshold: float = CALIBRATION_THRESHOLD        # = 1.5
    aligner_engine: str = "whisper"                             # "whisper" | "ctc"
    enable_vocal_separation: bool = False
    vocal_separation_model: str = "mel_band_roformer_vocals.ckpt"
```

几个容易踩的点：

- **`lrc_parser_data` 不含时间戳**，行级时间戳单独走 `lrc_timestamps` 字段，在子进程侧被塞回 parser（`whisper_worker.py:151`）。
- **`vocal_separation_model` 存的是 `config.VOCAL_MODEL_REGISTRY` 的键**，不是权重文件名。真实文件名由 `resolve_model_filename` 二次解析。
- **新增字段必须可 pickle**——这个实例要走 multiprocessing 序列化。

`__post_init__` 的四条兜底（`worker_types.py:28-42`，全部被测试锁定）：

1. `lrc_timestamps is None` → `[]`
2. `aligner_engine` 非法或为假值 → `"whisper"`；合法值统一 `.lower()`（`"CTC"` → `"ctc"`）
3. `vocal_separation_model` 为假值 → **硬编码字面量**回落（没用 `config.DEFAULT_VOCAL_MODEL`）
4. `calibration_threshold` 为 None / ≤0 / 无法 float 化 → 回落 `CALIBRATION_THRESHOLD`。注意合法值**不会**被转成 float，原类型保留

---

## 5. `worker_launcher.py` —— torch-free 跳板

```python
def daemon_worker_entry(task_queue, result_queue, progress_queue, stop_event):
    from core.whisper_worker import daemon_worker      # ← 延迟导入，全部意义所在
    daemon_worker(task_queue, result_queue, progress_queue, stop_event)
```

原理：Windows spawn 模式下 `Process(target=...)` 只按「模块路径 + 函数名」序列化引用，torch 的真实加载发生在子进程执行函数体时。

> **在本模块顶层新增任何 import（尤其间接引入 torch 的模块）会直接破坏「主进程不加载 torch」的设计目标。**
> 参数顺序与 `daemon_worker(...)` 及 `main_window` 的 `args=` 元组三处强耦合，改一处要同步三处。

---

## 6. `worker_policy.py` —— 崩溃恢复决策

把「子进程死掉后该怎么办」抽成无依赖的纯函数，脱离 GUI 可单测。**改恢复逻辑只动它。**

```python
def decide_worker_recovery(is_running_task: bool,
                           has_pending_args: bool,
                           retry_attempted: bool) -> str:
    if not is_running_task:
        return "restart"
    if has_pending_args and not retry_attempted:
        return "retry"
    return "error"
```

| is_running_task | has_pending_args | retry_attempted | 返回 |
|---|---|---|---|
| False | 任意 | 任意 | `"restart"`（空闲优先，静默拉起） |
| True | True | False | `"retry"`（重启 + 重投任务） |
| True | True | True | `"error"` |
| True | False | 任意 | `"error"` |

**分支顺序（先判 `is_running_task`）被测试锁死**：`decide_worker_recovery(False, True, True) == "restart"`。

主进程侧的消费见 [ui.md §4.3](ui.md)。因为 `start_task` 每次重置 `retry_attempted = False`，**每个任务最多自动重试一次**。

---

## 7. `whisper_worker.py` —— 子进程主体

### 7.1 公开接口

```python
def preprocess_cjk_spaces(text)                      # CJK 逐字加空格，给 model.align 的 ref_text 用
class ModelCache:
    def get(self)                                    # -> (model, model_size)
    def set(self, model, model_size)                 # model 为 None 时直接 return
    def clear(self, force=True)                      # force=False 时什么都不做
    def is_cached(self, model_size)
_model_cache = ModelCache()                          # 模块级全局单例

def daemon_worker(input_queue, result_queue, progress_queue, stop_event)
def run_inference_task(args: WorkerArgs, result_queue, progress_queue, stop_event)
```

`get_attr`（`:21-23`）是**死代码**，全仓库无调用点；`LrcAligner` 用的是自己的 `_get_attr`。

### 7.2 `daemon_worker` 循环

```
while True:
    task = input_queue.get()                  # 阻塞
    ├─ "EXIT"        → clear(force=True) → break
    ├─ WorkerArgs    → stop_event.clear() → run_inference_task() → gc + empty_cache（保留模型缓存）
    └─ 其他          → 静默丢弃
  except Exception:
    记 traceback；若 task_active 为真则补发 ("error", ...) 防 UI 永久等待；sleep(1) 防死循环
```

主进程侧关闭走三级降级：`put("EXIT")` → `join(3s)` → `terminate()+join(1)` → `kill()+join(1)`。进程 `daemon = True`。

### 7.3 `run_inference_task` 要点

1. 重建 `LrcParser`：`headers`/`lines_text`/`translations` 来自 `lrc_parser_data`，`lines_timestamps` 来自 `args.lrc_timestamps`。
2. `model_dir` 缺省为 `<cwd>/models`。
3. 设备判定 `torch.cuda.is_available()`，并推送 `"运行设备: CUDA/CPU"`。
4. **人声分离（可选）**：在 `<model_dir>/vocal_models` 下构造 `VocalSeparator`。`finally` 中**无条件** `release()`，与 `release_vram` 开关无关。
5. **引擎分派**（见 §9）。
6. `LrcAligner(...).run(result, stop_event, progress_queue)` → LRC 字符串。

### 7.4 模型缓存与 `release_vram` 的反直觉交互

```python
if not release_vram_flag:              # whisper_worker.py:247-248
    _model_cache.set(model, model_size)
```

**`release_vram=True`（默认值，`WorkerArgs` 与 config 默认配置均如此）时永不写缓存。** 跨任务的模型缓存只在用户主动关闭该开关后才生效。

切换模型时会先推送「切换模型中，释放旧模型显存...」再 `clear(force=True)`。

### 7.5 异常处理

```python
except torch.cuda.OutOfMemoryError:
    result_queue.put(("error", "显存不足！请尝试更小的模型")); _model_cache.clear(force=True)
except Exception as e:
    if stop_event.is_set():
        result_queue.put(("aborted", None))           # ← 停止期间也必须回终结消息
    else:
        result_queue.put(("error", f"错误: {str(e)}"))
finally:
    if release_vram_flag: _model_cache.clear(force=True)
```

模型加载异常统一包成 `RuntimeError(f"模型加载失败: {str(e)}")`。

> **`whisper_worker.py` 只有终结消息协议这一项测试**（`tests/test_whisper_worker.py`，CI 无 torch 会整体跳过），`worker_launcher.py` 无测试。引擎分派、模型缓存、推理路径的回归只能靠端到端跑。

---

## 8. `vocal_separator.py` —— 人声分离

封装 PyPI 包 `audio-separator`（`audio_separator.separator.Separator`），把整首歌分离出纯人声轨作为对齐输入。

```python
def resolve_model_filename(model_name: str) -> str

class VocalSeparator:
    def __init__(self, model_dir=None, model_name=DEFAULT_VOCAL_MODEL,
                 output_dir=None, device=None)
    def is_available(self) -> bool
    def separate(self, audio_path, progress_queue=None, stop_event=None) -> str
    def release(self)
```

### 8.1 模型名的三层解析

```
WorkerArgs.vocal_separation_model     "BS-Roformer-Viperx-1297.ckpt"       ← 注册表键
        ↓ resolve_model_filename（构造时即解析）
MODEL_ALIASES                         "model_bs_roformer_ep_317_....ckpt"  ← 真实权重文件名
        ↓ separator.load_model(model_filename=...)
audio-separator 从 model_file_dir 查找 / 自行下载
```

`MODEL_ALIASES` = `VOCAL_MODEL_REGISTRY` 的 3 个键 + 4 个历史简写（`mel_band_roformer` / `mel_band_roformer_vocals` / `bs_roformer` / `mdx_net`）。**未命中则原样返回**，因此支持任意自定义文件名。

### 8.2 输出与中断

- 输出目录默认 `<进程 cwd>/output/temp_vocals/`，格式 WAV，只产 Vocals 单轨。**全仓库没有任何清理 `temp_vocals` 的代码**，中间文件会持续累积。
- 文件选取：遍历返回的文件名列表，第一个含 `"vocals"`/`"vocal"` 的即为目标，都不匹配则兜底取 `[0]`。
- **中断时返回原始混音路径**（不是抛异常、不是 None）。上游 `whisper_worker.py:190-195` 靠 `stop_event.is_set()` 二次判断才不会误用混音——**调整这个返回约定需同步改上游**。
- `separator.separate(audio_path)` 这一步**无中断能力**，是整个流程最长的阻塞段。
- `self.device` 保存了但**从未传给 Separator**，设备由该库自行决定。

### 8.3 两个防御式补丁

```python
try:                          # torch 守卫
    import torch
except ImportError:
    torch = None
```

**librosa 全局猴子补丁**（`:20-31`）：模块导入时把 `librosa.get_duration` 替换为代理，将 `filename=` kwarg 改写为 `path=`（librosa 1.0.0+ 移除了 `filename`）。整段包在 `try/except Exception: pass` 里。这是**进程级全局补丁**，对进程内所有 librosa 使用者生效。

> `_DEFAULT_MODEL_FILENAME` 在**模块导入期**就索引 `VOCAL_MODEL_REGISTRY[DEFAULT_VOCAL_MODEL]`（`:57`）。从 config 移除该键会导致 import 期 KeyError，进而拖垮整个 worker 子进程。

---

## 9. 引擎选择机制

`config.ALIGNER_ENGINES` 是一个纯「code → 显示名」映射表，**只被 UI 用来填下拉框**，不含任何工厂/分派逻辑：

```python
ALIGNER_ENGINES = {
    "whisper": "Whisper 引擎 (标准/转写)",
    "ctc": "CTC 强制对齐 (歌声高精)"
}
```

生效链路：

```
UI 下拉框 (userData=code)
  → task_data["aligner_engine"]
  → WorkerArgs.aligner_engine    ← __post_init__ 白名单校验 + 小写化
  → whisper_worker.py:200-222    ← 真正的分派在这里
```

分派逻辑：

```python
if aligner_engine == "ctc" and ref_text and ref_text.strip():
    result = CTCAligner(device).align(...)
else:
    if aligner_engine == "ctc" and not ref_text.strip():
        progress_queue.put("未检测到底稿文本，CTC 模式自动切换至 Whisper 语音识别...")
    model = stable_whisper.load_model(...)
    result = model.align(...) if ref_text.strip() else model.transcribe(...)

# 无论走哪条分支：
lrc_content = LrcAligner(parser, ...).run(result, stop_event, progress_queue)
```

要点：

1. **CTC 只在「引擎=ctc **且** 有底稿文本」时启用**；选了 ctc 但没底稿会静默降级为 Whisper 转写（会推送提示消息）。
2. Whisper 分支内部还有二级分派：有底稿 → `model.align()`（`suppress_silence=True, regroup=False`）；无底稿 → `model.transcribe()`（`word_timestamps=True, vad=True`）。
3. 人声分离在两条分支**之前**统一执行，产出的 `align_target_audio` 对两条分支共用。
4. `release_vram` 对两个引擎的处理不同：CTC 分支 `finally` 里**仅当 `release_vram_flag` 为真**才 `release()`；人声分离则是无条件 `release()`。

---

## 10. `model_manager.py` —— 模型下载

### 10.1 公开接口

```python
class ModelType:
    ORIGINAL_WHISPER = "Original Whisper"
    MSST_VOCAL       = "MSST Vocal Separation"

class DownloadStopped(Exception): ...      # 用户主动停止

@dataclass
class ModelInfo:
    name: str; type: str; key: str; repo_id_or_url: str
    local_path: str = ""; size_mb: float = 0; is_downloaded: bool = False

class ModelManager:
    def __init__(self, base_dir: str)
    def get_model_list(self) -> List[ModelInfo]
    def delete_model(self, model_info: ModelInfo)

class ModelDownloader:
    def __init__(self, model_info: ModelInfo,
                 progress_callback: Optional[Callable[[int, str], None]] = None)
    def start(self); def stop(self)
```

模型源：

- **Whisper**：`ORIGINAL_WHISPER_MODELS`，6 个键 `tiny/base/small/medium/large-v2/large-v3`，URL 直连 openai CDN（`openaipublic.azureedge.net`）。**无 HuggingFace/镜像，不含 `.en` 变体、large-v1、turbo。**
- **人声分离**：`MSST_VOCAL_MODELS`，由 `config.VOCAL_MODEL_REGISTRY` 派生，托管在 `github.com/TRvlvr/model_repo/releases/`。

### 10.2 `is_downloaded` 的三条件

```python
os.path.isfile(local_path) and os.path.getsize(local_path) > 1024*1024 and not os.path.exists(local_path + ".part")
```

**文件存在 + 大于 1 MB + 无同名 `.part` 残留**，三者与运算。

### 10.3 下载流程与 `.part` 生命周期

```
start()
 └─ _download_url()                    ← 重试层，for attempt in range(1, 4)：共 3 次
      └─ _download_url_once()
           └─ _stream_download()
                ① .part 存在 → resume_pos = getsize(.part)，设 Range: bytes=N-，mode='ab'
                ② requests.get(stream=True, timeout=(5, 30))
                ③ 状态码必须是 200 或 206；返回 200（服务器不支持断点）→ 重置从头下
                ④ 分块写入，chunk_size = 1 MB，每块检查 stop_flag
                ⑤ 完整性校验（仅两项，无哈希校验）
                ⑥ os.replace(part_path, dest)     ← 原子替换
```

**`.part` 的三种归宿**：

| 情形 | `.part` | 效果 |
|---|---|---|
| 单次尝试失败（抛异常） | **保留** | 下次尝试用 Range 续传 |
| 用户暂停 | **删除**（两处都删） | 暂停后重来从 0 开始 |
| 3 次全失败 | **删除** | — |

两条失败路径都**只删 `.part`，保留 dest 处已有的完整旧模型**。

> **无 checksum 校验。** URL 路径里虽然带 SHA256，但代码从不比对；完整性只靠 content-length 与 >1 MB 大小判定。

### 10.4 进度回调协议

`Callable[[int, str], None]`，第一个参数有三种语义：

| 值 | 含义 |
|---|---|
| `0..100` | 正常百分比 |
| `-1` | 终止/错误（仅 `start()` 的 except 分支发出） |
| `-2` | 总长未知时的不确定进度 |

UI 侧目前把三者一律透传给 `pbar.setValue()`，未做分支处理。

### 10.5 死常量

`MAX_DOWNLOAD_RETRIES = 5` 和 `RETRY_BACKOFF_BASE = 2` **全仓库无引用**——实际重试次数硬编码为 3、退避固定 `time.sleep(1)`。`_stream_download` 的 `start_percent`/`end_percent` 形参也从未被调用方覆盖。

---

## 11. 改动前请注意

1. **测试用 monkeypatch 打的是模块属性。** `tests/test_model_manager.py` 通过 monkeypatch `mm.os.path.*` / `mm.requests.get` / `builtins.open` 实现——**任何把 `os.replace`/`os.path.exists` 改为局部别名或换成 `pathlib` 的重构都会让这些测试失效或失去保护**。

2. **原子写依赖 `os.replace`，`.part` 与 dest 必须同盘。** 改下载目标目录逻辑时要保持这一点。

3. **进度值是拼出来的全局轴**（见 §3.2 表格），改任一模块的 `PROGRESS:` 数值都可能造成 UI 进度回跳。

4. **`result_queue` 每任务恰好一条消息**。四处 `("aborted", None)` 后面都紧跟 `return`，`except Exception` 按 `stop_event` 分流到 aborted / error。新增提前返回的分支时别忘了发终结消息。

5. **`config.VOCAL_MODEL_REGISTRY` 是单一数据源**，被三处派生：`VOCAL_MODELS`（UI 下拉）、`MSST_VOCAL_MODELS`（下载）、`MODEL_ALIASES`（运行时解析）。增删条目要同时确认这三处。

6. **`CALIBRATION_THRESHOLD` 有两个独立来源**：`WorkerArgs` 的默认值取自 `config.CALIBRATION_THRESHOLD`，而 `LrcAligner.__init__` 自己硬编码了同一个 `1.5`（`lrc_aligner_v2.py:29`）。改 config 不会改到后者。

7. **`ModelManager.delete_model` 依赖 `model_info.is_downloaded` 早退**，传入未刷新的 `ModelInfo` 会静默不删。

8. **`vocal_separator` 的 librosa 猴子补丁是进程级的**，会影响进程内所有 librosa 使用者。

---

## 12. 测试覆盖现状

| 模块 | 测试文件 | 状态 |
|---|---|---|
| `worker_types.py` | `tests/test_worker_types.py` | 逐条锁定默认值与全部兜底分支 |
| `worker_policy.py` | `tests/test_worker_policy.py` | 覆盖全部 4 类返回情形 |
| `model_manager.py` | `tests/test_model_manager.py` | 续传 Range 头、进度、`os.replace` 参数、HTTP 416、stop 清理 |
| `vocal_separator.py` | `tests/test_vocal_separator.py` | 别名解析、目录创建、报错文案（正则锁定 `"audio-separator"` 字样）、stop 返回原路径、`release()` 幂等、librosa 补丁 |
| `lrc_parser.py` | `tests/test_lrc_parser.py` | 见 [core-alignment.md](core-alignment.md) |
| `lrc_aligner_v2.py` | `tests/test_lrc_aligner_basic.py` | 见 [core-alignment.md](core-alignment.md) |
| `ctc_aligner.py` | `tests/test_ctc_aligner.py` | 见 [core-alignment.md](core-alignment.md) |
| `whisper_worker.py` | `tests/test_whisper_worker.py` | **仅覆盖终结消息协议**（异常 → aborted/error 分流）。引擎分派、模型缓存、推理路径均无测试 |
| **`worker_launcher.py`** | — | **无测试** |

新测试照 `tests/test_worker_types.py` 的风格写。详见 [tests.md](tests.md)。

### 另一条调用路径

未跟踪的本地脚本 `batch_test.py` 直接 `from core.whisper_worker import run_inference_task`，自建 Queue 同步调用——**绕过 daemon 循环、单进程内跑推理**。它同样按 `(status, result)` 解包并过滤 `PROGRESS:` 前缀消息。改 `run_inference_task` 的签名或结果协议时要一并考虑它。
