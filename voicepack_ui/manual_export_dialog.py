"""Single-item, preview-bound recovery for measured audio export failures."""
from __future__ import annotations
from voicepack_backend.ui_i18n import tr, localize_message

from voicepack_backend.project_paths import processing_path
import copy
import json
import math
from pathlib import Path
from string import Template

from PySide6.QtCore import QSignalBlocker, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QHBoxLayout, QHeaderView, QLabel, QMessageBox,
    QPlainTextEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from voicepack_backend.audio_processing import settings_hash
from voicepack_backend.tool_paths import get_tool_paths
from voicepack_ui import theme
from voicepack_ui.controls import ScrollSafeComboBox, ScrollSafeSlider, WrappingPathLabel
from voicepack_ui.export_controls import confirm_export_targets
from voicepack_ui.media_player import AudioPlayer

# 表格密度（P1-4）：单行数据行 = 正文行盒 + 上下 s 内边距 = 36，落在 32~36 带内；
# 需要折行的诊断文本仍然按内容增高，不为压高度裁掉文字。
TABLE_ROW_HEIGHT = (round(theme.font_size("body") * theme.LINE_HEIGHT["body"])
                    + theme.space("s") * 2)
# 首列（文件／编号）定宽：编号长度稳定，跟着窗口伸缩只会挤压文本列。这是列宽不是间距，
# 所以保留显式数值。
NAME_COLUMN_WIDTH = 168

DIALOG_STYLE = Template("""
QDialog { background: #ffffff; color: #332e29; }
QLabel { font-size: ${body}px; }
QTableWidget { background: #ffffff; border: 1px solid #e9e3dc; border-radius: ${control}px;
gridline-color: transparent; selection-background-color: #fff0e2; selection-color: #332e29;
font-size: ${body}px; }
QTableWidget::item { padding: ${s}px; }
QHeaderView { background: transparent; border: 0; }
QHeaderView::section { background: #faf8f5; border: 0; text-align: left;
padding: ${s}px ${m}px; font-size: ${caption}px; font-weight: ${w_section}; }
QHeaderView::section:first { border-top-left-radius: ${control}px; }
QHeaderView::section:last { border-top-right-radius: ${control}px; }
QPushButton { padding: ${s}px ${m}px; border: 1px solid #e6ddd3; border-radius: ${control}px;
background: #faf8f5; font-size: ${body}px; }
QPushButton:hover { border-color: #ef8c40; }
QPushButton:disabled { color: #aaa39c; }
QPushButton#manualExport { background: #f18b3c; color: #ffffff; border-color: #f18b3c; }
QPushButton#manualExport:disabled { background: #f6d5bc; border-color: #f6d5bc; }
""").substitute(s=theme.space("s"), m=theme.space("m"), control=theme.radius("control"),
                caption=theme.font_size("caption"), body=theme.font_size("body"),
                w_section=theme.font_weight("section"))



class ManualExportDialog(QDialog):
    """Use the application export queue and player without editing source audio."""

    exported = Signal(object)

    def __init__(self, parent=None, *, project_path, project_id, failures,
                 coordinator=None, settings_provider=None, purpose="export"):
        super().__init__(parent)
        self.project_path = Path(project_path).resolve()
        self.project_id = str(project_id)
        if purpose not in ("export", "prepare"):
            raise ValueError(tr('手动调整用途无效。'))
        self.purpose = purpose
        self.failures = copy.deepcopy(list(failures))
        if coordinator is None:
            # audio_workspace imports this dialog when opening the recovery UI.
            from voicepack_ui.audio_workspace import get_audio_export_coordinator
            coordinator = get_audio_export_coordinator()
        self.coordinator = coordinator
        self.settings_provider = settings_provider
        self._closed = False
        self._generation = 0
        self._revision = 0
        self._requested_gain = 0.0
        self._gains = {}
        self._limiters = {}
        self._preview_record = None
        self._preview_revision = -1
        self._job = None
        self._submitting = False
        self._completed = set()
        self._build()
        self.coordinator.signals.progress.connect(self._progress)
        self.coordinator.signals.finished.connect(self._finished)
        self._signals_connected = True
        if self.failures:
            self.failures_table.selectRow(0)
        else:
            self.status.setText(tr('没有待手动处理的导出失败项。'))
        self._gate()

    def _build(self):
        self.setWindowTitle(tr('手动调整音轨') if self.purpose == "prepare" else tr('手动调整导出失败项'))
        self.resize(850, 570)
        self.setMinimumSize(670, 430)
        theme.apply_style(self, DIALOG_STYLE)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.space("l"), theme.space("l"),
                                  theme.space("l"), theme.space("l"))
        layout.setSpacing(theme.space("m"))
        title = QLabel(self.windowTitle())
        theme.apply_style(title, "font-size:%dpx; font-weight:%d;"
            % (theme.font_size("page"), theme.font_weight("section")))
        layout.addWidget(title)
        instruction = QLabel(tr('调整并试听，确认后进入音轨。此处不会发布到正式导出目录。') if self.purpose == "prepare"
            else tr('选择一条音频，调整增益并试听，再按当前效果导出。每条单独确认响度例外。'))
        instruction.setWordWrap(True)
        layout.addWidget(instruction)
        self.failures_table = QTableWidget(len(self.failures), 4)
        self.failures_table.setHorizontalHeaderLabels([tr('文件／编号'), tr('文本'), tr('时长'), tr('失败原因')])
        self.failures_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.failures_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.failures_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.failures_table.verticalHeader().hide()
        self.failures_table.verticalHeader().setDefaultSectionSize(TABLE_ROW_HEIGHT)
        self.failures_table.setWordWrap(True)
        header = self.failures_table.horizontalHeader()
        # 表头与列内容同向：QSS 的 text-align 在 Fusion 的表头上不生效，用属性直接钉住。
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.failures_table.setColumnWidth(0, NAME_COLUMN_WIDTH)
        for index, failure in enumerate(self.failures):
            item = failure.get("item", {})
            name = item.get("filename") or str(item.get("item_id", index + 1))
            duration = failure.get("source_duration", item.get("duration"))
            values = (name, item.get("text", ""), self._duration(duration), self._failure_message(failure, self.purpose))
            for column, value in enumerate(values):
                cell = QTableWidgetItem(str(value))
                cell.setToolTip(str(value))
                if column == 2:
                    # 时长是次要列：用主题里已有的弱化色，与文本／原因拉开一级层次。
                    cell.setForeground(theme.qcolor("#817970"))
                self.failures_table.setItem(index, column, cell)
        self._resize_failure_rows()
        header.sectionResized.connect(lambda *_: self._resize_failure_rows())
        layout.addWidget(self.failures_table, 1)
        self.source_label = WrappingPathLabel()
        self.source_label.setWordWrap(True)
        source_row = QHBoxLayout()
        source_row.addWidget(self.source_label, 1)
        self.details_button = QPushButton(tr('详情'))
        self.details_button.setMaximumWidth(70)
        source_row.addWidget(self.details_button)
        layout.addLayout(source_row)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMaximumHeight(110)
        self.details.hide()
        layout.addWidget(self.details)
        gain_row = QHBoxLayout()
        gain_row.addWidget(QLabel(tr('所选增益')))
        # 滚轮归页面（自写的 ignore 版不会把事件转发给外层视口，页面滚不动）；Ctrl+滚轮才改增益。
        self.gain_slider = ScrollSafeSlider(Qt.Orientation.Horizontal)
        from voicepack_backend.audio_export import MANUAL_GAIN_RANGE
        self.gain_slider.setRange(int(MANUAL_GAIN_RANGE[0] * 10), int(MANUAL_GAIN_RANGE[1] * 10))
        self.gain_slider.setSingleStep(1)
        self.gain_slider.setPageStep(10)
        self.gain_slider.setValue(0)
        self.gain_slider.setToolTip(tr('−18 至 +18 dB；这是限制器前的输入增益。超出真峰值上限须确认开启峰值限制，不能直接导出。'))
        gain_row.addWidget(self.gain_slider, 1)
        self.gain_label = QLabel("0.0 dB")
        self.gain_label.setMinimumWidth(78)
        gain_row.addWidget(self.gain_label)
        self.reset_button = QPushButton(tr('恢复原值'))
        gain_row.addWidget(self.reset_button)
        layout.addLayout(gain_row)
        self.limiter_checkbox = QCheckBox(tr('峰值限制'))
        self.limiter_checkbox.setToolTip(tr('超峰值时保留所选输入增益，并使用受控限制器。可能改变瞬态和音色，请试听后确认；最终以实际真峰值测量验收。'))
        layout.addWidget(self.limiter_checkbox)
        self.measurement_label = QLabel(tr('尚未生成当前调整效果。'))
        self.measurement_label.setWordWrap(True)
        layout.addWidget(self.measurement_label)
        playback_row = QHBoxLayout()
        self.source_combo = ScrollSafeComboBox()
        self.source_combo.addItem(tr('原编辑源'), "editing")
        self.source_combo.addItem(tr('调整效果'), "preview")
        playback_row.addWidget(self.source_combo)
        self.preview_button = QPushButton(tr('试听调整效果'))
        playback_row.addWidget(self.preview_button)
        playback_row.addStretch()
        layout.addLayout(playback_row)
        self.player = AudioPlayer(self, ffmpeg_path=get_tool_paths().export_ffmpeg, time_precision_ms=True)
        layout.addWidget(self.player)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        buttons = QHBoxLayout()
        buttons.addStretch()
        self.export_button = QPushButton(tr('确认并进入音轨') if self.purpose == "prepare" else tr('重新导出当前项'))
        self.export_button.setObjectName("manualExport")
        self.export_button.setAutoDefault(False)
        self.cancel_button = QPushButton(tr('关闭'))
        self.cancel_button.setAutoDefault(False)
        buttons.addWidget(self.export_button)
        buttons.addWidget(self.cancel_button)
        layout.addLayout(buttons)
        self.failures_table.itemSelectionChanged.connect(self._selection_changed)
        self.gain_slider.valueChanged.connect(self._gain_changed)
        self.limiter_checkbox.toggled.connect(self._limiter_changed)
        self.details_button.clicked.connect(self._toggle_details)
        self.reset_button.clicked.connect(self._reset_gain)
        self.source_combo.currentIndexChanged.connect(self._source_changed)
        self.preview_button.clicked.connect(self._preview_clicked)
        self.export_button.clicked.connect(self._export_clicked)
        self.cancel_button.clicked.connect(self._cancel_clicked)

    @staticmethod
    def _number(value, suffix="", *, signed=False):
        try:
            number = float(value)
        except (TypeError, ValueError):
            return tr('无法测量')
        if not math.isfinite(number):
            return tr('无法测量')
        return (f"{number:+.2f}" if signed else f"{number:.2f}") + suffix

    @staticmethod
    def _duration(value):
        try:
            return tr('{value_1:.3f} 秒', value_1=float(value)) if math.isfinite(float(value)) else tr('无法测量')
        except (TypeError, ValueError):
            return tr('无法测量')

    @staticmethod
    def _failure_message(failure, purpose="export"):
        if failure.get("category") == "valid_unmeasurable_loudness":
            return ManualExportDialog._unmeasurable_message(failure.get("source_duration"), purpose)
        return str(localize_message(failure.get("error")) or tr('无法完成自动响度处理，请查看详情。'))

    @staticmethod
    def _unmeasurable_message(duration, purpose="export"):
        # This is only wording after a validated non-silent decode and failed
        # loudness scan. Duration alone never classifies a file as valid.
        try:
            short = math.isfinite(float(duration)) and 0 < float(duration) < .4
        except (TypeError, ValueError):
            short = False
        if purpose == "prepare":
            return (tr("音频过短，无法按当前综合响度方法验收。请试听后调整并确认进入音轨。") if short else
                    tr("音频有有效信号，但无法按当前综合响度方法验收。请试听后调整并确认进入音轨。"))
        return (tr("音频过短，无法按当前综合响度方法验收。请试听后调整并确认导出。") if short else
                tr("音频有有效信号，但无法按当前综合响度方法验收。请试听后调整并确认导出。"))

    def _resize_failure_rows(self):
        table = self.failures_table
        table.resizeRowsToContents()
        # 折行以外的行统一抬到密度基准高度，让表格读起来是一整块而不是参差的短行。
        for row in range(table.rowCount()):
            if table.rowHeight(row) < TABLE_ROW_HEIGHT:
                table.setRowHeight(row, TABLE_ROW_HEIGHT)
        header = table.horizontalHeader()
        # The layout may otherwise allocate only the header and part of the
        # first wrapped row when the diagnostic summary grows after processing.
        row_height = table.rowHeight(0) if table.rowCount() else 0
        scroll_height = table.horizontalScrollBar().sizeHint().height() if table.horizontalScrollBar().isVisible() else 0
        table.setMinimumHeight(max(header.height(), header.sizeHint().height())
            + row_height + table.frameWidth() * 2 + scroll_height + 2)

    @Slot()
    def _toggle_details(self):
        self.details.setVisible(not self.details.isVisible())
        self.details_button.setText(tr('收起详情') if self.details.isVisible() else tr('详情'))

    def _update_details(self, failure, result=None):
        information = {tr("编辑源"): str(self._source_path(failure) or tr('未登记')),
            tr("原错误"): failure.get("error"), tr("分类"): failure.get("category"),
            tr("测量及日志"): failure.get("details", {})}
        if result:
            information[tr("当前处理记录")] = result
        self.details.setPlainText(json.dumps(information, ensure_ascii=False, indent=2, default=str))

    def _current(self):
        row = self.failures_table.currentRow()
        return self.failures[row] if 0 <= row < len(self.failures) else None

    @staticmethod
    def _failure_key(failure):
        item = failure.get("item", {})
        return str(failure.get("failure_id") or ":".join(str(failure.get(field, item.get(field, "")))
            for field in ("speaker_id", "task_id", "item_id")))

    def _context(self):
        failure = self._current()
        if not failure:
            return None
        return (self._generation, self._failure_key(failure), self._revision)

    def _source_path(self, failure):
        item = failure.get("item", {})
        value = item.get("audio_path") or item.get("path")
        if not value:
            return None
        path = Path(value)
        return path if path.is_absolute() else self.project_path / path

    @Slot()
    def _selection_changed(self):
        if self._closed:
            return
        self._generation += 1
        self._revision += 1
        self._preview_record = None
        self._preview_revision = -1
        failure = self._current()
        if failure:
            key = self._failure_key(failure)
            self._requested_gain = self._gains.get(key, 0.0)
            self._set_slider(self._requested_gain)
            blocker = QSignalBlocker(self.limiter_checkbox)
            self.limiter_checkbox.setChecked(self._limiters.get(key, False))
            del blocker
            path = self._source_path(failure)
            self.source_label.setText(tr('编辑源：{value_1}', value_1=path.name if path else tr('未登记')))
            self.source_label.setToolTip(str(path or tr('未登记')))
            self._update_details(failure)
            self.status.setText(tr('此条已导出。') if key in self._completed else tr('选择条目不会自动播放；点击播放试听原编辑源。'))
        self.measurement_label.setText(tr('尚未生成当前调整效果。'))
        self._set_source("editing")
        self._gate()

    def _confirm_limiter(self):
        dialog = QMessageBox(self)
        dialog.setWindowTitle(tr('启用峰值限制'))
        dialog.setIcon(QMessageBox.Icon.Warning)
        dialog.setText(tr('启用峰值限制，以保留所选输入增益？'))
        dialog.setInformativeText(tr('所选增益将在限制器前应用，不会被静默改低。限制器可能改变瞬态和音色，整段响度不会一定增加相同 dB。请处理后试听，再确认导出。较大增益可能产生明显限幅。'))
        accept = dialog.addButton(tr('启用限制'), QMessageBox.ButtonRole.AcceptRole)
        dialog.addButton(tr('暂不开启'), QMessageBox.ButtonRole.RejectRole)
        dialog.exec()
        return dialog.clickedButton() is accept and not self._closed

    @Slot(bool)
    def _limiter_changed(self, enabled):
        if self._closed or not self._current():
            return
        if enabled and not self._confirm_limiter():
            blocker = QSignalBlocker(self.limiter_checkbox)
            self.limiter_checkbox.setChecked(False)
            del blocker
            self.status.setText(tr('未启用峰值限制。超出峰值上限的增益不能直接导出，可调低增益后重试。'))
            return
        self._limiters[self._failure_key(self._current())] = bool(enabled)
        self._revision += 1
        self._preview_record = None
        self._preview_revision = -1
        if self.source_combo.currentData() == "preview":
            self._set_source("editing")
        self.measurement_label.setText(tr('峰值限制设置已改变，请重新试听。'))
        self.status.setText(tr('峰值限制已开启；请试听确认瞬态和音色。') if enabled else tr('峰值限制已关闭；超峰值时将停止处理，不自动降低所选增益。'))
        self._gate()

    def _set_slider(self, gain):
        blocker = QSignalBlocker(self.gain_slider)
        self.gain_slider.setValue(round(float(gain) * 10))
        del blocker
        self.gain_label.setText(self._number(gain, " dB", signed=True))

    @Slot(int)
    def _gain_changed(self, value):
        if self._closed or not self._current():
            return
        self._requested_gain = value / 10.0
        self._gains[self._failure_key(self._current())] = self._requested_gain
        self._revision += 1
        self._preview_record = None
        self._preview_revision = -1
        self.gain_label.setText(self._number(self._requested_gain, " dB", signed=True))
        self.measurement_label.setText(tr('增益已改变，请重新试听当前调整效果。'))
        if self.source_combo.currentData() == "preview":
            self._set_source("editing")
        self.status.setText(tr('当前调整尚未试听。'))
        self._gate()

    @Slot()
    def _reset_gain(self):
        if self._closed or not self._current() or self._job or self._submitting:
            return
        blocker = QSignalBlocker(self.limiter_checkbox)
        self.limiter_checkbox.setChecked(False)
        del blocker
        self._limiters[self._failure_key(self._current())] = False
        self._set_slider(0.0)
        self._gain_changed(0)
        self.measurement_label.setText(tr('已恢复 0 dB，峰值限制关闭；请按原编辑源试听，或重新生成当前效果。'))
        self.status.setText(tr('已恢复原值，未增加额外增益或限制处理，也未导出。'))

    def _set_source(self, source):
        blocker = QSignalBlocker(self.source_combo)
        self.source_combo.setCurrentIndex(self.source_combo.findData(source))
        del blocker
        self._source_changed(self.source_combo.currentIndex())

    @Slot(int)
    def _source_changed(self, _):
        if self._closed:
            return
        failure = self._current()
        if not failure:
            self.player.set_audio(None)
            return
        if self.source_combo.currentData() == "preview":
            if not self._preview_matches():
                self._set_source("editing")
                self.status.setText(tr('当前调整效果尚未生成，请点击试听调整效果。'))
                return
            record = self._preview_record
            self.player.set_audio(record.get("audio_path"), expected_sha256=record.get("export_sha256", record.get("sha256", "")))
        else:
            item = failure.get("item", {})
            self.player.set_audio(self._source_path(failure), expected_sha256=failure.get("source_sha256") or item.get("sha256", ""))

    def _settings_current(self, failure):
        if self.settings_provider is None:
            return True
        try:
            current = self.settings_provider()
            if settings_hash(current) != settings_hash(failure["settings"]):
                self.status.setText(tr('项目导出设置已改变，请按当前设置重新导出后再处理失败项。'))
                return False
        except (ValueError, OSError, RuntimeError, TypeError) as exc:
            self.status.setText(tr('无法校验当前导出设置：{value_1}', value_1=localize_message(str(exc))))
            return False
        return not self._closed

    def _preview_matches(self):
        failure, record = self._current(), self._preview_record
        if not failure or not record or self._preview_revision != self._revision:
            return False
        return self._record_matches(record, failure)

    def _record_matches(self, record, failure):
        """判定唯一实现在 audio_export.preview_mismatch_reason（服务面板同一条）。"""
        from voicepack_backend.audio_export import preview_mismatch_reason

        return preview_mismatch_reason(
            record, failure, failure.get("settings"),
            expected_params={"gain_db": self._requested_gain,
                             "limiter_enabled": self.limiter_checkbox.isChecked()},
            project_id=self.project_id) is None

    @Slot()
    def _preview_clicked(self):
        self._start_preview()

    def _arguments(self, failure, *, preview):
        item = copy.deepcopy(failure["item"])
        return dict(items=[item], destination=str(failure.get("destination", processing_path(self.project_path, 'cache'))),
            project_path=str(self.project_path), project_id=self.project_id,
            speaker_id=failure.get("speaker_id") or item.get("speaker_id", ""),
            task_id=failure.get("task_id") or item.get("task_id", ""),
            settings=copy.deepcopy(failure["settings"]), preview=preview,
            protected_paths=copy.deepcopy(failure.get("protected_paths", [])),
            ffmpeg_path=str(get_tool_paths().export_ffmpeg),
            manual_parameters={"gain_db": self._requested_gain, "limiter_enabled": self.limiter_checkbox.isChecked()},
            manual_failure_id=failure.get("failure_id"),
            **({"operation": "prepare"} if self.purpose == "prepare" else {}))

    def _start_preview(self, *, export_after=False):
        failure = self._current()
        if self._closed or self._job or self._submitting or not failure or self._failure_key(failure) in self._completed:
            return
        context = self._context()
        self._submitting = True
        self._gate()
        try:
            if not self._settings_current(failure) or self._context() != context:
                return
            arguments = self._arguments(failure, preview=True)
            identifier = self.coordinator.start(arguments)
            self._job = {"id": identifier, "context": context, "preview": True,
                "export_after": export_after, "failure": copy.deepcopy(failure)}
            self.status.setText(tr('正在生成当前调整效果…'))
        except (ValueError, OSError, RuntimeError, KeyError, TypeError) as exc:
            self.status.setText(tr('无法生成调整效果：{value_1}', value_1=localize_message(str(exc))))
        finally:
            self._submitting = False
            self._gate()

    @Slot()
    def _export_clicked(self):
        if self._closed or self._job or self._submitting:
            return
        if not self._preview_matches():
            self._start_preview(export_after=True)
            return
        self._confirm_and_export()

    def _confirm_exception(self, record, settings):
        """例外判定唯一实现在 audio_export.needs_exception（服务确认链同一条）。"""
        from voicepack_backend.audio_export import needs_exception

        needs, state, measurement = needs_exception(record)
        if not needs:
            return False
        dialog = QMessageBox(self)
        dialog.setWindowTitle(tr('确认当前音频的响度例外'))
        dialog.setIcon(QMessageBox.Icon.Warning)
        dialog.setText(tr('此音频无法验证综合响度') if state == "unmeasurable" else tr('此音频未达到目标响度'))
        dialog.setInformativeText(
            tr('目标：{value_1}，容差 ±{value_2}\n实际综合响度：{value_3}\n实际真峰值：{value_4}；上限：{value_5}\n所选增益：{value_6}；峰值限制：{value_7}\n确认仅适用于此条音频及当前试听效果。', value_1=self._number(settings.get('target_lufs'), ' LUFS'), value_2=self._number(settings.get('tolerance_lu'), ' LU'), value_3=self._number(measurement.get('integrated_lufs'), ' LUFS'), value_4=self._number(measurement.get('true_peak_dbtp'), ' dBTP'), value_5=self._number(settings.get('max_true_peak_dbtp'), ' dBTP'), value_6=self._number(measurement.get('requested_gain_db'), ' dB', signed=True), value_7=tr('开启') if measurement.get('limiter_enabled') else tr('未开启'))
        )
        accept = dialog.addButton(tr('确认当前试听效果') if self.purpose == "prepare" else tr('按当前试听效果导出'), QMessageBox.ButtonRole.AcceptRole)
        dialog.addButton(tr('取消'), QMessageBox.ButtonRole.RejectRole)
        dialog.exec()
        return True if dialog.clickedButton() is accept else None

    def _confirm_and_export(self):
        if self._closed or self._job or self._submitting or not self._preview_matches():
            return
        failure, context = copy.deepcopy(self._current()), self._context()
        record = copy.deepcopy(self._preview_record)
        self._submitting = True
        self._gate()
        try:
            if not self._settings_current(failure) or self._context() != context:
                return
            exception_confirmed = self._confirm_exception(record, failure["settings"])
            if exception_confirmed is None or self._closed or self._context() != context:
                return
            if self.purpose == "prepare":
                arguments = dict(operation="confirm_prepare", items=[copy.deepcopy(failure["item"])],
                    project_path=str(self.project_path), project_id=self.project_id,
                    speaker_id=failure.get("speaker_id") or failure["item"].get("speaker_id", ""),
                    task_id=failure.get("task_id") or failure["item"].get("task_id", ""),
                    prepared_id=record.get("preparation_id"), exception_confirmed=exception_confirmed,
                    settings=copy.deepcopy(failure["settings"]))
                identifier = self.coordinator.start(arguments)
                self._job = {"id": identifier, "context": context, "preview": False, "failure": failure}
                self.status.setText(tr('正在确认音轨；不会写入正式导出目录…'))
                return
            from voicepack_backend.audio_export import build_manual_confirmation
            confirmation = build_manual_confirmation(record, failure["item"], exception_confirmed=exception_confirmed)
            expected, replace = confirm_export_targets(self, failure["destination"], [failure["item"]])
            if (expected is None or self._closed or self._context() != context
                    or not self._settings_current(failure) or not self._preview_matches()):
                return
            arguments = self._arguments(failure, preview=False)
            arguments.update(expected_targets=expected, replace_existing=replace,
                manual_confirmation={failure["item"]["item_id"]: confirmation})
            identifier = self.coordinator.start(arguments)
            self._job = {"id": identifier, "context": context, "preview": False, "failure": failure}
            self.status.setText(tr('正在按当前试听效果重新导出…'))
        except (ValueError, OSError, RuntimeError, KeyError, TypeError) as exc:
            self.status.setText(tr('无法重新导出：{value_1}', value_1=localize_message(str(exc))))
        finally:
            self._submitting = False
            self._gate()

    @Slot(str, int, int)
    def _progress(self, identifier, done, total):
        job = self._job
        if self._closed or not job or identifier != job["id"] or job["context"] != self._context():
            return
        self.status.setText(f"{tr('调整效果') if job['preview'] else tr('重新导出')} {done}/{total}…")

    @Slot(str, object, str)
    def _finished(self, identifier, result, error):
        job = self._job
        if not job or identifier != job["id"]:
            return
        self._job = None
        self._gate()
        if self._closed or job["context"] != self._context():
            return
        if error:
            self.status.setText(tr('音频处理失败：{value_1}', value_1=localize_message(str(error))))
            return
        result = result if isinstance(result, dict) else {}
        if result.get("cancelled"):
            self.status.setText(tr('已取消；当前试听源保留，可稍后继续处理。'))
            return
        item = job["failure"]["item"]
        record = next((entry for entry in result.get("items", [])
            if str(entry.get("item_id")) == str(item.get("item_id")) and entry.get("status") == "succeeded"), None)
        if record is None:
            failed = result.get("failures", [])
            needs_limiter = next((entry for entry in failed if entry.get("category") == "limiter_required"), None)
            if needs_limiter is not None:
                self._update_details(job["failure"], needs_limiter)
                self.measurement_label.setText(tr('所选增益 {value_1} · 峰值限制关闭 · 当前增益超出真峰值上限，未生成可导出的效果。', value_1=self._number(self._requested_gain, ' dB', signed=True)))
                self.status.setText(tr('该增益需要峰值限制；未改变所选增益，也未发布。可启用限制并试听，或调低增益。'))
                if self._confirm_limiter() and job["context"] == self._context():
                    blocker = QSignalBlocker(self.limiter_checkbox)
                    self.limiter_checkbox.setChecked(True)
                    del blocker
                    self._limiters[self._failure_key(self._current())] = True
                    self._revision += 1
                    self._start_preview()
                self._gate()
                return
            errors = "\n".join(str(entry.get("error", "")) for entry in failed)
            self.status.setText(tr('音频处理失败：{value_1}', value_1=errors or tr('未得到当前音频的成功记录。')))
            return
        if not self._record_matches(record, job["failure"]):
            self.status.setText(tr('处理记录与当前音频归属或设置不一致，请重新处理。'))
            return
        if job["preview"]:
            if not self._settings_current(job["failure"]) or job["context"] != self._context():
                return
            self._preview_record = copy.deepcopy(record)
            self._preview_revision = self._revision
            if not self._preview_matches():
                self._preview_record = None
                self.status.setText(tr('试听记录与当前音频或增益不一致，请重新试听。'))
                return
            measurement = record.get("measurement", {})
            try:
                gain = float(measurement.get("requested_gain_db"))
                if not math.isfinite(gain) or gain != self._requested_gain:
                    raise ValueError(tr('所选增益不匹配'))
            except (TypeError, ValueError):
                self._preview_record = None
                self.status.setText(tr('试听记录缺少匹配的所选增益，请重新试听。'))
                return
            description = (tr('所选增益 {value_1} · 峰值限制{value_2} · 实测真峰值 {value_3}', value_1=self._number(gain, ' dB', signed=True), value_2=tr('开启') if measurement.get('limiter_enabled') else tr('未开启'), value_3=self._number(measurement.get('true_peak_dbtp'), ' dBTP')))
            if measurement.get("limiter_enabled"):
                description += tr('\n限制器前输入增益保持所选值；限制可能改变瞬态和音色，请试听确认。')
            if measurement.get("integrated_loudness_status") == "unmeasurable":
                duration = measurement.get("specification", {}).get("duration", job["failure"].get("source_duration"))
                description += "\n" + self._unmeasurable_message(duration, self.purpose)
            self.measurement_label.setText(description)
            self._update_details(job["failure"], record)
            self._set_source("preview")
            self.status.setText(tr('当前调整效果已生成；原编辑源与当前效果可切换试听。'))
            self._gate()
            if job.get("export_after"):
                self._confirm_and_export()
            else:
                self.player.replay()
        else:
            self._completed.add(self._failure_key(job["failure"]))
            row = self.failures_table.currentRow()
            self.failures_table.item(row, 3).setText(tr('音轨已就绪') if self.purpose == "prepare" else tr('已按当前试听效果导出'))
            self.status.setText(tr('{value_1}{value_2}', value_1=tr('音轨已就绪，正式导出请使用制作页导出按钮：') if self.purpose == 'prepare' else tr('当前项已重新导出：'), value_2=str(record.get('audio_path', ''))))
            warnings = result.get('warnings') or record.get('warnings') or []
            if warnings:
                self.status.setText(self.status.text() + "\n" + "\n".join(localize_message(str(entry.get("error", ""))) for entry in warnings))
            self.exported.emit(copy.deepcopy(record))
            self._gate()

    def _gate(self):
        failure = self._current()
        available = bool(failure and failure.get("remediable", True)
            and self._failure_key(failure) not in self._completed and not self._closed)
        busy = bool(self._job or self._submitting)
        self.failures_table.setEnabled(not busy and not self._closed)
        for control in (self.gain_slider, self.limiter_checkbox, self.reset_button, self.preview_button, self.export_button):
            control.setEnabled(available and not busy)
        self.source_combo.setEnabled(bool(failure) and not self._closed)
        self.cancel_button.setText(tr('取消当前任务') if self._job else tr('关闭'))

    @Slot()
    def _cancel_clicked(self):
        if self._job:
            self._cancel_pending()
        else:
            self.close()

    def _cancel_pending(self):
        if self._job:
            cancellation = self.coordinator.pending.get(self._job["id"])
            if cancellation is not None:
                cancellation.set()
            self.status.setText(tr('正在取消当前任务…'))

    def shutdown(self):
        if self._closed:
            return
        self._cancel_pending()
        self._closed = True
        self._generation += 1
        self.player.shutdown()
        if self._signals_connected:
            self.coordinator.signals.progress.disconnect(self._progress)
            self.coordinator.signals.finished.disconnect(self._finished)
            self._signals_connected = False

    def reject(self):
        self.shutdown()
        super().reject()

    def closeEvent(self, event):
        self.shutdown()
        super().closeEvent(event)
