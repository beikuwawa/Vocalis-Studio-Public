#include "app/i18n_catalog.h"

#include <QFile>
#include <QJsonDocument>
#include <QJsonObject>
#include <QRegularExpression>

// 静态库里的 qrc 资源必须显式初始化（exe 直挂的资源才会自动注册）。
// 必须在全局作用域：Q_INIT_RESOURCE 的 extern 声明要与 qrc 生成的
// qInitResources_vocalis_i18n 符号同域，放进命名空间会变成另一个符号（LNK2019）。
static void init_embedded_keys() { Q_INIT_RESOURCE(vocalis_i18n); }

namespace vocalis::app {
namespace {

const char* kSupportedLanguages[] = {"zh_CN", "en", "ja"};

QJsonObject read_json_object(const QString& path, QString* error) {
  QFile file(path);
  if (!file.open(QIODevice::ReadOnly)) {
    *error = QStringLiteral("cannot open %1").arg(path);
    return {};
  }
  QJsonParseError parse_error{};
  const QJsonDocument doc = QJsonDocument::fromJson(file.readAll(), &parse_error);
  if (parse_error.error != QJsonParseError::NoError || !doc.isObject()) {
    *error = QStringLiteral("invalid JSON in %1: %2")
                 .arg(path, parse_error.errorString());
    return {};
  }
  return doc.object();
}

}  // namespace

I18nCatalog::I18nCatalog(QString catalog_path, QString keys_path, QObject* parent)
    : QObject(parent),
      catalog_path_(std::move(catalog_path)),
      keys_path_(std::move(keys_path)) {}

bool I18nCatalog::isSupportedLanguage(const QString& language) {
  for (const char* supported : kSupportedLanguages) {
    if (language == QLatin1String(supported)) return true;
  }
  return false;
}

bool I18nCatalog::load() {
  load_error_.clear();
  entries_.clear();
  keys_.clear();
  codes_.clear();

  init_embedded_keys();
  const QString keys_source =
      keys_path_.isEmpty() ? QStringLiteral(":/i18n/i18n_keys.json") : keys_path_;
  QString error;
  const QJsonObject keys_root = read_json_object(keys_source, &error);
  if (!error.isEmpty()) {
    load_error_ = error;
    return false;
  }
  const QJsonObject text_map = keys_root.value("text").toObject();
  for (auto it = text_map.begin(); it != text_map.end(); ++it) {
    keys_.insert(it.key(), it.value().toString());
  }
  const QJsonObject message_map = keys_root.value("messages").toObject();
  for (auto it = message_map.begin(); it != message_map.end(); ++it) {
    codes_.insert(it.key(), it.value().toString());
  }
  const auto additional_codes = keys_root.value("codes").toObject();
  for (auto it = additional_codes.begin(); it != additional_codes.end(); ++it) {
    if (!codes_.contains(it.key())) codes_.insert(it.key(), it.value().toString());
  }

  const QJsonObject catalog_root = read_json_object(catalog_path_, &error);
  if (!error.isEmpty()) {
    load_error_ = error;
    return false;
  }
  const QJsonObject messages = catalog_root.value("messages").toObject();
  for (auto it = messages.begin(); it != messages.end(); ++it) {
    const QJsonObject pair = it.value().toObject();
    Entry entry;
    entry.en = pair.value("en").toString();
    entry.ja = pair.value("ja").toString();
    entries_.insert(it.key(), std::move(entry));
  }
  return true;
}

void I18nCatalog::applyLanguage(const QString& language) {
  if (!isSupportedLanguage(language) || language == language_) return;
  language_ = language;
  emit languageChanged();
}

QString I18nCatalog::text(const QString& key, const QVariantMap& params) const {
  // C++ 侧入口（QML 走具名属性）：不做属性读取——invokable 调用不在 QML 绑定
  // 捕获面上（ctest 钉实），这里读 language 注册不了依赖，纯浪费一次元对象查找。
  const QString source = keys_.value(key);
  if (source.isEmpty()) return key;
  return lookup(source, params);
}

QString I18nCatalog::message(const QString& code, const QVariantMap& params) const {
  const QString source = codes_.value(code);
  if (source.isEmpty()) {
    // 未登记码：通用失败文案 + 原码（诊断面），不假装渲染一条不存在的模板。
    return text(QStringLiteral("common.failed")) + QStringLiteral(" (%1)").arg(code);
  }
  if (code == QLatin1String("internal_error")) {
    // Only an RPC identifier belongs in {op}, never arbitrary exception text or a file path.
    static const QRegularExpression operation(QStringLiteral("\\A[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)+\\z"));
    if (!operation.match(params.value(QStringLiteral("op")).toString()).hasMatch())
      return lookup(source, {{QStringLiteral("op"), text(QStringLiteral("common.failed"))}});
  }
  return lookup(source, params);
}

QString I18nCatalog::lookup(const QString& source, const QVariantMap& params) const {
  if (language_ == QLatin1String("zh_CN")) return render(source, params);
  const Entry entry = entries_.value(source);
  const QString& template_text =
      language_ == QLatin1String("en") ? entry.en : entry.ja;
  // 缺条目回中文源：目录是唯一权威，缺翻译显式露出而不是吞掉。
  return render(template_text.isEmpty() ? source : template_text, params);
}

QString I18nCatalog::render(const QString& source, const QVariantMap& params) const {
  if (params.isEmpty() || !source.contains(QLatin1Char('{'))) return source;
  QString out;
  out.reserve(source.size());
  qsizetype cursor = 0;
  while (true) {
    const qsizetype open = source.indexOf(QLatin1Char('{'), cursor);
    if (open < 0) {
      out += source.mid(cursor);
      return out;
    }
    const qsizetype close = source.indexOf(QLatin1Char('}'), open + 1);
    if (close < 0) {
      out += source.mid(cursor);
      return out;
    }
    out += source.mid(cursor, open - cursor);
    const QString name = source.mid(open + 1, close - open - 1);
    // 命名占位符与 Python 侧 str.format 的字段名同形；未提供的原样保留（可见诊断）。
    out += params.contains(name) ? params.value(name).toString()
                                 : source.mid(open, close - open + 1);
    cursor = close + 1;
  }
}

}  // namespace vocalis::app
