// 作者适配的小模型集合（M4 B6）：选项勾选 + 样音清单。
//
// 纪律同 audio_model（docs/frontend_qml.md §3）：精确角色类型、委托 required
// property；状态改写只走控制器（QML 不直接 setData），模型发 dataChanged 回写。
// 语言/标签用「切换芯片」呈现（按钮态由模型驱动），不用 CheckBox 绑定——
// CheckBox 的点击内赋值会打断 checked 绑定，而模型回写需要绑定活着。
#pragma once

#include <QAbstractListModel>
#include <QString>
#include <QVector>

namespace vocalis::app {

class AuthorOptionModel : public QAbstractListModel {
  Q_OBJECT
  Q_PROPERTY(int count READ count NOTIFY countChanged)
  Q_PROPERTY(int checkedCount READ checkedCount NOTIFY countChanged)

 public:
  enum Role {
    KeyRole = Qt::UserRole + 1,
    LabelRole,
    CheckedRole,
  };

  struct Item {
    QString key;
    QString label;
    bool checked = false;
  };

  explicit AuthorOptionModel(QObject* parent = nullptr);

  int rowCount(const QModelIndex& parent = QModelIndex()) const override;
  QVariant data(const QModelIndex& index, int role) const override;
  QHash<int, QByteArray> roleNames() const override;

  int count() const { return items_.size(); }
  int checkedCount() const;

  void setItems(QVector<Item> items);
  // 勾选翻转（控制器调用）；语言侧「最多 3 项」的门也在控制器。
  void setChecked(int row, bool checked);
  void setCheckedKeys(const QStringList& keys);
  QStringList checkedKeys() const;

 signals:
  void countChanged();

 private:
  QVector<Item> items_;
};

class AuthorMediaModel : public QAbstractListModel {
  Q_OBJECT
  Q_PROPERTY(int count READ count NOTIFY countChanged)

 public:
  enum Role {
    ItemIdRole = Qt::UserRole + 1,
    DisplayNameRole,   // 槽位名（样音 1 / 后端 display_name）
    SourceNameRole,    // 已保存素材名或当前选择文件名
    SavedRole,         // 该槽位是否已有已保存素材
    SelectedRole,      // 是否有未保存的本地选择（含 path）
  };

  struct Item {
    QString id;
    QString display_name;
    QString source_name;    // 已保存素材名（后端 source_name）
    QString source_file;    // 已保存素材相对路径（info 行原样回传）
    QString ext;            // 已保存素材格式
    QString selected_path;  // 未保存的本地文件选择（空 = 无）
    bool saved = false;
  };

  explicit AuthorMediaModel(QObject* parent = nullptr);

  int rowCount(const QModelIndex& parent = QModelIndex()) const override;
  QVariant data(const QModelIndex& index, int role) const override;
  QHash<int, QByteArray> roleNames() const override;

  int count() const { return items_.size(); }

  void setItems(QVector<Item> items);
  void appendItem(const Item& item);
  void removeAt(int row);
  void setSelected(int row, const QString& path);
  void clearSelected(int row);
  // 组装 media_inputs：{id: 本地路径}（只含有未保存选择的行）。
  QVariantMap selectedPaths() const;
  // info 行投影（id/display_name/source_name/source_file/ext 原样回传给后端）。
  QVariantList rows() const;
  const Item* itemAt(int row) const;
  Item itemCopy(int row) const;

 signals:
  void countChanged();

 private:
  QVector<Item> items_;
};

}  // namespace vocalis::app
