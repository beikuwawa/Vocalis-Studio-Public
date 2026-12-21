// 校对打包问题列表模型（M4 B5）：QAbstractListModel + 精确角色类型。
//
// 纪律同 audio_model（docs/frontend_qml.md §3）：委托用 `required property <精确
// 类型>`；状态文案在 C++ 侧按三语目录渲染成角色，QML 不拼字符串、不做映射。
// 列表是只读投影：项目校对页按审计签名读取有界分页，不重扫文件。
#pragma once

#include <QAbstractListModel>
#include <QString>
#include <QVector>

namespace vocalis::app {

class I18nCatalog;

class PackIssueModel : public QAbstractListModel {
  Q_OBJECT
  Q_PROPERTY(int count READ count NOTIFY countChanged)
  Q_PROPERTY(bool empty READ empty NOTIFY countChanged)

 public:
  enum Role {
    StatusRole = Qt::UserRole + 1,  // 已渲染的状态文案（本地化）
    TriggerRole,                    // 触发 / 文件名
    DetailRole,                     // 期望路径与当前文件的合并展示
    RowKeyRole, CategoryRole, MessageRole, FilenameRole, StatusCodeRole,
  };

  struct Item {
    QString status;      // 稳定状态码（missing/misplaced/…），渲染时才查目录
    QString trigger;
    QString expected_path;
    QString current_path;
    QString row_key;
    QString item_id;
    QString section;
    QString category;
    QString filename;
    QString message;
  };

  explicit PackIssueModel(I18nCatalog* i18n, QObject* parent = nullptr);

  int rowCount(const QModelIndex& parent = QModelIndex()) const override;
  QVariant data(const QModelIndex& index, int role) const override;
  QHash<int, QByteArray> roleNames() const override;

  int count() const { return items_.size(); }
  bool empty() const { return items_.isEmpty(); }

  void setItems(QVector<Item> items);
  void clear();
  Item itemAt(int row) const;
  int rowForKey(const QString& key) const;

 signals:
  void countChanged();

 private:
  QVector<Item> items_;
  I18nCatalog* i18n_ = nullptr;  // 切语言发 dataChanged（不移除行）
};

}  // namespace vocalis::app
