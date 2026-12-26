"""Compact, shared project export preferences and playback source controls."""
from __future__ import annotations
from voicepack_backend.ui_i18n import tr, localize_message

import copy
import logging
import time
from pathlib import Path

from PySide6.QtCore import QObject, Signal, Slot, QRunnable, QThreadPool, QTimer, QEventLoop, QUrl, Qt, QSize, QPointF
from PySide6.QtGui import QDesktopServices, QIcon, QPixmap, QPainter, QPen
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QFormLayout, QLabel,
    QPushButton, QCheckBox, QFileDialog, QMessageBox, QApplication, QScrollArea, QFrame)

from voicepack_backend.export_settings import (ExportSettingsStore, export_defaults,
    validate_export_settings, resolve_export_root, export_directory, export_language, ensure_writable_directory)
from voicepack_backend.storage import file_hash
# 顶层导入：confirm_export_targets() 会把校验放到 QThreadPool 后台线程里跑；
# 首次在后台线程 import 模块（且可能与其他线程并发）会撞 importlib 的
# _path_stat，测得在累积多个用例后触发 0xC0000005 访问违规。
# air_voicepack 无 Qt/模型导入、无循环依赖，在 GUI 主线程加载时完成即可。
from voicepack_backend.air_voicepack import validate_filename
from voicepack_ui import theme
from voicepack_ui.controls import ScrollSafeComboBox, ScrollSafeDoubleSpinBox, WrappingPathLabel, HelpBadge

_LOGGER = logging.getLogger("voicewt.export_controls")


class _SettingsBus(QObject):
    changed = Signal(str)


def settings_bus():
    app = QApplication.instance()
    if not hasattr(app, "_voicepack_export_settings_bus"):
        app._voicepack_export_settings_bus = _SettingsBus(app)
    return app._voicepack_export_settings_bus


class _Signals(QObject):
    done = Signal(int, object, str)


class _Work(QRunnable):
    def __init__(self, token, fn, signals):
        super().__init__()
        self.token, self.fn, self.signals = token, fn, signals

    def run(self):
        try:
            result, error = self.fn(), ""
        except Exception as exc:
            result, error = None, str(exc)
        try:
            self.signals.done.emit(self.token, result, error)
        except RuntimeError:
            pass


class ExportSettingsPanel(QWidget):
    settings_changed = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.project = None
        self.config = None
        self.store = None
        self.revision = 0
        self._loading = False
        self._context_loading = False
        self._dirty = False
        self._pending = False
        self._token = 0
        self._values = export_defaults()
        self._error = ""
        self._closed = False
        self._closing, self._shutdown_prepared = False, False
        self._close_external_pending = False
        self._bus_connected = True
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self.signals = _Signals(self)
        self.signals.done.connect(self._done, Qt.ConnectionType.QueuedConnection)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(220)
        self.timer.timeout.connect(self._save)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(theme.space("xs"))
        self.processing_toggle = QPushButton()
        self.processing_toggle.setCheckable(True)
        theme.apply_style(self.processing_toggle, "QPushButton {text-align:left;background:#faf8f5;border:1px solid #eee7df;padding:%dpx %dpx;border-radius:%dpx;color:#62564b;}"
            % (theme.space("s"), theme.space("m"), theme.radius("chip")))
        disclosure_row = QHBoxLayout()
        disclosure_row.setSpacing(theme.space("s"))
        disclosure_row.addWidget(self.processing_toggle, 1)
        self.processing_details = QScrollArea()
        self.processing_details.setWidgetResizable(True)
        self.processing_details.setFrameShape(QFrame.Shape.NoFrame)
        self.processing_details.setMaximumHeight(100)
        processing_content = QWidget()
        self.processing_details.setWidget(processing_content)
        processing_form = QFormLayout(processing_content)
        processing_form.setContentsMargins(theme.space("s"), theme.space("xs"),
                                         theme.space("s"), theme.space("xs"))
        self.processing_details.hide()
        self.toggle = QPushButton()
        self.toggle.setCheckable(True)
        theme.apply_style(self.toggle, "QPushButton {text-align:left;background:#faf8f5;border:1px solid #eee7df;padding:%dpx %dpx;border-radius:%dpx;color:#62564b;}"
            % (theme.space("s"), theme.space("m"), theme.radius("chip")))
        disclosure_row.addWidget(self.toggle, 1)
        outer.addLayout(disclosure_row)
        outer.addWidget(self.processing_details)
        self.details = QScrollArea()
        self.details.setWidgetResizable(True)
        self.details.setFrameShape(QFrame.Shape.NoFrame)
        self.details.setMaximumHeight(172)
        detail_content = QWidget()
        self.details.setWidget(detail_content)
        form = QFormLayout(detail_content)
        form.setContentsMargins(theme.space("s"), theme.space("xs"),
                               theme.space("s"), theme.space("xs"))
        self.encoding = ScrollSafeComboBox()
        for bits in (16, 24, 32):
            self.encoding.addItem(f"PCM{bits}", f"pcm_s{bits}le")
        form.addRow(tr('文件格式') + " · WAV", self.encoding)
        self.rate = ScrollSafeComboBox()
        self.rate.addItem(tr('与源相同（逐条保留）'), None)
        for value in (16000, 22050, 32000, 44100, 48000):
            self.rate.addItem(f"{value} Hz", value)
        self.channels = ScrollSafeComboBox()
        self.channels.addItem(tr('单声道'), 1)
        self.channels.addItem(tr('双声道'), 2)
        specifications = QWidget()
        spec = QHBoxLayout(specifications)
        spec.setContentsMargins(0, 0, 0, 0)
        spec.addWidget(self.rate)
        spec.addWidget(self.channels)
        form.addRow(tr('采样率／声道'), specifications)
        self.loudness = QCheckBox(tr('响度统一'))
        processing_form.addRow(self.loudness)
        self.target = self._number(-70, -5, 1, " LUFS")
        self.tolerance = self._number(.01, 5, 2, " LU")
        self.peak = self._number(-9, 0, 1, " dBTP")
        levels = QWidget()
        levels_layout = QHBoxLayout(levels)
        levels_layout.setContentsMargins(0, 0, 0, 0)
        for text, widget in ((tr('目标'), self.target), (tr('容差'), self.tolerance), (tr('最大真峰值'), self.peak)):
            levels_layout.addWidget(QLabel(text))
            levels_layout.addWidget(widget)
        processing_form.addRow(tr('响度参数'), levels)
        # 常驻长说明收进 ⓘ（P2-3）：正文只留十个字的摘要，全文交给 HelpBadge 的 tooltip 和点击。
        # 仍是原来那一行、不新建容器：ⓘ 占标签槽、摘要占字段槽。反过来放会把整张表单的
        # 标签列撑到摘要那么宽，挤压上一行「响度参数」的三个数值框。
        self.processing_hint = QLabel("只用于之后生成的音轨")
        self.processing_hint.setWordWrap(True)
        theme.apply_style(self.processing_hint, "color:#8b827a;font-size:%dpx;" % theme.font_size("meta"))
        processing_form.addRow(HelpBadge("声音设置只应用于之后生成的音轨；已保存音轨保留确认时的声音。"),
                               self.processing_hint)
        self.root_label = WrappingPathLabel()
        self.root_label.setWordWrap(True)
        directory = QWidget()
        dl = QVBoxLayout(directory)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.addWidget(self.root_label)
        buttons = QHBoxLayout()
        self.open_button = QPushButton(tr('打开目录'))
        self.change_button = QPushButton(tr('更改'))
        buttons.addWidget(self.open_button)
        buttons.addWidget(self.change_button)
        buttons.addStretch()
        dl.addLayout(buttons)
        form.addRow(tr('导出根目录'), directory)
        self.status = QLabel()
        self.status.setWordWrap(True)
        form.addRow(self.status)
        self.details.hide()
        outer.addWidget(self.details)
        self.toggle.toggled.connect(self.details.setVisible)
        self.toggle.toggled.connect(self._summary)
        self.processing_toggle.toggled.connect(self.processing_details.setVisible)
        self.processing_toggle.toggled.connect(self._summary)
        self.encoding.currentIndexChanged.connect(self._changed)
        self.rate.currentIndexChanged.connect(self._changed)
        self.channels.currentIndexChanged.connect(self._changed)
        self.loudness.toggled.connect(self._changed)
        for spin in (self.target, self.tolerance, self.peak):
            spin.valueChanged.connect(self._changed)
        self.change_button.clicked.connect(self._change_root)
        self.open_button.clicked.connect(self._open_root)
        settings_bus().changed.connect(self._external_change)
        self._load_controls(export_defaults())

    @staticmethod
    def _number(minimum, maximum, decimals, suffix):
        control = ScrollSafeDoubleSpinBox()
        control.setRange(minimum, maximum)
        control.setDecimals(decimals)
        control.setSingleStep(.1 if decimals == 1 else .05)
        control.setSuffix(suffix)
        return control

    def set_scroll_area(self, area):
        for widget in (self.encoding, self.rate, self.channels, self.target, self.tolerance, self.peak):
            widget.wheel_scroll_area = area

    def _load_controls(self, settings):
        self._loading = True
        self._values = copy.deepcopy(settings)
        self.encoding.setCurrentIndex(self.encoding.findData(settings["encoding"]))
        self.rate.setCurrentIndex(self.rate.findData(settings["sample_rate"]))
        self.channels.setCurrentIndex(self.channels.findData(settings["channels"]))
        self.loudness.setChecked(settings["loudness_enabled"])
        self.target.setValue(settings["target_lufs"])
        self.tolerance.setValue(settings["tolerance_lu"])
        self.peak.setValue(settings["max_true_peak_dbtp"])
        self._loading = False
        self._summary()

    def values(self):
        return validate_export_settings({**self._values, "sample_rate": self.rate.currentData(),
            "encoding": self.encoding.currentData(),
            "channels": self.channels.currentData(), "loudness_enabled": self.loudness.isChecked(),
            "target_lufs": self.target.value(), "tolerance_lu": self.tolerance.value(),
            "max_true_peak_dbtp": self.peak.value()})

    def _summary(self, *_):
        values = self.values()
        rate = tr('源采样率') if values["sample_rate"] is None else f"{values['sample_rate']} Hz"
        channel = tr('单声道') if values["channels"] == 1 else tr('双声道')
        loudness = f"{values['target_lufs']:g} LUFS" if values["loudness_enabled"] else tr('响度统一关闭')
        self.toggle.setIcon(self._chevron_icon(self.toggle.isChecked()))
        self.toggle.setIconSize(QSize(12, 12))
        self.toggle.setText(tr('导出设置  WAV · {value_1} · {value_2}',
            value_1=f"{self.encoding.currentText()} · {rate}", value_2=channel))
        self.processing_toggle.setIcon(self._chevron_icon(self.processing_toggle.isChecked()))
        self.processing_toggle.setIconSize(QSize(12, 12))
        self.processing_toggle.setText(tr('生成后处理  {value_1} · 最大真峰值 {value_2:g} dBTP', value_1=loudness, value_2=values['max_true_peak_dbtp']))
        for widget in (self.target, self.tolerance, self.peak):
            widget.setEnabled(values["loudness_enabled"])
        if self.project:
            try:
                self.root_label.setText(str(resolve_export_root(self.project, values)))
            except ValueError as exc:
                self.root_label.setText(str(exc))

    def _chevron_icon(self, expanded):
        # Native style arrow icons can be colored navigation badges on Windows;
        # a small neutral vector keeps this disclosure control visually quiet.
        ratio = self.devicePixelRatioF()
        pixmap = QPixmap(round(12 * ratio), round(12 * ratio))
        pixmap.setDevicePixelRatio(ratio)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(theme.qcolor("#77716b"), 1.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        points = (QPointF(3, 4), QPointF(6, 7), QPointF(9, 4)) if expanded else (QPointF(4, 3), QPointF(7, 6), QPointF(4, 9))
        painter.drawLine(points[0], points[1])
        painter.drawLine(points[1], points[2])
        painter.end()
        return QIcon(pixmap)

    def _changed(self, *_):
        if self._closed or self._loading or self._context_loading:
            return
        self._dirty = True
        self._error = ""
        self._summary()
        self.settings_changed.emit(self.values())
        self.status.setText(tr('正在保存导出设置…'))
        self.timer.start()

    def set_context(self, project, config):
        self._closed = False
        self._closing = self._shutdown_prepared = False
        self._close_external_pending = False
        if not self._bus_connected:
            settings_bus().changed.connect(self._external_change)
            self._bus_connected = True
        if self.project == Path(project).resolve():
            self.config = config
            self._external_change(str(self.project))
            return
        if self.project and not self.flush():
            raise ValueError(tr('导出设置尚未保存，当前输入保留。'))
        self.project, self.config = Path(project).resolve(), config
        self.store = ExportSettingsStore(self.project)
        self._token += 1
        token, store = self._token, self.store
        config = copy.deepcopy(config)
        self._pending = True
        self._context_loading = True
        self.details.setEnabled(False)
        self.processing_details.setEnabled(False)
        self.status.setText(tr('正在读取项目导出设置…'))
        def initialize():
            # A readable preference file can remain editable even when its
            # external destination disappeared. Export is blocked, not closing.
            result = store.load()
            try:
                result = store.ensure()
                settings, revision = result
                category = config.get("category")
                if category not in ("air", "land"):
                    raise ValueError(tr('项目类别无效，未推测导出路由。'))
                from voicepack_backend.project_paths import compact_storage
                if compact_storage(store.project):
                    # ensure() owns compact all/crew/radio routing. Loading a
                    # panel must not manufacture legacy air/zh/free folders.
                    return result, "load"
                try:
                    language = export_language(config["language"])
                except ValueError:
                    return result, "load_custom_language"
                directory = resolve_export_root(store.project, settings) / category / language
                if category == "land":
                    directory /= "free"
                ensure_writable_directory(directory)
            except (OSError, ValueError) as exc:
                return result, "load_blocked:" + str(exc)
            return result, "load"
        self.pool.start(_Work(token, initialize, self.signals))

    def _save(self):
        if not self.store or self._pending or not self._dirty:
            return
        settings = self.values()
        revision, store = self.revision, self.store
        self._dirty = False
        self._pending = True
        self._token += 1
        token = self._token
        self.pool.start(_Work(token, lambda: ((settings, store.save(settings, revision)), "save"), self.signals))

    @Slot(int, object, str)
    def _done(self, token, result, error):
        if self._closed or token != self._token:
            return
        was_loading = self._context_loading
        previous_values = self._values
        # A malformed worker result must not leave the panel mid-operation:
        # a stuck _pending or an unarmed dirty write makes flush() (and
        # therefore prepare_shutdown()/close) fail forever.
        retry_dirty = True
        try:
            if error:
                self._error = error
                self._dirty = not was_loading or self._dirty
                self.status.setText(tr('{value_1}{value_2}', value_1=tr('设置未保存，当前输入保留：') if self._dirty else tr('导出配置暂不可用：'), value_2=localize_message(error)))
                self.details.show()
                self.toggle.setChecked(True)
                retry_dirty = False
                return
            (settings, revision), kind = result
            self.revision = revision
            if not self._dirty:
                self._load_controls(settings)
            self._error = kind.partition(":")[2] if kind.startswith("load_blocked:") else ""
            if self._error:
                self.status.setText(tr('导出目录暂不可用，可更改目录；原配置保留：{value_1}', value_1=self._error))
                self.toggle.setChecked(True)
            elif kind == "load_custom_language":
                self.status.setText(tr('项目使用自定义语种标签；导出语言目录按实际生成请求建立，不改写项目语种。'))
            else:
                self.status.setText(tr('设置已保存；声音设置应用于之后生成的音轨。') if kind == "save" else tr('导出仅转换采样率与声道；已保存音轨保留确认时的声音。'))
            if kind == "save":
                settings_bus().changed.emit(str(self.project))
            self.settings_changed.emit(self.values())
        except Exception:
            _LOGGER.exception("导出设置结果无效（token=%s）；保留当前输入。", token)
            self._values = previous_values
            self.status.setText(tr('导出设置结果无效，当前输入保留。'))
        finally:
            self._pending = False
            self._context_loading = False
            self._loading = False
            self.details.setEnabled(True)
            self.processing_details.setEnabled(True)
            if retry_dirty and self._dirty:
                self._save()

    @Slot(str)
    def _external_change(self, project):
        if self._closing:
            if self.project and project == str(self.project):
                self._close_external_pending = True
            return
        if self._closed or not self.project or project != str(self.project) or self._pending or self._dirty:
            return
        self._token += 1
        self._pending = True
        self._context_loading = True
        self.details.setEnabled(False)
        self.processing_details.setEnabled(False)
        store = self.store
        self.pool.start(_Work(self._token, lambda: (store.load(), "load"), self.signals))

    @property
    def dirty(self):
        return bool(self._dirty or self._pending or self.timer.isActive())

    def flush(self):
        self.timer.stop()
        if self._dirty and not self._error:
            self._save()
        deadline = time.monotonic() + 8
        while self._pending and time.monotonic() < deadline:
            loop = QEventLoop()
            QTimer.singleShot(20, loop.quit)
            loop.exec()
        return not self._pending and not self._dirty

    def snapshot(self):
        if self._closed:
            raise ValueError(tr('导出设置页面已关闭。'))
        if not self.flush() or self._error:
            raise ValueError(self._error or tr('导出设置仍在保存，请稍后重试。'))
        # Catch a second page's completed update before freezing a task.
        settings, revision = self.store.load()
        if revision != self.revision:
            self.revision = revision
            self._load_controls(settings)
        return copy.deepcopy(self.values())

    def prepare_shutdown(self, timeout=5):
        """Settle private work without disconnecting a still-usable panel."""
        if self._closed:
            return True
        if self._shutdown_prepared:
            return True
        self._closing = True
        if not self.flush():
            self.abort_shutdown()
            return False
        # A queued result can arrive just before run()/auto-delete has returned.
        # Keep the GUI responsive while the private pool leaves that boundary.
        deadline = time.monotonic() + timeout
        while self.pool.activeThreadCount() and time.monotonic() < deadline:
            loop = QEventLoop()
            QTimer.singleShot(20, loop.quit)
            loop.exec()
        if self.pool.activeThreadCount():
            self.status.setText(tr('正在结束设置文件操作，请稍后再关闭。'))
            self.abort_shutdown()
            return False
        self._shutdown_prepared = True
        return True

    def abort_shutdown(self):
        if self._closed:
            return
        self._closing = self._shutdown_prepared = False
        refresh, self._close_external_pending = self._close_external_pending, False
        if self._dirty and not self._pending and not self._error:
            self.timer.start()
        if refresh and self.project:
            self._external_change(str(self.project))

    def commit_shutdown(self):
        if self._closed:
            return
        if not self._shutdown_prepared:
            raise RuntimeError('Export settings close was not prepared')
        self.timer.stop()
        if self._bus_connected:
            settings_bus().changed.disconnect(self._external_change)
            self._bus_connected = False
        self._closed = True
        self._closing = False
        self._token += 1

    def shutdown(self):
        if not self.prepare_shutdown():
            return False
        self.commit_shutdown()
        return True

    def closeEvent(self, event):
        if not self.shutdown():
            event.ignore()
            return
        super().closeEvent(event)

    def directory(self, *, language, task_id=None, air=False):
        return export_directory(self.project, self.config, self.snapshot(), language=language, task_id=task_id, air=air)

    def _change_root(self):
        if not self.project:
            return
        try:
            initial = resolve_export_root(self.project, self.values())
        except ValueError:
            initial = self.project
        path = QFileDialog.getExistingDirectory(self, tr('更改导出根目录'), str(initial))
        if path:
            try:
                portable = Path(path).resolve().relative_to(self.project).as_posix()
            except ValueError:
                portable = str(Path(path).resolve())
            self._values["export_root"] = portable
            self._changed()

    def _open_root(self):
        if not self.project:
            return
        try:
            root = resolve_export_root(self.project, self.snapshot())
            root.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(root)))
        except (ValueError, OSError) as exc:
            self.status.setText(tr('目录无法打开：{value_1}', value_1=localize_message(str(exc))))


def confirm_export_targets(parent, destination, items):
    """Freeze existing target identities; one explicit, centralized replacement decision."""
    destination = Path(destination).resolve()
    # Hashing a 65-item pack must not run on the GUI thread. This uses the
    # existing thread pool; a nested event loop keeps cancellation/painting live.
    frozen_items = copy.deepcopy(items)
    def collect():
        targets, conflicts = {}, []
        for index, item in enumerate(frozen_items, 1):
            name = item.get("filename") or f"{index:04d}.wav"
            validate_filename(name)
            target = destination / name
            if target.exists():
                if not target.is_file():
                    raise ValueError(tr('导出目标不是普通文件：{value_1}', value_1=str(target)))
                targets[str(target)] = file_hash(target)
                conflicts.append(name)
            else:
                targets[str(target)] = None
        return targets, conflicts
    signals, loop, response = _Signals(), QEventLoop(), []
    def done(token, value, error):
        response.append((value, error))
        loop.quit()
    signals.done.connect(done)
    QThreadPool.globalInstance().start(_Work(0, collect, signals))
    timeout = QTimer()
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)
    timeout.start(30000)
    loop.exec()
    timeout.stop()
    if not response:
        raise ValueError("导出目标检查超时；请稍后重试，未发布任何文件。")
    result, error = response[0]
    if error:
        raise ValueError(error)
    targets, conflicts = result
    if not conflicts:
        return targets, False
    dialog = QMessageBox(parent)
    dialog.setWindowTitle(tr('导出文件已存在'))
    dialog.setText(tr('{value_1} 个同名文件已存在。确认后替换，并保留可恢复备份。', value_1=len(conflicts)))
    dialog.setDetailedText("\n".join(conflicts))
    replace = dialog.addButton(tr('替换并保留备份'), QMessageBox.ButtonRole.AcceptRole)
    dialog.addButton(tr('取消'), QMessageBox.ButtonRole.RejectRole)
    dialog.exec()
    return (targets, True) if dialog.clickedButton() is replace else (None, False)


def choose_track_peak_action(parent, failure):
    """Delivery acceptance never offers another pass of sound processing."""
    dialog = QMessageBox(parent)
    dialog.setWindowTitle(tr('导出规格需要调整'))
    dialog.setText(tr('当前音轨片段或规格转换结果的最终真峰值超过此音轨确认时的上限，文件未发布。'))
    specification = failure.get("native_specification") or {}
    rate, channels = specification.get("sample_rate"), specification.get("channels")
    actual, maximum = failure.get("actual_true_peak_dbtp"), failure.get("max_true_peak_dbtp")
    details = []
    if actual is not None and maximum is not None:
        details.append(tr('当前 {value_1:.2f} dBTP · 上限 {value_2:.2f} dBTP', value_1=actual, value_2=maximum))
    if rate and channels:
        details.append(tr('音轨原规格：{value_1} Hz · {value_2} 声道', value_1=rate, value_2=channels))
    dialog.setInformativeText("\n".join(details))
    native = dialog.addButton(tr('使用音轨原规格'), QMessageBox.ButtonRole.AcceptRole)
    adjust = dialog.addButton(tr('调整导出规格'), QMessageBox.ButtonRole.ActionRole)
    dialog.addButton(tr('取消'), QMessageBox.ButtonRole.RejectRole)
    dialog.exec()
    return "native" if dialog.clickedButton() is native else "adjust" if dialog.clickedButton() is adjust else "cancel"


class ExportPlaybackControls(QWidget):
    source_changed = Signal(str)
    retry_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.retry_button = QPushButton(tr('重试处理'))
        self.retry_button.hide()
        self.heading = QLabel(tr('当前音轨'))
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.retry_button)
        layout.addWidget(self.heading)
        layout.addWidget(self.status, 1)
        self.retry_button.clicked.connect(self.retry_requested)

    @Slot(int)
    def _source_changed(self, _):
        self.source_changed.emit('prepared')

    def set_source(self, source):
        # Historical callers may restore a mode. There is now only one visible
        # editing object; restoring a name never selects a different sound.
        return 'prepared'

    def set_retry_state(self, record, *, enabled=True):
        # An ordinary repaint never restarts a failure or a cancelled request.
        self.retry_button.setVisible(bool(record and not (record.get("track_id") or record.get("base_id") or record.get("locked_track"))
            and record.get("state") in ("error", "pending")))
        self.retry_button.setEnabled(bool(enabled))

    def message(self, message):
        self.status.setText(localize_message(message))


def preparation_message(record):
    """A pending/failed prepared track must never masquerade as its raw input."""
    state = (record or {}).get("state")
    if state == 'error' and record.get('locked_track'):
        return tr('音轨文件核验失败 · 请检查文件或重新生成{value_1}', value_1=' · ' + str(record['error']) if record.get('error') else '')
    messages = {"ready": tr('当前音轨 · 尚未导出'), "preparing": tr('正在处理音轨…'),
        "needs_manual": tr('音轨响度需手动确认 · 生成音频已保留'), "error": tr('音轨处理失败 · 原音频保留'),
        "outdated": tr('音轨与当前生成结果不匹配 · 请检查或重新生成'),
        "pending": tr('音轨尚未就绪 · 请检查生成任务或手动确认')}
    return tr('{value_1}{value_2}', value_1=messages.get(state, tr('尚无当前音轨，正在检查处理状态…')), value_2=' · ' + str(record.get('error', '')) if record and record.get('error') else '')


def blocked_track_summary(records):
    counts = {}
    labels = {'checking': tr('核对中'), 'preparing': tr('处理中'), 'pending': tr('待进入'),
        'needs_manual': tr('待手动确认'), 'confirmation_required': tr('待手动确认'),
        'error': tr('错误'), 'missing': tr('文件缺失'), 'outdated': tr('来源已变化')}
    for record in records:
        state = (record or {}).get('state') or (record or {}).get('ready_status') or 'pending'
        label = labels.get(state, tr('待进入'))
        counts[label] = counts.get(label, 0) + 1
    return ' · '.join(f'{label} {count}' for label, count in counts.items())


def reference_protected_paths(request=None, current=None):
    """Include external originals, task copies and auxiliary references."""
    values = []
    current = current or {}
    values.append(current.get("ref_audio_path", ""))
    values.extend(current.get("aux_ref_audio_paths", []))
    if request is not None:
        inputs, parameters = request.inputs, request.parameters
        values.extend(inputs.get(key, "") for key in ("ref_audio_path", "source_ref_audio_path"))
        values.extend(inputs.get("source_aux_ref_audio_paths", []))
        values.extend(parameters.get("aux_ref_audio_paths", []))
        values.extend(entry.get("path", "") for entry in inputs.get("aux_ref_audio_hashes", []) if isinstance(entry, dict))
    return list(dict.fromkeys(str(Path(value).resolve()) for value in values if isinstance(value, (str, Path)) and value))
