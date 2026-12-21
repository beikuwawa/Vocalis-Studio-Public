// 01 音频标注控制器（M5.3）：flow.annotation.* / flow.asr.* 的唯一数据入口。
//
// 语义来源：docs/ipc_protocol.md §6「M5.3 四阶段工作台」。本仓纪律：
// - 所有派生字符串（统计/进度/状态）在 C++ 算，QML 只绑属性；
// - 校对写入走服务 CAS，客户端不拼标注行；
// - 播放复用 PlaybackController（惰性构造），波形复用 peaks 文件；
// - 切语言即时重算（label() + refresh*）。
#pragma once

#include <QAbstractListModel>
#include <QHash>
#include <QObject>
#include <QString>
#include <QStringList>
#include <QTimer>
#include <QVariantList>
#include <QVariantMap>

#include <functional>
#include <memory>

#include "app/playback_controller.h"
#include "app/flow_text.h"
#include "app/service_client.h"
#include "app/annotation_review_controller.h"

namespace vocalis::app {

class I18nCatalog;

class AnnotateRowModel : public QAbstractListModel {
  Q_OBJECT
  Q_PROPERTY(int count READ count NOTIFY countChanged)

 public:
  enum Role {
    ItemIdRole = Qt::UserRole + 1,
    NameRole,
    TextRole,
    StatusRole,
    StatusLabelRole,
    ReviewedRole,
    PendingReviewRole,
    DurationRole,
    ErrorRole,
    FailedRole,
  };

  struct Item {
    QString item_id;
    QString name;
    QString text;
    QString status;
    QString status_label;
    QString duration;
    QString error;
    bool reviewed = false;
    bool pending_review = false;
  };

  explicit AnnotateRowModel(QObject* parent = nullptr);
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

// 「待复核」过滤视图（flow.review 卡）：只含 pending_review 行，并携带其在
// rows 里的原始行号（selectRow 以原始行号为准）。页面不再用 visible/height
// 隐藏 delegate——ListView 会为隐藏行保留委托并留空洞。
class AnnotatePendingModel : public QAbstractListModel {
  Q_OBJECT
  Q_PROPERTY(int count READ count NOTIFY countChanged)

 public:
  enum Role { RowIndexRole = Qt::UserRole + 1, NameRole, DurationRole };

  struct Item {
    int row_index = -1;
    QString name;
    QString duration;
  };

  explicit AnnotatePendingModel(QObject* parent = nullptr);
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

class AnnotateController : public QObject {
  Q_OBJECT
  Q_PROPERTY(AnnotateRowModel* rows READ rows CONSTANT)
  Q_PROPERTY(AnnotatePendingModel* pendingRows READ pendingRows CONSTANT)
  Q_PROPERTY(int selectedRow READ selectedRow NOTIFY selectionChanged)
  Q_PROPERTY(bool empty READ empty NOTIFY rowsChanged)
  Q_PROPERTY(bool hasSession READ hasSession NOTIFY stateChanged)
  // 页头身份行：项目名 · 说话人可读名（多说话人项目要看得出是哪一位）。
  Q_PROPERTY(QString projectLabel READ projectLabel NOTIFY snapshotChanged)

  // ---- 选中样本（播放/校对块）----
  Q_PROPERTY(QString selectedName READ selectedName NOTIFY selectionChanged)
  Q_PROPERTY(QString selectedText READ selectedText NOTIFY selectionChanged)
  Q_PROPERTY(QString selectedDuration READ selectedDuration NOTIFY selectionChanged)
  Q_PROPERTY(QString selectedStatus READ selectedStatus NOTIFY selectionChanged)
  Q_PROPERTY(bool asrDone READ asrDone NOTIFY asrChanged)
  Q_PROPERTY(QString reviewRatio READ reviewRatio NOTIFY snapshotChanged)
  Q_PROPERTY(QString totalDurationText READ totalDurationText NOTIFY snapshotChanged)
  Q_PROPERTY(QString reviewedCountText READ reviewedCountText NOTIFY snapshotChanged)
  Q_PROPERTY(QString pendingCountText READ pendingCountText NOTIFY snapshotChanged)
  Q_PROPERTY(QString textDraft READ textDraft WRITE setTextDraft NOTIFY textDraftChanged)
  Q_PROPERTY(bool canSaveText READ canSaveText NOTIFY textDraftChanged)
  Q_PROPERTY(bool textDirty READ textDirty NOTIFY textDraftChanged)
  Q_PROPERTY(QString saveTextHint READ saveTextHint NOTIFY textDraftChanged)
  Q_PROPERTY(PlaybackController* player READ player CONSTANT)
  Q_PROPERTY(bool hasWaveform READ hasWaveform NOTIFY waveformChanged)
  Q_PROPERTY(QString waveformPath READ waveformPath NOTIFY waveformChanged)
  Q_PROPERTY(QString waveformSha256 READ waveformSha256 NOTIFY waveformChanged)

  // ---- 统计与快照（页面上的派生文案全部在 C++ 组好）----
  Q_PROPERTY(QString totalLabel READ totalLabel NOTIFY snapshotChanged)
  Q_PROPERTY(QString metaLabel READ metaLabel NOTIFY snapshotChanged)
  Q_PROPERTY(QString durationLabel READ durationLabel NOTIFY snapshotChanged)
  Q_PROPERTY(QString reviewedLabel READ reviewedLabel NOTIFY snapshotChanged)
  Q_PROPERTY(QString pendingLabel READ pendingLabel NOTIFY snapshotChanged)
  Q_PROPERTY(QString failedLabel READ failedLabel NOTIFY snapshotChanged)
  Q_PROPERTY(int pendingCount READ pendingCount NOTIFY snapshotChanged)
  Q_PROPERTY(QString modelLabel READ modelLabel NOTIFY snapshotChanged)
  Q_PROPERTY(QString languageLabel READ languageLabel NOTIFY snapshotChanged)
  Q_PROPERTY(QString deviceLabel READ deviceLabel NOTIFY snapshotChanged)
  Q_PROPERTY(QString outputLabel READ outputLabel NOTIFY snapshotChanged)
  Q_PROPERTY(QString listPathLabel READ listPathLabel NOTIFY snapshotChanged)
  Q_PROPERTY(QString countLabel READ countLabel NOTIFY snapshotChanged)

  // ---- ASR 任务态 ----
  Q_PROPERTY(bool busy READ busy NOTIFY asrChanged)
  Q_PROPERTY(qreal progress READ progress NOTIFY asrChanged)
  Q_PROPERTY(int segments READ segments NOTIFY asrChanged)
  Q_PROPERTY(QString taskLabel READ taskLabel NOTIFY asrChanged)
  Q_PROPERTY(QString statusLabel READ statusLabel NOTIFY asrChanged)
  Q_PROPERTY(bool canRun READ canRun NOTIFY asrChanged)
  Q_PROPERTY(bool canCancelRead READ canCancelRead NOTIFY asrChanged)

  // ---- ASR 设置（逐说话人草稿；与 Widgets 同一 training_workspace.json）----
  Q_PROPERTY(QVariantMap asrSettings READ asrRequestSettings NOTIFY asrSettingsChanged)
  Q_PROPERTY(QVariantMap savedAsrSettings READ savedAsrSettings NOTIFY asrSettingsChanged)
  Q_PROPERTY(bool asrSettingsLoaded READ asrSettingsLoaded NOTIFY asrSettingsChanged)
  Q_PROPERTY(bool asrSettingsDirty READ asrSettingsDirty NOTIFY asrSettingsChanged)
  Q_PROPERTY(bool canSaveAsrSettings READ canSaveAsrSettings NOTIFY asrSettingsChanged)
  Q_PROPERTY(QString asrSettingsError READ asrSettingsError NOTIFY asrSettingsChanged)

  // ---- 流水线阶段卡投影 ----
  Q_PROPERTY(QString stageValue READ stageValue NOTIFY snapshotChanged)
  Q_PROPERTY(QString stageMeta READ stageMeta NOTIFY snapshotChanged)
  Q_PROPERTY(int stageState READ stageState NOTIFY asrChanged)

  // ---- 外部标注导入 / 另存 / 候选修订采纳（M5-A）----
  Q_PROPERTY(QString listPath READ listPath NOTIFY snapshotChanged)
  Q_PROPERTY(QString revision READ revision NOTIFY snapshotChanged)
  Q_PROPERTY(QStringList candidateRows READ candidateRows NOTIFY candidatesChanged)
  Q_PROPERTY(bool importBusy READ importBusy NOTIFY importChanged)
  Q_PROPERTY(QString snapshotSpeaker READ snapshotSpeaker NOTIFY snapshotChanged)
  Q_PROPERTY(QString errorLabel READ errorLabel NOTIFY stateChanged)
  Q_PROPERTY(QString errorText READ errorText NOTIFY stateChanged)
  Q_PROPERTY(AnnotationReviewController* editor READ editor CONSTANT)
  Q_PROPERTY(bool candidateConfirmVisible READ candidateConfirmVisible NOTIFY candidatesChanged)
  Q_PROPERTY(bool candidateAdoptBusy READ candidateAdoptBusy NOTIFY candidatesChanged)
  Q_PROPERTY(QString candidateConfirmText READ candidateConfirmText NOTIFY candidatesChanged)

 public:
  AnnotateController(ServiceClient* client, I18nCatalog* i18n, QObject* parent = nullptr);
  ~AnnotateController() override;

  AnnotateRowModel* rows() { return &rows_; }
  AnnotatePendingModel* pendingRows() { return &pending_rows_; }
  PlaybackController* player();
  int selectedRow() const { return selected_row_; }
  bool empty() const { return rows_.count() == 0; }
  bool hasSession() const { return has_session_; }
  QString selectedName() const;
  QString selectedText() const;
  QString selectedDuration() const;
  QString selectedStatus() const;
  bool asrDone() const { return asr_done_; }
  QString reviewRatio() const;
  QString totalDurationText() const { return flow_duration(total_ms_); }
  QString reviewedCountText() const { return count_text(reviewed_count_); }
  QString pendingCountText() const { return count_text(pending_count_); }
  QString textDraft() const { return text_draft_; }
  bool canSaveText() const;
  bool hasWaveform() const { return !peaks_path_.isEmpty(); }
  QString waveformPath() const { return peaks_path_; }
  QString waveformSha256() const { return peaks_sha_; }

  QString totalLabel() const { return total_label_; }
  QString metaLabel() const { return meta_label_; }
  QString projectLabel() const { return project_label_; }
  QString durationLabel() const { return duration_label_; }
  QString reviewedLabel() const { return reviewed_label_; }
  QString pendingLabel() const { return pending_label_; }
  QString failedLabel() const { return failed_label_; }
  int pendingCount() const { return pending_count_; }
  QString modelLabel() const { return model_label_; }
  QString languageLabel() const { return language_label_; }
  QString deviceLabel() const { return device_label_; }
  QString outputLabel() const { return output_label_; }
  QString listPathLabel() const { return list_path_; }
  QString listPath() const { return list_path_; }
  QString revision() const { return revision_; }
  QString exportedPath() const;
  QStringList candidateRows() const { return candidate_rows_; }
  bool importBusy() const { return import_busy_; }
  QString snapshotSpeaker() const { return snapshot_speaker_; }
  QString countLabel() const;

  bool busy() const { return busy_ || submitting_asr_; }
  qreal progress() const { return progress_; }
  int segments() const;
  QString taskLabel() const { return task_label_; }
  QString statusLabel() const { return status_label_; }
  bool canRun() const;
  bool canCancelRead() const { return busy_; }

  QVariantMap savedAsrSettings() const { return saved_asr_settings_; }
  Q_INVOKABLE void setAsrSettings(const QVariantMap& settings);
  bool asrSettingsLoaded() const { return asr_settings_loaded_; }
  bool asrSettingsDirty() const;
  bool canSaveAsrSettings() const;
  QString asrSettingsError() const { return asr_settings_error_; }

  QString stageValue() const { return stage_value_; }
  QString stageMeta() const { return stage_meta_; }
  int stageState() const;

  QString errorLabel() const;
  QString errorText() const { return error_text_; }
  AnnotationReviewController* editor() const { return editor_; }
  bool candidateConfirmVisible() const { return candidate_confirm_visible_; }
  bool candidateAdoptBusy() const { return candidate_busy_; }
  QString candidateConfirmText() const;

  void setActive(bool active);
  void setCanvasMode(bool enabled);
  void bindCanvasSpeaker(const QString& speaker);
  bool active() const { return active_; }

  Q_INVOKABLE void reload();
  Q_INVOKABLE void selectRow(int row);
  Q_INVOKABLE void setTextDraft(const QString& value);
  Q_INVOKABLE void saveDraftText();
  using SaveReply = std::function<void(bool, const QString&)>;
  using NavigationOwnerCheck = std::function<bool()>;
  bool textDraftDirty() const { return text_draft_ != rows_.itemCopy(selected_row_).text; }
  bool textDirty() const;
  QString saveTextHint() const;
  void saveDraftTextForNavigation(SaveReply reply, NavigationOwnerCheck ownerCheck);
  void saveAsrSettingsForNavigation(SaveReply reply, NavigationOwnerCheck ownerCheck);
  Q_INVOKABLE void confirmSelected();
  Q_INVOKABLE void togglePlay();
  Q_INVOKABLE void seekRatio(qreal ratio);
  Q_INVOKABLE void previewImport(const QString& path, const QString& audioDir, const QString& speaker);
  Q_INVOKABLE void confirmImport(const QString& sourceLabel, const QString& audioDirectory);
  Q_INVOKABLE void dismissImport();
  Q_INVOKABLE void exportList(const QString& destination);
  Q_INVOKABLE void loadCandidates();
  Q_INVOKABLE void adoptCandidateAt(int index);
  Q_INVOKABLE void confirmCandidateAdopt();
  Q_INVOKABLE void cancelCandidateAdopt();
  Q_INVOKABLE void openReview();
  Q_INVOKABLE void openCandidateReviewAt(int index);
  Q_INVOKABLE void runAsr(const QVariantMap& settings = {});
  void runSavedAsr(const QVariantMap& settings);
  Q_INVOKABLE void cancelAsr();
  Q_INVOKABLE void loadAsrSettings();
  Q_INVOKABLE void revertAsrSettings();
  Q_INVOKABLE void saveAsrSettings();
  Q_INVOKABLE QString label(const QString& key) const;

  // 后端十种任务状态 → 目录键（01/02/04 三页共用同一档口径）。
  static QString statusKeyFor(const QString& status);

  // 协议事件入口（flow.asr.* / task.changed）；ctest 也直接喂这里。
  void applyEvent(const QString& op, const QVariantMap& payload);
  // 测试/补拉用：直接应用一份投影。
  void applySnapshot(const QVariantMap& payload);

 signals:
  void rowsChanged();
  void selectionChanged();
  void textDraftChanged();
  void waveformChanged();
  void snapshotChanged();
  void asrChanged();
  void candidatesChanged();
  void importChanged();
  void importPrepared(const QVariantMap& preview);
  void listImported(const QVariantMap& snapshot);
  void asrSettingsChanged();
  void asrSettingsSaved();
  void stateChanged();

 private:
  void saveDraftTextImpl(SaveReply reply, NavigationOwnerCheck ownerCheck);
  void saveAsrSettingsImpl(SaveReply reply, NavigationOwnerCheck ownerCheck);
  void requestFlow(const QString& op, const QVariantMap& payload,
                   std::function<void(bool, const QVariantMap&, const QString&,
                                      const QVariantMap&)> cb);
  void ensureSessionThen(std::function<void()> load);
  void loadRows();
  void loadWaveform(const QString& item_id);
  // 连续选行只发最后一次波形请求（120ms 单次定时器）；选中态本身立即更新。
  void scheduleWaveform(const QString& item_id);
  void refreshCandidates(const QVariantMap& payload);
  void commitCandidateAdopt(bool confirmed);
  void refreshLabels();
  void refreshStage();
  void applyAsrTask(const QVariantMap& asr);
  void applyAsrSettings(const QVariantMap& payload);
  void readAsrSettings(bool preserve_draft);
  QVariantMap asrRequestSettings() const;
  void setError(const QString& code, const QString& detail);
  QString statusText(const QString& status, bool reviewed) const;

  ServiceClient* client_ = nullptr;
  AnnotationReviewController* editor_ = nullptr;
  QVariantMap candidate_context_;
  QVariantMap pending_candidate_context_;
  QString pending_candidate_revision_;
  QVector<bool> candidate_partial_;
  quint64 candidate_generation_ = 0;
  bool candidate_confirm_visible_ = false;
  bool candidate_busy_ = false;
  I18nCatalog* i18n_ = nullptr;
  AnnotateRowModel rows_;
  AnnotatePendingModel pending_rows_;
  std::unique_ptr<PlaybackController> player_;

  bool active_ = false, canvas_mode_ = false, submitting_asr_ = false;
  quint64 context_generation_ = 0;
  bool has_session_ = false;
  bool session_pending_ = false;
  QString session_path_;
  QString applied_path_;
  QString revision_;
  QString list_path_;
  QString audio_dir_;
  QString project_label_;
  QString peaks_path_;
  QString peaks_sha_;
  // P1.2 草稿袋：text_draft_base_ 是当前行「服务端已知文本」，draft_stash_ 按
  // item_id 收纳换行时的脏草稿，回切原样恢复（见 selectRow/applySnapshot）。
  QString text_draft_;
  QString text_draft_base_;
  QHash<QString, QString> draft_stash_;
  bool text_save_pending_ = false;
  bool asr_settings_save_pending_ = false;
  int selected_row_ = -1;
  QTimer waveform_timer_;
  QString waveform_pending_id_;

  // ASR 设置（逐说话人草稿）
  QVariantMap asr_settings_;
  QVariantMap saved_asr_settings_;
  int asr_settings_revision_ = 0;
  bool asr_settings_loaded_ = false;
  QString asr_settings_error_;

  int total_ = 0;
  int succeeded_ = 0;
  int failed_ = 0;
  int pending_count_ = 0;
  int reviewed_count_ = 0;
  int total_ms_ = 0;
  QString total_label_;
  QString meta_label_;
  QString duration_label_;
  QString reviewed_label_;
  QString pending_label_;
  QString failed_label_;
  QString model_label_;
  QString language_label_;
  QString device_label_;
  QString output_label_;
  QString stage_value_;
  QString count_text(int count) const;
  QString stage_meta_;
  bool asr_done_ = false;
  QString selected_waveform_id_;
  QString exported_path_;
  QStringList candidate_rows_;
  QStringList candidate_revisions_;
  QString snapshot_speaker_;
  QVariantMap pending_import_;
  quint64 import_generation_ = 0;
  bool import_busy_ = false;

  bool busy_ = false;
  qreal progress_ = -1.0;
  QString asr_task_id_;
  QString task_label_;
  QString status_label_;

  bool loaded_ = false;
  QString error_code_;
  QString error_text_;
};

}  // namespace vocalis::app
