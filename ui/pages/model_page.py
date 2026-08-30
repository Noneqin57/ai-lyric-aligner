# -*- coding: utf-8 -*-
"""
模型管理页面 (ModelPage)
基于 QFluentWidgets Fluent Design 风格构建，提供 OpenAI 官方 Whisper 模型（tiny ~ large-v3）
的状态检测、CDN 直连极速下载、断点续传、进度追踪与本地文件清理。
支持按 ASR 语音识别模型与人声分离模型分类展示。
"""
import os
from typing import Dict, Optional, Tuple, List
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QHeaderView, QTableWidgetItem, QStackedWidget
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QObject

from qfluentwidgets import CardWidget, PrimaryPushButton, PushButton, TableWidget, ProgressBar, FluentIcon as FIF, TitleLabel, CaptionLabel, InfoBar, InfoBarPosition, Pivot

from core.model_manager import (DownloadStopped, ModelManager, ModelInfo,
                                ModelDownloader, ModelType)
from config import ConfigManager
from ui.styles.theme_manager import theme_manager

class DownloadWorker(QObject):
    progress = pyqtSignal(int, str)
    finished = pyqtSignal(bool, str) # success, msg

    def __init__(self, model_info: ModelInfo):
        super().__init__()
        self.model_info = model_info
        self.downloader = None

    def run(self):
        try:
            self.downloader = ModelDownloader(self.model_info, self._callback)
            self.downloader.start()
            self.finished.emit(True, "Success")
        except DownloadStopped:
            self.finished.emit(False, "Stopped")
        except Exception as e:
            self.finished.emit(False, str(e))

    def _callback(self, percent, msg):
        self.progress.emit(percent, msg)

    def stop(self):
        if self.downloader:
            self.downloader.stop()


class ModelPage(QWidget):
    """模型管理页面，支持 ASR 语音识别与人声分离模型分类展示。"""

    # 分类路由键
    _ROUTE_ASR = "asr"
    _ROUTE_VOCAL = "vocal"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ModelPage")
        self.config = ConfigManager()

        model_dir = self.config.get("MODEL_DIR") or "models"
        if not os.path.isabs(model_dir):
            model_dir = os.path.abspath(model_dir)

        self.manager = ModelManager(model_dir)
        # 扁平模型列表（ModelManager 返回的全量）
        self.model_list: List[ModelInfo] = []
        # 按分类切分的子列表
        self._asr_models: List[ModelInfo] = []
        self._vocal_models: List[ModelInfo] = []

        # download_threads: key -> (thread, worker)
        # 使用 model.key 作为索引，避免 row 变化导致状态丢失
        self.download_threads: Dict[str, Tuple[QThread, DownloadWorker]] = {}

        self.setup_ui()
        self.refresh_list()

    # ------------------------------------------------------------------
    # UI 构建
    # ------------------------------------------------------------------

    def _create_table(self) -> TableWidget:
        """创建并返回一个配置好的模型表格。"""
        table = TableWidget(self)
        table.setColumnCount(4)
        table.setHorizontalHeaderLabels(["模型名称", "本地状态", "下载进度", "操作"])
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        table.setAlternatingRowColors(True)
        table.verticalHeader().hide()
        return table

    def setup_ui(self):
        main_lay = QVBoxLayout(self)
        main_lay.setContentsMargins(28, 20, 28, 24)
        main_lay.setSpacing(14)

        # 1. 顶部 Header
        header_lay = QHBoxLayout()
        t_box = QVBoxLayout()
        t_box.setSpacing(2)
        self.title_lbl = TitleLabel("模型管理")
        sub_lbl = CaptionLabel(
            "支持 OpenAI Whisper 语音识别模型与 MSST/RoFormer 人声提取模型管理、断点续传与本地存储。"
        )
        sub_lbl.setStyleSheet(f"color: {theme_manager.get_color('text_secondary')};")
        t_box.addWidget(self.title_lbl)
        t_box.addWidget(sub_lbl)
        header_lay.addLayout(t_box)
        header_lay.addStretch()

        self.btn_refresh = PushButton("刷新列表", self, FIF.SYNC)
        self.btn_refresh.clicked.connect(self.refresh_list)
        header_lay.addWidget(self.btn_refresh)
        main_lay.addLayout(header_lay)

        # 2. 分类 Pivot（标签页切换）
        self.pivot = Pivot(self)
        self.pivot.addItem(self._ROUTE_ASR, "ASR 语音识别模型")
        self.pivot.addItem(self._ROUTE_VOCAL, "人声分离模型")
        self.pivot.currentItemChanged.connect(self._on_tab_changed)
        main_lay.addWidget(self.pivot)

        # 3. 分类表格容器（StackedWidget）
        self.stack = QStackedWidget(self)

        # ASR 表格
        self.asr_card = CardWidget(self)
        asr_card_lay = QVBoxLayout(self.asr_card)
        asr_card_lay.setContentsMargins(12, 12, 12, 12)
        asr_card_lay.setSpacing(8)
        self.asr_table = self._create_table()
        asr_card_lay.addWidget(self.asr_table)
        self.stack.addWidget(self.asr_card)

        # 人声分离表格
        self.vocal_card = CardWidget(self)
        vocal_card_lay = QVBoxLayout(self.vocal_card)
        vocal_card_lay.setContentsMargins(12, 12, 12, 12)
        vocal_card_lay.setSpacing(8)
        self.vocal_table = self._create_table()
        vocal_card_lay.addWidget(self.vocal_table)
        self.stack.addWidget(self.vocal_card)

        main_lay.addWidget(self.stack, 1)

        # 默认选中 ASR
        self.pivot.setCurrentItem(self._ROUTE_ASR)
        self.stack.setCurrentIndex(0)

    def _on_tab_changed(self, route_key: str):
        if route_key == self._ROUTE_ASR:
            self.stack.setCurrentIndex(0)
        else:
            self.stack.setCurrentIndex(1)

    # ------------------------------------------------------------------
    # 数据刷新
    # ------------------------------------------------------------------

    def _split_by_type(self):
        """按类型将 model_list 拆分为 ASR 和人声分离两组。"""
        self._asr_models = [
            m for m in self.model_list
            if m.type == ModelType.ORIGINAL_WHISPER
        ]
        self._vocal_models = [
            m for m in self.model_list
            if m.type == ModelType.MSST_VOCAL
        ]

    def _populate_table(self, table: TableWidget, models: List[ModelInfo]):
        """用 models 列表填充指定表格，操作按钮通过 model.key 回调。"""
        table.setRowCount(len(models))
        for row, info in enumerate(models):
            table.setRowHeight(row, 50)

            name_item = QTableWidgetItem(f" {info.name}")
            name_item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            table.setItem(row, 0, name_item)

            status_str = "已就绪" if info.is_downloaded else "未下载"
            status_item = QTableWidgetItem(status_str)
            status_item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            if info.is_downloaded:
                status_item.setForeground(theme_manager.get_qcolor("accent_primary"))
            table.setItem(row, 1, status_item)

            pbar = ProgressBar(table)
            pbar.setRange(0, 100)
            pbar.setValue(100 if info.is_downloaded else 0)
            table.setCellWidget(row, 2, pbar)

            act_widget = QWidget()
            act_lay = QHBoxLayout(act_widget)
            act_lay.setContentsMargins(6, 4, 6, 4)
            act_lay.setSpacing(6)

            if info.is_downloaded:
                del_btn = PushButton("删除", act_widget, FIF.DELETE)
                del_btn.setFixedHeight(30)
                del_btn.clicked.connect(lambda ch, k=info.key: self.delete_model(k))
                act_lay.addWidget(del_btn)
            else:
                down_btn = PrimaryPushButton("下载", act_widget, FIF.DOWNLOAD)
                down_btn.setFixedHeight(30)
                down_btn.clicked.connect(lambda ch, k=info.key: self.start_download(k))
                act_lay.addWidget(down_btn)

            table.setCellWidget(row, 3, act_widget)

    def refresh_list(self):
        self.model_list = self.manager.get_model_list()
        self._split_by_type()
        self._populate_table(self.asr_table, self._asr_models)
        self._populate_table(self.vocal_table, self._vocal_models)

    # ------------------------------------------------------------------
    # 行定位（通过 key 动态查找当前 row）
    # ------------------------------------------------------------------

    def _find_row(self, table: TableWidget, models: List[ModelInfo], key: str) -> Optional[int]:
        for i, m in enumerate(models):
            if m.key == key:
                return i
        return None

    # ------------------------------------------------------------------
    # 下载 / 暂停 / 完成
    # ------------------------------------------------------------------

    def start_download(self, model_key: str):
        if model_key in self.download_threads:
            return

        info = next((m for m in self.model_list if m.key == model_key), None)
        if info is None:
            return

        is_asr = info.type == ModelType.ORIGINAL_WHISPER
        table = self.asr_table if is_asr else self.vocal_table
        models = self._asr_models if is_asr else self._vocal_models

        worker = DownloadWorker(info)
        thread = QThread()
        worker.moveToThread(thread)

        thread.started.connect(worker.run)
        worker.progress.connect(lambda pct, msg, k=model_key: self._on_progress(k, pct, msg))
        worker.finished.connect(lambda success, msg, k=model_key: self._on_finished(k, success, msg))

        self.download_threads[model_key] = (thread, worker)
        thread.start()

        row = self._find_row(table, models, model_key)
        if row is not None:
            table.item(row, 1).setText("下载中...")
            act_widget = QWidget()
            act_lay = QHBoxLayout(act_widget)
            act_lay.setContentsMargins(6, 4, 6, 4)
            stop_btn = PushButton("暂停", act_widget, FIF.PAUSE)
            stop_btn.setFixedHeight(30)
            stop_btn.clicked.connect(lambda ch, k=model_key: self.stop_download(k))
            act_lay.addWidget(stop_btn)
            table.setCellWidget(row, 3, act_widget)

        InfoBar.info(
            title="开始下载",
            content=f"正在连接 OpenAI CDN 下载 {info.name} 模型...",
            parent=self,
            position=InfoBarPosition.TOP_RIGHT,
            duration=3000
        )

    def stop_download(self, model_key: str):
        if model_key in self.download_threads:
            _, worker = self.download_threads[model_key]
            worker.stop()

    def _update_row_progress(self, model_key: str, percent: int):
        """根据 key 找到对应表格行并更新进度。"""
        info = next((m for m in self.model_list if m.key == model_key), None)
        if info is None:
            return
        is_asr = info.type == ModelType.ORIGINAL_WHISPER
        table = self.asr_table if is_asr else self.vocal_table
        models = self._asr_models if is_asr else self._vocal_models
        row = self._find_row(table, models, model_key)
        if row is None:
            return
        pbar = table.cellWidget(row, 2)
        if isinstance(pbar, ProgressBar):
            pbar.setValue(percent)
        if table.item(row, 1):
            table.item(row, 1).setText(f"{percent}%")

    def _on_progress(self, model_key: str, percent: int, msg: str):
        self._update_row_progress(model_key, percent)

    def _on_finished(self, model_key: str, success: bool, msg: str):
        if model_key in self.download_threads:
            thread, _ = self.download_threads[model_key]
            thread.quit()
            thread.wait()
            del self.download_threads[model_key]

        info = next((m for m in self.model_list if m.key == model_key), None)
        if info is None:
            return

        if success:
            InfoBar.success(
                title="下载完成",
                content=f"模型 {info.name} 已成功就绪！",
                parent=self,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500
            )
        elif msg == "Stopped":
            InfoBar.warning(
                title="下载已暂停",
                content=f"模型 {info.name} 下载已暂停，支持断点续传。",
                parent=self,
                position=InfoBarPosition.TOP_RIGHT,
                duration=2500
            )
        else:
            InfoBar.error(
                title="下载失败",
                content=f"模型 {info.name} 下载异常: {msg}",
                parent=self,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4000
            )

        self.refresh_list()

    def delete_model(self, model_key: str):
        info = next((m for m in self.model_list if m.key == model_key), None)
        if info is None:
            return
        try:
            self.manager.delete_model(info)
            InfoBar.success(
                title="删除成功",
                content=f"已成功移除本地模型: {info.name}",
                parent=self,
                position=InfoBarPosition.TOP_RIGHT,
                duration=2500
            )
        except Exception as e:
            InfoBar.error(
                title="删除失败",
                content=str(e),
                parent=self,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3000
            )
        self.refresh_list()
