// 02 数据集格式化控制器（M5.3）：flow.dataset.inspect + task.submit(dataset_all)。
//
// 六联检/质量行不在这里重复：页面直接绑 `Shell.training.checks`（同一份
// train.check.* 结果，两个页共用一个执行者）。本控制器只管产物投影与格式化提交。
#pragma once

#include <QAbstractListModel>
#include <QHash>
#include <QObject>
#include <QString>
#include <QStringList>
#include <QVariantList>
#include <QVariantMap>

#include <functional>

#include "app/service_client.h"

namespace vocalis::app {

class I18nCatalog;

class DatasetArtifactModel : public QAbstractListModel {
  Q_OBJECT
  Q_PROPERTY(int count READ count NOTIFY countChanged)

 public:
  enum Role { NameRole = Qt::UserRole + 1, CountRole, SizeRole };
  struct Item {
    QString name;
    QString count;
    QString size;
  };

  explicit DatasetArtifactModel(QObject* parent = nullptr);
  int rowCount(const QModelIndex& parent = QModelIndex()) const override;
  QVariant data(const QModelIndex& index, int role) const override;
  QHash<int, QByteArray> roleNames() const override;
  int count() const { return items_.size(); }
  int itemCount() const { return items_.size(); }
  QString rowSizeLabel(int row) const { return row >= 0 && row < items_.size() ? items_.at(row).size : QString(); }
  void setItems(QVector<Item> items);

 signals:
  void countChanged();

 private:
  QVector<Item> items_;
};

class DatasetController : public QObject {
  Q_OBJECT
  Q_PROPERTY(DatasetArtifactModel* artifacts READ artifacts CONSTANT)
  Q_PROPERTY(QStringList logLines READ logLines NOTIFY snapshotChanged)
  Q_PROPERTY(bool hasSession READ hasSession NOTIFY stateChanged)
  // 页头身份行：项目名 · 说话人可读名（与 01/04 页同口径）。
  Q_PROPERTY(QString projectLabel READ projectLabel NOTIFY snapshotChanged)
  Q_PROPERTY(bool empty READ empty NOTIFY snapshotChanged)

  Q_PROPERTY(QString version READ version NOTIFY snapshotChanged)
  Q_PROPERTY(QString datasetId READ datasetId NOTIFY snapshotChanged)
  Q_PROPERTY(QString datasetPathLabel READ datasetPathLabel NOTIFY snapshotChanged)
  Q_PROPERTY(QString datasetPath READ datasetPath NOTIFY snapshotChanged)

  // 1A/1B/1C 子步骤（三行固定，逐值绑页面）
  Q_PROPERTY(QString step1aCount READ step1aCount NOTIFY snapshotChanged)
  Q_PROPERTY(bool step1aValidated READ step1aValidated NOTIFY snapshotChanged)
  Q_PROPERTY(QString step1bCount READ step1bCount NOTIFY snapshotChanged)
  Q_PROPERTY(bool step1bValidated READ step1bValidated NOTIFY snapshotChanged)
  Q_PROPERTY(QString step1cCount READ step1cCount NOTIFY snapshotChanged)
  Q_PROPERTY(bool step1cValidated READ step1cValidated NOTIFY snapshotChanged)

  Q_PROPERTY(QString mainValue READ mainValue NOTIFY snapshotChanged)
  Q_PROPERTY(QString metaLabel READ metaLabel NOTIFY snapshotChanged)
  Q_PROPERTY(bool ready READ ready NOTIFY snapshotChanged)
  Q_PROPERTY(bool annotationReady READ annotationReady NOTIFY snapshotChanged)

  Q_PROPERTY(QString taskStatus READ taskStatus NOTIFY taskChanged)
  Q_PROPERTY(qreal taskProgress READ taskProgress NOTIFY taskChanged)
  Q_PROPERTY(int taskSegments READ taskSegments NOTIFY taskChanged)
  Q_PROPERTY(bool taskActive READ taskActive NOTIFY taskChanged)
  Q_PROPERTY(bool canFormat READ canFormat NOTIFY taskChanged)
  Q_PROPERTY(bool busy READ busy NOTIFY taskChanged)

  Q_PROPERTY(QString stageValue READ stageValue NOTIFY snapshotChanged)
  Q_PROPERTY(QString stageMeta READ stageMeta NOTIFY snapshotChanged)
  Q_PROPERTY(int stageState READ stageState NOTIFY taskChanged)

  Q_PROPERTY(QString errorLabel READ errorLabel NOTIFY stateChanged)
  Q_PROPERTY(QString errorText READ errorText NOTIFY stateChanged)

 public:
  DatasetController(ServiceClient* client, I18nCatalog* i18n, QObject* parent = nullptr);

  DatasetArtifactModel* artifacts() { return &artifacts_; }
  QStringList logLines() const { return log_lines_; }
  bool hasSession() const { return has_session_; }
  bool empty() const { return dataset_id_.isEmpty(); }
  QString version() const { return version_; }
  QString datasetId() const { return dataset_id_; }
  QString projectLabel() const { return project_label_; }
  QString datasetPathLabel() const { return dataset_path_label_; }
  QString datasetPath() const { return dataset_path_; }
  QString step1aCount() const { return step_count(0); }
  bool step1aValidated() const { return step_validated(0); }
  QString step1bCount() const { return step_count(1); }
  bool step1bValidated() const { return step_validated(1); }
  QString step1cCount() const { return step_count(2); }
  bool step1cValidated() const { return step_validated(2); }
  QString mainValue() const { return main_value_; }
  QString metaLabel() const { return meta_label_; }
  bool ready() const { return ready_; }
  bool annotationReady() const { return annotation_ready_; }
  QString taskStatus() const { return task_status_; }
  qreal taskProgress() const { return task_progress_; }
  int taskSegments() const;
  bool taskActive() const { return task_active_; }
  bool canFormat() const;
  bool busy() const { return busy_; }
  QString stageValue() const { return stage_value_; }
  QString stageMeta() const { return stage_meta_; }
  int stageState() const;
  QString errorLabel() const;
  QString errorText() const { return error_text_; }

  void setActive(bool active);
  void bindCanvasSpeaker(const QString& speaker);
  bool active() const { return active_; }

  Q_INVOKABLE void reload();
  Q_INVOKABLE void runFormat();
  Q_INVOKABLE QString label(const QString& key) const;

  void applyEvent(const QString& op, const QVariantMap& payload);
  void applySnapshot(const QVariantMap& payload);

 signals:
  void snapshotChanged();
  void taskChanged();
  void stateChanged();

 private:
  void request(const QString& op, const QVariantMap& payload,
               std::function<void(bool, const QVariantMap&, const QString&,
                                  const QVariantMap&)> cb);
  void ensureSessionThen(std::function<void()> load);
  void load();
  QString step_count(int index) const;
  bool step_validated(int index) const;
  void applyTask(const QVariantMap& task);
  void refreshStage();
  void setError(const QString& code, const QString& detail);

  ServiceClient* client_ = nullptr;
  I18nCatalog* i18n_ = nullptr;
  DatasetArtifactModel artifacts_;
  QStringList log_lines_;

  bool active_ = false;
  quint64 context_generation_ = 0;
  bool has_session_ = false;
  bool session_pending_ = false;
  QString session_path_;
  QString applied_path_;
  QString version_;
  QString speaker_id_;
  QString dataset_id_;
  QString project_label_;
  QString dataset_path_label_;
  QString dataset_path_;
  int step_counts_[3] = {0, 0, 0};
  bool step_valid_[3] = {false, false, false};
  QString main_value_;
  QString meta_label_;
  QString stage_value_;
  QString stage_meta_;
  bool ready_ = false;
  bool annotation_ready_ = false;

  QString task_id_;
  QString task_status_;
  qreal task_progress_ = 0.0;
  bool task_active_ = false;
  bool busy_ = false;

  bool loaded_ = false;
  QString error_code_;
  QString error_text_;
};

}  // namespace vocalis::app
