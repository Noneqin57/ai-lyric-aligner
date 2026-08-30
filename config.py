# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later

import logging
import os
import json
import re
from threading import Lock
from typing import Any

# 镜像源配置
logger = logging.getLogger(__name__)

# 常量配置
MIN_DURATION = 0.06  # 最小时间间隔（秒）
TIMEOUT_CHECK_INTERVAL = 0.5  # 超时检查间隔（秒）
CALIBRATION_THRESHOLD = 1.5  # 强制校准触发阈值（秒）

# 逐字分词正则：英文/数字保留整词，CJK 汉字与日文假名逐字切分。
# lrc_aligner_v2 与 ctc_aligner 必须共用同一套切分规则——两者若不一致，
# 「字 → 音素」映射会整体错位并静默丢字，故在此集中定义并预编译，
# 不要在各模块内重复字面量。
WORD_TOKEN_PATTERN = re.compile(
    r"([a-zA-Z0-9']+|[\u4e00-\u9fa5\u3040-\u309f\u30a0-\u30ff])"
)

# 对齐引擎列表
ALIGNER_ENGINES = {
    "whisper": "Whisper 引擎 (标准/转写)",
    "ctc": "CTC 强制对齐 (歌声高精)"
}

# 人声提取模型注册表（单一数据源：UI 显示 / 模型下载 / 运行时解析共用，
# 修改模型条目只改这里；键为 settings.json 中 VOCAL_MODEL 的存储值）
VOCAL_MODEL_REGISTRY = {
    "mel_band_roformer_vocals.ckpt": {
        "filename": "model_mel_band_roformer_ep_3005_sdr_11.4360.ckpt",
        "label": "Mel-Band RoFormer (人声增强·推荐)",
        "url": "https://github.com/TRvlvr/model_repo/releases/download/all_public_uvr_models/model_mel_band_roformer_ep_3005_sdr_11.4360.ckpt",
        "size_mb": 820.0,
    },
    "BS-Roformer-Viperx-1297.ckpt": {
        "filename": "model_bs_roformer_ep_317_sdr_12.9755.ckpt",
        "label": "BS-RoFormer (极致精度·SDR领先)",
        "url": "https://github.com/TRvlvr/model_repo/releases/download/all_public_uvr_models/model_bs_roformer_ep_317_sdr_12.9755.ckpt",
        "size_mb": 640.0,
    },
    "UVR-MDX-NET-Inst_HQ_3.onnx": {
        "filename": "UVR-MDX-NET-Inst_HQ_3.onnx",
        "label": "MDX-Net Inst HQ 3 (轻量极速·低显存)",
        "url": "https://github.com/TRvlvr/model_repo/releases/download/all_public_uvr_models/UVR-MDX-NET-Inst_HQ_3.onnx",
        "size_mb": 60.0,
    },
}
# 人声提取模型列表 (MSST / RoFormer / UVR 系列)：供 UI 下拉框使用（键 → 显示名）
VOCAL_MODELS = {key: meta["label"] for key, meta in VOCAL_MODEL_REGISTRY.items()}
DEFAULT_VOCAL_MODEL = "mel_band_roformer_vocals.ckpt"

# 完整语言列表 (Whisper支持的主要语言)
LANGUAGES = {
    "zh": "Chinese (中文)",
    "en": "English (英语)",
    "ja": "Japanese (日语)",
    "ko": "Korean (韩语)",
    "yue": "Cantonese (粤语)",
    "fr": "French (法语)",
    "de": "German (德语)",
    "es": "Spanish (西班牙语)",
    "ru": "Russian (俄语)",
    "it": "Italian (意大利语)",
    "pt": "Portuguese (葡萄牙语)",
    "nl": "Dutch (荷兰语)",
    "tr": "Turkish (土耳其语)",
    "pl": "Polish (波兰语)",
    "sv": "Swedish (瑞典语)",
    "id": "Indonesian (印度尼西亚语)",
    "vi": "Vietnamese (越南语)",
    "th": "Thai (泰语)",
    "ms": "Malay (马来语)",
    "hi": "Hindi (印地语)"
}

# 优化后的默认提示词
PROMPT_DEFAULTS = {
    "zh": "这是一首中文歌曲，歌词包含标点符号。",
    "ja": "这是一首日语歌曲，包含汉字和假名。",
    "en": "This is a pop song with clear lyrics.",
    "yue": "这是一首粤语歌曲。",
    "ko": "This is a Korean song.",
    "default": "Music lyrics."
}

class ConfigManager:
    """线程安全的配置管理器"""
    
    def __init__(self, config_file="settings.json"):
        self.config_file = config_file
        self.config = {}
        self._lock = Lock()
        self.load()

    def load(self):
        """加载配置文件

        文件中的值优先，缺失的键用默认值补齐。不做合并的话，新增配置项
        对老用户已有的 settings.json 恒为 None（该文件里根本没有这个键），
        只能靠每个读取点自己 `or` 兜底。
        """
        with self._lock:
            defaults = self._get_default_config()
            if not os.path.exists(self.config_file):
                self.config = defaults
                return

            try:
                with open(self.config_file, 'r', encoding='utf-8') as f:
                    loaded = json.load(f)
            except (json.JSONDecodeError, IOError, UnicodeDecodeError) as e:
                logger.warning("Failed to load config file: %s. Using default config.", e)
                self.config = defaults
                return

            if not isinstance(loaded, dict):
                # 合法 JSON 但不是对象（如顶层是数组），后续 .get() 会崩
                logger.warning("Config file is not a JSON object. Using default config.")
                self.config = defaults
                return

            self.config = {**defaults, **loaded}

    def save(self):
        """保存配置到文件"""
        with self._lock:
            # 必须在 try 之前绑定：否则 makedirs 抛错时 except 分支引用
            # 未绑定的 temp_file，会把一条本该被记录的错误变成 NameError
            temp_file = self.config_file + '.tmp'
            try:
                directory = os.path.dirname(self.config_file) or "."
                os.makedirs(directory, exist_ok=True)
                # 创建临时文件，避免写入失败导致配置丢失
                with open(temp_file, 'w', encoding='utf-8') as f:
                    json.dump(self.config, f, indent=4, ensure_ascii=False)
                
                # 原子性替换
                if os.path.exists(self.config_file):
                    os.replace(temp_file, self.config_file)
                else:
                    os.rename(temp_file, self.config_file)
                    
            except Exception as e:
                logger.error("Failed to save config: %s", e)
                # 清理临时文件
                if os.path.exists(temp_file):
                    try:
                        os.remove(temp_file)
                    except OSError as cleanup_error:
                        logger.error("Failed to cleanup temp file: %s", cleanup_error)

    def get(self, key: str, default: Any = None) -> Any:
        """获取配置项
        
        Args:
            key: 配置键
            default: 默认值
            
        Returns:
            配置值或默认值
        """
        with self._lock:
            return self.config.get(key, default)

    def set(self, key: str, value: Any):
        """设置配置项
        
        Args:
            key: 配置键
            value: 配置值
        """
        with self._lock:
            self.config[key] = value
    
    def update(self, updates: dict):
        """批量更新配置
        
        Args:
            updates: 更新字典
        """
        with self._lock:
            self.config.update(updates)
    
    def _get_default_config(self) -> dict:
        """获取默认配置
        
        Returns:
            默认配置字典
        """
        return {
            "ALIGNER_ENGINE": "whisper",
            "ENABLE_VOCAL_SEPARATION": False,
            "VOCAL_MODEL": DEFAULT_VOCAL_MODEL,
            "MODEL_SIZE": "large-v2",
            "LANGUAGE": "ja",
            "PROMPT": "",
            "OFFSET": 0,
            "CALIBRATION_THRESHOLD": 1.5,
            "RELEASE_VRAM": True,
            "MODEL_DIR": "./models",
            "OUTPUT_DIR": "",
            "THEME": "dark"
        }