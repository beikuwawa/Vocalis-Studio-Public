// 手动调整控制器（2026-11-04）：原 `voicepack_ui/manual_export_dialog.py` 的数据面。
//
// 面板只做绑定：失败清单、逐条增益/峰值限制、试听、响度例外确认、重新导出。
// 真活全在服务侧 `tools.manual.*`（`manual_ops.py`，复用 AudioExportCoordinator）：
// 预览/导出都是作业，进度与结果走 `tools.manual.state` 事件。
//
// 与旧对话框的差异只有一处（任务书 D.0.1 之外的必要调整）：覆盖确认不弹
// QMessageBox，改成「先问 targets，冲突时同窗确认，再带 replace_existing 重发」。
#pragma once

#include <QAbstractListModel>
#include <QObject>
#include <QString>
#include <QStringList>
#include <QVector>

#include "app/playback_controller.h"
#include "app/service_client.h"

namespace vocalis::app {

class I18nCatalog;

class ManualFailureModel : public QAbstractListModel {
  Q_OBJECT
  Q_PROPERTY(int count READ count NOTIFY countChanged)

 public:
  enum Role {
    FailureIdRole = Qt::UserRole + 1,
    FilenameRole,
    CategoryRole,
    StatusRole,
    ErrorRole,
    RemediableRole,
    DurationRole,
    TextRole,
  };
  struct Item {
    QString failure_id;
    QString filename;
    QString category;
    QString status;
    QString error;
    QVariant source_duration;
    bool remediable = true;
    QString duration;   // 时长列：服务端投影，C++ 只做透传，不在 QML 拼数值
    QString text;
  };

  explicit ManualFailureModel(QObject* parent = nullptr);
  int rowCount(const QModelIndex& parent = QModelIndex()) const override;
  QVariant data(const QModelIndex& index, int role) const override;
  QHash<int, QByteArray> roleNames() const override;
  int count() const { return items_.size(); }
  QString failureIdAt(int row) const;
  bool remediableAt(int row) const;
  void setItems(QVector<Item> items);
  void setDisplayContext(I18nCatalog* i18n, bool prepare);
  void retranslate();

 signals:
  void countChanged();

 private:
  QVector<Item> items_;
  I18nCatalog* i18n_ = nullptr;
  bool prepare_ = false;
};

class ManualExportController : public QObject {
  Q_OBJECT
  Q_PROPERTY(ManualFailureModel* items READ items CONSTANT)
  // 试听复用一个独立播放器（不借用标注页那份，避免互相打断）。
  Q_PROPERTY(PlaybackController* player READ player CONSTANT)
  Q_PROPERTY(bool hasProject READ hasProject NOTIFY stateChanged)
  Q_PROPERTY(bool loaded READ loaded NOTIFY stateChanged)
  Q_PROPERTY(bool busy READ busy NOTIFY stateChanged)
  Q_PROPERTY(QString summary READ summary NOTIFY stateChanged)
  Q_PROPERTY(QString errorLabel READ errorLabel NOTIFY stateChanged)

  Q_PROPERTY(int selected READ selected NOTIFY stateChanged)
  Q_PROPERTY(QString detailFilename READ detailFilename NOTIFY stateChanged)
  Q_PROPERTY(QString detailText READ detailText NOTIFY stateChanged)
  Q_PROPERTY(QString detailError READ detailError NOTIFY stateChanged)
  Q_PROPERTY(QString detailRawError READ detailRawError NOTIFY stateChanged)
  Q_PROPERTY(QString detailDestination READ detailDestination NOTIFY stateChanged)
  Q_PROPERTY(QString settingsText READ settingsText NOTIFY stateChanged)

  Q_PROPERTY(double gain READ gain WRITE setGain NOTIFY paramsChanged)
  // 滑条用比例（0..1）交互，换算留在 C++（QML 零算术纪律）。
  Q_PROPERTY(qreal gainRatio READ gainRatio NOTIFY paramsChanged)
  Q_PROPERTY(bool limiter READ limiter WRITE setLimiter NOTIFY paramsChanged)
  Q_PROPERTY(bool paramsValid READ paramsValid NOTIFY paramsChanged)

  Q_PROPERTY(bool previewReady READ previewReady NOTIFY stateChanged)
  Q_PROPERTY(QString previewPath READ previewPath NOTIFY stateChanged)
  Q_PROPERTY(QString previewStateText READ previewStateText NOTIFY stateChanged)
  // 响度例外：met / unmeasurable / target_unmet / ""（未试听）
  Q_PROPERTY(QString loudnessStatus READ loudnessStatus NOTIFY stateChanged)
  // 实测数值：服务在 preview_ready 里就回了（integrated_lufs / true_peak_dbtp /
  // requested_gain_db / limiter_enabled），之前只取了响度状态一项，其余全丢。
  Q_PROPERTY(QString measurementText READ measurementText NOTIFY stateChanged)
  Q_PROPERTY(bool selectedRemediable READ selectedRemediable NOTIFY stateChanged)
  Q_PROPERTY(bool needsException READ needsException NOTIFY stateChanged)

  Q_PROPERTY(QString jobPhase READ jobPhase NOTIFY stateChanged)
  Q_PROPERTY(double progress READ progress NOTIFY stateChanged)
  Q_PROPERTY(QString jobStage READ jobStage NOTIFY stateChanged)
  Q_PROPERTY(int exportedCount READ exportedCount NOTIFY stateChanged)
  Q_PROPERTY(QStringList failures READ failures NOTIFY stateChanged)
  Q_PROPERTY(bool canExport READ canExport NOTIFY stateChanged)
  // 任务 D · M3：面板双模式（导出失败项 / 音轨准备）。purpose 由服务侧筛选
  // 失败清单，prepare 模式确认进音轨、不写正式导出目录。
  Q_PROPERTY(int purposeIndex READ purposeIndex NOTIFY stateChanged)
  Q_PROPERTY(bool prepareMode READ prepareMode NOTIFY stateChanged)
  Q_PROPERTY(QStringList purposeLabels READ purposeLabels NOTIFY stateChanged)
  // 任务 D · M4：对比播放与预览 SHA 校验、params.set 回执。
  Q_PROPERTY(QString previewSha256 READ previewSha256 NOTIFY stateChanged)
  Q_PROPERTY(QString sourceSha256 READ sourceSha256 NOTIFY stateChanged)
  Q_PROPERTY(QString sourcePath READ sourcePath NOTIFY stateChanged)
  Q_PROPERTY(QString paramsHash READ paramsHash NOTIFY stateChanged)
  Q_PROPERTY(QString processingIdentity READ processingIdentity NOTIFY stateChanged)
  Q_PROPERTY(bool preparationContext READ preparationContext NOTIFY stateChanged)

 public:
  ManualExportController(ServiceClient* client, I18nCatalog* i18n, QObject* parent = nullptr);

  ManualFailureModel* items() { return &items_; }
  PlaybackController* player() { return &player_; }
  bool hasProject() const { return has_project_; }
  bool loaded() const { return loaded_; }
  bool busy() const { return busy_; }
  QString summary() const;
  QString errorLabel() const;

  int selected() const { return selected_; }
  QString detailFilename() const { return detail_filename_; }
  QString detailText() const { return detail_text_; }
  QString detailError() const;
  QString detailRawError() const { return detail_error_; }
  QString detailDestination() const { return detail_destination_; }
  QString settingsText() const { return settings_text_; }

  double gain() const { return gain_; }
  bool limiter() const { return limiter_; }
  bool paramsValid() const { return !detail_filename_.isEmpty(); }

  bool previewReady() const { return preview_ready_; }
  QString previewPath() const { return preview_path_; }
  QString previewStateText() const;
  QString loudnessStatus() const { return loudness_status_; }
  QString measurementText() const;
  bool selectedRemediable() const {
    return items_.remediableAt(selected_) || selected_ < 0;
  }
  bool needsException() const {
    return loudness_status_ == QLatin1String("unmeasurable")
           || loudness_status_ == QLatin1String("target_unmet");
  }

  QString jobPhase() const { return job_phase_; }
  double progress() const { return progress_; }
  QString jobStage() const { return job_stage_; }
  int exportedCount() const { return exported_count_; }
  QStringList failures() const { return failures_; }
  bool canExport() const {
    return preview_ready_ && !busy_ && selected_ >= 0 && selectedRemediable();
  }

  void setGain(double value);
  qreal gainRatio() const;
  Q_INVOKABLE void setGainFromRatio(qreal ratio);
  void setLimiter(bool value);

  int purposeIndex() const { return purpose_index_; }
  bool prepareMode() const { return purpose_index_ == 1; }
  QString purpose() const {
    return prepareMode() ? QStringLiteral("prepare") : QStringLiteral("export");
  }
  QStringList purposeLabels() const;
  Q_INVOKABLE void setPurpose(int index);
  QString previewSha256() const { return preview_sha256_; }
  QString sourceSha256() const { return source_sha256_; }
  QString sourcePath() const { return source_path_; }
  QString paramsHash() const { return params_hash_; }
  QString processingIdentity() const { return processing_identity_; }
  Q_INVOKABLE void playSource();
  Q_INVOKABLE void playPreview();

  Q_INVOKABLE void reload();
  Q_INVOKABLE void select(int row);
  Q_INVOKABLE void previewStart();
  Q_INVOKABLE void exportStart(bool exceptionConfirmed, bool replaceExisting);
  Q_INVOKABLE void confirmException();
  Q_INVOKABLE void cancel();
  // 覆盖前先问：冲突时面板出确认条，确认后再带 replaceExisting 重发。
  Q_INVOKABLE void requestExport(bool exceptionConfirmed);
  Q_INVOKABLE bool pendingException() const;
  bool preparationContext() const { return !context_.isEmpty(); }
  bool openPreparation(const QVariantMap& context);
  Q_INVOKABLE void dismissPreparation();

  void applyList(const QVariantMap& payload);
  void applyDetails(const QVariantMap& payload);
  void applyEvent(const QVariantMap& payload);

 signals:
  void stateChanged();
  void paramsChanged();
  // 导出目标冲突：面板据此显示同窗确认条（不是 QMessageBox）。
  void targetConflict(QString target);
  void openRequested();
  void preparationReady(QVariantMap identity);
  void preparationClosed();

 private:
  void request(const QString& op, const QVariantMap& payload, bool busyGate = true);
  void send(const QString& op, const QVariantMap& payload, ServiceClient::PackReply callback);
  bool acceptsContext(const QVariantMap& payload) const;
  void resetDisplay();
  void pushParams();
  bool shaMatches(const QString& path, const QString& expected) const;
  void setError(const QString& code, const QVariantMap& params);
  void clearError();

  ServiceClient* client_ = nullptr;
  I18nCatalog* i18n_ = nullptr;
  ManualFailureModel items_;
  PlaybackController player_;
  bool has_project_ = false;
  bool loaded_ = false;
  bool busy_ = false;
  QString error_code_;
  QString error_detail_;
  QVariantMap error_params_;
  int total_ = 0;

  int selected_ = -1;
  QString detail_filename_;
  QString detail_text_;
  QString detail_error_;
  QString detail_category_;
  QVariant detail_duration_;
  QString detail_destination_;
  QString settings_text_;

  double gain_ = 0.0;
  bool limiter_ = false;

  bool preview_ready_ = false;
  QString preview_path_;
  QString loudness_status_;
  bool preview_accepted_ = false;
  double measured_lufs_ = 0.0;
  double measured_peak_ = 0.0;
  double measured_gain_ = 0.0;
  bool measured_limiter_ = false;
  bool measured_valid_ = false;

  QString job_phase_;
  bool pending_exception_ = false;
  double progress_ = 0.0;
  QString job_stage_;
  int exported_count_ = 0;
  QStringList failures_;
  int purpose_index_ = 0;   // 0=export 1=prepare
  QString preview_sha256_;
  QString source_sha256_;
  QString source_path_;
  QString params_hash_;
  QString processing_identity_;
  QVariantMap context_;
  quint64 context_epoch_ = 0;
};

}  // namespace vocalis::app
