#include "app/pack_issue_model.h"

#include <QStringList>

#include "app/i18n_catalog.h"

namespace vocalis::app {

PackIssueModel::PackIssueModel(I18nCatalog* i18n, QObject* parent)
    : QAbstractListModel(parent), i18n_(i18n) {
  if (i18n_) {
    connect(i18n_, &I18nCatalog::languageChanged, this, [this] {
      if (items_.isEmpty()) return;
      emit dataChanged(index(0, 0), index(items_.size() - 1, 0),
                       {StatusRole, DetailRole, CategoryRole, MessageRole});
    });
  }
}

int PackIssueModel::rowCount(const QModelIndex& parent) const {
  return parent.isValid() ? 0 : items_.size();
}

QVariant PackIssueModel::data(const QModelIndex& index, int role) const {
  if (!index.isValid() || index.row() < 0 || index.row() >= items_.size()) return {};
  const Item& item = items_.at(index.row());
  switch (role) {
    case StatusRole: {
      // 稳定码 → 目录文案；目录缺失时回码本身（不吞掉诊断信息）。
      const QString key = (item.status == QLatin1String("unsupported") || item.status == QLatin1String("invalid"))
          ? QStringLiteral("pack.page.invalid_status") : QStringLiteral("pack.issue.") + item.status;
      const QString text = i18n_ ? i18n_->text(key) : item.status;
      return text == key ? item.status : text;
    }
    case TriggerRole:
      return item.trigger;
    case DetailRole: {
      // 期望路径/当前文件拼装留在 C++（零逻辑纪律：QML 不做字符串拼接）。
      QString detail = item.expected_path;
      if (!item.current_path.isEmpty()) {
        if (!detail.isEmpty()) detail += QStringLiteral("\n");
        detail += item.current_path;
      }
      return detail;
    }
    case RowKeyRole: return item.row_key;
    case FilenameRole: return item.filename;
    case StatusCodeRole: return item.status;
    case CategoryRole: {
      QString category = item.category;
      if (i18n_ && (category == QLatin1String("information") || category == QLatin1String("situation")))
        category = i18n_->text(QStringLiteral("workbench.category.") + category) + QStringLiteral(" / ") + category;
      if (item.section == QLatin1String("crew") || item.section == QLatin1String("radio")) {
        const QString section = i18n_ ? i18n_->text(QStringLiteral("workbench.section.") + item.section) : item.section;
        return category.isEmpty() ? section : section + QStringLiteral(" / ") + category;
      }
      return category;
    }
    case MessageRole: {
      static const QStringList codes{QStringLiteral("aligned"), QStringLiteral("wrong_route"),
          QStringLiteral("extra_file"), QStringLiteral("linked_entry"), QStringLiteral("not_regular"),
          QStringLiteral("directory_changed"), QStringLiteral("pcm16_required"),
          QStringLiteral("missing_file"), QStringLiteral("empty_file")};
      return i18n_ && codes.contains(item.message)
          ? i18n_->text(QStringLiteral("pack.audit.message.") + item.message) : item.message;
    }
    default:
      return {};
  }
}

QHash<int, QByteArray> PackIssueModel::roleNames() const {
  return {{StatusRole, "statusText"}, {TriggerRole, "trigger"}, {DetailRole, "detail"},
          {RowKeyRole, "rowKey"}, {CategoryRole, "categoryText"}, {MessageRole, "messageText"},
          {FilenameRole, "filename"}, {StatusCodeRole, "statusCode"}};
}

void PackIssueModel::setItems(QVector<Item> items) {
  beginResetModel();
  items_ = std::move(items);
  endResetModel();
  emit countChanged();  // 行重置已让委托重取；count 派生属性单独通知一次
}

void PackIssueModel::clear() {
  if (items_.isEmpty()) return;
  beginResetModel();
  items_.clear();
  endResetModel();
  emit countChanged();
}

PackIssueModel::Item PackIssueModel::itemAt(int row) const {
  return row >= 0 && row < items_.size() ? items_.at(row) : Item{};
}

int PackIssueModel::rowForKey(const QString& key) const {
  if (key.isEmpty()) return -1;
  for (int row = 0; row < items_.size(); ++row) if (items_[row].row_key == key) return row;
  return -1;
}

}  // namespace vocalis::app
