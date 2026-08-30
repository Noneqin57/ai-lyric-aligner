# core/ —— 歌词解析与对齐算法

> 面向要改这份代码的开发者。只描述现状，不含改进建议。
> 进程模型、worker、模型下载见 **[core.md](core.md)**。

覆盖三个文件：`lrc_parser.py`(190) · `lrc_aligner_v2.py`(587) · `ctc_aligner.py`(433)。

---

## 0. 三者的关系

```
歌词文件(.lrc/.txt/.srt) ──► LrcParser.parse() ──► headers / lines_text / translations / lines_timestamps
                                                              │
音频 ──┬─(engine=whisper)─► stable_whisper.align/transcribe ──┤
       └─(engine=ctc)────► CTCAligner.align() ───────────────┤  两者产出同构的 segments/words
                                                              ▼
                                            LrcAligner.run()  ──► 逐字 LRC 文本
```

> **CTC 不是 `LrcAligner` 的替代品，而是它的上游。** 两者串联而非并联：CTC/Whisper 负责产生词级时间戳，`LrcAligner` 负责与用户原文对齐并排版。CTC 的结果同样会经历幻觉清洗、插值、强制校准、硬边界压缩。

**改对齐逻辑必须跑测试锁定行为**：`tests/test_lrc_parser.py`、`tests/test_lrc_aligner_basic.py`、`tests/test_ctc_aligner.py`（共 44 例）。

---

# 一、`lrc_parser.py`

把 LRC / 纯文本 / SRT 三类底稿解析成四份数据。

## 1.1 输出的四份数据

```python
class LrcParser:
    headers: List[str]                    # 元数据行 + 被判定为制作人信息的整行原文（含时间标签）
    lines_text: List[str]                 # 纯歌词正文，已去时间标签/HTML
    translations: Dict[int, List[str]]    # key = lines_text 下标
    lines_timestamps: List[float]         # 单位【秒】，与 lines_text 一一对应；无时间戳为 -1.0

    def parse(self, content: str, ext: str) -> str      # 返回 "\n".join(lines_text)
```

> **时间单位约定**：`lines_timestamps` 是**秒**；`utils.time_utils.parse_time_tag` 返回**毫秒**；`format_time` 接受**秒**。

## 1.2 格式分派

**只有 `ext.lower() == ".srt"` 走 SRT 分支，其余全部（`.lrc` / `.txt` / 空 / 任意）走同一条 LRC 分支。** UI 粘贴框的内容一律以 `".lrc"` 解析（`main_window.py:164,173`）。

## 1.3 LRC / 纯文本分支的处理顺序

逐行执行，顺序严格如下：

| # | 步骤 | 说明 |
|---|---|---|
| 1 | 去 BOM | `﻿`，**只在开头去一次** |
| 2 | 跳过空行 | 每行先 `strip()` |
| 3 | **头部判定** | `line.startswith('[') and not time_tag_pattern.match(line)` → 进 `headers`。`[ti:]`/`[ar:]`/`[offset:]` 因不是数字开头而归为 header |
| 4 | **拆标签与正文** | 匹配则 `time_tag=group(1)`、正文 = `group(2)` 再删除**行内所有剩余时间标签** + 去 HTML |
| 5 | 正文为空则跳过 | 纯标签行被丢弃 |
| 6 | **制作人信息判定** | 对 NFKC 规范化后的文本做 `credits_pattern.match`，命中则把**未规范化的原始整行**塞进 `headers` |
| 7 | **翻译行判定** | 见下 |
| 8 | 否则作为新歌词行 | 时间戳 = `parse_time_tag(tag)/1000.0`，异常或无标签为 `-1.0` |

> **步骤 4 的副作用**：逐字 LRC（`[00:01.00]你[00:01.50]好`）回读后得到 `你好`，只保留首标签作为行时间戳。这是重新导入已生成结果时的既定行为。

### 翻译行是怎么识别的

三条同时成立：

1. `time_tag` 非空（**纯文本行永远不是翻译**）
2. `time_tag == last_time_tag` —— 与上一条**被接受为正文的**行标签**字符串完全相同**（字符串比较，不是数值比较）
3. `current_index >= 0`（已经有上一行）

命中则追加到 `translations[current_index]`，且**不更新 `last_time_tag`**，因此同一时间标签下的第 3、4 行会继续挂到同一个 `current_index`。被 credits 过滤掉的行不影响 `last_time_tag`。

> **已知坑**：原歌词两行时间戳完全一致（而非真的翻译）会被误判为翻译行。这是隐式识别的固有限制。

### credits 正则的 7 条分支

| 分支 | 规则 | 例 |
|---|---|---|
| A | 单字角色 `{1,4}` + 可选分隔符链，**必须以冒号结尾** | `作词：某人`、`曲/词/编曲/混音：-物理` |
| B | 角色链 + 最多 28 字中英混合后缀 + 冒号 | `混音录音室Mixing Studio :` |
| C | `_loose_roles` + 空格 + 非空白，**无需冒号** | `调音 Creuzer`、`后期 沈逸丹` |
| D | 英文角色词 + `:` / `by` / `at` | `Produced by :`、`Mixed at prime sound studio` |
| E | 字面量 `^翻译源自` | `翻译源自哔哩@someone` |
| F | 英文缩写前缀（`Lyr/Com/Arr/Sin/Voc/Mix/Mas/Pro/Art/Cov/Gui/Bas/Dru/Str/SP`）+ 冒号 | `SP : 索尼音乐版权代理` |
| G | `【…版权/授权/翻录/翻唱/商用/转载/法律…】` | `【本音乐作品已获得版权方正版授权…】` |

**收紧策略**：A 分支坚持要冒号，防止「唱 一首情歌」「和 你在一起」「词 不达意」被误杀；C 分支只收录不可能作歌词开头的角色词，防止「吉他 声响起」被误杀。

`tests/test_lrc_parser.py:113` 是这条红线的守卫——**改 credits 正则必先跑它**。

另有一条：NFKC 只用于**判定**，`headers` 里必须存原始字符（测试锁定了康熙部首 U+2F09 不被规范化写回）。

## 1.4 SRT 分支

- 按 `\n\s*\n` 切块；时间行用 `search` 而非 `match`，允许前后有别的字符。
- **只取开始时间**，结束时间被完全丢弃。毫秒段 `ljust(3,'0')`，即 `,5` → 500ms。
- **支持小时**：`01:00:01,000` → `3601.0`（改解析器注意小时级边界，有专门测试）。
- 同一块的多行文本用**空格**合并。
- **不做 credits 过滤、不做翻译行识别、不填 headers** —— `headers`/`translations` 恒为空。

## 1.5 时间戳的取整规则

在 `utils/time_utils.py`，两个方向的规则**不同**：

| 函数 | 取整 | 备注 |
|---|---|---|
| `parse_time_tag(tag) -> int`（毫秒） | **`int()` 截断向零** | 段数必须为 2 或 3，否则返回 `-1`；`max(0, ...)` 保证非负 |
| `format_time(sec, offset=0) -> str` | **`round()`，banker's rounding** | 负时间钳到 0；`@lru_cache(1024)` |

几个易错点：

- 小数段按**秒的小数**解释，不是厘秒：`[00:01.5]` → 1500ms（不是 1050ms）。
- 3 段格式 `[00:01:50]` 会拼成 `1.50` 秒 = 1.5s（冒号当小数点）。
- `format_time` 的分钟**不对 60 取模**：3601s 输出 `60:01.000` 而非 `01:00:01`。
- 输出格式恒为 `mm:ss.mmm`（3 位毫秒），由 `_format_total_ms` 单点决定。

---

# 二、`lrc_aligner_v2.py`

用 difflib 做「用户歌词 token 序列 ↔ ASR/CTC token 序列」的全局比对，把识别时间戳回填到用户原文，再经清洗、插值、校准、压缩渲染成逐字 LRC。

## 2.1 接口

```python
class LrcAligner:
    def __init__(self, parser: LrcParser, time_offset: float = 0.0,
                 enable_force_calibration: bool = True,
                 enable_avg_distribution: bool = False,
                 calibration_threshold: float = 1.5)      # ← 硬编码，不读 config

    def run(self, whisper_result, stop_event, progress_queue) -> str      # 唯一公开入口
```

`stop_event` 只需有 `.is_set()`，`progress_queue` 只需有 `.put()`——测试用 `_DummyQueue` 替身即可。

**无第三方依赖，不 import torch/whisper**，这是它能在无 torch 的 CI 里被测试的原因。

## 2.2 核心数据结构

都是普通 dict，无 dataclass/TypedDict。

```python
# 用户 token
{
  "text":       str,            # 原始原文，保留大小写
  "pre":        str,            # 该 token 之前的间隔原文（标点/空格），已删 "\n"
  "time":       float | None,   # 时间戳(秒)，初值 None
  "end_idx":    int,            # 在原行中的结束下标，用于拼接行尾残余
  "line_idx":   int,            # 所属 lines_text 下标
  "clean_text": str,            # _clean_token(text)，difflib 比对用
}

# AI token
{ "text": str, "start": float, "orig_obj": 原 word 对象 }
```

## 2.3 分词规则

```python
re.finditer(r"([a-zA-Z0-9']+|[一-龥぀-ゟ゠-ヿ])", line)
```

- **英文/数字/撇号连续串 = 1 个 token**（`don't` → 一个，`2026` → 一个）
- **CJK 汉字 U+4E00–9FA5、平假名、片假名：每字符独立成 token**
- 片假名区间含长音符 `ー`(U+30FC) 和中点 `・`(U+30FB)，故 `ラーメン` 切成 **4 个** token
- 未匹配的字符（标点、空格、韩文、扩展汉字区 U+9FA6+）**不产生 token**，而是存进下一个 token 的 `pre` 字段——保证渲染时不丢失

清洗 `_clean_token`：`re.sub(r'[^\w一-龥぀-ゟ゠-ヿ]', '', text).lower()`，实际效果 = **去标点空格 + 转小写**（`\w` 在 Unicode 模式下已覆盖 CJK/假名）。带 `lru_cache(2048)`。

> **这条正则在两个文件里字面重复**：`lrc_aligner_v2.py:418` 与 `ctc_aligner.py:141`。两者必须保持一致——这是「CTC 输出能被 LrcAligner 直接消费」的隐含前提。

## 2.4 流水线：15 个阶段

### 阶段 0 — 头部输出
`parser.headers` 逐行原样写入；非空时**再追加一个空行**。

### 阶段 1 — 抽取 AI 词池 `_extract_words_from_result`
- 取 `result.segments`；为空则尝试 `list(result)`（兼容可迭代的 stable-ts 结果）。
- segment 有 `words` → 直接 `extend`（**原样入池，不拆分**）。
- **兜底路径**：无 words 时，取 `seg.text` → `_clean_token` → `_tokenize_line` → 按**字符数比例**在 `[seg.start, seg.end]` 上均摊，生成伪 word `{'word','start','end'}`。

### 阶段 2 — 无底稿短路
`lines_text` 为空 → `_generate_raw_lrc`：有 words 则逐词 `[ts]word` 拼一行，无 words 则整段一行。每个 segment 前检查 stop。

### 阶段 3 — 用户序列
逐行 `_tokenize_line` → 补 `line_idx`/`clean_text` → 拍平成全局一维序列。

### 阶段 4 — AI 序列细分
目的：让 AI 侧与用户侧**分词粒度一致**（中文逐字、英文整词），否则 SequenceMatcher 在「用户单字 vs AI 整词」间无法匹配。

对每个 AI word：`_clean_token` → 空则跳过 → `_tokenize_line`。

**时间细分**：`token_start = start + (offset / total_chars) * duration`；`duration <= 0` 时全部落在 `start`。

**重复词游标**：用 `clean_text.index(text, char_cursor)` + 推进游标，保证 `hello hello` 不会都指向第一次出现。

### 阶段 5 — 全局比对

```python
matcher = difflib.SequenceMatcher(None, user_tokens_str, ai_tokens_str)
```

difflib 比对的是**两个 Python 字符串列表**（不是字符串），元素粒度 = token（CJK 单字 / 英文整词），且双方都已小写去标点。

> **注意 `autojunk`**：`SequenceMatcher` 的 `autojunk` 默认 `True`——当 AI 序列长度 ≥ 200 时，出现次数超过 `len(b)//100+1` 的 token 会被列为 popular 而**不参与匹配**。长歌曲里的高频字（「的」「我」）会落入此列。

### 阶段 6 — opcode 回填

维护单调游标 `last_valid_time`（初值 0.0）：

| opcode | 处理 |
|---|---|
| `equal` | 逐位配对，`time = ai[j1+k]['start']`；**小于 `last_valid_time` 则钳到它**（强制单调不递减） |
| `replace` | 调 `_match_replace_region` 做**区间内二次 SequenceMatcher**，只回填其中的 equal 子段，同样钳制；其余保持 `None` |
| `delete` | 用户有 AI 无（漏读）→ 不处理，留给行内插值 |
| `insert` | AI 有用户无（幻觉/多读）→ **直接忽略** |

### 阶段 7 — 按行分组
按 `token['line_idx']` 归位成 `lines_tokens_map`。之后逐行处理，每行开头检查 stop。行间游标 `current_last_time`（初值 0.0）。

### 阶段 8 — 幻觉清洗 `_clean_hallucinations`

- 对每个 token，`t2` = 从下一个起**第一个非 None** 的时间。
- **判据：`t2 - t1 > 3.0`（硬编码）→ 把前一个的 `time` 置 `None`。**
- 即「同一行内相邻字间隔超过 3 秒视为幻觉」，**删的是前一个时间戳**。
- 最后一个 token 永不被清洗；不产生级联。

### 阶段 9 — 插值 `_interpolate_timestamps`

对每个 `time is None` 的 token，`prev_time` = 往前第一个非 None（找不到用上一行结尾），`next_time` = 往后第一个非 None：

| 条件 | 策略 | 公式 |
|---|---|---|
| 有 next 且 `gap > 2.5` | **右吸附** | `back = next - (steps+1)*0.3`；`time = max(prev+0.1, back)` |
| 有 next 且 `gap <= 2.5` | **平滑插值** | `step_gap = clamp(gap/(steps+1), MIN_DURATION=0.06, 0.4)`；`time = prev + step_gap` |
| 无 next | **左吸附** | `time = prev + 0.25` |

> 平滑分支是**逐个前向递推**，不是一次性等分：每次用刚写好的前一个作新 `prev`。`[None,None,1.0]` 且 prev=0 → 1/3、2/3。

### 阶段 10 — 强制校准

**触发条件**：`enable_force_calibration and original_ts > 0`。

> 因为要求 `> 0`，**纯文本底稿（时间戳 -1）和第一行 `[00:00.00]`（=0）都不会触发校准**。

| 情况 | 动作 |
|---|---|
| 本行完全无时间戳，且 `line_tokens` 非空 | 从 `original_ts` 起按 **0.25s 步长**铺满 |
| 本行完全无时间戳，且 `line_tokens` 为空（纯标点行） | 跳过，原样输出 |
| 有时间戳，`abs(首字时间 - original_ts) > calibration_threshold`（默认 1.5s） | **整行平移** `correction = original_ts - generated_start`，只移 `time is not None` 的 token |

命中后置 `is_force_calibrated = True`。

### 阶段 11 — 重叠压缩
门槛：`not enable_avg_distribution and next_line_start and line_tokens`，且仍在 `original_ts > 0` 内。
判据 `last_token.time > next_line_start - 0.1` → 整行等步长重排到 `[start, next_line_start-0.1]`。

### 阶段 12 — 平均分配
仅当 `is_force_calibrated and enable_avg_distribution`。基础 `target_end = start + count*0.3`；有下一行时以 `next-0.1` 为上限（间距不足 0.2 则退化为 `count*0.25`）；另有「拖长保护」分支。最后等步长重排，`duration` 下限 0.2。

### 阶段 13 — 最终硬边界 ⚠️
**无条件执行，不受 `enable_force_calibration` 影响。**

- `hard_limit = lines_timestamps[i+1] - 0.05`
- 最后一个有时间的 token 若超过 `hard_limit` → 压缩：`step = (hard_limit - start_t) / count`，**只重排 `[第一个有时间, 最后一个有时间]` 区间**。
- `duration` 下限 0.1；`start_t >= hard_limit` 时改用 `max(0, hard_limit-0.2)`。

测试锁定的例子：`hard_limit = 1.0-0.05 = 0.95`，2 个 token → `step = 0.475`。

### 阶段 14 — 渲染 `_construct_line_string`

调用时第三参 `last_valid_time` 固定传 `0.0` —— **每行的单调基准独立重置**。

- 单调修正：`t < current_last_time` 或（`t == current_last_time` 且 `k > 0`）→ `t = current_last_time + MIN_DURATION(0.06)`。`k==0` 且相等时不修正，保证首字可以停在 `00:00.000`。
- **标签位置规则**（跨模块契约）：

  | 条件 | 输出 |
  |---|---|
  | `k==0` 且 `pre.strip()` 非空 | `[ts]pre + text` —— 标签在前导标点**之前** |
  | 其他 | `pre + [ts] + text` —— 标签紧贴文字，标点留在上一字后面 |

- 行尾残余：`line_str += original_line[last_token['end_idx']:]`，保留末尾标点。
- `ui/word_editor.py:29` 的注释显式声明前端解析器与本函数的约定绑定。

### 阶段 15 — 翻译行
`parser.translations[i]` 每条输出 `[format_time(final_time, offset)]译文`，`final_time` = **本行首字时间**（不是原始 LRC 时间）。

> **`time_offset` 只在 `format_time` 渲染时叠加**，不参与任何中间计算。

## 2.5 阈值常量速查

| 值 | 位置 | 用途 |
|---|---|---|
| `3.0` | 阶段 8 | 幻觉判据：行内相邻字间隔上限 |
| `2.5` | 阶段 9 | 右吸附 vs 平滑插值的分界 |
| `0.3` | 阶段 9 / 12 | 右吸附的单字估计时长 / 平均分配的基础步长 |
| `0.25` | 阶段 9 / 10 | 左吸附增量 / 无时间戳行的铺设步长 |
| `0.4` | 阶段 9 | 平滑插值 step 上限 |
| `MIN_DURATION = 0.06` | `config.py` | 平滑插值 step 下限 + 单调修正增量 |
| `calibration_threshold = 1.5` | 阶段 10 | 强制校准触发阈值，可配 |
| `0.1` | 阶段 11 | 重叠压缩的行间安全距 |
| `0.05` | 阶段 13 | 硬边界安全距 |

除 `MIN_DURATION` 和 `calibration_threshold` 外**全是内联字面量**。

---

# 三、`ctc_aligner.py`

用 TorchAudio 的 **MMS_FA** 强制对齐模型 + Viterbi trellis，在已知底稿的前提下逐行切片对齐，产出与 Whisper 同构的结果。

## 3.1 接口

```python
class CTCModelCache: ...                     # 全局单例 _ctc_model_cache
def split_text_into_phonetic_units(text: str) -> List[Tuple[str, str]]     # (原字/词, 音素串)
def load_audio_waveform(audio_path: str, target_sr: int = 16000) -> Tuple[Any, float]

class CTCAligner:
    def __init__(self, device: Optional[str] = None)      # torch 缺失时抛 ImportError
    def load_model(self); def release(self)
    def align_audio_segment(self, waveform_slice, line_text, slice_offset_sec) -> List[Dict]
    def align(self, audio_path, parser, ref_text, stop_event=None,
              progress_queue=None, time_offset=0.0) -> Dict[str, Any]
```

输出结构（**刻意兼容 `LrcAligner`**）：

```python
{"segments": [{"text": str, "start": float, "end": float,
               "words": [{"word": str, "start": float, "end": float, "probability": float}]}]}
```

> `probability` 字段**被 `LrcAligner` 完全忽略**——全文没有任何置信度过滤逻辑。

`CTCModelCache.get(device)` **仅当 `str(self.device) == str(device)`** 才返回缓存，否则 `None`（换设备强制重载）。

## 3.2 音素化：多语种怎么处理

`split_text_into_phonetic_units` 先判断是否含假名（`[぀-ゟ゠-ヿ]`）：

### 日语分支（含假名 且 pykakasi 可用）
`kakasi.convert(text)` 得罗马字，`re.sub(r"[^a-z']", '', hepburn.lower())`。按 `orig` 长度分三种：

1. 单字符 → 直接 `(orig, hep)`
2. 全假名多字符 → **逐字符再 convert**（失败兜底 `'a'`）
3. 含汉字的复合词 → 先逐字符 convert；**若拼接结果等于整词罗马字则直接采用逐字映射**，否则**按字符数等比切分**整词罗马字（末字吃余数，空片段兜底 `'a'`）

### 中/英分支
用与 `LrcAligner._tokenize_line` **完全相同**的正则切分，然后：

| token | 音素 |
|---|---|
| 单个汉字 | `pypinyin.lazy_pinyin` 取首个读音，小写去非 `a-z'` |
| 单个汉字（**pypinyin 缺失**） | 占位音素 `"c"`（仅为保住分词结构） |
| 单个假名（**pykakasi 缺失**） | 占位音素 `"a"` |
| 英文词/数字 | `re.sub(r"[^a-z']", "", token.lower())`；**结果为空则整个 token 被丢弃** |

> **后果：纯数字 token（如 `2026`）永远被丢掉。** 测试 `test_split_text_mixed_english` 明确锁定了这一点。标点与空白因不匹配正则而自动跳过。

## 3.3 音频加载

优先 `whisper.audio.load_audio(path, sr=16000)`（走 ffmpeg，原生支持 FLAC/MP3/WAV/M4A/OGG，避免 torchcodec/soundfile 依赖）；失败回退 `torchaudio.load` + `resample` + `mean(dim=0)` 转单声道。

## 3.4 `align()` 逐行流程

1. `load_model()` → `PROGRESS:35`
2. 加载音频 → `waveform`, `total_audio_sec`
3. 取 `lines_text`/`lines_timestamps`；为空时用 `ref_text.splitlines()` 兜底；**仍为空则 `raise ValueError("CTC 强制对齐需要提供有效的歌词底稿！")`**
4. 逐行循环：
   - stop → 立即 `return {"segments": []}`
   - 进度 `40 + int(i/num_lines*45)`
   - **窗口确定**：
     - 有行级时间戳 → `line_start = max(0, ts[i]+offset)`；`line_end = ts[i+1]+offset`（须递增），否则 `line_start + 10.0`
     - 无时间戳 → 按行号在全曲上**等分**
   - **Padding 前后各 0.2s**，越界时收缩
   - 切片 → `align_audio_segment(...)`
   - segment 的 `start/end` 取首末 word 时间；无 word 时退化为 `line_start/line_end`

## 3.5 `align_audio_segment()` 单行流程

1. 音素化，空则返回 `[]`
2. **拼接整行音素串** → `tokenizer(...)`
3. 前向 `emission, _ = model(waveform_slice)`；`num_frames==0` 返回 `[]`
4. `time_per_frame = (waveform.size(1)/sample_rate) / num_frames`
5. `aligner(emission[0], token_indices)` → 扁平化 spans；**任何异常都捕获并 fallback 到均摊**
6. **一致性校验**：`expected_tokens = sum(len(u[1]) for u in units)`；`len(spans) != expected_tokens` → 打 warning 并**整行走均摊兜底**
   > 理由写在注释里：MMS 逐字符分词，数量不一致会导致「字-时间映射整体错位并静默丢字」。这条校验不能去掉。
7. **回卷成字**：按每个 unit 的音素长度在 spans 上滑动游标；`w_end <= w_start` 时强制 `w_start + 0.05`；`probability` = 各 span score 的算术平均。全部 `round(..., 3)`

`_fallback_even_distribution` 的 `probability` **恒为 `0.5`**——这是「非真实对齐」的标记。

## 3.6 守卫导入

| 依赖 | 缺失时 |
|---|---|
| `torch` / `torchaudio` | 置 `None`；`_inference_mode` 退化为 no-op 装饰器工厂；构造 `CTCAligner` 抛 `ImportError` |
| `pypinyin` | 汉字用占位音素 `"c"` |
| `pykakasi` | 假名用占位音素 `"a"` |
| `whisper` | 函数内 try 导入，回退 torchaudio |

`os` 与 `math` 被 import 但**全文未使用**。

## 3.7 与 `lrc_aligner_v2` 的格式一致性

| 项 | Whisper | CTC |
|---|---|---|
| 结果类型 | 对象（属性访问） | dict |
| word 粒度 | 通常是多字词组 | 单个汉字/假名/英文整词 |
| 时间精度 | 原始浮点 | 已 `round(..., 3)` |
| `probability` | — | 有，但被忽略 |

`LrcAligner._get_attr` 同时支持 dict 与对象，且 `_prepare_ai_sequence_tokens` 会再做一次 `_tokenize_line` 细分，**两条路径最终进入 difflib 的粒度相同**。

---

# 四、测试锁定的行为

改这三个模块前先看这张表——每一条都对应一个会挂的测试。

## 4.1 `tests/test_lrc_parser.py`

| 锁定内容 |
|---|
| 同标签第二行进 `translations`；含时间标签的 credits 原文进 `headers`；`lines_timestamps` 单位为**秒** |
| `.txt` 原样返回，时间戳全 `-1.0` |
| BOM + `<span>` 被剥除 |
| SRT 取块开始时间；`headers`/`translations` 必须为空 |
| **同一 parser 实例重复 parse 必须清空旧状态** |
| `01:00:01,000` → `3601.0`（小时位必须参与计算） |
| `[00:01:50]` → `1.5`（冒号当小数点） |
| credits 过滤：斜杠链、中英混排、`Mixed at`(无冒号)、`SP :`、`【…版权…】`、康熙部首 NFKC |
| **`headers` 中必须仍含原始 U+2F09 字符**（禁止把规范化结果写回存储） |
| **误杀红线**：`通称：愛情対象年齢`、`唱 一首…`、`和 你在一起…`、`词 不达意…`、`Produced no colon here`、`吉他 声响起了吗`、`SP 不代表任何歌词含义` 必须全部保留 |

## 4.2 `tests/test_lrc_aligner_basic.py`

| 锁定内容 |
|---|
| 无底稿 → 段级 raw LRC |
| AI 词「你好」0-1s 必须细分成 你@0.000 / 好@0.500（词内按字符比例细分） |
| 英文按**整词**对齐不拆字母；假名**逐字**；中英混排共存 |
| **insert 区被忽略**，输出精确等于 `[00:00.000]你[00:00.250]好`（锁定左吸附 0.25 + 无空格时标签紧贴） |
| replace 区无局部 equal → 靠插值补出且字不能丢 |
| 无 words 的 segment 按 text 字符均摊，结果与有 words 时等价 |
| **默认阈值 1.5s**：偏差 1.0s 不触发；阈值 0.5s 时偏差 1.0s 整行平移 |
| **硬边界公式**：`(1.0-0.05)/2 = 0.475` |
| **平均分配公式**：铺到 `next-0.1=2.9`，2 token → `[00:01.950]` |
| 标点不丢且位置固定：`，[00:00.500]世` |
| 重复词 `hello hello` 分别拿到 0.0 / 1.0 |
| 两条路径都必须响应 stop → `""` |
| 翻译行时间 = 本行**首字**时间，不是原始 LRC 时间 |
| offset 全量叠加；输出必须以 `headers + 一个空行` 开头 |
| 平滑插值 = 1/3、2/3（前向递推）；`gap=5.0>2.5` 右吸附 = `5.0-0.3=4.7` |
| 幻觉清洗：`gap 4.0 > 3.0` → 前者置 None；`gap 2.0` 不动 |
| 有 words 时**原样入池不拆分**；无 words 时伪词首 start=0.0、末 end=2.0 |

## 4.3 `tests/test_ctc_aligner.py`

| 锁定内容 |
|---|
| `"海阔天空"` → **恰好 4 个 unit**（不校验拼音内容，兼容无 pypinyin 环境） |
| 片假名 `ミ`/`ク` 必须**逐字**出现，不能合成 `ミク` |
| `"Hello 世界 2026!"` → `["Hello","世","界"]` —— 英文保留大小写、汉字逐字、**纯数字被丢弃**、标点被丢弃；音素小写 |
| 空串与纯标点返回 `[]` |
| 均摊公式：`start=1.0, duration=2.0, 2 units` → `(1.0,2.0)` 与 `(2.0,3.0)`（整个断言包在 `try/except ImportError` 中，无 torch 自动跳过） |
| 缓存语义：**不同 device 必须返回 None**；`clear()` 后回到 None |

**未被覆盖**：`CTCAligner.align()`、`align_audio_segment()`、`load_audio_waveform()`、`load_model()`/`release()` 全部无测试（依赖真实模型与音频）。

---

# 五、跨模块一致性约定

改动时需要同步的隐含契约：

1. **分词正则在两处字面重复**：`lrc_aligner_v2.py:418` 与 `ctc_aligner.py:141`。必须保持一致，这是 CTC 输出能被 LrcAligner 消费的前提。
2. **时间单位**：`lines_timestamps` = 秒；`parse_time_tag` = 毫秒；`format_time` 接受秒。
3. **输出标签格式统一 `mm:ss.mmm`**，由 `utils/time_utils.py::_format_total_ms` 单点决定。逐字 LRC 时间精度敏感，有专门边界测试。
4. **标签位置约定**（标签在字之前）绑定 `_construct_line_string` ↔ `ui/word_editor.py` 的 `parse_word_level_line`/`build_word_level_line`。改任一端会产出双标签或丢首字时间。
5. **`CALIBRATION_THRESHOLD` 有两个独立来源**：`WorkerArgs` 默认值取自 `config.CALIBRATION_THRESHOLD`，而 `LrcAligner.__init__` 自己硬编码了同一个 `1.5`。改 config 不会改到后者。
6. **`config.SEARCH_WINDOW = 20` 已无引用者**——是被清理掉的贪心窗口搜索的遗留（模块 docstring 说明 `_map_lines_to_segments` / `_match_time_for_line` 已被移除）。
