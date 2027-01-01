// 训练页控制器：快照、任务、损失、事件、草稿与提交。
//
// 语义来源：docs/ipc_protocol.md §6 的 train.* / task.* op 与事件，行为参照
// Widgets `training_workspace.py`。本仓纪律：
// - 所有派生字符串（标注摘要/进度/门文案）在 C++ 算，QML 只绑属性；
// - 写路径（草稿保存/检查/提交/取消）都走服务 op，客户端不拼请求体里的
//   profile/dataset 等冻结值；
// - 切语言即时重算（label() + 各 refresh* 助手）。
//
// 已知边界（docs/frontend_m4_training.md §5）：profile 20 字段编辑、数据集提交
// （dataset_*）、重试/续训、任务详情、标注流水线不在本批。
#pragma once

#include <QAbstractListModel>
#include <QHash>
#include <QPair>
#include <QObject>
#include <QString>
#include <QStringList>
#include <QTimer>
#include <QVariantList>
#include <QVariantMap>

#include <functional>

#include "app/service_client.h"

namespace vocalis::app {

class I18nCatalog;

class TrainingTaskModel : public QAbstractListModel {
  Q_OBJECT
  Q_PROPERTY(int count READ count NOTIFY countChanged)

 public:
  enum Role {
    TaskIdRole = Qt::UserRole + 1,
    KindRole,
    StatusRole,
    ProgressRole,
    ProgressLabelRole,
    ActiveRole,
    UpdatedRole,
  };

  struct Item {
    QString task_id;
    QString kind;          // 原始码（服务契约，gsv_task_contract.TaskKind）
    QString status;        // 原始码（TaskStatus）
    QString kind_label;    // 本地化展示（training.task.kind.<code>；未知码回退原码）
    QString status_label;  // 本地化展示（training.task.status.<code>）
    qreal progress = 0.0;
    QString progress_label;
    bool active = false;
    QString updated;
  };

  explicit TrainingTaskModel(QObject* parent = nullptr);
  int rowCount(const QModelIndex& parent = QModelIndex()) const override;
  QVariant data(const QModelIndex& index, int role) const override;
  QHash<int, QByteArray> roleNames() const override;
  int count() const { return items_.size(); }
  void setItems(QVector<Item> items);
  Item itemCopy(int row) const;

 signals:
  void countChanged();

 private:
  QVector<Item> items_;
};

class TrainingLossModel : public QAbstractListModel {
  Q_OBJECT
  Q_PROPERTY(int count READ count NOTIFY countChanged)
  Q_PROPERTY(QVariantList ratios READ ratios NOTIFY countChanged)
  // 保留服务返回的采样值，绘图和悬停共用同一序列。
  Q_PROPERTY(QVariantList series READ series NOTIFY countChanged)
  Q_PROPERTY(QStringList names READ names NOTIFY countChanged)
  Q_PROPERTY(QVariantList epochs READ epochs NOTIFY countChanged)
  Q_PROPERTY(QVariantList steps READ steps NOTIFY countChanged)

 public:
  enum Role { RatioRole = Qt::UserRole + 1 };
  explicit TrainingLossModel(QObject* parent = nullptr);
  int rowCount(const QModelIndex& parent = QModelIndex()) const override;
  QVariant data(const QModelIndex& index, int role) const override;
  QHash<int, QByteArray> roleNames() const override;
  int count() const { return ratios_.size(); }
  QVariantList ratios() const;
  QVariantList series() const { return series_; }
  QStringList names() const { return names_; }
  QVariantList epochs() const { return epochs_; }
  QVariantList steps() const { return steps_; }
  void setCoordinates(QVariantList epochs, QVariantList steps);
  void setRatios(QVector<qreal> ratios);
  void setSeries(QVector<QPair<QString, QVector<qreal>>> series, QStringList names,
                 const QVariantMap& sampleSteps = {}, const QVariantMap& sampleEpochs = {});

 signals:
  void countChanged();

 private:
  QVector<qreal> ratios_;
  QVariantList series_;
  QStringList names_;
  QVariantList epochs_, steps_;
};

class TrainingCheckModel : public QAbstractListModel {
  Q_OBJECT
  Q_PROPERTY(int count READ count NOTIFY countChanged)

 public:
  enum Role { KindRole = Qt::UserRole + 1, StateRole, DetailRole, StateKindRole };
  struct Item {
    QString kind;
    QString state;
    QString detail;
    int state_kind = 0;  // 0=未检 1=通过 2=有问题（驱动行点颜色）
  };
  explicit TrainingCheckModel(QObject* parent = nullptr);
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

// 训练参数（profile）可编辑投影：类型由服务侧回的值决定，QML 只出字符串与开关。
class TrainingProfileModel : public QAbstractListModel {
  Q_OBJECT
  Q_PROPERTY(int count READ count NOTIFY countChanged)

 public:
  enum Role { KeyRole = Qt::UserRole + 1, LabelRole, ValueRole, KindRole, DefaultRole };
  enum Kind { Text = 0, Integer, Number, Boolean };
  struct Item {
    QString key;
    QString label;
    QString value;
    Kind kind = Text;
    bool from_defaults = false;
  };

  explicit TrainingProfileModel(QObject* parent = nullptr);
  int rowCount(const QModelIndex& parent = QModelIndex()) const override;
  QVariant data(const QModelIndex& index, int role) const override;
  QHash<int, QByteArray> roleNames() const override;
  int count() const { return items_.size(); }
  void setItems(QVector<Item> items);
  Item itemCopy(int row) const;
  // 待写值同步到显示字段：QML 只绑 fieldValue，不开第二条显示通路。
  void setValueText(int row, const QString& value);

 signals:
  void countChanged();

 private:
  QVector<Item> items_;
};

class TrainingController : public QObject {
  Q_OBJECT
  Q_PROPERTY(bool hasSession READ hasSession NOTIFY snapshotChanged)
  Q_PROPERTY(bool productionReady READ productionReady NOTIFY productionReadyChanged)
  Q_PROPERTY(QString projectName READ projectName NOTIFY snapshotChanged)
  Q_PROPERTY(QString projectMeta READ projectMeta NOTIFY snapshotChanged)
  Q_PROPERTY(QString speakerLabel READ speakerLabel NOTIFY snapshotChanged)
  Q_PROPERTY(QString currentSpeakerId READ currentSpeakerId NOTIFY snapshotChanged)
  Q_PROPERTY(QString versionLabel READ versionLabel NOTIFY snapshotChanged)
  Q_PROPERTY(QStringList speakerLabels READ speakerLabels NOTIFY snapshotChanged)
  Q_PROPERTY(int speakerIndex READ speakerIndex NOTIFY snapshotChanged)
  Q_PROPERTY(QStringList versionLabels READ versionLabels NOTIFY snapshotChanged)
  Q_PROPERTY(int versionIndex READ versionIndex NOTIFY snapshotChanged)
  Q_PROPERTY(QString annotationText READ annotationText NOTIFY snapshotChanged)
  Q_PROPERTY(QString deviceText READ deviceText NOTIFY snapshotChanged)
  Q_PROPERTY(QStringList deviceOptions READ deviceOptions NOTIFY profileChanged)
  Q_PROPERTY(int deviceIndex READ deviceIndex NOTIFY profileChanged)
  Q_PROPERTY(QStringList datasetOptions READ datasetOptions NOTIFY profileChanged)
  Q_PROPERTY(int datasetIndex READ datasetIndex NOTIFY profileChanged)
  Q_PROPERTY(QString detailFolder READ detailFolder NOTIFY detailChanged)
  Q_PROPERTY(int detailOutputCount READ detailOutputCount NOTIFY detailChanged)
  Q_PROPERTY(QString gateText READ gateText NOTIFY snapshotChanged)
  Q_PROPERTY(TrainingTaskModel* tasks READ tasks CONSTANT)
  Q_PROPERTY(int selectedTask READ selectedTask NOTIFY selectionChanged)
  Q_PROPERTY(QString selectedTaskProgressLabel READ selectedTaskProgressLabel NOTIFY selectionChanged)
  Q_PROPERTY(QString selectedTaskKind READ selectedTaskKind NOTIFY selectionChanged)
  Q_PROPERTY(QString selectedTaskStatus READ selectedTaskStatus NOTIFY selectionChanged)
  Q_PROPERTY(qreal selectedTaskProgress READ selectedTaskProgress NOTIFY selectionChanged)
  Q_PROPERTY(int selectedTaskSegments READ selectedTaskSegments NOTIFY selectionChanged)
  Q_PROPERTY(bool selectedTaskActive READ selectedTaskActive NOTIFY selectionChanged)
  Q_PROPERTY(QString selectedTaskId READ selectedTaskId NOTIFY selectionChanged)
  Q_PROPERTY(QString selectedTaskRawKind READ selectedTaskRawKind NOTIFY selectionChanged)
  Q_PROPERTY(bool progressExpanded READ progressExpanded WRITE setProgressExpanded NOTIFY selectionChanged)
  Q_PROPERTY(QVariantMap progressSnapshot READ progressSnapshot NOTIFY selectionChanged)
  Q_PROPERTY(QVariantMap weightsSnapshot READ weightsSnapshot NOTIFY weightsChanged)
  Q_PROPERTY(QVariantMap weightPolicy READ weightPolicy NOTIFY profileChanged)
  // ---- 选中任务详情（task.detail：日志只回路径+大小，尾部由 C++ 读）----
  Q_PROPERTY(QString detailStage READ detailStage NOTIFY detailChanged)
  Q_PROPERTY(QString detailMessage READ detailMessage NOTIFY detailChanged)
  Q_PROPERTY(QString detailError READ detailError NOTIFY detailChanged)
  Q_PROPERTY(QString detailCurrentFile READ detailCurrentFile NOTIFY detailChanged)
  Q_PROPERTY(QString detailStats READ detailStats NOTIFY detailChanged)
  Q_PROPERTY(QStringList detailLogTail READ detailLogTail NOTIFY detailChanged)
  Q_PROPERTY(bool canRetry READ canRetry NOTIFY detailChanged)
  Q_PROPERTY(bool canResume READ canResume NOTIFY detailChanged)
  Q_PROPERTY(bool canReverify READ canReverify NOTIFY detailChanged)
  Q_PROPERTY(bool confirmRequired READ confirmRequired NOTIFY detailChanged)
  Q_PROPERTY(QString confirmText READ confirmText NOTIFY detailChanged)

  // ---- 训练参数（train.draft.get 的 profile + 可编辑回写）----
  Q_PROPERTY(TrainingProfileModel* profile READ profile CONSTANT)
  Q_PROPERTY(QVariantList profileRows READ profileRows NOTIFY profileChanged)
  Q_PROPERTY(bool profileDirty READ profileDirty NOTIFY profileChanged)
  Q_PROPERTY(bool canSaveProfile READ canSaveProfile NOTIFY profileChanged)
  Q_PROPERTY(QString profileVersion READ profileVersion NOTIFY profileChanged)
  Q_PROPERTY(QString profileBatchHint READ profileBatchHint NOTIFY profileChanged)
  Q_PROPERTY(TrainingLossModel* loss READ loss CONSTANT)
  Q_PROPERTY(QVariantMap lossCharts READ lossCharts NOTIFY lossChartsChanged)
  Q_PROPERTY(QString lossText READ lossText NOTIFY selectionChanged)
  Q_PROPERTY(QString lossTaskKind READ lossTaskKind NOTIFY selectionChanged)
  Q_PROPERTY(QString lossTaskId READ lossTaskId NOTIFY selectionChanged)
  Q_PROPERTY(bool lossReady READ lossReady NOTIFY selectionChanged)
  Q_PROPERTY(bool lossPolling READ lossPolling NOTIFY selectionChanged)
  Q_PROPERTY(QString lossPlaceholder READ lossPlaceholder NOTIFY selectionChanged)
  Q_PROPERTY(QVariantList lossLatest READ lossLatest NOTIFY selectionChanged)
  Q_PROPERTY(QString lossStepText READ lossStepText NOTIFY selectionChanged)
  Q_PROPERTY(QString lossEpochText READ lossEpochText NOTIFY selectionChanged)
  Q_PROPERTY(QString lossColumnsHint READ lossColumnsHint NOTIFY selectionChanged)
  Q_PROPERTY(QString statusLabel READ statusLabel NOTIFY stateChanged)
  Q_PROPERTY(QString errorLabel READ errorLabel NOTIFY stateChanged)
  Q_PROPERTY(QString eventText READ eventText NOTIFY stateChanged)
  Q_PROPERTY(bool busy READ busy NOTIFY stateChanged)
  Q_PROPERTY(bool canCancel READ canCancel NOTIFY stateChanged)

  // ---- 草稿输入（非绑定控件：C++ 发 draftLoaded，QML 命令式回填）----
  Q_PROPERTY(QString draftAudioDir READ draftAudioDir NOTIFY draftChanged)
  Q_PROPERTY(QString draftListPath READ draftListPath NOTIFY draftChanged)
  Q_PROPERTY(QString draftExperiment READ draftExperiment NOTIFY draftChanged)
  Q_PROPERTY(bool annotationReady READ annotationReady NOTIFY draftChanged)
  Q_PROPERTY(bool draftDirty READ draftDirty NOTIFY draftChanged)
  Q_PROPERTY(bool canSaveDraft READ canSaveDraft NOTIFY stateChanged)

  Q_PROPERTY(bool canSubmitTraining READ canSubmitTraining NOTIFY stateChanged)

  // ---- 流水线阶段卡投影（M5.3 四阶段壳）----
  Q_PROPERTY(QString stageValue READ stageValue NOTIFY selectionChanged)
  Q_PROPERTY(QString stageMeta READ stageMeta NOTIFY snapshotChanged)
  Q_PROPERTY(int stageState READ stageState NOTIFY stateChanged)

 public:
  TrainingController(ServiceClient* client, I18nCatalog* i18n, QObject* parent = nullptr);
  ~TrainingController() override;

  bool hasSession() const { return has_session_; }
  bool productionReady() const { return production_ready_; }
  QString projectName() const { return project_name_; }
  // 定义在 .cpp：本头只前向声明 I18nCatalog，内联调用会撞 C2027。
  QString projectMeta() const;
  QString speakerLabel() const;
  QString versionLabel() const;
  QStringList speakerLabels() const { return speaker_labels_; }
  int speakerIndex() const { return speaker_index_; }
  QStringList versionLabels() const { return version_labels_; }
  int versionIndex() const { return version_index_; }
  QString annotationText() const { return annotation_text_; }
  QString deviceText() const { return device_text_; }
  QString gateText() const { return gate_text_; }
  TrainingTaskModel* tasks() { return &tasks_; }
  int selectedTask() const { return selected_task_; }
  QString selectedTaskProgressLabel() const;
  QString selectedTaskKind() const;
  QString selectedTaskStatus() const;
  qreal selectedTaskProgress() const;
  int selectedTaskSegments() const;
  bool selectedTaskActive() const;
  QString selectedTaskId() const { return tasks_.itemCopy(selected_task_).task_id; }
  QString selectedTaskRawKind() const { return tasks_.itemCopy(selected_task_).kind; }
  bool progressExpanded() const { return progress_expanded_; }
  void setProgressExpanded(bool expanded);
  QVariantMap progressSnapshot() const;
  QVariantMap weightsSnapshot() const { return weights_snapshot_; }
  QVariantMap weightPolicy() const { return weight_policy_; }
  Q_INVOKABLE void refreshWeightPolicy();
  void reloadWeights(bool refresh = false);
  Q_INVOKABLE void editWeightSelection(const QString& kind, const QVariantList& keepIds);
  Q_INVOKABLE void retainWeights(const QString& kind, const QVariantList& keepIds);
  Q_INVOKABLE QString weightPolicySummary(const QString& kind) const;
  TrainingProfileModel* profile() { return &profile_; }
  bool profileDirty() const { return !profile_edits_.isEmpty(); }
  bool canSaveProfile() const { return has_session_ && !busy_ && profileDirty(); }
  QString profileVersion() const { return profile_version_; }
  QString profileBatchHint() const { return profile_batch_hint_; }
  TrainingLossModel* loss() { return &loss_; }
  QVariantMap lossCharts() const { return loss_charts_; }
  QString lossText() const { return loss_text_; }
  QString lossTaskKind() const;
  QString lossTaskId() const;
  bool lossReady() const { return loss_ready_; }
  bool lossPolling() const { return loss_polling_; }
  QString lossPlaceholder() const;
  QVariantList lossLatest() const { return loss_latest_; }
  QString lossStepText() const { return loss_step_text_; }
  QString lossEpochText() const { return loss_epoch_text_; }
  QString lossColumnsHint() const;
  QString statusLabel() const { return status_; }
  QString detailStage() const { return detail_stage_; }
  QString detailMessage() const { return detail_message_; }
  QString detailError() const { return detail_error_; }
  QString detailCurrentFile() const { return detail_current_file_; }
  QString detailStats() const { return detail_stats_; }
  QStringList detailLogTail() const { return detail_log_tail_; }
  bool canRetry() const { return detail_retry_; }
  bool canResume() const { return detail_resume_; }
  bool canReverify() const { return detail_reverify_; }
  bool confirmRequired() const { return confirm_pending_; }
  QString confirmText() const { return confirm_text_; }
  QString errorLabel() const;
  QString eventText() const { return event_text_; }
  bool busy() const { return busy_; }
  // 任务模型里有排队/运行中的行（不只是「请求在飞」）：壳层关窗保护要用它。
  bool hasActiveTask() const;
  bool canCancel() const;

  QString draftAudioDir() const { return draft_audio_dir_; }
  QString draftListPath() const { return draft_list_path_; }
  QString draftExperiment() const { return draft_experiment_; }
  bool annotationReady() const { return annotation_ready_; }
  bool draftDirty() const { return draft_dirty_; }
  bool canSaveDraft() const { return has_session_ && draft_dirty_ && !busy_; }
  bool canSubmitTraining() const;
  QString stageValue() const;
  QString stageMeta() const;
  int stageState() const;

  void setActive(bool active);
  Q_INVOKABLE void setLossVisible(bool visible);

  Q_INVOKABLE void selectSpeaker(int index);
  void selectSpeakerById(const QString& id) { selectSpeaker(speaker_ids_.indexOf(id)); }
  bool speakerSessionReady() const { return has_session_ && speaker_ready_; }
  void productionSpeakerChanged();
  void refreshPreselection(const QString& speaker);
  Q_INVOKABLE void selectTask(int row);
  Q_INVOKABLE void showStageTask(const QString& stage);
  Q_INVOKABLE void refreshDevice();
  QStringList deviceOptions() const { return device_options_; }
  int deviceIndex() const { return device_index_; }
  QStringList datasetOptions() const { return dataset_options_; }
  int datasetIndex() const { return dataset_index_; }
  QString detailFolder() const { return detail_folder_; }
  int detailOutputCount() const { return detail_output_count_; }
  Q_INVOKABLE void selectDevice(int index);
  Q_INVOKABLE void selectDataset(int index);
  Q_INVOKABLE void cancelSelected();
  Q_INVOKABLE void retrySelected();
  Q_INVOKABLE void resumeSelected();
  Q_INVOKABLE void reverifySelected();
  Q_INVOKABLE void acceptConfirm();
  Q_INVOKABLE void dismissConfirm();
  Q_INVOKABLE void retrySpeakerRead();
  Q_INVOKABLE void reload();
  Q_INVOKABLE void setDraftField(int field, const QString& value);
  Q_INVOKABLE void applyImportedAnnotation(const QVariantMap& snapshot);
  Q_INVOKABLE void setAnnotationReady(bool value);
  Q_INVOKABLE void saveDraft();
  using SaveReply = std::function<void(bool, const QString&)>;
  using NavigationOwnerCheck = std::function<bool()>;
  void saveDraftForNavigation(SaveReply reply, NavigationOwnerCheck ownerCheck);
  void saveProfileForNavigation(SaveReply reply, NavigationOwnerCheck ownerCheck);
  QString currentSpeakerId() const { return speakerId(); }
  QVariantList profileRows() const;
  Q_INVOKABLE void setProfileText(int row, const QString& value);
  Q_INVOKABLE void toggleProfile(int row);
  Q_INVOKABLE void saveProfile();
  Q_INVOKABLE void revertProfile();
  Q_INVOKABLE void submitTraining(const QString& kind);
  Q_INVOKABLE void submitWithDataset(const QString& kind, const QString& id);
  // 静态文案（目录键）：绑定依赖 snapshotChanged/stateChanged（切语言重发）。
  Q_INVOKABLE QString label(const QString& key) const;

  // 协议事件入口（task.changed/task.log/train.device.inventory）；
  // ctest 也直接喂这里。
  void applyEvent(const QString& op, const QVariantMap& payload);
  // 测试/补拉用：直接应用一份投影。
  void applySnapshot(const QVariantMap& snapshot);
  void applyTasks(const QVariantMap& listing);
  void applyLoss(const QVariantMap& loss);

 signals:
  void productionReadyChanged();
  void snapshotChanged();
  void draftLoaded();
  void speakerSessionChanged();
  void draftChanged();
  void profileChanged();
  void selectionChanged();
  void stateChanged();
  void detailChanged();
  void weightsChanged();
  void trainedInventoryChanged(QString speakerId, QString version);
  void datasetSelectionRequired(QString kind, QStringList ids);
  void lossChartsChanged();

 private:
  void saveDraftImpl(SaveReply reply, NavigationOwnerCheck ownerCheck);
  void syncAnnotationEditing(bool clear = false);
  void saveProfileImpl(SaveReply reply, NavigationOwnerCheck ownerCheck);
  void ensureSession();
  void applyProductionStatus(const QVariantMap& status);
  void setProductionReady(bool ready);
  void requestTraining(const QString& op, const QVariantMap& payload,
                       std::function<void(bool, const QVariantMap&, const QString&,
                                          const QVariantMap&)> cb, int attempt = 0);
  QString speakerId() const;
  void appendEvent(const QString& line);
  void pollLoss();
  void syncLossCharts();
  QStringList logTail(const QString& path, int limit);
  void resetLossCharts();
  void clearLoss();
  void setError(const QString& code, const QString& detail);
  void refreshAnnotation();
  void loadDraft();
  void applyDraft(const QVariantMap& payload);
  void refreshProfileLabels();
  void loadDetail();
  void clearDetail();
  void followSubmittedTask(const QString& taskId);
  void applyDetail(const QVariantMap& detail);
  void requestRetry(bool confirm_fp16);
  void requestResume();
  // confirm_fp16 是服务侧风险门的显式确认；版本随确认一并记住，重发不漂。
  void requestSubmit(const QString& kind, const QString& version, bool confirm_fp16);
  QString label_(const QString& key) const;
  // 任务 kind/status 原始码 → 本地化标签；未知码原样返回（见 .cpp 的契约表）。
  QString taskKindLabel(const QString& kind) const;
  QString taskStatusLabel(const QString& status) const;

  ServiceClient* client_ = nullptr;
  I18nCatalog* i18n_ = nullptr;
  TrainingTaskModel tasks_;
  TrainingLossModel loss_;
  TrainingProfileModel profile_;
  QString profile_version_;
  QString profile_batch_hint_;
  QVariantMap profile_edits_;   // key -> 待写值（QVariant 只在 C++ 侧流转）
  QVariantMap tasks_listing_;   // 最近一次任务清单投影（切语言重投影用）
  QTimer loss_timer_;
  QVariantMap loss_charts_;
  QHash<QString, quint64> chart_requests_;
  struct LogTail { qint64 offset = 0; QStringList lines; };
  QHash<QString, LogTail> log_tails_;
  quint64 next_chart_request_ = 0;

  bool active_ = false;
  bool production_ready_ = false;
  quint64 owner_generation_ = 0;
  bool speaker_ready_ = false;
  bool resume_speaker_ = false;
  bool has_session_ = false;
  bool busy_ = false;
  QString session_path_;
  QString project_name_;
  QString project_category_;
  QStringList speaker_labels_;
  QStringList speaker_ids_;
  int speaker_index_ = 0;
  QStringList version_labels_;
  QStringList version_ids_;
  int version_index_ = 0;
  QString annotation_text_;
  int annotation_revision_ = 0;
  bool annotation_ready_ = false;
  QString device_text_;
  QVariantMap device_state_, device_inventory_;
  QStringList device_options_, dataset_options_, dataset_ids_, dataset_context_;
  QVariantList device_selections_;
  int device_index_ = 0, dataset_index_ = 0;
  QString detail_folder_;
  int detail_output_count_ = 0;
  void refreshDeviceOptions();
  QString gate_text_;
  int selected_task_ = -1;
  QString pending_task_id_;
  bool progress_expanded_ = false;
  QVariantMap progress_info_, weights_snapshot_, weight_policy_, weight_check_edits_;
  QString loss_text_;
  QString loss_placeholder_code_;
  QVariantList loss_latest_;
  QString loss_step_text_, loss_epoch_text_;
  QStringList loss_missing_series_;
  bool loss_ready_ = false, loss_polling_ = false, loss_visible_ = false;
  quint64 loss_generation_ = 0;
  QString status_;
  QString error_code_;
  QString error_detail_;
  QStringList event_lines_;
  QString event_text_;
  QString detail_task_id_;
  QString detail_stage_;
  QString detail_message_;
  QString detail_error_;
  QString detail_current_file_;
  QString detail_stats_;
  QStringList detail_log_tail_;
  bool detail_retry_ = false;
  bool detail_resume_ = false;
  bool detail_reverify_ = false;
  bool confirm_pending_ = false;
  QString confirm_text_;
  QString confirm_action_;  // retry | submit：确认后重发的动作
  QString confirm_kind_;    // submit 专用：确认前提交的训练种类/版本
  QString confirm_version_;

  QString draft_audio_dir_;
  QString draft_list_path_;
  QString draft_experiment_;
  bool draft_dirty_ = false;
  QVariantMap annotation_editing_scope_;
  bool annotation_editing_ = false;
  bool draft_save_pending_ = false;
  bool profile_save_pending_ = false;
};

}  // namespace vocalis::app
