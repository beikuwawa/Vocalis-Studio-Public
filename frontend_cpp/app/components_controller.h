// 组件概览控制器（M5-A）：`components.overview` 的唯一入口，只读。
//
// 安装/更新/卸载不在这里：那会下载大组件、动运行环境，仍属 Widgets 安装器
// （AGENTS 红线「不升级 GSV／ASR 环境」）。本控制器只转述后端算出来的真实状态。
#pragma once

#include <QAbstractListModel>
#include <QHash>
#include <QObject>
#include <QString>

#include "app/service_client.h"

namespace vocalis::app {

class I18nCatalog;

class ComponentModel : public QAbstractListModel {
  Q_OBJECT
  Q_PROPERTY(int count READ count NOTIFY countChanged)

 public:
  enum Role {
    IdRole = Qt::UserRole + 1,
    NameRole,
    StateRole,
    StateLabelRole,
    VersionRole,
    PathRole,
    DetailRole,
    ReadyRole,
    SizeRole,
  };
  struct Item {
    QString tool_id;
    QString name;
    QString state;
    QString state_label;
    QString version;
    QString path;
    QString detail;
    bool ready = false;
    QString size;
  };

  explicit ComponentModel(QObject* parent = nullptr);
  int rowCount(const QModelIndex& parent = QModelIndex()) const override;
  QVariant data(const QModelIndex& index, int role) const override;
  QHash<int, QByteArray> roleNames() const override;
  int count() const { return items_.size(); }
  void setItems(QVector<Item> items);

 signals:
  void countChanged();

 private:
  QVector<Item> items_;
};

class ComponentsController : public QObject {
  Q_OBJECT
  Q_PROPERTY(ComponentModel* items READ items CONSTANT)
  Q_PROPERTY(bool loaded READ loaded NOTIFY stateChanged)
  Q_PROPERTY(bool busy READ busy NOTIFY stateChanged)
  Q_PROPERTY(QString errorLabel READ errorLabel NOTIFY stateChanged)
  Q_PROPERTY(bool toolsUsageBusy READ toolsUsageBusy NOTIFY stateChanged)
  Q_PROPERTY(bool projectUsageBusy READ projectUsageBusy NOTIFY stateChanged)
  Q_PROPERTY(QString toolsStatus READ toolsStatus NOTIFY stateChanged)
  Q_PROPERTY(QString projectStatus READ projectStatus NOTIFY stateChanged)
  Q_PROPERTY(QStringList projectOptions READ projectOptions NOTIFY stateChanged)
  Q_PROPERTY(int projectIndex READ projectIndex NOTIFY stateChanged)
  Q_PROPERTY(QString projectPath READ projectPath NOTIFY stateChanged)
  Q_PROPERTY(QVariantList modelRows READ modelRows NOTIFY stateChanged)
  Q_PROPERTY(QVariantMap batchRecommendations READ batchRecommendations NOTIFY stateChanged)

 public:
  ComponentsController(ServiceClient* client, I18nCatalog* i18n, QObject* parent = nullptr);

  ComponentModel* items() { return &items_; }
  bool loaded() const { return loaded_; }
  bool busy() const { return busy_; }
  QString errorLabel() const;
  bool toolsUsageBusy() const { return tools_usage_busy_; }
  bool projectUsageBusy() const { return project_usage_busy_; }
  QString toolsStatus() const;
  QString projectStatus() const;
  QStringList projectOptions() const;
  int projectIndex() const { return project_index_; }
  QString projectPath() const;
  QVariantList modelRows() const;
  QVariantMap batchRecommendations() const;

  Q_INVOKABLE void reload();
  Q_INVOKABLE void setActive(bool active);
  Q_INVOKABLE void refreshTools(bool force = true);
  Q_INVOKABLE void selectProject(int index);
  Q_INVOKABLE void measureProject(bool force = true);
  Q_INVOKABLE void cancelProject();
  Q_INVOKABLE QString label(const QString& key) const;

  // 测试用：直接应用一份投影。
  void applyOverview(const QVariantMap& payload);
  void applyUsageEvent(const QString& op, const QVariantMap& payload);

 signals:
  void stateChanged();

 private:
  static QString stateKey(const QString& state);
  QString sizeLabel(const QVariantMap& row) const;
  QString bytesLabel(const QVariant& value) const;
  void loadProjects(bool measure);
  void beginProjectMeasurement(bool force);
  void cancelUsage(const QString& kind);

  ServiceClient* client_ = nullptr;
  I18nCatalog* i18n_ = nullptr;
  ComponentModel items_;
  bool loaded_ = false;
  bool busy_ = false;
  bool overview_stale_ = false;
  quint64 overview_revision_ = 0;
  QString error_code_;
  QString error_detail_;
  bool active_ = false;
  bool tools_usage_busy_ = false;
  bool project_usage_busy_ = false;
  bool pending_project_measurement_ = false;
  bool pending_project_force_ = false;
  quint64 request_counter_ = 0;
  QString tools_request_id_;
  QString project_request_id_;
  QVariantMap overview_;
  QHash<QString, QVariantMap> tools_measurements_;
  QVariantList project_entries_;
  int project_index_ = 0;
  QVariantMap project_measurement_;
  QString tools_status_key_;
  QString project_status_key_;
  QString project_error_;
};

}  // namespace vocalis::app
