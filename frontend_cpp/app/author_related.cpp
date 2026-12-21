#include "app/author_related.h"

#include <QUuid>

#include "app/i18n_catalog.h"

namespace vocalis::app {

AuthorRelated::AuthorRelated(I18nCatalog* i18n, QObject* parent)
    : QObject(parent), samples_(), i18n_(i18n) {}

void AuthorRelated::emitChanged() { emit changed(); }

void AuthorRelated::setName(const QString& value) {
  if (name_ == value) return;
  name_ = value;
  emitChanged();
}

void AuthorRelated::setDescription(const QString& value) {
  if (description_ == value) return;
  description_ = value;
  emitChanged();
}

void AuthorRelated::setLink(const QString& value) {
  if (link_ == value) return;
  link_ = value;
  // 与主表单链接同一条校验：非空必须带主机名（前后端共用规则，错误本地呈现）。
  link_error_.clear();
  if (!link_.trimmed().isEmpty()) {
    const int scheme = link_.indexOf(QStringLiteral("://"));
    QString host;
    if (scheme > 0 && (link_.startsWith(QStringLiteral("http://"), Qt::CaseInsensitive)
                       || link_.startsWith(QStringLiteral("https://"), Qt::CaseInsensitive))) {
      const QString rest = link_.mid(scheme + 3);
      const int slash = rest.indexOf(QLatin1Char('/'));
      host = slash < 0 ? rest : rest.left(slash);
    }
    if (host.isEmpty()) {
      link_error_ = QStringLiteral("author.link_error");
    }
  }
  emitChanged();
}

void AuthorRelated::setPendingAvatar(const QString& path) {
  avatar_local_ = path;
  clear_avatar_ = false;
  refreshAvatarSource();
  emitChanged();
}

void AuthorRelated::chooseAvatar(const QUrl& file) {
  const QString path = file.isLocalFile() ? file.toLocalFile() : file.toString();
  if (path.isEmpty()) return;
  setPendingAvatar(path);
}

void AuthorRelated::clearAvatar() {
  avatar_local_.clear();
  if (has_avatar_ || !avatar_source_.isEmpty()) clear_avatar_ = true;
  has_avatar_ = false;
  refreshAvatarSource();
  emitChanged();
}

void AuthorRelated::refreshAvatarSource() {
  avatar_source_ = avatar_local_;
}

void AuthorRelated::chooseSample(int row, const QUrl& file) {
  const QString path = file.isLocalFile() ? file.toLocalFile() : file.toString();
  if (path.isEmpty()) return;
  samples_.setSelected(row, path);
  emitChanged();
}

void AuthorRelated::removeSample(int row) {
  samples_.clearSelected(row);
  emitChanged();
}

void AuthorRelated::addSampleRow() {
  if (samples_.count() >= 3) return;
  AuthorMediaModel::Item item;
  item.id = QUuid::createUuid().toString(QUuid::WithoutBraces);
  item.display_name = i18n_ ? i18n_->text(QStringLiteral("author.sample.row"),
                                           {{QStringLiteral("index"), samples_.count() + 1}})
                            : QString();
  samples_.appendItem(item);
  emitChanged();
}

void AuthorRelated::fillFrom(const QVariantMap& row, const QVariantMap& preview) {
  id_ = row.value(QStringLiteral("id")).toString();
  name_ = row.value(QStringLiteral("name")).toString();
  description_ = row.value(QStringLiteral("description")).toString();
  link_ = row.value(QStringLiteral("link")).toString();
  avatar_file_ = row.value(QStringLiteral("avatar_file")).toString();
  has_avatar_ = !avatar_file_.isEmpty();
  avatar_local_.clear();
  clear_avatar_ = false;
  const QVariantMap avatars = preview.value(QStringLiteral("avatars")).toMap();
  const QVariantMap materialized = avatars.value(id_).toMap();
  avatar_source_ = materialized.value(QStringLiteral("path")).toString();

  QVector<AuthorMediaModel::Item> items;
  const QVariantMap audio_paths = preview.value(QStringLiteral("audio_paths")).toMap();
  const QVariantList samples = row.value(QStringLiteral("preview_audio_files")).toList();
  for (const QVariant& raw : samples) {
    const QVariantMap sample = raw.toMap();
    AuthorMediaModel::Item item;
    item.id = sample.value(QStringLiteral("id")).toString();
    item.display_name = sample.value(QStringLiteral("display_name")).toString();
    item.source_name = sample.value(QStringLiteral("source_name")).toString();
    item.source_file = sample.value(QStringLiteral("source_file")).toString();
    item.ext = sample.value(QStringLiteral("ext")).toString();
    item.saved = audio_paths.contains(item.id);
    items.push_back(item);
  }
  samples_.setItems(std::move(items));
  emitChanged();
}

QVariantMap AuthorRelated::toInfo() const {
  QVariantMap row;
  row.insert(QStringLiteral("id"), id_);
  row.insert(QStringLiteral("name"), name_);
  row.insert(QStringLiteral("description"), description_);
  row.insert(QStringLiteral("link"), link_);
  row.insert(QStringLiteral("avatar_file"), avatar_file_);
  row.insert(QStringLiteral("preview_audio_files"), samples_.rows());
  return row;
}

void AuthorRelated::collectInputs(QVariantMap& media_inputs) const {
  QVariantMap incoming;
  if (clear_avatar_) incoming.insert(QStringLiteral("clear_avatar"), true);
  if (!avatar_local_.isEmpty()) incoming.insert(QStringLiteral("avatar"), avatar_local_);
  const QVariantMap selected = samples_.selectedPaths();
  if (!selected.isEmpty()) incoming.insert(QStringLiteral("preview_audio_files"), selected);
  if (!incoming.isEmpty()) {
    QVariantMap all = media_inputs.value(QStringLiteral("related_voicepacks")).toMap();
    all.insert(id_, incoming);
    media_inputs.insert(QStringLiteral("related_voicepacks"), all);
  }
}

}  // namespace vocalis::app
