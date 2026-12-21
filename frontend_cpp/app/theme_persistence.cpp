#include "app/theme_persistence.h"

#include <QCoreApplication>
#include <QDir>
#include <QFile>
#include <QFileInfo>

// 必须在全局作用域：Q_INIT_RESOURCE 的 extern 声明要与 qrc 生成的初始化函数
// 同 TU 才可见（i18n_catalog.cpp 同法）；静态库资源不会自动初始化，放匿名
// 命名空间会把 qInitResources_* 声明降成内部链接 → LNK2019（本轮实测）。
static void init_embedded_themes() { Q_INIT_RESOURCE(vocalis_themes); }
// M5-B：静态材质贴图（噪点/徽章光晕，固定种子生成）同样在静态库里，
// 需要显式初始化；QML 侧按 qrc:/textures/<name>.png 引用。
static void init_embedded_textures() { Q_INIT_RESOURCE(vocalis_textures); }
// 随包图片（默认封面）同法：QML 按 qrc:/assets/<name> 引用。
static void init_embedded_assets() { Q_INIT_RESOURCE(vocalis_assets); }

namespace vocalis::app::theme_persistence {
namespace {

// 与 voicepack_ui/theme.py 的 MODE_SETTING 同源（Widgets 同键共享）。
constexpr char kThemeKey[] = "ui/theme_name";
constexpr char kDefaultTheme[] = "vocalis-light";

QStringList themeNames() {
  return {QStringLiteral("vocalis-light"), QStringLiteral("vocalis-night"),
          QStringLiteral("trainflow-light"), QStringLiteral("neon-noir"),
          QStringLiteral("editorial-light")};
}

}  // namespace

QString userDataDirectory() {
  QString dir = qEnvironmentVariable("VOCALIS_SETTINGS_DIR");
  if (dir.isEmpty()) dir = qEnvironmentVariable("VOCALIS_QSETTINGS_DIR");
  if (dir.isEmpty()) {
    dir = QDir(QCoreApplication::applicationDirPath()).filePath(QStringLiteral("user_data"));
  }
  QDir().mkpath(dir);
  return dir;
}

QSettings makeSettings() {
  // 显式 INI 路径：不传组织/应用名，Qt 不会落到 HKCU\Software。
  return QSettings(QDir(userDataDirectory()).filePath(QStringLiteral("vocalis-settings.ini")),
                   QSettings::IniFormat);
}

QString savedThemeName() {
  return makeSettings()
      .value(QLatin1String(kThemeKey), QLatin1String(kDefaultTheme))
      .toString();
}

void saveThemeName(const QString& name) {
  makeSettings().setValue(QLatin1String(kThemeKey), name);
}

QStringList availableThemes(const QString& repoRoot) {
  QStringList names;
  for (const QString& name : themeNames()) {
    if (!themeFileFor(name, repoRoot).isEmpty()) names.append(name);
  }
  return names;
}

QString themeFileFor(const QString& name, const QString& repoRoot) {
  if (name.isEmpty() || repoRoot.isEmpty()) return QString();
  // 名字只用于拼主题文件名，先挡路径分隔符防目录穿越。
  if (name.contains(QLatin1Char('/')) || name.contains(QLatin1Char('\\')) ||
      name.contains(QLatin1String(".."))) {
    return QString();
  }
  // M5：前端自有主题副本优先（qrc :/themes/<name>.json，随 exe 分发、只随本前端
  // 更新）；缺失再回仓库共享目录 voicepack_ui/themes/（Widgets 主程序仍用那边）。
  init_embedded_themes();
  const QString qrc_path =
      QStringLiteral(":/themes/%1.json").arg(name);
  if (QFileInfo::exists(qrc_path)) return qrc_path;
  const QString path = QDir(repoRoot).filePath(
      QStringLiteral("voicepack_ui/themes/%1.json").arg(name));
  return QFileInfo::exists(path) ? path : QString();
}

void ensureEmbeddedResources() {
  init_embedded_themes();
  init_embedded_textures();
  init_embedded_assets();
}

}  // namespace vocalis::app::theme_persistence
