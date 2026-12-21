// 三语目录（M4 B2a）：前端文案的唯一渲染入口（handoff §10.11 P2-14 裁决的落地——
// 即时切换走「自研目录 + 属性通知」，禁 QQmlEngine::retranslate() 与重建根组件）。
//
// 资源分工（docs/ipc_protocol.md §2 大负载纪律同样适用于文案）：
// - 前端键 → 中文源：frontend_cpp/assets/i18n_keys.json，qrc 嵌入（C++/QML 零中文字面量）；
// - 中文源 → en/ja：voicepack_backend/data/ui_messages.json，**磁盘读**（唯一权威，
//   与 Widgets 侧共用，不生成 C++ 子集、不嵌入副本）。
//
// 绑定刷新契约：text()/message() 经元对象读 `language` 属性——QML 绑定求值期对
// metacall 属性读取注册依赖，成员直读不会注册，切语言后绑定就不会重算（钉在
// tests/test_i18n_catalog.cpp 的 QML 绑定捕获项）。C++ 侧监听 languageChanged
// 自行重发通知/重算角色（ServiceClient/Shell/两个列表模型）。
#pragma once

#include <QHash>
#include <QObject>
#include <QString>
#include <QVariantMap>

namespace vocalis::app {

class I18nCatalog : public QObject {
  Q_OBJECT
  Q_PROPERTY(QString language READ language NOTIFY languageChanged)
  // QML 侧用具名属性（属性读取经 QObjectWrapper 注册依赖，切语言自动重算）。
  // text()/message() 供 C++ 与工具调用——QML 直调 invokable 不会注册语言依赖
  //（QObject::property 的元调用路径不在 QML 捕获面上，已被 ctest 钉实）。
  // 键 → 属性名：i18n_keys.json 的 text 段逐键映射（nav.home → navHome …）。
  Q_PROPERTY(QString navHome READ navHome NOTIFY languageChanged)
  Q_PROPERTY(QString navAudio READ navAudio NOTIFY languageChanged)
  Q_PROPERTY(QString navTools READ navTools NOTIFY languageChanged)
  Q_PROPERTY(QString homeTitle READ homeTitle NOTIFY languageChanged)
  Q_PROPERTY(QString homeSubtitle READ homeSubtitle NOTIFY languageChanged)
  Q_PROPERTY(QString homeOpen READ homeOpen NOTIFY languageChanged)
  Q_PROPERTY(QString homePickFolder READ homePickFolder NOTIFY languageChanged)
  Q_PROPERTY(QString homeRecent READ homeRecent NOTIFY languageChanged)
  Q_PROPERTY(QString homeEmpty READ homeEmpty NOTIFY languageChanged)
  Q_PROPERTY(QString homeClose READ homeClose NOTIFY languageChanged)
  Q_PROPERTY(QString audioTruncated READ audioTruncated NOTIFY languageChanged)
  Q_PROPERTY(QString audioEmpty READ audioEmpty NOTIFY languageChanged)
  Q_PROPERTY(QString audioPlay READ audioPlay NOTIFY languageChanged)
  Q_PROPERTY(QString audioPause READ audioPause NOTIFY languageChanged)
  Q_PROPERTY(QString audioReload READ audioReload NOTIFY languageChanged)
  Q_PROPERTY(QString toolsSlots READ toolsSlots NOTIFY languageChanged)
  Q_PROPERTY(QString toolsEmpty READ toolsEmpty NOTIFY languageChanged)
  Q_PROPERTY(QString toolsSelectHint READ toolsSelectHint NOTIFY languageChanged)
  // M4.1-A 外观页（appearance.* 四键）。
  Q_PROPERTY(QString appearanceThemeColor READ appearanceThemeColor NOTIFY languageChanged)
  Q_PROPERTY(QString appearanceGlassHint READ appearanceGlassHint NOTIFY languageChanged)
  Q_PROPERTY(QString appearanceHintAutosave READ appearanceHintAutosave NOTIFY languageChanged)

 public:
  // catalog_path：ui_messages.json 的磁盘路径（main 传仓库根相对路径）。
  // keys_path：空 = qrc:/i18n/i18n_keys.json；测试可传磁盘路径覆盖。
  I18nCatalog(QString catalog_path, QString keys_path = QString(),
              QObject* parent = nullptr);

  // 读两份 JSON；失败不抛（缺目录时查表回退键/源文，启动不被文案挡死）。
  // 返回 false 时 loadError() 给出诊断原文。
  bool load();
  QString loadError() const { return load_error_; }

  QString language() const { return language_; }
  static bool isSupportedLanguage(const QString& language);

  // 前端键（i18n_keys.json text 段）→ 当前语言文案；占位符由 params 插值。
  // 未知键回键本身；键没有目录条目回中文源（zh 恒命中）。
  Q_INVOKABLE QString text(const QString& key,
                           const QVariantMap& params = QVariantMap()) const;
  // 稳定错误码 → 当前语言文案；未登记码回「操作失败 (code)」。
  QString message(const QString& code, const QVariantMap& params = QVariantMap()) const;
  // Controllers that store a single diagnostic value must keep the RPC name for internal errors.
  static QString errorParameter(const QString& code) {
    return code == QLatin1String("internal_error") ? QStringLiteral("op") : QStringLiteral("detail");
  }

  // 项目类别内部码（air/land）→ 展示名。收在这里是因为两处都要用而曾经只有一处
  // 映射：最近项目走了目录、训练页副标题把 `land` 原样显示给了用户。
  QString categoryLabel(const QString& code) const {
    if (code == QLatin1String("air")) return text(QStringLiteral("category.air"));
    if (code == QLatin1String("land")) return text(QStringLiteral("category.land"));
    return code;
  }

  // ---- QML 具名属性（text(key) 的零参投影，见类头注释）----
  QString navHome() const { return text(QStringLiteral("nav.home")); }
  QString navAudio() const { return text(QStringLiteral("nav.audio")); }
  QString navTools() const { return text(QStringLiteral("nav.tools")); }
  QString homeTitle() const { return text(QStringLiteral("home.title")); }
  QString homeSubtitle() const { return text(QStringLiteral("home.subtitle")); }
  QString homeOpen() const { return text(QStringLiteral("home.open")); }
  QString homePickFolder() const { return text(QStringLiteral("home.pick_folder")); }
  QString homeRecent() const { return text(QStringLiteral("home.recent")); }
  QString homeEmpty() const { return text(QStringLiteral("home.empty")); }
  QString homeClose() const { return text(QStringLiteral("home.close")); }
  QString audioTruncated() const { return text(QStringLiteral("audio.truncated")); }
  QString audioEmpty() const { return text(QStringLiteral("audio.empty")); }
  QString audioPlay() const { return text(QStringLiteral("audio.play")); }
  QString audioPause() const { return text(QStringLiteral("audio.pause")); }
  QString audioReload() const { return text(QStringLiteral("audio.reload")); }
  QString toolsSlots() const { return text(QStringLiteral("tools.slots")); }
  QString toolsEmpty() const { return text(QStringLiteral("tools.empty")); }
  QString toolsSelectHint() const { return text(QStringLiteral("tools.select_hint")); }
  QString appearanceThemeColor() const {
    return text(QStringLiteral("appearance.field.theme_color"));
  }
  QString appearanceGlassHint() const {
    return text(QStringLiteral("appearance.hint_glass"));
  }
  QString appearanceHintAutosave() const {
    return text(QStringLiteral("appearance.hint_autosave"));
  }

  // 切语言（唯一入口）：语言不变是 no-op；合法切换只发一次 languageChanged，
  // 由 QML 绑定捕获与 C++ 监听者各自刷新。不重建窗口、不 retranslate。
  Q_INVOKABLE void applyLanguage(const QString& language);

 signals:
  void languageChanged();

 private:
  struct Entry {
    QString en;
    QString ja;
  };

  QString render(const QString& source, const QVariantMap& params) const;
  QString lookup(const QString& source, const QVariantMap& params) const;

  QString catalog_path_;
  QString keys_path_;
  QString load_error_;
  QString language_ = QStringLiteral("zh_CN");
  QHash<QString, QString> keys_;    // 前端键 → 中文源
  QHash<QString, QString> codes_;   // 稳定错误码 → 中文源
  QHash<QString, Entry> entries_;   // 中文源 → {en, ja}
};

}  // namespace vocalis::app
