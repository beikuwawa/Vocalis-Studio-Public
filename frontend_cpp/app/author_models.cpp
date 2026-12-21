#include "app/author_models.h"

namespace vocalis::app {

// ---------------------------------------------------------------- 选项模型

AuthorOptionModel::AuthorOptionModel(QObject* parent) : QAbstractListModel(parent) {}

int AuthorOptionModel::rowCount(const QModelIndex& parent) const {
  return parent.isValid() ? 0 : items_.size();
}

QVariant AuthorOptionModel::data(const QModelIndex& index, int role) const {
  if (!index.isValid() || index.row() < 0 || index.row() >= items_.size()) return {};
  const Item& item = items_.at(index.row());
  switch (role) {
    case KeyRole: return item.key;
    case LabelRole: return item.label;
    case CheckedRole: return item.checked;
    default: return {};
  }
}

QHash<int, QByteArray> AuthorOptionModel::roleNames() const {
  // 角色名用 selected：与委托组件的自有属性避让（label/checked 是常见控件属性名）。
  return {{KeyRole, "key"}, {LabelRole, "label"}, {CheckedRole, "selected"}};
}

int AuthorOptionModel::checkedCount() const {
  int total = 0;
  for (const Item& item : items_) total += item.checked ? 1 : 0;
  return total;
}

void AuthorOptionModel::setItems(QVector<Item> items) {
  beginResetModel();
  items_ = std::move(items);
  endResetModel();
  emit countChanged();
}

void AuthorOptionModel::setChecked(int row, bool checked) {
  if (row < 0 || row >= items_.size() || items_[row].checked == checked) return;
  items_[row].checked = checked;
  emit dataChanged(index(row, 0), index(row, 0), {CheckedRole});
  emit countChanged();
}

void AuthorOptionModel::setCheckedKeys(const QStringList& keys) {
  for (int row = 0; row < items_.size(); ++row) {
    const bool checked = keys.contains(items_[row].key);
    if (items_[row].checked != checked) {
      items_[row].checked = checked;
      emit dataChanged(index(row, 0), index(row, 0), {CheckedRole});
    }
  }
  emit countChanged();
}

QStringList AuthorOptionModel::checkedKeys() const {
  QStringList keys;
  for (const Item& item : items_) {
    if (item.checked) keys << item.key;
  }
  return keys;
}

// ---------------------------------------------------------------- 媒体模型

AuthorMediaModel::AuthorMediaModel(QObject* parent) : QAbstractListModel(parent) {}

int AuthorMediaModel::rowCount(const QModelIndex& parent) const {
  return parent.isValid() ? 0 : items_.size();
}

QVariant AuthorMediaModel::data(const QModelIndex& index, int role) const {
  if (!index.isValid() || index.row() < 0 || index.row() >= items_.size()) return {};
  const Item& item = items_.at(index.row());
  switch (role) {
    case ItemIdRole: return item.id;
    case DisplayNameRole: return item.display_name;
    case SourceNameRole: return item.source_name;
    case SavedRole: return item.saved;
    case SelectedRole: return !item.selected_path.isEmpty();
    default: return {};
  }
}

QHash<int, QByteArray> AuthorMediaModel::roleNames() const {
  return {{ItemIdRole, "itemId"}, {DisplayNameRole, "displayName"},
          {SourceNameRole, "sourceName"}, {SavedRole, "saved"},
          {SelectedRole, "selected"}};
}

void AuthorMediaModel::setItems(QVector<Item> items) {
  beginResetModel();
  items_ = std::move(items);
  endResetModel();
  emit countChanged();
}

void AuthorMediaModel::appendItem(const Item& item) {
  beginInsertRows(QModelIndex(), items_.size(), items_.size());
  items_.push_back(item);
  endInsertRows();
  emit countChanged();
}

void AuthorMediaModel::removeAt(int row) {
  if (row < 0 || row >= items_.size()) return;
  beginRemoveRows(QModelIndex(), row, row);
  items_.removeAt(row);
  endRemoveRows();
  emit countChanged();
}

AuthorMediaModel::Item AuthorMediaModel::itemCopy(int row) const {
  return row >= 0 && row < items_.size() ? items_.at(row) : Item();
}

void AuthorMediaModel::setSelected(int row, const QString& path) {
  if (row < 0 || row >= items_.size()) return;
  items_[row].selected_path = path;
  emit dataChanged(index(row, 0), index(row, 0), {SelectedRole, SourceNameRole});
}

void AuthorMediaModel::clearSelected(int row) {
  if (row < 0 || row >= items_.size()) return;
  items_[row].selected_path.clear();
  emit dataChanged(index(row, 0), index(row, 0), {SelectedRole, SourceNameRole});
}

QVariantMap AuthorMediaModel::selectedPaths() const {
  QVariantMap paths;
  for (const Item& item : items_) {
    if (!item.selected_path.isEmpty()) paths.insert(item.id, item.selected_path);
  }
  return paths;
}

QVariantList AuthorMediaModel::rows() const {
  QVariantList rows;
  for (const Item& item : items_) {
    QVariantMap row;
    row.insert(QStringLiteral("id"), item.id);
    row.insert(QStringLiteral("display_name"), item.display_name);
    row.insert(QStringLiteral("source_name"), item.source_name);
    row.insert(QStringLiteral("source_file"), item.source_file);
    row.insert(QStringLiteral("ext"), item.ext);
    rows.append(row);
  }
  return rows;
}

const AuthorMediaModel::Item* AuthorMediaModel::itemAt(int row) const {
  if (row < 0 || row >= items_.size()) return nullptr;
  return &items_.at(row);
}

}  // namespace vocalis::app
