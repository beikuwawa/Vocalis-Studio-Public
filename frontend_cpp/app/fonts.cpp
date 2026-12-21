#include "app/fonts.h"

#include <QFont>
#include <QFontDatabase>
#include <QGuiApplication>
#include <QStringList>

namespace vocalis::app {
namespace {

const char* kDigitSansFamily = "Vocalis Digit Sans";

const char* kFallbackFamilies[] = {
    "Segoe UI",          "Microsoft YaHei UI", "Microsoft YaHei",
    "Yu Gothic UI",      "Meiryo",             "Noto Sans CJK SC",
    "Noto Sans",
};

void register_embedded() {
  // 嵌入的可分发字体（OFL）：失败不阻断启动，链里同名族会被逐字符回退跳过。
  for (const char* path : {":/fonts/VocalisDigitSans-Regular.ttf",
                           ":/fonts/VocalisDigitSans-Bold.ttf",
                           ":/fonts/CascadiaMono-Regular.ttf",
                           ":/fonts/CascadiaMono-Bold.ttf"}) {
    QFontDatabase::addApplicationFont(QString::fromLatin1(path));
  }
}

QStringList yahei_families() {
  // 只写族名可能被系统解析成宋体；用 msyh.ttc 的实际族名兜住（与 theme.py 同法）。
  // 注册结果缓存：addApplicationFont 重复注册同一路径会累积字体 ID，切语言
  // 每次重排族链都调到这里，进程内只注册一次。
  static const QStringList cached = [] {
    QStringList out;
    const int id =
        QFontDatabase::addApplicationFont(QStringLiteral("C:/Windows/Fonts/msyh.ttc"));
    if (id >= 0) out = QFontDatabase::applicationFontFamilies(id);
    return out;
  }();
  return cached;
}

}  // namespace

void install_ui_fonts() {
  static bool installed = false;
  if (!installed) {
    installed = true;
    register_embedded();
  }
  apply_ui_font_chain(QStringLiteral("zh_CN"));
}

void apply_ui_font_chain(const QString& language) {
  QStringList ordered;
  ordered << QString::fromLatin1(kDigitSansFamily);
  // ja 链调整（theme.py ui_font 的搬移）：Yu Gothic UI/Meiryo 紧随数字族，
  // 假名命中日文字体、数字仍走圆体子集；判定只看语言，不做字体嗅探。
  if (language.startsWith(QStringLiteral("ja"))) {
    ordered << QStringLiteral("Yu Gothic UI") << QStringLiteral("Meiryo");
  }
  ordered << QStringLiteral("Segoe UI");
  const QStringList yahei = yahei_families();
  for (const QString& name : yahei) {
    if (name.contains(QStringLiteral("YaHei UI"))) ordered << name;
  }
  for (const QString& name : yahei) {
    if (name.contains(QStringLiteral("YaHei")) && !ordered.contains(name)) ordered << name;
  }
  for (const char* name : kFallbackFamilies) {
    const QString family = QString::fromLatin1(name);
    if (!ordered.contains(family)) ordered << family;
  }

  QFont font;
  font.setFamilies(ordered);
  if (auto* app = qobject_cast<QGuiApplication*>(QGuiApplication::instance())) {
    app->setFont(font);
  }
}

}  // namespace vocalis::app
