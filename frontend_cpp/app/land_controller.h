// 陆战逐槽工作台控制器（M6）：`land.*` op 的唯一数据入口。
//
// 语义来源：docs/ipc_protocol.md §6.1（land.*）与 docs/land_workspace.md。
// 本仓纪律：
// - 派生字符串（计数、页码、状态、空态）在 C++ 算，QML 只绑属性；
// - 写入一律带服务回的 revision（CAS），冲突时刷新而不是覆盖；
// - 台词表「预览 → 确认 → 采用/保存」把文件 SHA 原样带回，界面不自己记文件状态；
// - 切语言即时重算（statusLabel 由目录现算 + 发 dataChanged）。
#pragma once

#include <QAbstractListModel>
#include <QHash>
#include <QObject>
#include <QString>
#include <QStringList>
#include <QSet>
#include <QTimer>
#include <QUrl>
#include <QVariantMap>
#include <QVector>

#include <functional>
#include <optional>

#include "app/playback_controller.h"
#include "app/service_client.h"

namespace vocalis::app {

class I18nCatalog;
class InferController;

class LandGroupModel : public QAbstractListModel {
  Q_OBJECT
  Q_PROPERTY(int count READ count NOTIFY countChanged)

 public:
  enum Role { GroupIdRole = Qt::UserRole + 1, LabelRole, CountRole };

  struct Item {
    QString group_id;
    QString label;
    int count = 0;
    QString section;
  };

  explicit LandGroupModel(QObject* parent = nullptr);
  int rowCount(const QModelIndex& parent = QModelIndex()) const override;
  QVariant data(const QModelIndex& index, int role) const override;
  QHash<int, QByteArray> roleNames() const override;
  int count() const { return items_.size(); }
  void setItems(QVector<Item> items);
  QString idAt(int row) const;

 signals:
  void countChanged();

 private:
  QVector<Item> items_;
};

class LandRowModel : public QAbstractListModel {
  Q_OBJECT
  Q_PROPERTY(int count READ count NOTIFY countChanged)

 public:
  enum Role {
    ItemIdRole = Qt::UserRole + 1,
    FilenameRole,
    DescriptionRole,
    TextRole,
    StatusRole,
    StatusLabelRole,
    HasAudioRole,
    ReadyRole,
    ErrorRole,
    GroupIdRole,
    RowKindRole,
    SourceRowRole,
    FamilyIdRole,
    ExpandedRole,
    MemberCountRole,
    DisplayLabelRole,
    DepthRole,
    RowWaveRole,
    AudioStatusRole,
    HasPreviousFormalRole,
    ManualRecoveryRole,
    NoteRole,
    SourceSpeakerNameRole,
    SourceSpeakerColorRole,
    // 纯展示投影（追加在末尾，已有 role 的数值与顺序不变）
    OrdinalRole,
  };

  struct Item {
    QString item_id;
    QString filename;
    QString description;
    QString text;
    int text_revision = 0;
    QString status;
    QString group_id;
    QString audio_id;
    bool has_audio = false;
    bool ready = false;
    bool error_present = false;
    QString audio_status;
    bool has_previous_formal = false;
    // Presentation only. The authoritative rows remain one item per slot.
    QString family_id;
    QString row_kind = QStringLiteral("slot");
    QString display_label;
    int source_row = -1;
    int member_count = 0;
    int depth = 0;
    bool expanded = false;
    QVariantMap row_wave;
    QVariantMap manual_recovery;
    QString note;
    QString source_speaker_id;
    QString source_speaker_name;
    // 展示用：当前分组内的槽位序号（1 起），族标题行为 0。只读投影，不参与业务
    int ordinal = 0;
    bool operator==(const Item& other) const;
    QVariantMap generationGuard() const;
  };

  explicit LandRowModel(I18nCatalog* i18n, QObject* parent = nullptr);
  int rowCount(const QModelIndex& parent = QModelIndex()) const override;
  QVariant data(const QModelIndex& index, int role) const override;
  QHash<int, QByteArray> roleNames() const override;
  int count() const { return items_.size(); }
  void setItems(QVector<Item> items);
  void setDisplayItems(QVector<Item> items);
  int rowForId(const QString& item_id) const;
  Item itemCopy(int row) const;
  void setToolsWorkflow(bool tools);
  void patchWave(const QString& id, const QVariantMap& wave);
  void patchRecovery(const QString& id, const QVariantMap& recovery);
  void patchAudioStates(const QVariantMap& states);
  void patchAudioId(const QString& item_id, const QString& audio_id);
  // 写回成功后只改这一行：不整表重取，滚动与选中都不动。
  void patchText(const QString& item_id, const QString& text, const QString& status,
                 bool ready, int text_revision = 0);

 signals:
  void countChanged();

 private:
  QVector<Item> items_;
  I18nCatalog* i18n_ = nullptr;
  bool tools_workflow_ = false;
};

class LandController : public QObject {
  Q_OBJECT
  Q_PROPERTY(LandGroupModel* groups READ groups CONSTANT)
  Q_PROPERTY(LandRowModel* rows READ rows CONSTANT)
  Q_PROPERTY(LandRowModel* displayRows READ displayRows CONSTANT)
  Q_PROPERTY(LandRowModel* threeColumnSlots READ threeColumnSlots CONSTANT)
  Q_PROPERTY(QString audioFilter READ audioFilter NOTIFY audioFilterChanged)
  Q_PROPERTY(QVariantMap audioStateCounts READ audioStateCounts NOTIFY audioStateCountsChanged)
  // 只读展示投影（项目概览/制作页汇总）：全部已加载分组的成品状态汇总
  Q_PROPERTY(QVariantMap overviewAudioCounts READ overviewAudioCounts NOTIFY audioMenuStatesChanged)
  // 整表槽位数（空战页头也用它显示总槽位）
  Q_PROPERTY(int totalSlotCount READ totalSlotCount NOTIFY stateChanged)

  Q_PROPERTY(bool hasSession READ hasSession NOTIFY stateChanged)
  Q_PROPERTY(bool loaded READ loaded NOTIFY stateChanged)
  Q_PROPERTY(bool busy READ busy NOTIFY stateChanged)
  Q_PROPERTY(bool toolsWorkflow READ toolsWorkflow NOTIFY stateChanged)
  Q_PROPERTY(QStringList landProductionGroups READ landProductionGroups NOTIFY stateChanged)
  Q_PROPERTY(bool landScopeConfirmed READ landScopeConfirmed NOTIFY stateChanged)
  Q_PROPERTY(bool landScopeSaving READ landScopeSaving NOTIFY stateChanged)
  Q_PROPERTY(bool selectionLocked READ selectionLocked NOTIFY selectionGuardChanged)
  Q_PROPERTY(bool canFocusTextRow READ canFocusTextRow NOTIFY selectionGuardChanged)
  Q_PROPERTY(QString category READ category CONSTANT)
  Q_PROPERTY(QString language READ language NOTIFY stateChanged)
  Q_PROPERTY(QString airGenerationRestriction READ airGenerationRestriction NOTIFY stateChanged)
  Q_PROPERTY(QString noteSpeakerId READ noteSpeakerId NOTIFY stateChanged)
  Q_PROPERTY(QString section READ section NOTIFY stateChanged)
  // 页头身份行：项目名（陆战目录下的项目名由服务给，客户端不拼）。
  Q_PROPERTY(QString projectLabel READ projectLabel NOTIFY stateChanged)
  Q_PROPERTY(QString countsLabel READ countsLabel NOTIFY stateChanged)
  Q_PROPERTY(QString completionLabel READ completionLabel NOTIFY completionChanged)
  Q_PROPERTY(QString completionDetail READ completionDetail NOTIFY completionChanged)
  Q_PROPERTY(QVariantMap externalTrackStates READ externalTrackStates NOTIFY completionChanged)
  Q_PROPERTY(QVariantMap directoryTrackRevisions READ directoryTrackRevisions NOTIFY completionChanged)
  Q_PROPERTY(bool audioDirectoryPreview READ audioDirectoryPreview NOTIFY audioChanged)
  Q_PROPERTY(bool completionCanRetry READ completionCanRetry NOTIFY completionChanged)
  Q_PROPERTY(bool completionCanRefresh READ completionCanRefresh NOTIFY completionChanged)
  Q_PROPERTY(QString pageLabel READ pageLabel NOTIFY stateChanged)
  Q_PROPERTY(bool canPrev READ canPrev NOTIFY stateChanged)
  Q_PROPERTY(bool canNext READ canNext NOTIFY stateChanged)
  Q_PROPERTY(QString emptyLabel READ emptyLabel NOTIFY stateChanged)
  Q_PROPERTY(QString errorLabel READ errorLabel NOTIFY stateChanged)
  // 当前分组筛选（空 = 全部）；左侧列表据此高亮。
  Q_PROPERTY(int killEffectCount READ killEffectCount NOTIFY stateChanged)
  Q_PROPERTY(QString selectedGroupId READ selectedGroupId NOTIFY stateChanged)
  Q_PROPERTY(bool selectedKillEffect READ selectedKillEffect NOTIFY selectionChanged)
  Q_PROPERTY(QVariantList threeColumnCategories READ threeColumnCategories NOTIFY threeColumnChanged)
  Q_PROPERTY(QVariantList threeColumnTriggers READ threeColumnTriggers NOTIFY threeColumnChanged)
  Q_PROPERTY(QVariantMap threeColumnCategoryAudioStates READ threeColumnCategoryAudioStates NOTIFY audioMenuStatesChanged)
  Q_PROPERTY(QVariantMap threeColumnTriggerAudioCounts READ threeColumnTriggerAudioCounts NOTIFY audioMenuStatesChanged)
  Q_PROPERTY(QString threeColumnTriggerId READ threeColumnTriggerId NOTIFY selectionChanged)
  Q_PROPERTY(QVariantMap threeColumnRowWaves READ threeColumnRowWaves NOTIFY threeColumnWavesChanged)

  Q_PROPERTY(int selectedRow READ selectedRow NOTIFY selectionChanged)
  Q_PROPERTY(QString selectedItemId READ selectedItemId NOTIFY selectionChanged)
  Q_PROPERTY(bool hasSelection READ hasSelection NOTIFY selectionChanged)
  Q_PROPERTY(QString selectedFilename READ selectedFilename NOTIFY selectionChanged)
  Q_PROPERTY(QString selectedMeta READ selectedMeta NOTIFY selectionChanged)
  Q_PROPERTY(QString textDraft READ textDraft NOTIFY textChanged)
  Q_PROPERTY(bool canSaveText READ canSaveText NOTIFY textChanged)
  Q_PROPERTY(bool hasUnsavedText READ hasUnsavedText NOTIFY textChanged)
  Q_PROPERTY(bool textWritePending READ textWritePending NOTIFY stateChanged)
  Q_PROPERTY(QString textSaveError READ textSaveError NOTIFY textChanged)
  Q_PROPERTY(bool storeReadFailed READ storeReadFailed NOTIFY stateChanged)
  // P1.2 草稿保护：当前台词草稿或草稿袋任一未保存。
  Q_PROPERTY(bool textDirty READ textDirty NOTIFY textChanged)
  Q_PROPERTY(QString textStatus READ textStatus NOTIFY textChanged)

  Q_PROPERTY(QString lyricsPath READ lyricsPath NOTIFY lyricsChanged)
  Q_PROPERTY(QString lyricsExportPath READ lyricsExportPath NOTIFY lyricsChanged)
  Q_PROPERTY(QString lyricsExportName READ lyricsExportName NOTIFY lyricsChanged)
  Q_PROPERTY(QString lyricsStatus READ lyricsStatus NOTIFY lyricsChanged)
  Q_PROPERTY(bool lyricsBusy READ lyricsBusy NOTIFY lyricsChanged)
  Q_PROPERTY(QVariantList lyricsPresets READ lyricsPresets NOTIFY lyricsChanged)
  Q_PROPERTY(QString lyricsPresetError READ lyricsPresetError NOTIFY lyricsChanged)
  Q_PROPERTY(bool lyricsConfirmVisible READ lyricsConfirmVisible NOTIFY lyricsChanged)
  Q_PROPERTY(QString lyricsConfirmText READ lyricsConfirmText NOTIFY lyricsChanged)
  Q_PROPERTY(bool lyricsPreviewVisible READ lyricsPreviewVisible NOTIFY lyricsChanged)
  Q_PROPERTY(QString lyricsPreviewText READ lyricsPreviewText NOTIFY lyricsChanged)
  Q_PROPERTY(bool canAdoptLyrics READ canAdoptLyrics NOTIFY lyricsChanged)
  Q_PROPERTY(bool lyricsPickerVisible READ lyricsPickerVisible NOTIFY lyricsChanged)
  Q_PROPERTY(bool lyricsPickerLoading READ lyricsPickerLoading NOTIFY lyricsChanged)
  Q_PROPERTY(QVariantList lyricsPickerRows READ lyricsPickerRows NOTIFY lyricsChanged)
  Q_PROPERTY(QVariantList lyricsPickerPreview READ lyricsPickerPreview NOTIFY lyricsChanged)
  Q_PROPERTY(QString lyricsPickerSelectedId READ lyricsPickerSelectedId NOTIFY lyricsChanged)
  Q_PROPERTY(QString lyricsPickerSelectedName READ lyricsPickerSelectedName NOTIFY lyricsChanged)
  Q_PROPERTY(bool lyricsPickerRemember READ lyricsPickerRemember NOTIFY lyricsChanged)
  Q_PROPERTY(QString lyricsPickerRememberedId READ lyricsPickerRememberedId NOTIFY lyricsChanged)
  Q_PROPERTY(QVariantMap lyricsCurrent READ lyricsCurrent NOTIFY lyricsChanged)
  Q_PROPERTY(QString lyricsPickerError READ lyricsPickerError NOTIFY lyricsChanged)
  Q_PROPERTY(bool lyricsSwitchConfirmVisible READ lyricsSwitchConfirmVisible NOTIFY lyricsChanged)
  Q_PROPERTY(bool lyricsRestorePending READ lyricsRestorePending NOTIFY lyricsChanged)

  // ---- 逐槽音频（M6 第三批）----
  Q_PROPERTY(PlaybackController* player READ player CONSTANT)
  Q_PROPERTY(bool hasAudio READ hasAudio NOTIFY audioChanged)
  Q_PROPERTY(bool audioReady READ audioReady NOTIFY audioChanged)
  Q_PROPERTY(QString audioStateLabel READ audioStateLabel NOTIFY audioChanged)
  Q_PROPERTY(QString audioDetail READ audioDetail NOTIFY audioChanged)
  Q_PROPERTY(QString audioDurationLabel READ audioDurationLabel NOTIFY audioChanged)
  Q_PROPERTY(QString audioFormatLabel READ audioFormatLabel NOTIFY audioChanged)
  Q_PROPERTY(QString audioSourceLabel READ audioSourceLabel NOTIFY audioChanged)
  Q_PROPERTY(QVariantMap normalization READ normalization NOTIFY audioChanged)
  Q_PROPERTY(QString peaksPath READ peaksPath NOTIFY audioChanged)
  Q_PROPERTY(QString peaksSha256 READ peaksSha256 NOTIFY audioChanged)
  Q_PROPERTY(QString audioBaseId READ audioBaseId NOTIFY audioChanged)
  Q_PROPERTY(bool hasGainTrack READ hasGainTrack NOTIFY audioChanged)
  Q_PROPERTY(qreal trackGainDb READ trackGainDb NOTIFY trackGainChanged)
  Q_PROPERTY(bool trackGainSettled READ trackGainSettled NOTIFY trackGainChanged)
  Q_PROPERTY(bool airDropConfirmVisible READ airDropConfirmVisible NOTIFY selectionGuardChanged)
  Q_PROPERTY(int audioDurationMs READ audioDurationMs NOTIFY audioChanged)
  Q_PROPERTY(bool audioBusy READ audioBusy NOTIFY audioChanged)
  Q_PROPERTY(bool canUndoAudio READ canUndoAudio NOTIFY stateChanged)
  Q_PROPERTY(QString audioErrorLabel READ audioErrorLabel NOTIFY audioChanged)
  Q_PROPERTY(bool generating READ generating NOTIFY audioChanged)
  Q_PROPERTY(bool batchEnabled READ batchEnabled WRITE setBatchEnabled NOTIFY batchChanged)
  Q_PROPERTY(int batchCount READ batchCount WRITE setBatchCount NOTIFY batchChanged)
  Q_PROPERTY(QVariantMap batchState READ batchState NOTIFY batchChanged)
  Q_PROPERTY(QVariantMap productionBatch READ productionBatch NOTIFY productionBatchChanged)
  Q_PROPERTY(int batchSelection READ batchSelection NOTIFY batchChanged)
  Q_PROPERTY(int batchPlaying READ batchPlaying NOTIFY batchChanged)
  Q_PROPERTY(bool batchAdopting READ batchAdopting NOTIFY batchChanged)
  Q_PROPERTY(QString batchError READ batchError NOTIFY batchChanged)
  Q_PROPERTY(QString generatingItemId READ generatingItemId NOTIFY audioChanged)
  Q_PROPERTY(QString generateTaskId READ generateTaskId NOTIFY audioChanged)
  Q_PROPERTY(QString generationLabel READ generationLabel NOTIFY generationChanged)
  Q_PROPERTY(QString generationItemId READ generationItemId NOTIFY generationChanged)
  Q_PROPERTY(QString generationPhase READ generationPhase NOTIFY generationChanged)
  Q_PROPERTY(QString generationStageLabel READ generationStageLabel NOTIFY generationChanged)
  Q_PROPERTY(bool generationRunning READ generationRunning NOTIFY generationChanged)
  Q_PROPERTY(double generationProgress READ generationProgress NOTIFY generationChanged)
  Q_PROPERTY(QString generationError READ generationError NOTIFY generationChanged)
  Q_PROPERTY(QString generationSpeakerId READ generationSpeakerId NOTIFY generationChanged)
  Q_PROPERTY(QString generationTaskId READ generationTaskId NOTIFY generationChanged)
  Q_PROPERTY(bool generationLoudnessEnabled READ generationLoudnessEnabled NOTIFY generationChanged)
  Q_PROPERTY(bool generateConfirmVisible READ generateConfirmVisible NOTIFY audioChanged)
  Q_PROPERTY(bool generateConfirmSaving READ generateConfirmSaving NOTIFY audioChanged)
  Q_PROPERTY(QString generateConfirmError READ generateConfirmError NOTIFY audioChanged)
  Q_PROPERTY(bool canManualRecovery READ canManualRecovery NOTIFY recoveryChanged)
  Q_PROPERTY(bool canRetryAudio READ canRetryAudio NOTIFY recoveryChanged)

  // ---- 复制音轨 / 波形裁剪（M6 第四批 a）----
  // 来源候选：本页已就绪、且不是当前槽的行（服务端还会再核验音轨字节）。
  Q_PROPERTY(QVariantList copySources READ copySources NOTIFY copySourcesChanged)
  Q_PROPERTY(bool canEditAudio READ canEditAudio NOTIFY audioChanged)
  Q_PROPERTY(bool canUndoEdit READ canUndoEdit NOTIFY audioChanged)
  Q_PROPERTY(bool canRedoEdit READ canRedoEdit NOTIFY audioChanged)

  // ---- 分配计划（M6 第四批 b）----
  Q_PROPERTY(bool allocVisible READ allocVisible NOTIFY allocChanged)
  Q_PROPERTY(bool allocBusy READ allocBusy NOTIFY allocChanged)
  Q_PROPERTY(QString trackSyncStatus READ trackSyncStatus NOTIFY stateChanged)
  Q_PROPERTY(bool trackSyncRunning READ trackSyncRunning NOTIFY stateChanged)
  Q_PROPERTY(bool trackSyncFailed READ trackSyncFailed NOTIFY stateChanged)
  Q_PROPERTY(QVariantList allocFamilyLabels READ allocFamilyLabels NOTIFY allocChanged)
  Q_PROPERTY(int allocFamilyIndex READ allocFamilyIndex NOTIFY allocChanged)
  Q_PROPERTY(QVariantList allocModeLabels READ allocModeLabels CONSTANT)
  Q_PROPERTY(int allocModeIndex READ allocModeIndex NOTIFY allocChanged)
  Q_PROPERTY(QVariantList allocSources READ allocSources NOTIFY allocChanged)
  Q_PROPERTY(QVariantList allocPlanRows READ allocPlanRows NOTIFY allocChanged)
  Q_PROPERTY(QString allocStatusLabel READ allocStatusLabel NOTIFY allocChanged)
  Q_PROPERTY(bool allocCanApply READ allocCanApply NOTIFY allocChanged)
  Q_PROPERTY(bool allocRequiresOverwrite READ allocRequiresOverwrite NOTIFY allocChanged)
  Q_PROPERTY(bool allocFamilyLocked READ allocFamilyLocked NOTIFY allocChanged)
  Q_PROPERTY(bool allocAverageAvailable READ allocAverageAvailable NOTIFY allocChanged)
  Q_PROPERTY(QString allocAverageUnavailableReason READ allocAverageUnavailableReason NOTIFY allocChanged)
  Q_PROPERTY(QString allocPreviewToken READ allocPreviewToken NOTIFY allocChanged)

  // ---- 正式导出（M6 第三批）----
  Q_PROPERTY(bool exporting READ exporting NOTIFY exportChanged)
  Q_PROPERTY(bool exportBusy READ exportBusy NOTIFY exportChanged)
  Q_PROPERTY(int exportProgress READ exportProgress NOTIFY exportChanged)
  Q_PROPERTY(QString exportStatus READ exportStatus NOTIFY exportChanged)
  Q_PROPERTY(bool exportConfirmVisible READ exportConfirmVisible NOTIFY exportChanged)
  Q_PROPERTY(QString exportConfirmText READ exportConfirmText NOTIFY exportChanged)

 public:
  LandController(ServiceClient* client, I18nCatalog* i18n, QObject* parent = nullptr,
                 const QString& category = QStringLiteral("land"));

  LandGroupModel* groups() { return &groups_; }
  LandRowModel* rows() { return &rows_; }
  LandRowModel* displayRows() { return &display_rows_; }
  LandRowModel* threeColumnSlots() { return &three_column_slots_; }
  QString audioFilter() const { return audio_filter_; }
  QVariantMap audioStateCounts() const { return audio_state_counts_; }
  QVariantMap overviewAudioCounts() const;
  int totalSlotCount() const { return total_; }

  bool hasSession() const { return has_session_; }
  bool loaded() const { return loaded_; }
  bool busy() const { return busy_; }
  bool toolsWorkflow() const;
  QStringList landProductionGroups() const { return land_production_groups_; }
  bool landScopeConfirmed() const { return land_scope_confirmed_; }
  bool landScopeSaving() const { return land_scope_saving_; }
  Q_INVOKABLE void saveLandProductionScope(bool crew, bool radio);
  bool selectionLocked() const;
  bool canFocusTextRow() const;
  QString category() const { return category_; }
  QString language() const { return language_; }
  QString airGenerationRestriction() const;
  QString noteSpeakerId() const { return note_speaker_id_; }
  QString section() const { return section_; }
  QString projectLabel() const;
  QString countsLabel() const;
  QString completionLabel() const;
  QString completionDetail() const { return completion_detail_; }
  QVariantMap externalTrackStates() const { return completion_payload_.value(QStringLiteral("external_states")).toMap(); }
  QVariantMap directoryTrackRevisions() const { return completion_payload_.value(QStringLiteral("directory_revisions")).toMap(); }
  bool audioDirectoryPreview() const { return audio_source_ == QLatin1String("directory_preview"); }
  bool completionCanRetry() const;
  bool completionCanRefresh() const;
  QString pageLabel() const;
  bool canPrev() const { return offset_ > 0; }
  bool canNext() const { return offset_ + returned_ < matched_; }
  QString emptyLabel() const;
  QString errorLabel() const;
  QString selectedGroupId() const { return group_id_; }
  bool selectedKillEffect() const {
    return selected_row_ >= 0 && rows_.itemCopy(selected_row_).group_id == QLatin1String("air_kill_effects");
  }
  QVariantList threeColumnCategories() const { return three_column_categories_; }
  QVariantList threeColumnTriggers() const { return three_column_triggers_; }
  QVariantMap threeColumnCategoryAudioStates() const { return three_column_category_audio_states_; }
  QVariantMap threeColumnTriggerAudioCounts() const { return three_column_trigger_audio_counts_; }
  QString threeColumnTriggerId() const;
  QVariantMap threeColumnRowWaves() const;

  int selectedRow() const { return selected_row_; }
  QString selectedItemId() const { return selected_id_; }
  bool hasSelection() const { return selected_row_ >= 0; }
  QString selectedFilename() const;
  QString selectedMeta() const;
  QString textDraft() const { return draft_; }
  bool canSaveText() const;
  bool hasUnsavedText() const { return draft_ != draft_base_; }
  bool textWritePending() const { return text_writing_; }
  QString textSaveError() const { return text_save_error_; }
  bool storeReadFailed() const { return store_read_failed_; }
  bool deferUntilTextSaved(std::function<void()> action);
  Q_INVOKABLE void retryTextSave();
  bool textDirty() const;
  QString textStatus() const;

  QString lyricsPath() const { return lyrics_path_; }
  QString lyricsExportPath() const { return resolvedLyricsPath({}); }
  QString lyricsExportName() const;
  QVariantList lyricsPresets() const { return lyrics_presets_; }
  QString lyricsPresetError() const { return lyrics_preset_error_; }
  QString lyricsStatus() const { return lyrics_status_; }
  bool lyricsBusy() const { return lyrics_busy_ || queued_lyrics_; }
  bool lyricsConfirmVisible() const { return lyrics_confirm_visible_; }
  QString lyricsConfirmText() const;
  bool lyricsPreviewVisible() const { return lyrics_preview_visible_; }
  QString lyricsPreviewText() const;
  bool canAdoptLyrics() const { return lyrics_preview_visible_ && !lyrics_busy_; }
  bool lyricsPickerVisible() const { return picker_visible_; }
  bool lyricsPickerLoading() const { return picker_loading_; }
  QVariantList lyricsPickerRows() const { return picker_rows_; }
  QVariantList lyricsPickerPreview() const { return picker_preview_; }
  QString lyricsPickerSelectedId() const { return picker_id_; }
  QString lyricsPickerSelectedName() const { return picker_name_; }
  bool lyricsPickerRemember() const { return picker_remember_; }
  QString lyricsPickerRememberedId() const { return remembered_preset_; }
  QVariantMap lyricsCurrent() const { return current_lyrics_; }
  QString lyricsPickerError() const { return picker_error_; }
  bool lyricsSwitchConfirmVisible() const { return switch_confirm_; }
  bool lyricsRestorePending() const { return restore_pending_; }

  PlaybackController* player();
  bool hasAudio() const { return has_audio_; }
  bool audioReady() const { return audio_state_ == QLatin1String("ready") && !playback_check_pending_; }
  QString audioStateLabel() const;
  QString audioDetail() const { return audio_detail_; }
  QString audioDurationLabel() const;
  QString audioFormatLabel() const;
  QString audioSourceLabel() const;
  QVariantMap normalization() const { return normalization_; }
  QString peaksPath() const { return peaks_path_; }
  QString peaksSha256() const { return peaks_sha_; }
  QString audioBaseId() const { return playback_track_.value(QStringLiteral("base_id")).toString(); }
  bool hasGainTrack() const;
  qreal trackGainDb() const { return preview_gain_db_.value_or(saved_gain_db_); }
  bool trackGainSettled() const { return !preview_gain_db_ && !pending_gain_.contains(selected_id_); }
  int audioDurationMs() const { return audio_duration_ms_; }
  bool audioBusy() const { return audio_busy_ || playback_check_pending_; }
  bool canUndoAudio() const { return undo_available_ && !busy_ && !audioBusy(); }
  QString audioErrorLabel() const;
  bool generating() const { return generating_; }
  QString generatingItemId() const { return generate_item_id_; }
  QString generateTaskId() const { return generate_task_id_; }
  QString generationLabel() const;
  QString generationItemId() const { return generation_item_; }
  QString generationPhase() const;
  QString generationStageLabel() const;
  bool generationRunning() const { return generation_running_; }
  double generationProgress() const;
  QString generationError() const;
  QString generationSpeakerId() const { return generation_speaker_; }
  QString generationTaskId() const { return generation_task_; }
  bool generationLoudnessEnabled() const { return generation_loudness_; }
  bool generateConfirmVisible() const { return generate_confirm_visible_; }
  bool generateConfirmSaving() const { return generate_confirm_saving_; }
  QString generateConfirmError() const { return generate_confirm_error_; }
  bool canManualRecovery() const;
  bool canRetryAudio() const;

  bool exporting() const { return exporting_; }
  bool exportBusy() const { return export_busy_; }
  int exportProgress() const { return export_progress_; }
  QString exportStatus() const { return export_status_; }
  bool exportConfirmVisible() const { return export_confirm_visible_; }
  QString exportConfirmText() const;

  QVariantList copySources() const { return copy_sources_; }
  bool canEditAudio() const {
    return audioReady() && !audioDirectoryPreview() && !audio_busy_ && !(generation_running_ && selected_id_ == generation_item_);
  }
  bool canUndoEdit() const { return audio_can_undo_; }
  bool canRedoEdit() const { return audio_can_redo_; }

  bool allocVisible() const { return alloc_visible_; }
  bool allocBusy() const { return alloc_busy_; }
  QString trackSyncStatus() const { return track_sync_status_; }
  bool trackSyncRunning() const { return track_sync_running_; }
  bool trackSyncFailed() const { return track_sync_failed_; }
  QVariantList allocFamilyLabels() const;
  int allocFamilyIndex() const { return alloc_family_index_; }
  QVariantList allocModeLabels() const;
  int allocModeIndex() const { return alloc_mode_index_; }
  QVariantList allocSources() const { return alloc_sources_; }
  QVariantList allocPlanRows() const { return alloc_plan_rows_; }
  QString allocStatusLabel() const { return alloc_status_; }
  bool allocCanApply() const { return alloc_can_apply_ && !alloc_busy_; }
  bool allocRequiresOverwrite() const { return alloc_requires_overwrite_; }
  bool allocFamilyLocked() const { return alloc_family_locked_; }
  bool allocAverageAvailable() const;
  QString allocAverageUnavailableReason() const;
  QString allocPreviewToken() const { return alloc_preview_token_; }

  Q_INVOKABLE void reload();
  Q_INVOKABLE void refresh();
  // 页面可见性（Shell 切页驱动）：首访建会话并读表，之后每次进入刷新一次。
  void setActive(bool active);
  void setInferenceController(InferController* controller);
  Q_INVOKABLE void selectGroup(const QString& group_id);
  Q_INVOKABLE void selectThreeColumnCategory(const QString& group_id);
  Q_INVOKABLE void setLandThreeColumnActive(bool active);
  Q_INVOKABLE void selectThreeColumnTrigger(const QString& trigger_id);
  Q_INVOKABLE void selectThreeColumnSlot(const QString& item_id);
  Q_INVOKABLE void requestThreeColumnRowWave(const QString& item_id);
  Q_INVOKABLE QVariantMap deskSlot(const QString& itemId, bool source) const;
  Q_INVOKABLE void generateThreeColumnSlot(const QString& item_id);
  Q_INVOKABLE void exportThreeColumnSlot(const QString& item_id);
  Q_INVOKABLE void setQuery(const QString& query);
  Q_INVOKABLE void setAudioFilter(const QString& filter);
  Q_INVOKABLE void nextPage();
  Q_INVOKABLE void prevPage();
  Q_INVOKABLE void selectRow(int row);
  Q_INVOKABLE void toggleFamily(const QString& family_id);
  Q_INVOKABLE void setAudioSelection(bool selected);
  Q_INVOKABLE void setLanguage(const QString& language);
  Q_INVOKABLE void setSection(const QString& section);
  Q_INVOKABLE void retryCompletion();
  Q_INVOKABLE void refreshCompletedFiles();
  void refreshCompletionContext();
  Q_INVOKABLE void setTextDraft(const QString& text);
  Q_INVOKABLE void saveText();
  // 台词表：path 为空时用记住的位置 / 默认位置（保存）；预览必须给真实文件。
  Q_INVOKABLE void exportLyrics(const QString& path);
  Q_INVOKABLE void saveLyricsPreset(const QString& name);
  Q_INVOKABLE QString beginLyricsPreset();
  Q_INVOKABLE void clearLyricsPresetError();
  Q_INVOKABLE void refreshLyricsPresets();
  Q_INVOKABLE void beginLyricsPicker();
  Q_INVOKABLE void selectLyricsPreset(const QString& id);
  Q_INVOKABLE void setLyricsPickerRemember(bool remember);
  Q_INVOKABLE void openSelectedLyricsPreset();
  Q_INVOKABLE void cancelLyricsPicker();
  Q_INVOKABLE void beginRestoreLyrics();
  Q_INVOKABLE void confirmLyricsSwitch();
  Q_INVOKABLE void cancelLyricsSwitch();
  Q_INVOKABLE void confirmLyricsOverwrite();
  Q_INVOKABLE void cancelLyrics();
  Q_INVOKABLE void previewLyrics(const QString& path);
  Q_INVOKABLE void adoptLyrics();
  Q_INVOKABLE QString label(const QString& key) const;

  // 逐槽音频：导入本地文件、插入 0.1 秒静音、撤销上次音频变更、试听。
  int killEffectCount() const { return kill_effect_count_; }
  Q_INVOKABLE QVariantMap airManualTarget(const QString& item_id);
  Q_INVOKABLE void importAudio(const QString& path, bool addKillEffect = false, QVariantMap target = {});
  Q_INVOKABLE void removeKillEffect(const QString& id, QVariantMap target = {});
  Q_INVOKABLE void createKillEffect();
  Q_INVOKABLE void requestAirRowWave(const QString& item_id);
  Q_INVOKABLE void prefetchAirRows(int first, int last);
  Q_INVOKABLE bool acceptsAirDrop(const QUrl& url) const;
  Q_INVOKABLE bool dropAirRow(const QString& item_id, const QUrl& url, QVariantMap target = {});
  Q_INVOKABLE bool acceptsLandDrop(const QString& item_id, const QUrl& url) const;
  Q_INVOKABLE bool dropLandRow(const QString& item_id, const QUrl& url);
  Q_INVOKABLE void finishAirDrop(bool accept);
  Q_INVOKABLE void exportAirRow(const QString& item_id);
  bool airDropConfirmVisible() const { return !air_drop_id_.isEmpty(); }
  Q_INVOKABLE void insertSilence();
  Q_INVOKABLE void undoAudio();
  Q_INVOKABLE void toggleAudio();
  Q_INVOKABLE void previewTrackGain(qreal db);
  Q_INVOKABLE void saveTrackGain();
  Q_INVOKABLE void toggleAudioRange(qreal start_ratio, qreal end_ratio);
  Q_INVOKABLE void pauseAudio();
  Q_INVOKABLE void seekAudio(qreal ratio);
  // 逐槽生成：脏台词先存再提交；已有音频需二次确认。
  Q_INVOKABLE void generateAudio();
  Q_INVOKABLE void generateRow(int row);
  bool batchEnabled() const { return batch_enabled_; }
  int batchCount() const { return batch_count_; }
  QVariantMap batchState() const { return batch_state_; }
  QVariantMap productionBatch() const { return production_batch_; }
  Q_INVOKABLE void previewProductionBatch();
  Q_INVOKABLE void dismissProductionPreview();
  Q_INVOKABLE void confirmProductionBatch();
  Q_INVOKABLE void stopProductionBatch();
  int batchSelection() const { return batch_selection_; }
  int batchPlaying() const;
  bool batchAdopting() const { return batch_adopting_; }
  QString batchError() const { return batch_error_; }
  void setBatchEnabled(bool enabled);
  void setBatchCount(int count);
  Q_INVOKABLE void selectBatchCandidate(int number);
  Q_INVOKABLE void playBatchCandidate(int number);
  Q_INVOKABLE void adoptBatchCandidate();
  Q_INVOKABLE void cancelBatchGeneration();
  Q_INVOKABLE void confirmGenerate(bool remember = false);
  Q_INVOKABLE void retryGeneration(const QString& item_id);
  Q_INVOKABLE void cancelGenerate();
  Q_INVOKABLE void openManualRecovery();
  Q_INVOKABLE void openAirRowRecovery(const QString& itemId, const QString& failureId);
  Q_INVOKABLE void retryAudio();
  void adoptManualReady(const QVariantMap& identity);
  // 导出全部已就绪槽位：先预览冲突，确认后按已核实的分组目录发布。
  Q_INVOKABLE void generateExport();
  Q_INVOKABLE void exportScope(const QString& scope);
  Q_INVOKABLE void confirmExport();
  Q_INVOKABLE void skipExistingExports();
  Q_INVOKABLE void cancelExport();

  // 复制音轨：把另一槽已确认音轨的当前剪辑字节复制到当前槽（不重新响度处理）。
  Q_INVOKABLE void copyAudio(const QString& source_item_id);
  // 波形裁剪：operation 为 keep/remove 时 selection 是界面波形上的比例区间，
  // undo/redo/restore 忽略 selection；服务端换算基底帧。
  Q_INVOKABLE void editAudio(const QString& operation, qreal start_ratio, qreal end_ratio);
  // 分配计划：家族级循环复制（fill/rearrange/average），预览确认后一次提交。
  Q_INVOKABLE void openAllocation();
  Q_INVOKABLE void syncArtilleryCoordinates();
  Q_INVOKABLE void syncCrewTracks(const QString& event);
  Q_INVOKABLE void resetTrackSyncFeedback();
  Q_INVOKABLE void openAllocationForFamily(const QString& family_id);
  Q_INVOKABLE void closeAllocation();
  Q_INVOKABLE void setAllocFamilyIndex(int index);
  Q_INVOKABLE void setAllocModeIndex(int index);
  Q_INVOKABLE void toggleAllocSource(int index);
  Q_INVOKABLE void applyAllocation(bool confirm_overwrite = false,
                                   const QString& confirmed_token = QString());

  // 测试/离线投影：直接喂一份 `land.store.get` 结果。
  void applyStore(const QVariantMap& payload);
  // 测试/离线投影：直接喂一份 `land.audio.get` 结果。
  void applyAudio(const QVariantMap& payload);
  // 测试：模拟「当前打开的是陆战项目」。
  void setSessionForTest(bool has_session, const QString& path);

 signals:
  void recoveryChanged();
  void manualPreparationRequested(QVariantMap context);
  void airRecoveryLocated(int displayRow);
  void completionChanged();
  void selectionGuardChanged();
  void stateChanged();
  void landScopeSaved();
  void selectionChanged();
  void patchTrackChanged(const QString& itemId);
  void threeColumnChanged();
  void threeColumnWavesChanged();
  void audioFilterChanged();
  void airQueryCleared();
  void audioStateCountsChanged();
  void audioMenuStatesChanged();
  void audioFilterTransition(const QString& filename, const QString& state);
  void textChanged();
  void textWriteFinished(bool success);
  void lyricsChanged();
  void lyricsPresetAccepted();
  void audioChanged();
  void trackGainChanged();
  void generationChanged();
  void batchChanged();
  void productionBatchChanged();
  void exportChanged();
  void copySourcesChanged();
  void allocChanged();

 private:
  InferController* inference_ = nullptr;
  using Reply = std::function<void(bool, const QVariantMap&, const QString&,
                                   const QVariantMap&)>;
  void request(const QString& op, const QVariantMap& payload, Reply cb);
  void ensureSessionThen(std::function<void()> load);
  void syncTrackAudio(const QString& operation, const QString& label, QVariantMap payload);
  void loadPage(bool ensure);
  void enterLyricsSelection();
  void applyLyricsSelection(const QString& operation, const QVariantMap& options);
  void loadAudio();
  bool takeAirTarget(const QString& item_id, QVariantMap& target);
  void loadPlaybackSource();
  void clearRowWaves();
  void readAirThumbnails();
  void setAirRowWave(const QString& item_id, const QVariantMap& wave);
  void setAirWaveResult(const QString& item_id, const QVariantMap& payload);
  void scheduleCompletionSync();
  void syncCompletion();
  bool completionEligible() const;
  bool landDirectoryPreviewOnly() const;
  bool completionContextCurrent(const QVariantMap& context) const;
  bool completionMatches(const QVariantMap& payload) const;
  void acceptCompletion(const QVariantMap& payload);
  void stopCompletion(bool preserve_display = false);
  void sendCompletionStop(const QVariantMap& context);
  void clearAudio();
  void invalidatePlaybackCheck();
  bool samePlaybackSource(const QVariantMap& payload) const;
  bool waitingForSamePlayback(const QVariantMap& payload) const;
  void verifyPlayback(bool play_after, qreal seek_ratio = -1,
                      qreal start_ratio = 0, qreal end_ratio = 1);
  void adoptRevision(const QVariant& revision);
  void saveTextInternal(bool then_generate);
  void finishTextNavigation();
  void submitGenerate(bool confirm_replace, const QString& item_id = {}, const QString& retry_task = {});
  void withGenerationReference(const QString& item_id, std::function<void()> action);
  bool generationContextCurrent() const;
  void generateSelectedAudio();
  void startBatchGeneration();
  void readProductionBatch();
  void applyProductionBatch(const QVariantMap& state);
  void acceptBatchState(const QVariantMap& state);
  QVariantMap batchCandidate(int number) const;
  void clearBatchGeneration();
  void updateGeneration(const QVariantMap& detail);
  void refreshGeneration();
  void previewExport(const QVariantMap& selection);
  void submitTrackGain(const QVariantMap& payload);
  void resumeTrackWrites(bool ok);
  void startExport(bool overwrite, bool skipExisting = false);
  QString exportSummary(const QVariantMap& payload) const;
  void rebuildCopySources();
  void rebuildGroups();
  void rebuildDisplayRows();
  void rebuildThreeColumnSlots();
  void acceptCommittedLandTracks(const QVariantList& updates);
  QVariantList buildThreeColumnTriggers() const;
  void refreshThreeColumnMenus();
  void rebuildAudioMenuStates();
  void rebuildAudioStateCounts();
  QVariantMap countsForAudioSlots(const QStringList& ids) const;
  // 只读统计投影内部实现：按分组聚合已观测的成品状态；仅给 overviewAudioCounts 用
  QVariantMap aggregateGroupAudioCounts() const;
  void acceptAudioStates(const QVariantMap& states);
  void resetAllocation();
  void openAllocationAt(int index, bool locked);
  QVariantMap allocationFamily(const QString& family_id) const;
  void invalidateAllocationPreview();
  void requestAllocPreview();
  void rebuildAllocSources(bool preserve_selection = false);
  QStringList checkedAllocSources() const;
  void applyAllocPlan(const QVariantMap& plan);
  void setError(const QString& code, const QString& detail);
  void clearError();
  void resetForProject();
  QString statusKey(const QString& status) const;
  QString resolvedLyricsPath(const QString& path) const;
  void submitLyricsExport(QVariantMap options);
  QVariantMap storePayload() const;

  ServiceClient* client_ = nullptr;
  I18nCatalog* i18n_ = nullptr;
  const QString category_;
  QString language_;
  QString note_speaker_id_;
  QString section_;
  LandGroupModel groups_;
  QVector<LandGroupModel::Item> all_groups_;
  bool land_three_column_active_ = true;
  QString loaded_group_;
  QVariantList three_column_categories_, three_column_triggers_;
  QVariantMap three_column_category_audio_states_, three_column_trigger_audio_counts_;
  QHash<QString, QString> three_column_selected_items_;
  LandRowModel rows_;
  LandRowModel display_rows_;
  LandRowModel three_column_slots_;
  QString audio_filter_ = QStringLiteral("all");
  QVariantMap audio_state_counts_;
  QVariantMap audio_states_;
  QString remembered_production_group_;
  QString remembered_production_section_;
  QSet<QString> expanded_families_;
  bool expand_search_results_ = false;
  QHash<QString, QVariantMap> air_waves_;
  quint64 next_wave_request_ = 0;
  QTimer thumbnail_timer_;
  int thumbnail_first_ = 0, thumbnail_last_ = -1;
  bool thumbnails_in_flight_ = false;
  QString air_drop_id_, air_drop_path_;
  QVariantMap air_drop_target_;

  bool has_session_ = false;
  bool session_pending_ = false;
  bool active_ = false;
  quint64 project_generation_ = 0;
  // Coalesce existing selection/dirty/busy notifications; this timer is not a
  // filesystem watcher. Only the original Python monitor observes the output.
  QTimer completion_sync_;
  quint64 completion_generation_ = 0;
  QVariantMap completion_context_;
  QVariantMap completion_payload_;
  QVariantMap completion_last_select_;
  QVariantMap completion_last_ready_;
  QString completion_detail_;
  bool completion_start_pending_ = false;
  bool completion_start_attempted_ = false;
  bool completion_select_pending_ = false;
  bool completion_retry_requested_ = false;
  bool completion_rescan_requested_ = false;
  bool completion_refresh_pending_ = false;
  bool external_store_refresh_ = false;
  QSet<QString> external_updated_ids_;
  bool audio_refresh_pending_ = false;
  bool audio_selection_ = false;
  bool loaded_ = false;
  bool busy_ = false;
  QStringList land_production_groups_{QStringLiteral("crew"), QStringLiteral("radio")};
  bool land_scope_confirmed_ = false;
  bool land_scope_saving_ = false;
  QString session_path_;
  QString project_name_;
  QString group_id_;
  QString query_;
  int offset_ = 0;
  // The existing service permits 400; each reviewed category fits in this page.
  int limit_ = 400;
  int matched_ = 0;
  int returned_ = 0;
  QVariant revision_ = 0;
  bool initialized_ = false;
  int total_ = 0;
  int kill_effect_count_ = 0;
  int ready_ = 0;
  int with_audio_ = 0;
  int groups_count_ = 0;
  QString empty_code_;
  QString error_code_;
  QString error_detail_;

  int selected_row_ = -1;
  QString selected_id_;
  QString selected_filename_;
  QString selected_meta_;
  QString draft_;
  QString draft_base_;
  int draft_text_revision_ = 0;
  bool text_writing_ = false;
  bool save_requested_again_ = false;
  QString text_save_error_;
  bool store_read_failed_ = false;
  std::function<void()> after_text_saved_;
  // P1.2 草稿袋：换槽时未保存的台词按 item_id 收纳，回切恢复；切项目清空。
  QHash<QString, QString> draft_stash_;
  QString text_status_;

  QString lyrics_path_;
  QString lyrics_default_path_;
  QString lyrics_status_;
  bool lyrics_busy_ = false;
  bool queued_lyrics_ = false;
  QVariantMap queued_lyrics_request_;
  QVariantMap pending_lyrics_request_;
  QVariantList lyrics_presets_;
  QString lyrics_preset_error_;
  bool lyrics_confirm_visible_ = false;
  QString pending_export_path_;
  QString pending_export_sha_;
  bool lyrics_preview_visible_ = false;
  QString preview_path_;
  QString preview_sha_;
  QVariant preview_revision_ = 0;
  QVariantMap preview_counts_;
  bool lyrics_pending_ = false;
  bool picker_visible_ = false;
  bool picker_loading_ = false;
  bool picker_remember_ = false;
  bool switch_confirm_ = false;
  bool restore_pending_ = false;
  bool lyrics_entry_pending_ = true;
  bool lyrics_selection_refresh_ = false;
  int picker_sequence_ = 0;
  QVariantList picker_rows_;
  QVariantList picker_preview_;
  QString picker_id_;
  QString picker_name_;
  QString remembered_preset_;
  QString picker_error_;
  QVariantMap current_lyrics_;

  PlaybackController* player_ = nullptr;
  bool has_audio_ = false;
  bool undo_available_ = false;
  bool audio_busy_ = false;
  QString audio_state_;
  QString audio_detail_;
  QString audio_source_;
  QString audio_path_;
  QString delivery_path_;
  QString playback_sha_;
  QVariantMap playback_track_;
  QString wave_key_;
  QVariantMap normalization_;
  QHash<QString, QVariantMap> pending_gain_, queued_gain_;
  std::function<void()> deferred_clip_edit_;
  std::function<void()> deferred_export_;
  bool clip_edit_pending_ = false;
  qreal saved_gain_db_ = 0;
  std::optional<qreal> preview_gain_db_;
  bool playback_check_pending_ = false;
  int playback_check_seq_ = 0;
  std::function<void()> playback_resume_;
  QString audio_error_code_;
  QString audio_error_detail_;
  QString peaks_path_;
  QString peaks_sha_;
  int audio_duration_ms_ = 0;
  int audio_sample_rate_ = 0, audio_channels_ = 0, audio_bit_depth_ = 0;
  int audio_seq_ = 0;
  bool generating_ = false;
  bool batch_enabled_ = false;
  int batch_count_ = 4;
  int batch_selection_ = 0;
  bool batch_adopting_ = false;
  QVariantMap batch_state_;
  QVariantMap production_batch_;
  quint64 production_batch_seq_ = 0;
  QString batch_error_;
  PlaybackController* batch_player_ = nullptr;
  bool generate_confirm_visible_ = false;
  bool generate_confirm_saving_ = false;
  QString generate_confirm_error_;
  QVariantMap generate_confirm_slot_;
  quint64 generation_context_ = 0;
  QString generation_language_;
  QString waiting_reference_item_;
  QSet<QString> generation_reconfirm_;
  bool pending_generate_ = false;
  QString generate_task_id_;
  QString generate_item_id_;
  QVariantMap generation_detail_;
  QString generation_file_;
  QString generation_item_;
  QString generation_task_;
  QString generation_speaker_;
  bool generation_loudness_ = true;
  bool generation_running_ = false;
  qint64 generation_started_ = 0;
  qint64 generation_finished_ = 0;
  QTimer generation_clock_;
  QVariantMap audio_identity_;
  QString audio_owner_;
  QString preparation_id_;
  bool manual_auto_pending_ = false;
  QString auto_recovery_id_;
  QSet<QString> manual_shown_;

  bool exporting_ = false;
  bool export_busy_ = false;
  int export_progress_ = 0;
  QString export_status_;
  bool export_confirm_visible_ = false;
  int export_conflicts_ = 0;
  int export_jobs_ = 0;
  QVariantMap export_selection_;

  // 复制音轨 / 裁剪 / 分配计划（M6 第四批）
  QVariantList copy_sources_;
  bool audio_can_undo_ = false;
  bool audio_can_redo_ = false;
  QVariantList alloc_families_;      // {family_id, label} 原样存 store 投影
  QVariantList alloc_sources_;       // {item_id, filename, checked}
  QVariantList alloc_plan_rows_;
  QString alloc_status_;
  bool alloc_fill_failed_ = false;
  QString alloc_family_id_;
  QString alloc_mode_ = QStringLiteral("fill");
  int alloc_family_index_ = -1;
  int alloc_mode_index_ = 0;
  bool alloc_visible_ = false;
  bool alloc_busy_ = false;
  bool track_sync_running_ = false;
  bool track_sync_failed_ = false;
  QString track_sync_status_;
  bool alloc_pending_ = false;       // busy 期间勾选又变了：完成后补一次预览
  bool alloc_can_apply_ = false;
  bool alloc_requires_overwrite_ = false;
  bool alloc_family_locked_ = false;
  bool alloc_applying_ = false;
  // 刚写好"已写入 N 槽"摘要：紧随其后的整页重读与音频事件都是本次提交自己的回声，
  // 不能再反手重预览，否则摘要在同一轮里被抹成空白。
  bool alloc_summary_hold_ = false;
  quint64 alloc_request_ = 0;
  QVariant alloc_preview_revision_;
  QString alloc_preview_token_;
};

}  // namespace vocalis::app
