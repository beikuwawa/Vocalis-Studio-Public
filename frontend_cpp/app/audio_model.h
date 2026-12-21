// 音频页条目模型（M3）：QAbstractListModel + 精确角色类型。
//
// 纪律（docs/frontend_qml.md §3）：委托用 `required property <精确类型>`，不给
// `var`；派生文案（副标题、错误色）在这里算成角色，别让 QML 每次求值。
// 列表是**扁平**的（P1-5：不做树），QML 侧 `reuseItems: true`（调研 §12.2：
// 默认关，长列表必须显式开，前提是委托无状态——我们的委托全是 required property）。
#pragma once

#include <QAbstractListModel>
#include <QString>
#include <QVector>

namespace vocalis::app {

class I18nCatalog;

class AudioItemModel : public QAbstractListModel {
  Q_OBJECT
  Q_PROPERTY(int count READ count NOTIFY countChanged)
  Q_PROPERTY(bool empty READ empty NOTIFY countChanged)

 public:
  enum Role {
    ItemIdRole = Qt::UserRole + 1,
    LabelRole,
    SecondaryRole,     // 「有音频 / 待生成」这类派生文案
    HasAudioRole,
  };

  struct Item {
    QString item_id;
    QString label;
    QString text;
    QString group;
    bool has_audio = false;
  };

  explicit AudioItemModel(I18nCatalog* i18n, QObject* parent = nullptr);

  int rowCount(const QModelIndex& parent = QModelIndex()) const override;
  QVariant data(const QModelIndex& index, int role) const override;
  QHash<int, QByteArray> roleNames() const override;

  int count() const { return items_.size(); }
  bool empty() const { return items_.isEmpty(); }

  void setItems(QVector<Item> items);
  void clear();

  // 自检/钉用：按 id 找行号（-1 = 不存在）。
  int rowForId(const QString& item_id) const;
  QString idAt(int row) const;
  QString labelAt(int row) const;
  bool hasAudioAt(int row) const;

 signals:
  void countChanged();

 private:
  QVector<Item> items_;
  I18nCatalog* i18n_ = nullptr;  // 目录派生角色（audio.pending）；语言切换发 dataChanged
};

}  // namespace vocalis::app
