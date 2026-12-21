// 主题持久化（M4 B3）：只用程序旁 INI，绝不使用 Windows 注册表。
//
// 与 Widgets 侧同键（voicepack_ui/theme.py::MODE_SETTING = "ui/theme_name"），
// 两个前端共享同一份 `<user_data>/vocalis-settings.ini`。目录优先级：
// `VOCALIS_SETTINGS_DIR` → `VOCALIS_QSETTINGS_DIR`（测试钩）→ 可执行体旁
// `user_data`。写入只发生在用户显式换肤（SettingsController.applyThemeAt）。
#pragma once

#include <QString>
#include <QStringList>
#include <QSettings>

namespace vocalis::app::theme_persistence {

// 程序旁可写数据目录（与 Python application_paths 同语义）。
QString userDataDirectory();

QSettings makeSettings();

// 持久化主题名；缺省 vocalis-light（与 Widgets 的 DEFAULT_MODE 一致语义）。
QString savedThemeName();
void saveThemeName(const QString& name);

// QML 范围内可选皮肤：五个名字逐个确认 voicepack_ui/themes/<name>.json 真实存在。
// 注意 tokyo-night 是 Widgets 的 Python 内置深色表（无 JSON 文件），不在 QML 范围；
// 持久化值命中它或未知名字时由调用方回退基线。
QStringList availableThemes(const QString& repoRoot);

// 名字对应文件存在 → 绝对路径；否则空串（调用方构造基线主题）。
QString themeFileFor(const QString& name, const QString& repoRoot);

// 注册静态库里的主题/贴图 qrc（qrc:/themes、qrc:/textures）。main 在装载 QML
// 前调用；重复调用无副作用。
void ensureEmbeddedResources();

}  // namespace vocalis::app::theme_persistence
