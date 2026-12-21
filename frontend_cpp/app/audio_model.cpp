#include "app/audio_model.h"

#include "app/i18n_catalog.h"

namespace vocalis::app {

AudioItemModel::AudioItemModel(I18nCatalog* i18n, QObject* parent)
    : QAbstractListModel(parent), i18n_(i18n) {
  if (i18n_) {
    // 切语言重发派生角色的行数据；item_id/label 等原始数据不动（模型状态零丢失）。
    connect(i18n_, &I18nCatalog::languageChanged, this, [this] {
      if (items_.isEmpty()) return;
      const QModelIndex first = index(0, 0);
      const QModelIndex last = index(items_.size() - 1, 0);
      emit dataChanged(first, last, {SecondaryRole});
    });
  }
}

int AudioItemModel::rowCount(const QModelIndex& parent) const {
  return parent.isValid() ? 0 : items_.size();
}

QVariant AudioItemModel::data(const QModelIndex& index, int role) const {
  if (!index.isValid() || index.row() < 0 || index.row() >= items_.size()) return {};
  const Item& item = items_.at(index.row());
  switch (role) {
    case ItemIdRole:
      return item.item_id;
    case LabelRole:
      return item.label;
    case SecondaryRole:
      // 派生文案在 C++ 算好（QML 零逻辑）：有音频显示文本摘要，否则提示待录制。
      if (item.has_audio) return item.text.isEmpty() ? item.group : item.text;
      return i18n_ ? i18n_->text(QStringLiteral("audio.pending")) : QString();
    case HasAudioRole:
      return item.has_audio;
    default:
      return {};
  }
}

QHash<int, QByteArray> AudioItemModel::roleNames() const {
  return {{ItemIdRole, "itemId"},
          {LabelRole, "label"},
          {SecondaryRole, "secondaryText"},
          {HasAudioRole, "hasAudio"}};
}

void AudioItemModel::setItems(QVector<Item> items) {
  beginResetModel();
  items_ = std::move(items);
  endResetModel();
  emit countChanged();
}

void AudioItemModel::clear() {
  if (items_.isEmpty()) return;
  beginResetModel();
  items_.clear();
  endResetModel();
  emit countChanged();
}

int AudioItemModel::rowForId(const QString& item_id) const {
  for (int row = 0; row < items_.size(); ++row) {
    if (items_.at(row).item_id == item_id) return row;
  }
  return -1;
}

QString AudioItemModel::idAt(int row) const {
  return row >= 0 && row < items_.size() ? items_.at(row).item_id : QString();
}

QString AudioItemModel::labelAt(int row) const {
  return row >= 0 && row < items_.size() ? items_.at(row).label : QString();
}

bool AudioItemModel::hasAudioAt(int row) const {
  return row >= 0 && row < items_.size() && items_.at(row).has_audio;
}

}  // namespace vocalis::app
