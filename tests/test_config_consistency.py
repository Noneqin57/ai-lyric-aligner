# -*- coding: utf-8 -*-
"""配置项三处同步一致性测试。

新增一个配置项必须同时改三个地方，漏掉任何一处该项都会静默失效：

1. ``config.py::ConfigManager._get_default_config()`` —— 缺失则老用户的
   settings.json 里没有这个键，读取点恒拿到 None；
2. ``settings.json.example`` —— 缺失则模板与实际行为不符，误导使用者；
3. ``ui/pages/settings_page.py::save_settings()`` —— 缺失则设置页永远
   写不回这个键，用户在界面上改了也不生效。

这三处此前只靠文档提醒人工同步。本测试把它变成硬约束。

对 settings_page 采用 AST 静态解析而非 import：测试环境与 CI 都不装
PyQt6 / QFluentWidgets，import 会直接失败。
"""
import ast
import json
from pathlib import Path

import pytest

from config import ConfigManager

REPO_ROOT = Path(__file__).resolve().parents[1]
SETTINGS_PAGE = REPO_ROOT / "ui" / "pages" / "settings_page.py"
SETTINGS_EXAMPLE = REPO_ROOT / "settings.json.example"


def _default_config_keys() -> set:
    """config.py 声明的默认配置键。"""
    # 指向一个不存在的文件，load() 直接落到默认值分支，不读也不写磁盘
    manager = ConfigManager(str(REPO_ROOT / "__no_such_settings__.json"))
    return set(manager._get_default_config())


def _example_keys() -> set:
    """settings.json.example 模板里的键。"""
    return set(json.loads(SETTINGS_EXAMPLE.read_text(encoding="utf-8")))


def _settings_page_keys() -> set:
    """settings_page.save_settings() 中 config_manager.set("KEY", ...) 的键。"""
    tree = ast.parse(SETTINGS_PAGE.read_text(encoding="utf-8"))

    save_fn = next(
        (
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "save_settings"
        ),
        None,
    )
    assert save_fn is not None, "settings_page.py 里找不到 save_settings()"

    keys = set()
    for node in ast.walk(save_fn):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "set"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            keys.add(node.args[0].value)
    return keys


def test_settings_page_writes_every_default_key():
    defaults = _default_config_keys()
    page = _settings_page_keys()

    missing = defaults - page
    assert not missing, (
        f"这些键有默认值但设置页从不写回，用户改了不生效: {sorted(missing)}。"
        f"请在 {SETTINGS_PAGE.name}::save_settings() 中补上。"
    )


def test_settings_page_writes_no_unknown_key():
    defaults = _default_config_keys()
    page = _settings_page_keys()

    unknown = page - defaults
    assert not unknown, (
        f"设置页写入了未声明默认值的键: {sorted(unknown)}。"
        f"请在 config.py::_get_default_config() 中补上，否则新装用户拿不到默认值。"
    )


def test_example_template_matches_defaults():
    defaults = _default_config_keys()
    example = _example_keys()

    assert example == defaults, (
        f"settings.json.example 与默认配置不一致——"
        f"模板缺少: {sorted(defaults - example)}；模板多出: {sorted(example - defaults)}"
    )


@pytest.mark.parametrize(
    "key",
    ["ALIGNER_ENGINE", "CALIBRATION_THRESHOLD", "RELEASE_VRAM", "THEME", "OFFSET"],
)
def test_known_keys_present_everywhere(key):
    """对几个关键项做点名检查，失败信息比集合差集更直观。"""
    assert key in _default_config_keys(), f"{key} 缺少默认值"
    assert key in _example_keys(), f"{key} 未写入 settings.json.example"
    assert key in _settings_page_keys(), f"{key} 未被 save_settings() 写回"
