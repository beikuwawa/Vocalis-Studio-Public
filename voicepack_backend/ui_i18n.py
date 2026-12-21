"""Offline UI messages, independent of project/voice languages and Qt widgets.

Call tr() only for application-owned presentation text. Never pass user data,
filenames, persisted identifiers or third-party logs through this API.
The language is selected once before constructing the main application's UI.
"""
import json
import re
from functools import lru_cache
from pathlib import Path
from string import Formatter


UI_LANGUAGES = ('zh_CN', 'en', 'ja')
UI_LANGUAGE_NAMES = (('zh_CN', '简体中文'), ('en', 'English'), ('ja', '日本語'))
CATALOG_PATH = Path(__file__).resolve().parent / 'data' / 'ui_messages.json'
_language = 'zh_CN'
_catalog = None
_qt_translator = None
_STATUS_SOURCES = {
    'queued': '排队中', 'preflighting': '预检中', 'running': '运行中',
    'cancelling': '正在取消', 'succeeded': '已完成', 'partial': '部分完成',
    'paused': '已暂停', 'failed': '失败', 'cancelled': '已取消', 'interrupted': '已中断',
}
_STAGE_SOURCES = {
    'validation': '验证输入', 'preflight': '检查运行环境', 'runtime_import': '初始化运行环境',
    'device_probe': '检测计算设备', 'tts_import': '加载TTS与语言前端',
    'model_loading': '加载模型', 'model_switch': '切换模型', 'model_verified': '验证模型',
    'reference_snapshot': '核验参考快照', 'reference_audio': '提取参考音频特征',
    'reference_text': '提取参考文本特征', 'target_frontend': '初始化目标语言前端',
    'reference_ready': '参考就绪', 'synthesis': '语音合成', 'checkpoint': '保存检查点',
    'device_verified': '设备已验证', 'dataset_1a': '文本与BERT特征',
    'dataset_1b': 'HuBERT与音频特征', 'dataset_1c': '语义Token提取',
    'gpt_train': 'GPT训练', 'sovits_train': 'SoVITS训练', 'asr': '语音识别',
    'request_done': '请求清理完成', 'session': '推理会话',
}


def validate_ui_language(value):
    if not isinstance(value, str) or value not in UI_LANGUAGES:
        raise ValueError('界面语言无效，请选择简体中文、English 或 日本語。')
    return value


def current_ui_language():
    return _language


def status_label(status):
    value = str(status)
    return tr(_STATUS_SOURCES[value]) if value in _STATUS_SOURCES else value


def stage_label(stage):
    value = str(stage)
    return tr(_STAGE_SOURCES[value]) if value in _STAGE_SOURCES else localize_message(value)


def _fields(value):
    return [(name, spec, conversion) for _, name, spec, conversion in Formatter().parse(value)
            if name is not None]


def load_catalog(path=None):
    """Validate the small local catalog; no network or automatic translation."""
    document = json.loads(Path(path or CATALOG_PATH).read_text(encoding='utf-8'))
    if (not isinstance(document, dict) or type(document.get('schema_version')) is not int
            or document.get('schema_version') != 1 or not isinstance(document.get('messages'), dict)):
        raise ValueError('UI translation resource is invalid or unsupported.')
    messages = document['messages']
    for source, translations in messages.items():
        if not isinstance(source, str) or not isinstance(translations, dict):
            raise ValueError('Invalid UI translation entry.')
        for language in ('en', 'ja'):
            translated = translations.get(language)
            if not isinstance(translated, str) or not translated:
                raise ValueError('Missing UI translation: %s / %s' % (language, source))
            if sorted(_fields(source), key=repr) != sorted(_fields(translated), key=repr):
                raise ValueError('UI translation placeholders differ: %s / %s' % (language, source))
    return messages


def set_ui_language(language):
    """Bootstrap/test hook. Saving preferences does not call this function."""
    global _language, _catalog
    validate_ui_language(language)
    if _catalog is None:
        _catalog = load_catalog()
    _language = language
    _patterns.cache_clear()
    localize_message.cache_clear()


def install_ui_language(app, language):
    """Select application and Qt standard-dialog text before creating windows."""
    global _qt_translator
    set_ui_language(language)
    from PySide6.QtCore import QLibraryInfo, QTranslator
    if _qt_translator is not None:
        app.removeTranslator(_qt_translator)
    _qt_translator = None
    if language != 'en':
        translator = QTranslator(app)
        directory = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
        if translator.load('qtbase_' + language, directory):
            app.installTranslator(translator)
            _qt_translator = translator


def tr(source, *args, **values):
    """Translate one complete source template, then interpolate unchanged data."""
    if not isinstance(source, str):
        source = str(source)
    template = source
    if _language != 'zh_CN':
        global _catalog
        if _catalog is None:
            _catalog = load_catalog()
        template = _catalog.get(source, {}).get(_language, source)
    return template.format(*args, **values) if args or values else template


@lru_cache(maxsize=1)
def _patterns():
    """Exact, anchored application templates, never a substring replacement."""
    global _catalog
    if _catalog is None:
        _catalog = load_catalog()
    result = []
    for source in _catalog:
        fields = _fields(source)
        if not fields or len(source) < 6:
            continue
        pieces, names = [], []
        literals = []
        valid = True
        for literal, name, spec, conversion in Formatter().parse(source):
            pieces.append(re.escape(literal))
            literals.append(literal)
            if name is not None:
                # Field accesses and nested formatting require the original
                # values: do not reconstruct them from a rendered message.
                if not name.isidentifier() or spec or conversion or name in names:
                    valid = False
                    break
                names.append(name)
                pieces.append('(?P<' + name + '>.*?)')
        if valid and sum(char.isalnum() for char in ''.join(literals)) >= 2:
            result.append((sum(len(part) for part in pieces), source,
                           re.compile(''.join(pieces), re.DOTALL)))
    return sorted(result, key=lambda row: row[0], reverse=True)


@lru_cache(maxsize=256)
def localize_message(message):
    """Display a known application message while retaining unknown/raw details.

    Only call at application status/error boundaries. Raw log panes and user
    content must bypass this function. Templates match the entire message.
    """
    if _language == 'zh_CN' or not isinstance(message, str):
        return message
    translated = tr(message)
    if translated != message:
        return translated
    for _, source, pattern in _patterns():
        match = pattern.fullmatch(message)
        if match:
            return tr(source, **match.groupdict())
    return message
