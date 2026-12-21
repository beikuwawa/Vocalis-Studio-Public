"""Local personal profile editor. No project, account or model dependencies."""
from __future__ import annotations

import copy
import threading
import uuid
from pathlib import Path

from PySide6.QtCore import (QBuffer, QByteArray, QEasingCurve, QIODevice, QObject,
    QPropertyAnimation, QRunnable, QSize, QStandardPaths, QThreadPool, Qt, Signal)
from PySide6.QtGui import QImage, QImageReader
from PySide6.QtWidgets import (QDialog, QFileDialog, QFrame, QGraphicsOpacityEffect, QGridLayout, QHBoxLayout,
    QLabel, QLineEdit, QMainWindow, QMenu, QMessageBox, QPushButton, QScrollArea,
    QSizePolicy, QStackedWidget, QToolButton, QVBoxLayout, QWidget)
from shiboken6 import isValid

from voicepack_backend.app_settings import AppSettingsStore, normalize_general, validate_profile
from .profile_avatar import AvatarWidget, SquareCropDialog
from .motion import animations_enabled
from .controls import ScrollSafeComboBox
from voicepack_backend.ui_i18n import tr, localize_message, UI_LANGUAGE_NAMES


LINK_LABELS = (('bilibili', 'B站'), ('wtlive', 'WT Live'), ('wtliker', 'WT Liker'),
               ('fans', '粉丝群'), ('contact', '联系方式'))

# Semantic page rules over ui_theme's palette and shared buttons/menu states.
# No application-wide widget selectors or alternative control theme.
PAGE_STYLE = """
QWidget#profileRoot {background:palette(window);}
QFrame#settingsSidebar {background:palette(base);border:0;border-right:1px solid #EBE5DE;}
QPushButton#profileNavigation {text-align:center;padding:9px 12px;}
QPushButton#profileNavigation:checked {background:#FFF0E2;color:#A65B25;border-color:#EFD6C2;}
QLabel#settingsHeading {font-size:23px;font-weight:600;}
QLabel#profilePageTitle, QLabel#generalPageTitle {font-size:24px;font-weight:600;}
QLabel#profileSubtitle, QLabel#generalSubtitle {color:#8C8073;font-size:12px;}
QFrame#profileCard {background:palette(base);border:1px solid #E8E2DA;border-radius:14px;}
QLabel#profilePreviewName {font-size:24px;font-weight:600;color:#393029;}
QLabel#profilePreviewBio {color:#8B7D70;font-size:12px;}
QLabel#profileFieldTitle {font-weight:600;color:#65564A;}
QLabel#profileSectionTitle {font-size:16px;font-weight:600;margin-top:8px;}
QLineEdit#profileInput {background:palette(base);color:palette(text);border:1px solid #DED8D1;
    border-radius:8px;padding:8px 10px;min-height:20px;}
QLineEdit#profileInput:hover {border-color:#C7B8AA;}
QLineEdit#profileInput:focus {border-color:#E77926;}
QLineEdit#profileInput[validationError="true"] {border-color:#C97852;}
QLabel#profileFieldError {color:#AC5835;font-size:11px;}
QLabel#profileStatus {color:#8A7C70;font-size:12px;}
QLabel#profileStatus[error="true"] {color:#AC5835;}
QToolButton#avatarMenu {padding:0;min-height:0;border:1px solid #DED8D1;
    border-radius:14px;background:palette(base);}
"""


def default_settings_directory():
    from voicepack_backend.application_paths import get_app_paths
    return get_app_paths().data_dir


def legacy_settings_directory():
    return Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation))


def default_profile_store():
    return AppSettingsStore(default_settings_directory(), legacy_directory=legacy_settings_directory())


def read_saved_profile(store):
    document, avatar_bytes, warning = store.load_profile_snapshot()
    image = None
    if avatar_bytes is not None:
        try:
            image = QImage.fromData(avatar_bytes, 'PNG')
            if image.isNull():
                raise ValueError(tr('处理后的头像不是有效的小型 PNG 图片。'))
        except Exception as exc:
            warning = tr('{error} 请更换头像或恢复默认。', error=localize_message(str(exc)))
    if warning:
        warning = localize_message(warning)
    return document, image, warning


def _read_image(path):
    """Decode outside the GUI, respecting orientation and bounding memory."""
    path = Path(path)
    if not path.is_file():
        raise ValueError(tr('图片文件不存在或不可读取。'))
    if path.stat().st_size > 50 * 1024 * 1024:
        raise ValueError(tr('图片超过50MB，请选择较小的图片。'))
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    size = reader.size()
    if size.isValid() and size.width() * size.height() > 80_000_000:
        raise ValueError(tr('图片像素过大，请选择不超过8000万像素的图片。'))
    if size.isValid() and max(size.width(), size.height()) > 1600:
        reader.setScaledSize(size.scaled(QSize(1600, 1600), Qt.AspectRatioMode.KeepAspectRatio))
    image = reader.read()
    if image.isNull():
        raise ValueError(tr('无法读取图片：{error}', error=reader.errorString()))
    if max(image.width(), image.height()) > 1600:
        image = image.scaled(1600, 1600, Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
    return image


def _png_bytes(image):
    data = QByteArray()
    buffer = QBuffer(data)
    if not buffer.open(QIODevice.OpenModeFlag.WriteOnly) or not image.save(buffer, 'PNG'):
        raise ValueError(tr('头像转换失败，请重新选择图片。'))
    return bytes(data)


class _Signals(QObject):
    finished = Signal(str, str, object, str)


class _Job(QRunnable):
    def __init__(self, kind, function):
        super().__init__()
        self.kind, self.function = kind, function
        self.token = uuid.uuid4().hex
        self.cancelled = threading.Event()
        self.signals = _Signals()

    def run(self):
        result, error = None, ''
        try:
            if not self.cancelled.is_set():
                result = self.function()
        except Exception as exc:
            error = str(exc)
        if self.cancelled.is_set() or not isValid(self.signals):
            return
        try:
            self.signals.finished.emit(self.token, self.kind, result, error)
        except RuntimeError:
            if isValid(self.signals):
                raise


class SettingsWindow(QMainWindow):
    closed = Signal()
    profile_saved = Signal(object, object)

    def __init__(self, parent=None, *, store=None, project_store=None,
                 project_context=None, manager=None, paths=None, components_options=None):
        super().__init__(parent)
        self.store = store if store is not None else default_profile_store()
        self._components_options = dict(components_options or {})
        self._components_options.update(project_store=project_store,
            project_context=project_context, manager=manager, paths=paths)
        self._document = None
        self._baseline = {}
        self._general_baseline_path = ''
        self._general_baseline_fmod = ''
        self._general_baseline_fmod_project = ''
        self._general_baseline_language = 'zh_CN'
        self._avatar_image = self._crop_source = None
        self._avatar_change = None
        self._loading, self._busy, self._closed, self._close_after_save = True, '', False, False
        self._jobs = {}
        self._filling = False
        self.setObjectName('settingsWindow')
        self.setWindowTitle(tr('设置 · Vocalis Studio'))
        self.setMinimumSize(600, 520)
        self.resize(1080, 820)
        self.setStyleSheet(PAGE_STYLE)
        self._build()
        self.reload()

    def _build(self):
        root = QWidget()
        root.setObjectName('profileRoot')
        self.setCentralWidget(root)
        outer = QHBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.sidebar = QFrame()
        self.sidebar.setObjectName('settingsSidebar')
        side = QVBoxLayout(self.sidebar)
        # Keep the category on the sidebar's left inset; its text stays centered.
        side.setContentsMargins(16, 22, 12, 20)
        side.setSpacing(22)
        self.back_button = QPushButton(tr('← 首页'))
        self.back_button.clicked.connect(self.close)
        side.addWidget(self.back_button, 0, Qt.AlignmentFlag.AlignLeft)
        heading = QLabel(tr('设置'))
        heading.setObjectName('settingsHeading')
        side.addWidget(heading)
        categories = QVBoxLayout()
        categories.setContentsMargins(0, 0, 0, 0)
        categories.setSpacing(8)
        self.general_navigation = QPushButton(tr('常规'))
        self.general_navigation.setObjectName('profileNavigation')
        self.general_navigation.setCheckable(True)
        self.general_navigation.setAutoExclusive(True)
        self.general_navigation.clicked.connect(lambda: self.pages.setCurrentWidget(self.general_page))
        categories.addWidget(self.general_navigation, 0, Qt.AlignmentFlag.AlignLeft)
        self.navigation = QPushButton(tr('个人主页'))
        self.navigation.setObjectName('profileNavigation')
        self.navigation.setCheckable(True)
        self.navigation.setAutoExclusive(True)
        self.navigation.setChecked(True)
        self.navigation.clicked.connect(lambda: self.pages.setCurrentWidget(self.right_area))
        categories.addWidget(self.navigation, 0, Qt.AlignmentFlag.AlignLeft)
        self.tools_navigation = QPushButton(tr('工具与组件').replace('&', '&&'))
        self.tools_navigation.setObjectName('profileNavigation')
        self.tools_navigation.setCheckable(True)
        self.tools_navigation.setAutoExclusive(True)
        self.tools_navigation.setStyleSheet('padding:9px 6px;')
        self.tools_navigation.setToolTip(tr('工具与组件'))
        self.tools_navigation.clicked.connect(self._show_tools)
        categories.addWidget(self.tools_navigation, 0, Qt.AlignmentFlag.AlignLeft)
        side.addLayout(categories)
        side.addStretch()
        outer.addWidget(self.sidebar)
        self.sidebar.setFixedWidth(176)
        self.navigation.setFixedWidth(self.sidebar.width() - 32)
        self.general_navigation.setFixedWidth(self.sidebar.width() - 32)
        self.tools_navigation.setFixedWidth(self.sidebar.width() - 32)

        self.pages = QStackedWidget()
        outer.addWidget(self.pages, 1)

        right = QWidget()
        self.right_area = right
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(15)
        self.scroll = self._page_scroll()
        holder = QWidget()
        centered = QHBoxLayout(holder)
        centered.setContentsMargins(24, 24, 24, 0)
        centered.setSpacing(0)
        self.content_container = QWidget()
        self.content_container.setMaximumWidth(680)
        self.content_container.setMinimumWidth(0)
        self.content_container.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        centered.addWidget(self.content_container, 1)
        layout = QVBoxLayout(self.content_container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(15)
        title = QLabel(tr('个人主页'))
        title.setObjectName('profilePageTitle')
        layout.addWidget(title)
        caption = QLabel(tr('个人资料仅保存在这台电脑，不需要登录。'))
        caption.setObjectName('profileSubtitle')
        caption.setWordWrap(True)
        layout.addWidget(caption)
        self.form = QWidget()
        self.form.setMaximumWidth(680)
        self.form.setMinimumWidth(0)
        form = QVBoxLayout(self.form)
        # The page scrolls at the right edge; keep the form's breathing room.
        form.setContentsMargins(0, 0, 12, 8)
        form.setSpacing(10)
        layout.addWidget(self.form)
        layout.addStretch()
        self.scroll.setWidget(holder)
        right_layout.addWidget(self.scroll, 1)

        card = QFrame()
        card.setObjectName('profileCard')
        self.profile_card = card
        self._card_effect = QGraphicsOpacityEffect(card)
        card.setGraphicsEffect(self._card_effect)
        self._card_effect.setOpacity(1.0)
        self._card_animation = QPropertyAnimation(self._card_effect, b'opacity', self)
        self._card_animation.setDuration(160)
        self._card_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._card_animated = False
        preview = QHBoxLayout(card)
        preview.setContentsMargins(22, 22, 22, 22)
        preview.setSpacing(18)
        avatar_host = QWidget()
        grid = QGridLayout(avatar_host)
        grid.setContentsMargins(0, 0, 0, 0)
        self.avatar = AvatarWidget(diameter=88)
        grid.addWidget(self.avatar, 0, 0)
        self.avatar_button = QToolButton()
        self.avatar_button.setObjectName('avatarMenu')
        self.avatar_button.setText('···')
        self.avatar_button.setFixedSize(28, 28)
        self.avatar_button.setAccessibleName(tr('编辑头像'))
        self.avatar_button.setToolTip(tr('更换、裁剪或恢复默认头像'))
        self.avatar_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.avatar_button)
        self.change_avatar_action = menu.addAction(tr('更换头像…'), self.choose_avatar)
        self.crop_avatar_action = menu.addAction(tr('裁剪头像…'), self.crop_avatar)
        menu.addSeparator()
        self.default_avatar_action = menu.addAction(tr('恢复默认'), self.restore_avatar)
        self.avatar_button.setMenu(menu)
        grid.addWidget(self.avatar_button, 0, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom)
        preview.addWidget(avatar_host, 0)
        text = QVBoxLayout()
        self.preview_name = QLabel(tr('创作者'))
        self.preview_name.setObjectName('profilePreviewName')
        self.preview_name.setTextFormat(Qt.TextFormat.PlainText)
        self.preview_name.setWordWrap(True)
        self.preview_name.setMinimumWidth(0)
        self.preview_name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.preview_bio = QLabel(tr('在这里整理你的个人主页。'))
        self.preview_bio.setObjectName('profilePreviewBio')
        self.preview_bio.setTextFormat(Qt.TextFormat.PlainText)
        self.preview_bio.setWordWrap(True)
        self.preview_bio.setMinimumWidth(0)
        text.addWidget(self.preview_name)
        text.addWidget(self.preview_bio)
        preview.addLayout(text, 1)
        form.addWidget(card)
        self.avatar_error = self._error_label()
        form.addWidget(self.avatar_error)
        self.name_edit = self._input(tr('昵称（选填）'), tr('创作者'), form, limit=80)
        self.name_error = self._error_label()
        form.addWidget(self.name_error)
        self.bio_edit = self._input(tr('简介（选填）'), tr('一句简短的自我介绍'), form, limit=240)
        self.bio_error = self._error_label()
        form.addWidget(self.bio_error)
        section = QLabel(tr('主页与联系方式'))
        section.setObjectName('profileSectionTitle')
        form.addWidget(section)
        self.link_edits, self.link_errors = {}, {}
        for key, label in LINK_LABELS:
            placeholder = (tr('群号或邀请地址') if key == 'fans' else
                           tr('联系方式或账号') if key == 'contact' else tr('主页地址或账号'))
            self.link_edits[key] = self._input(label, placeholder, form, limit=2048)
            self.link_errors[key] = self._error_label()
            form.addWidget(self.link_errors[key])
        self.footer = QWidget()
        self.footer.setMaximumWidth(680)
        footer = QHBoxLayout(self.footer)
        footer.setContentsMargins(0, 0, 0, 0)
        self.status = QLabel('')
        self.status.setObjectName('profileStatus')
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.setMinimumWidth(0)
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        footer.addWidget(self.status, 1)
        self.retry_button = QPushButton(tr('重试读取'))
        self.retry_button.clicked.connect(self.reload)
        self.retry_button.hide()
        footer.addWidget(self.retry_button)
        self.save_button = QPushButton(tr('保存'))
        self.save_button.setProperty('uiRole', 'primary')
        self.save_button.setMinimumWidth(92)
        self.save_button.clicked.connect(self.save)
        footer.addWidget(self.save_button)
        right_layout.addWidget(self._page_footer(self.scroll, self.footer))
        self.pages.addWidget(right)
        self.general_page = self._build_general_page()
        self.pages.addWidget(self.general_page)
        from .components_settings import ToolsComponentsPage
        self.tools_page = ToolsComponentsPage(store=self.store, job_factory=_Job,
            **self._components_options)
        self.tools_page.saved.connect(self._presets_saved)
        self.tools_page.save_failed.connect(self._presets_failed)
        self.tools_page.saving_changed.connect(self._presets_saving)
        self.pages.addWidget(self.tools_page)
        self.pages.setCurrentWidget(right)
        self._refresh()

    def _show_tools(self):
        self.pages.setCurrentWidget(self.tools_page)
        self.tools_page.activate()

    def _presets_saving(self, saving):
        self._busy = 'save_presets' if saving else ''
        self._refresh()

    def _presets_saved(self, document):
        # Share the latest revision, without committing/resetting other pages' drafts.
        self._document = copy.deepcopy(document)
        if self._close_after_save:
            self._close_after_save = False
            self._save_before_close()

    def _presets_failed(self):
        self._close_after_save = False

    @staticmethod
    def _page_scroll():
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        return scroll

    @staticmethod
    def _page_footer(scroll, footer):
        """Keep Save visible while the page scrollbar uses the full right edge."""
        host = QWidget()
        centered = QHBoxLayout(host)
        centered.setSpacing(0)
        footer.setMaximumWidth(680)
        footer.setMinimumWidth(0)
        footer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        centered.addWidget(footer, 1)

        def align(*_args):
            bar = scroll.verticalScrollBar()
            reserved = bar.sizeHint().width() if bar.maximum() > 0 else 0
            centered.setContentsMargins(24, 0, 24 + reserved, 20)

        scroll.verticalScrollBar().rangeChanged.connect(align)
        align()
        return host

    def _build_general_page(self):
        page = QWidget()
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(15)
        self.general_scroll = self._page_scroll()
        holder = QWidget()
        centered = QHBoxLayout(holder)
        centered.setContentsMargins(24, 24, 24, 0)
        content = QWidget()
        content.setMaximumWidth(680)
        content.setMinimumWidth(0)
        content.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        centered.addWidget(content, 1)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(15)
        title = QLabel(tr('常规'))
        title.setObjectName('generalPageTitle')
        layout.addWidget(title)
        caption = QLabel(tr('程序全局设置。FMOD 路径供所有项目使用；默认保存位置只影响新项目；界面语言在下次启动时生效。'))
        caption.setObjectName('generalSubtitle')
        caption.setWordWrap(True)
        layout.addWidget(caption)
        self.general_form = QWidget()
        fields = QVBoxLayout(self.general_form)
        fields.setContentsMargins(0, 10, 0, 0)
        fields.setSpacing(8)
        label = QLabel(tr('默认新建项目保存位置'))
        label.setObjectName('profileFieldTitle')
        fields.addWidget(label)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.project_parent_edit = QLineEdit()
        self.project_parent_edit.setObjectName('profileInput')
        self.project_parent_edit.setAccessibleName(tr('默认新建项目保存位置'))
        self.project_parent_edit.setMinimumWidth(0)
        self.project_parent_edit.textChanged.connect(self._general_changed)
        label.setBuddy(self.project_parent_edit)
        row.addWidget(self.project_parent_edit, 1)
        self.choose_project_parent_button = QPushButton(tr('选择目录'))
        self.choose_project_parent_button.clicked.connect(self.choose_project_parent)
        row.addWidget(self.choose_project_parent_button)
        fields.addLayout(row)
        self.project_parent_error = self._error_label()
        fields.addWidget(self.project_parent_error)
        hint = QLabel(tr('这里选择父目录，每个新项目仍会建立独立文件夹。向导中另选位置只用于当次新建。'))
        hint.setObjectName('generalSubtitle')
        hint.setWordWrap(True)
        fields.addWidget(hint)
        fields.addSpacing(15)
        fmod_label = QLabel(tr('本机 FMOD 程序路径'))
        fmod_label.setObjectName('profileFieldTitle')
        fields.addWidget(fmod_label)
        fmod_row = QHBoxLayout()
        self.fmod_executable_edit = QLineEdit()
        self.fmod_executable_edit.setObjectName('profileInput')
        self.fmod_executable_edit.setMinimumWidth(0)
        self.fmod_executable_edit.setAccessibleName(tr('本机 FMOD 程序路径'))
        self.fmod_executable_edit.textChanged.connect(self._general_changed)
        fmod_label.setBuddy(self.fmod_executable_edit)
        fmod_row.addWidget(self.fmod_executable_edit, 1)
        self.choose_fmod_button = QPushButton(tr('选择程序'))
        self.choose_fmod_button.clicked.connect(self.choose_fmod_executable)
        fmod_row.addWidget(self.choose_fmod_button)
        fields.addLayout(fmod_row)
        self.fmod_executable_error = self._error_label()
        fields.addWidget(self.fmod_executable_error)
        fmod_hint = QLabel(tr('选择本机 FMOD Studio 可执行程序；保存不会启动程序或构建。'))
        fmod_hint.setObjectName('generalSubtitle')
        fmod_hint.setWordWrap(True)
        fields.addWidget(fmod_hint)
        fields.addSpacing(15)
        project_label = QLabel(tr('默认 FMOD 工程（.fspro）'))
        project_label.setObjectName('profileFieldTitle')
        fields.addWidget(project_label)
        project_row = QHBoxLayout()
        self.fmod_project_edit = QLineEdit()
        self.fmod_project_edit.setObjectName('profileInput')
        self.fmod_project_edit.setMinimumWidth(0)
        self.fmod_project_edit.setAccessibleName(tr('默认 FMOD 工程（.fspro）'))
        self.fmod_project_edit.textChanged.connect(self._general_changed)
        project_label.setBuddy(self.fmod_project_edit)
        project_row.addWidget(self.fmod_project_edit, 1)
        self.choose_fmod_project_button = QPushButton(tr('选择工程'))
        self.choose_fmod_project_button.clicked.connect(self.choose_fmod_project)
        project_row.addWidget(self.choose_fmod_project_button)
        fields.addLayout(project_row)
        self.fmod_project_error = self._error_label()
        fields.addWidget(self.fmod_project_error)
        project_hint = QLabel(tr('项目已关联的 FMOD 工程优先；未关联时使用此默认工程。保存不会打开或构建工程。'))
        project_hint.setObjectName('generalSubtitle')
        project_hint.setWordWrap(True)
        fields.addWidget(project_hint)
        fields.addSpacing(15)
        language_label = QLabel(tr('界面语言'))
        language_label.setObjectName('profileFieldTitle')
        fields.addWidget(language_label)
        self.ui_language_combo = ScrollSafeComboBox()
        self.ui_language_combo.setAccessibleName(tr('界面语言'))
        for code, native_name in UI_LANGUAGE_NAMES:
            self.ui_language_combo.addItem(native_name, code)
        self.ui_language_combo.currentIndexChanged.connect(self._general_changed)
        language_label.setBuddy(self.ui_language_combo)
        fields.addWidget(self.ui_language_combo)
        language_hint = QLabel(tr('保存后，下次启动程序时生效。界面语言不会改变项目或台词语种。'))
        language_hint.setObjectName('generalSubtitle')
        language_hint.setWordWrap(True)
        fields.addWidget(language_hint)
        layout.addWidget(self.general_form)
        layout.addStretch(1)
        self.general_scroll.setWidget(holder)
        page_layout.addWidget(self.general_scroll, 1)
        self.general_footer = QWidget()
        footer = QHBoxLayout(self.general_footer)
        footer.setContentsMargins(0, 0, 0, 0)
        self.general_status = QLabel('')
        self.general_status.setObjectName('profileStatus')
        self.general_status.setTextFormat(Qt.TextFormat.PlainText)
        self.general_status.setWordWrap(True)
        self.general_status.setMinimumWidth(0)
        self.general_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        footer.addWidget(self.general_status, 1)
        self.general_retry_button = QPushButton(tr('重试读取'))
        self.general_retry_button.clicked.connect(self.reload)
        self.general_retry_button.hide()
        footer.addWidget(self.general_retry_button)
        self.general_save_button = QPushButton(tr('保存'))
        self.general_save_button.setProperty('uiRole', 'primary')
        self.general_save_button.setMinimumWidth(92)
        self.general_save_button.clicked.connect(self.save_general)
        footer.addWidget(self.general_save_button)
        page_layout.addWidget(self._page_footer(self.general_scroll, self.general_footer))
        return page

    def _input(self, title, placeholder, layout, *, limit):
        block = QWidget()
        field = QVBoxLayout(block)
        field.setContentsMargins(0, 0, 0, 0)
        field.setSpacing(5)
        label = QLabel(tr(title))
        label.setObjectName('profileFieldTitle')
        edit = QLineEdit()
        edit.setObjectName('profileInput')
        edit.setAccessibleName(title)
        edit.setPlaceholderText(placeholder)
        edit.setMaxLength(limit)
        label.setBuddy(edit)
        edit.textChanged.connect(self._changed)
        field.addWidget(label)
        field.addWidget(edit)
        layout.addWidget(block)
        return edit

    @staticmethod
    def _error_label():
        label = QLabel(' ')
        label.setObjectName('profileFieldError')
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        label.setMinimumHeight(16)
        label.hide()
        return label

    def profile(self):
        return {'name': self.name_edit.text(), 'bio': self.bio_edit.text(),
                'avatar_file': self._baseline.get('avatar_file', ''),
                'links': {key: edit.text() for key, edit in self.link_edits.items()}}

    def is_dirty(self):
        return self._document is not None and (self.profile() != self._baseline or self._avatar_change is not None)

    def general(self):
        result = copy.deepcopy(self._document.get('general', {'project_parent': ''})) if self._document else {'project_parent': ''}
        if self.project_parent_edit.text() != self._general_baseline_path:
            result['project_parent'] = self.project_parent_edit.text()
        if self.fmod_executable_edit.text() != self._general_baseline_fmod:
            result['fmod_executable'] = self.fmod_executable_edit.text()
        if self.fmod_project_edit.text() != self._general_baseline_fmod_project:
            result['fmod_project'] = self.fmod_project_edit.text()
        return result

    def general_is_dirty(self):
        return self._document is not None and (
            self.project_parent_edit.text() != self._general_baseline_path or
            self.fmod_executable_edit.text() != self._general_baseline_fmod or
            self.fmod_project_edit.text() != self._general_baseline_fmod_project or
            self.ui_language_combo.currentData() != self._general_baseline_language)

    def _general_message(self, text, *, error=False):
        self.general_status.setText(localize_message(text))
        self.general_status.setProperty('error', bool(error))
        self.general_status.style().unpolish(self.general_status)
        self.general_status.style().polish(self.general_status)

    def _general_changed(self, *_args):
        if not self._filling:
            self._general_message(tr('有未保存的修改') if self.general_is_dirty() else '')
            self._refresh()

    def choose_project_parent(self):
        if self._busy or self._loading or self._document is None:
            return
        path = QFileDialog.getExistingDirectory(self, tr('选择新项目保存父目录'), self.project_parent_edit.text())
        if path:
            self.project_parent_edit.setText(path)

    def choose_fmod_executable(self):
        path, _ = QFileDialog.getOpenFileName(self, tr('选择本机 FMOD Studio 程序'),
            self.fmod_executable_edit.text(), 'Windows executable (*.exe)')
        if path:
            self.fmod_executable_edit.setText(path)

    def _fmod_path_error(self):
        value = self.fmod_executable_edit.text().strip()
        if not value:
            return ''
        try:
            normalize_general({'fmod_executable': value})
            path = Path(value)
            if path.suffix.lower() != '.exe' or not path.is_file():
                return tr('FMOD 程序路径无效：请选择存在的 .exe 文件。')
        except (OSError, ValueError) as exc:
            return localize_message(str(exc))
        return ''

    def choose_fmod_project(self):
        if self._busy or self._loading or self._document is None:
            return
        path, _ = QFileDialog.getOpenFileName(self, tr('选择默认 FMOD Studio 工程'),
            self.fmod_project_edit.text(), 'FMOD Studio (*.fspro)')
        if path:
            self.fmod_project_edit.setText(path)

    def _fmod_project_path_error(self):
        value = self.fmod_project_edit.text().strip()
        if not value:
            return ''
        try:
            normalize_general({'fmod_project': value})
            path = Path(value)
            if path.suffix.lower() != '.fspro' or not path.is_file():
                return tr('默认 FMOD 工程路径无效：请选择存在的 .fspro 文件。')
        except (OSError, ValueError) as exc:
            return localize_message(str(exc))
        return ''

    def _message(self, text, *, error=False):
        self.status.setText(localize_message(text))
        self.status.setProperty('error', bool(error))
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)

    def _refresh(self):
        if not hasattr(self, 'link_edits'):
            return
        profile = self.profile()
        errors = validate_profile(profile)
        self.preview_name.setText(profile['name'] if profile['name'].strip() else tr('创作者'))
        self.preview_bio.setText(profile['bio'] if profile['bio'].strip() else tr('在这里整理你的个人主页。'))
        for key, edit, label in [('name', self.name_edit, self.name_error),
                                 ('bio', self.bio_edit, self.bio_error),
                                 *[(f'links.{key}', self.link_edits[key], self.link_errors[key]) for key, _ in LINK_LABELS]]:
            error = localize_message(errors.get(key, ''))
            label.setText(error or ' ')
            label.setVisible(bool(error))
            if edit.property('validationError') != bool(error):
                edit.setProperty('validationError', bool(error))
                edit.style().unpolish(edit)
                edit.style().polish(edit)
        enabled = not self._busy and not self._loading and self._document is not None
        self.form.setEnabled(enabled)
        self.save_button.setEnabled(enabled and self.is_dirty() and not errors)
        if hasattr(self, 'general_form'):
            self.general_form.setEnabled(enabled)
            general_error = ''
            try:
                normalize_general({'project_parent': self.general().get('project_parent', '')})
            except ValueError as exc:
                general_error = str(exc)
            self.project_parent_error.setText(general_error or ' ')
            self.project_parent_error.setVisible(bool(general_error))
            self.project_parent_edit.setToolTip(self.project_parent_edit.text())
            fmod_error = self._fmod_path_error()
            self.fmod_executable_error.setText(fmod_error or ' ')
            self.fmod_executable_error.setVisible(bool(fmod_error))
            self.fmod_executable_edit.setToolTip(self.fmod_executable_edit.text())
            fmod_project_error = self._fmod_project_path_error()
            self.fmod_project_error.setText(fmod_project_error or ' ')
            self.fmod_project_error.setVisible(bool(fmod_project_error))
            self.fmod_project_edit.setToolTip(self.fmod_project_edit.text())
            # An obsolete saved FMOD path is shown without blocking unrelated
            # language/project-parent changes; a newly entered invalid path is
            # never persisted by this form.
            changed_fmod = self.fmod_executable_edit.text() != self._general_baseline_fmod
            changed_project = self.fmod_project_edit.text() != self._general_baseline_fmod_project
            self.general_save_button.setEnabled(enabled and self.general_is_dirty() and not general_error
                                               and not (changed_fmod and fmod_error)
                                               and not (changed_project and fmod_project_error))
        self.crop_avatar_action.setEnabled(enabled and self._crop_source is not None)
        self.default_avatar_action.setEnabled(enabled and (self._avatar_image is not None or bool(profile['avatar_file'])))
        self.change_avatar_action.setEnabled(enabled)
        self.avatar_error.setVisible(bool(self.avatar_error.text().strip()))
        if hasattr(self, 'tools_page'):
            if enabled:
                self.tools_page._refresh_save()
            elif not self.tools_page.saving:
                self.tools_page.preset_form.setEnabled(False)
                self.tools_page.save_button.setEnabled(False)

    def _changed(self):
        if not self._filling:
            self._message(tr('有未保存的修改') if self.is_dirty() else '')
            self._refresh()

    def _run(self, kind, function):
        self._busy = kind
        self._refresh()
        job = _Job(kind, function)
        job.signals.finished.connect(self._finished, Qt.ConnectionType.QueuedConnection)
        self._jobs[job.token] = job
        QThreadPool.globalInstance().start(job)

    def reload(self):
        if self._busy or self._closed:
            return
        self._loading = True
        self.retry_button.hide()
        self.general_retry_button.hide()
        self._message(tr('正在读取个人资料…'))
        self._general_message(tr('正在读取设置…'))
        self._run('load', lambda: read_saved_profile(self.store))

    def _set_document(self, document, image):
        self._document = copy.deepcopy(document)
        self._baseline = copy.deepcopy(document['profile'])
        self._avatar_change = None
        self._avatar_image = self._crop_source = QImage(image) if image is not None else None
        self.avatar.set_image(self._avatar_image)
        self._filling = True
        try:
            if self.name_edit.text() != self._baseline.get('name', ''):
                self.name_edit.setText(self._baseline.get('name', ''))
            if self.bio_edit.text() != self._baseline.get('bio', ''):
                self.bio_edit.setText(self._baseline.get('bio', ''))
            for key, edit in self.link_edits.items():
                if edit.text() != self._baseline['links'].get(key, ''):
                    edit.setText(self._baseline['links'].get(key, ''))
        finally:
            self._filling = False

    def _set_general_document(self, document):
        self._document = copy.deepcopy(document)
        self._general_baseline_path = str(self.store.default_project_parent(document))
        self._general_baseline_fmod = document.get('general', {}).get('fmod_executable', '')
        self._general_baseline_fmod_project = document.get('general', {}).get('fmod_project', '')
        self._general_baseline_language = document.get('ui_language', 'zh_CN')
        self._filling = True
        try:
            self.project_parent_edit.setText(self._general_baseline_path)
            self.fmod_executable_edit.setText(self._general_baseline_fmod)
            self.fmod_project_edit.setText(self._general_baseline_fmod_project)
            self.ui_language_combo.setCurrentIndex(self.ui_language_combo.findData(self._general_baseline_language))
        finally:
            self._filling = False

    def _finished(self, token, kind, result, error):
        if self._jobs.pop(token, None) is None or self._closed:
            return
        self._busy = ''
        if kind == 'load':
            self._loading = False
        if error:
            self._close_after_save = False
            if kind != 'save_general':
                source = ('读取失败：{error}' if kind == 'load' else '保存失败：{error}' if kind == 'save' else '图片读取失败：{error}')
                self._message(tr(source, error=localize_message(error)), error=True)
            if kind in ('load', 'save_general'):
                source = '读取失败：{error}' if kind == 'load' else '保存失败：{error}'
                self._general_message(tr(source, error=localize_message(error)), error=True)
            self.retry_button.setVisible(kind == 'load')
            self.general_retry_button.setVisible(kind == 'load')
            self._refresh()
            return
        if kind == 'load':
            document, image, warning = result
            self._set_document(document, image)
            self._set_general_document(document)
            self.tools_page.set_document(document, preserve_draft=False)
            self.avatar_error.setText(warning or ' ')
            self._message('')
            self._general_message('')
            if not self._card_animated and self.profile_card.isVisible():
                self._card_animated = True
                if animations_enabled():
                    self._card_animation.setStartValue(.85)
                    self._card_animation.setEndValue(1.0)
                    self._card_animation.start()
        elif kind == 'save':
            self._set_document(result, self._avatar_image)
            self.avatar_error.setText(' ')
            self._message(getattr(self.store, 'last_warning', '') or tr('已保存'))
            self.profile_saved.emit(copy.deepcopy(result), self._avatar_image)
            self.tools_page.set_document(result)
        elif kind == 'save_general':
            language_changed = self._general_baseline_language != result.get('ui_language', 'zh_CN')
            self._set_general_document(result)
            self.tools_page.set_document(result)
            self._general_message(tr('已保存。界面语言将在下次启动时生效。') if language_changed else tr('常规设置已保存。FMOD 路径供所有项目使用，默认项目位置仅影响之后新建。'))
        elif kind == 'image':
            self._offer_crop(result)
        self._refresh()
        if kind in ('save', 'save_general') and self._close_after_save:
            self._close_after_save = False
            self._save_before_close()

    def save(self, _checked=False, *, close_after=False):
        if self._busy or self._document is None:
            return
        if validate_profile(self.profile()):
            self._refresh()
            self._message(tr('请先修正标出的字段。'), error=True)
            return
        if not self.is_dirty():
            if close_after:
                self.close()
            return
        profile, avatar, revision = copy.deepcopy(self.profile()), self._avatar_change, self._document['revision']
        self._close_after_save = close_after
        self._message(tr('正在保存…'))
        self._run('save', lambda: self.store.save(profile, avatar, expected_revision=revision))

    def save_general(self, _checked=False, *, close_after=False):
        if self._busy or self._document is None:
            return
        if self.fmod_executable_edit.text() != self._general_baseline_fmod:
            fmod_error = self._fmod_path_error()
            if fmod_error:
                self._general_message(fmod_error, error=True)
                self._refresh()
                return
        if self.fmod_project_edit.text() != self._general_baseline_fmod_project:
            project_error = self._fmod_project_path_error()
            if project_error:
                self._general_message(project_error, error=True)
                self._refresh()
                return
        try:
            general = normalize_general(self.general())
        except ValueError as exc:
            self._general_message(str(exc), error=True)
            self._refresh()
            return
        if not self.general_is_dirty():
            if close_after:
                self._save_before_close()
            return
        revision = self._document['revision']
        ui_language = self.ui_language_combo.currentData()
        self._close_after_save = close_after
        self._general_message(tr('正在保存常规设置…'))
        self._run('save_general', lambda: self.store.save_general(general, expected_revision=revision, ui_language=ui_language))

    def _save_before_close(self):
        if self.is_dirty():
            self.save(close_after=True)
        elif self.general_is_dirty():
            self.save_general(close_after=True)
        elif self.tools_page.is_dirty():
            self._close_after_save = True
            self.tools_page.save()
        else:
            self.close()

    def choose_avatar(self):
        if self._busy or self._loading:
            return
        path, _ = QFileDialog.getOpenFileName(self, tr('选择头像'), '', tr('图片 (*.png *.jpg *.jpeg *.webp *.bmp)'))
        if path:
            self.load_avatar(path)

    def load_avatar(self, path):
        if self._busy or self._loading:
            return
        self._message(tr('正在读取图片…'))
        self._run('image', lambda: _read_image(path))

    def _offer_crop(self, image):
        dialog = SquareCropDialog(image, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            result = dialog.result_image()
            if result is not None:
                try:
                    encoded = _png_bytes(result)
                except ValueError as exc:
                    self._message(tr('头像处理失败：{error}', error=localize_message(str(exc))), error=True)
                    dialog.deleteLater()
                    return
                self._crop_source = QImage(image)
                self._avatar_image = QImage(result)
                self._avatar_change = encoded
                self.avatar.set_image(result)
                self.avatar_error.setText(' ')
                self._changed()
        elif not self._closed:
            self._message(tr('有未保存的修改') if self.is_dirty() else '')
        dialog.deleteLater()

    def crop_avatar(self):
        if not self._busy and self._crop_source is not None:
            self._offer_crop(self._crop_source)
            self._refresh()

    def restore_avatar(self):
        if self._busy or self._loading:
            return
        self._avatar_image = self._crop_source = None
        self._avatar_change = b'' if self._baseline.get('avatar_file') else None
        self.avatar.set_image(None)
        self.avatar_error.setText(' ')
        self._changed()

    def _leave_decision(self):
        box = QMessageBox(self)
        box.setWindowTitle(tr('保存修改？'))
        box.setText(tr('设置有未保存的修改。') if self.general_is_dirty() or self.tools_page.is_dirty() else tr('个人资料有未保存的修改。'))
        save = box.addButton(tr('保存'), QMessageBox.ButtonRole.AcceptRole)
        discard = box.addButton(tr('放弃'), QMessageBox.ButtonRole.DestructiveRole)
        cancel = box.addButton(tr('取消'), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(save)
        box.setEscapeButton(cancel)
        box.exec()
        return 'save' if box.clickedButton() is save else 'discard' if box.clickedButton() is discard else 'cancel'

    def closeEvent(self, event):  # noqa: N802 - Qt API
        if self._busy in ('save', 'save_general', 'save_presets'):
            self._close_after_save = True
            event.ignore()
            return
        if self.is_dirty() or self.general_is_dirty() or self.tools_page.is_dirty():
            choice = self._leave_decision()
            if choice == 'save':
                self._save_before_close()
                event.ignore()
                return
            if choice != 'discard':
                event.ignore()
                return
        if not self._closed:
            self._closed = True
            for job in self._jobs.values():
                job.cancelled.set()
            self.tools_page.shutdown()
            self.closed.emit()
        super().closeEvent(event)

    def resizeEvent(self, event):  # noqa: N802 - Qt API
        super().resizeEvent(event)
        if hasattr(self, 'sidebar'):
            self.sidebar.setFixedWidth(138 if self.width() < 800 else 176)
            self.navigation.setFixedWidth(self.sidebar.width() - 32)
            self.general_navigation.setFixedWidth(self.sidebar.width() - 32)
            self.tools_navigation.setFixedWidth(self.sidebar.width() - 32)
            # A short two-line label fits the existing narrow sidebar without
            # shifting its title, profile layout or save controls.
            caption = tr('工具与组件')
            available = self.tools_navigation.width() - 12
            caption = caption if self.tools_navigation.fontMetrics().horizontalAdvance(caption) <= available else tr('工具与\n组件')
            self.tools_navigation.setText(caption.replace('&', '&&'))
