// 04 推理生成控制器（M5.3）：flow.infer.options / history / start + 参考样本。
//
// 参考音频取自 01 的真实标注行（flow.annotation.get：名称/时长/识别文本），
// 生成走服务侧请求合成（模型对 = models/pairs.json 的 usable 记录），
// 历史 = 该说话人的 inference 任务记录 + 真实产物路径。
#pragma once

#include <QAbstractListModel>
#include <QHash>
#include <QMap>
#include <QObject>
#include <QString>
#include <QUrl>
#include <QVariantMap>
#include <QTimer>

#include <functional>
#include <memory>

#include "app/playback_controller.h"
#include "app/reference_management_controller.h"
#include "app/service_client.h"

namespace vocalis::app {

class I18nCatalog;

class InferRefModel : public QAbstractListModel {
  Q_OBJECT
  Q_PROPERTY(int count READ count NOTIFY countChanged)

 public:
  enum Role { ItemIdRole = Qt::UserRole + 1, NameRole, DurationRole, TextRole };
  struct Item {
    QString item_id;
    QString name;
    QString duration;
    QString text;
    QString audio_path;
    QString language;
  };

  explicit InferRefModel(QObject* parent = nullptr);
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

class InferCardModel : public QAbstractListModel {
  Q_OBJECT
  Q_PROPERTY(int count READ count NOTIFY countChanged)

 public:
  enum Role { CardIdRole = Qt::UserRole + 1, NameRole, TextRole, DurationRole, AvailableRole,
              LangRole };
  struct Item {
    QString card_id;
    QString name;
    QString text;
    QString duration;
    QString lang;
    bool available = false;
  };

  explicit InferCardModel(QObject* parent = nullptr);
  int rowCount(const QModelIndex& parent = QModelIndex()) const override;
  QVariant data(const QModelIndex& index, int role) const override;
  QHash<int, QByteArray> roleNames() const override;
  int count() const { return items_.size(); }
  Item itemCopy(int row) const;
  void setItems(QVector<Item> items);

 signals:
  void countChanged();

 private:
  QVector<Item> items_;
};

// 04 合成参数（项目草稿）：类型与选项由 C++ 静态表 + 服务投影共同决定。
class SynthesisSettingsModel : public QAbstractListModel {
  Q_OBJECT
  Q_PROPERTY(int count READ count NOTIFY countChanged)

 public:
  enum Role { KeyRole = Qt::UserRole + 1, LabelRole, ValueRole, KindRole,
              ChoicesRole, ChoiceValuesRole, ChoiceIndexRole };
  enum Kind { Integer = 0, Number, Boolean, Choice };
  struct Item {
    QString key;
    QString label;
    QString value;
    Kind kind = Number;
    QStringList choices;
    QStringList choice_values;
    int choice_index = 0;
  };

  explicit SynthesisSettingsModel(QObject* parent = nullptr);
  int rowCount(const QModelIndex& parent = QModelIndex()) const override;
  QVariant data(const QModelIndex& index, int role) const override;
  QHash<int, QByteArray> roleNames() const override;
  int count() const { return items_.size(); }
  void setItems(QVector<Item> items);
  Item itemCopy(int row) const;
  void setValueText(int row, const QString& value);
  void setChoiceIndex(int row, int index);

 signals:
  void countChanged();

 private:
  QVector<Item> items_;
};

class InferHistoryModel : public QAbstractListModel {  Q_OBJECT
  Q_PROPERTY(int count READ count NOTIFY countChanged)

 public:
  enum Role { TaskIdRole = Qt::UserRole + 1, TimeRole, DurationRole, StatusRole, OutputRole,
              FailedRole, ModelsRole };
  struct Item {
    QString task_id;
    QString time;
    QString duration;
    int duration_ms = 0;
    QString status;
    QString output;
    QString models;
    bool failed = false;
  };

  explicit InferHistoryModel(QObject* parent = nullptr);
  int rowCount(const QModelIndex& parent = QModelIndex()) const override;
  QVariant data(const QModelIndex& index, int role) const override;
  QHash<int, QByteArray> roleNames() const override;
  int count() const { return items_.size(); }
  QString rowDuration(int row) const { return row >= 0 && row < items_.size() ? items_.at(row).duration : QString(); }
  Item itemCopy(int row) const { return row >= 0 && row < items_.size() ? items_.at(row) : Item(); }
  bool rowFailed(int row) const { return row >= 0 && row < items_.size() && items_.at(row).failed; }
  void setItems(QVector<Item> items);

 signals:
  void countChanged();

 private:
  QVector<Item> items_;
};

class InferController : public QObject {
  Q_OBJECT
  Q_PROPERTY(InferRefModel* refs READ refs CONSTANT)
  Q_PROPERTY(InferHistoryModel* history READ history CONSTANT)
  Q_PROPERTY(InferCardModel* cards READ cards CONSTANT)
  Q_PROPERTY(ReferenceManagementController* referenceManager READ referenceManager CONSTANT)
  Q_PROPERTY(QStringList cardNames READ cardNames NOTIFY cardsChanged)
  Q_PROPERTY(int selectedCard READ selectedCard NOTIFY cardsChanged)
  Q_PROPERTY(bool hasCard READ hasCard NOTIFY cardsChanged)
  Q_PROPERTY(QString cardLabel READ cardLabel NOTIFY cardsChanged)
  Q_PROPERTY(QString cardText READ cardText NOTIFY cardsChanged)
  Q_PROPERTY(PlaybackController* cardPreview READ cardPreview CONSTANT)
  Q_PROPERTY(QString cardsSummary READ cardsSummary NOTIFY cardsChanged)
  Q_PROPERTY(bool canSaveCard READ canSaveCard NOTIFY selectionChanged)
  Q_PROPERTY(bool canRemoveCard READ canRemoveCard NOTIFY cardsChanged)
  Q_PROPERTY(int selectedRef READ selectedRef NOTIFY selectionChanged)
  Q_PROPERTY(QString referenceName READ referenceName NOTIFY selectionChanged)
  Q_PROPERTY(QString referenceDuration READ referenceDuration NOTIFY selectionChanged)
  Q_PROPERTY(QString referenceText READ referenceText NOTIFY selectionChanged)
  Q_PROPERTY(bool hasReference READ hasReference NOTIFY selectionChanged)

  Q_PROPERTY(QString targetText READ targetText WRITE setTargetText NOTIFY targetChanged)
  Q_PROPERTY(int targetLength READ targetLength NOTIFY targetChanged)
  Q_PROPERTY(bool canGenerate READ canGenerate NOTIFY targetChanged)

  Q_PROPERTY(QString modelLabel READ modelLabel NOTIFY snapshotChanged)
  Q_PROPERTY(QString productionModelLabel READ productionModelLabel NOTIFY snapshotChanged)
  Q_PROPERTY(bool productionModelMissing READ productionModelMissing NOTIFY snapshotChanged)
  Q_PROPERTY(QString productionModelVersion READ productionModelVersion NOTIFY snapshotChanged)
  Q_PROPERTY(QString productionSpeakerName READ productionSpeakerName NOTIFY snapshotChanged)
  Q_PROPERTY(QVariantList productionSpeakers READ productionSpeakers NOTIFY snapshotChanged)
  Q_PROPERTY(QString productionSpeakerId READ productionSpeakerId NOTIFY snapshotChanged)
  Q_PROPERTY(bool productionSpeakerPending READ productionSpeakerPending NOTIFY snapshotChanged)
  Q_PROPERTY(QString productionGenerationState READ productionGenerationState NOTIFY productionGenerationChanged)
  Q_PROPERTY(QString productionGenerationHint READ productionGenerationHint NOTIFY productionGenerationChanged)
  Q_PROPERTY(bool productionGenerationAllowed READ productionGenerationAllowed NOTIFY productionGenerationChanged)
  Q_PROPERTY(QVariantMap modelSelection READ modelSelection NOTIFY snapshotChanged)
  Q_PROPERTY(QString modelSelectionError READ modelSelectionError NOTIFY snapshotChanged)
  Q_PROPERTY(bool modelSelecting READ modelSelecting NOTIFY snapshotChanged)
  Q_PROPERTY(QVariantMap externalModel READ externalModel NOTIFY externalModelChanged)
  Q_PROPERTY(QVariantMap externalInspection READ externalInspection NOTIFY externalInspectionChanged)
  Q_PROPERTY(bool externalModelBusy READ externalModelBusy NOTIFY externalModelChanged)
  Q_PROPERTY(QString externalModelError READ externalModelError NOTIFY externalModelChanged)
  Q_PROPERTY(QString deviceLabel READ deviceLabel NOTIFY snapshotChanged)
  Q_PROPERTY(QString paramsLabel READ paramsLabel NOTIFY snapshotChanged)
  Q_PROPERTY(QString outputLabel READ outputLabel NOTIFY snapshotChanged)
  Q_PROPERTY(bool modelsReady READ modelsReady NOTIFY snapshotChanged)

  Q_PROPERTY(bool cpufastSelectable READ cpufastSelectable NOTIFY cpufastChanged)
  Q_PROPERTY(bool cpufastChecked READ cpufastChecked NOTIFY cpufastChanged)
  Q_PROPERTY(QString cpufastNote READ cpufastNote NOTIFY cpufastChanged)

  // ---- 合成参数（项目草稿；与 Widgets 同一 audio_workspace*.json）----
  Q_PROPERTY(SynthesisSettingsModel* synthesis READ synthesis CONSTANT)
  Q_PROPERTY(int synthesisRevision READ synthesisRevision NOTIFY synthesisChanged)
  Q_PROPERTY(bool synthesisDirty READ synthesisDirty NOTIFY synthesisChanged)
  Q_PROPERTY(bool canSaveSynthesis READ canSaveSynthesis NOTIFY synthesisChanged)
  Q_PROPERTY(QString synthesisErrorLabel READ synthesisErrorLabel NOTIFY synthesisChanged)
  Q_PROPERTY(QVariantMap debugSettings READ synthesisPayload NOTIFY synthesisChanged)
  Q_PROPERTY(bool debugReady READ debugReady NOTIFY synthesisChanged)
  Q_PROPERTY(bool productionKeepRandom READ productionKeepRandom NOTIFY productionRandomChanged)
  Q_PROPERTY(bool productionRandomReady READ productionRandomReady NOTIFY productionRandomChanged)
  Q_PROPERTY(bool canLockProductionSeed READ canLockProductionSeed NOTIFY productionRandomChanged)
  Q_PROPERTY(QString productionSeedLabel READ productionSeedLabel NOTIFY productionRandomChanged)
  Q_PROPERTY(QString productionRandomError READ productionRandomError NOTIFY productionRandomChanged)
  Q_PROPERTY(QVariantList sampleStepChoices READ sampleStepChoices NOTIFY synthesisChanged)
  Q_PROPERTY(QStringList languageChoices READ languageChoices NOTIFY synthesisChanged)
  Q_PROPERTY(QStringList languageValues READ languageValues NOTIFY synthesisChanged)
  Q_PROPERTY(QStringList splitChoices READ splitChoices NOTIFY synthesisChanged)
  Q_PROPERTY(QStringList splitValues READ splitValues NOTIFY synthesisChanged)
  Q_PROPERTY(QString referenceLanguage READ referenceLanguage NOTIFY selectionChanged)

  // ---- 参考卡片编辑（复用 flow.cards.save 的 card_id 分支）----
  Q_PROPERTY(bool cardEditActive READ cardEditActive NOTIFY cardEditChanged)
  Q_PROPERTY(QString cardEditName READ cardEditName WRITE setCardEditName NOTIFY cardEditChanged)
  Q_PROPERTY(QString cardEditText READ cardEditText WRITE setCardEditText NOTIFY cardEditChanged)
  Q_PROPERTY(QString cardEditLang READ cardEditLang WRITE setCardEditLang NOTIFY cardEditChanged)
  Q_PROPERTY(bool canSaveCardEdit READ canSaveCardEdit NOTIFY cardEditChanged)

  Q_PROPERTY(bool busy READ busy NOTIFY stateChanged)
  Q_PROPERTY(bool hasSession READ hasSession NOTIFY stateChanged)
  // 常驻推理会话控制面（后端 TaskManager 已有预热/释放/可见性，此前前端完全够不着：
  // 每次生成吃冷启动、显存不能主动放、离开页面也不注销可见性 owner）。
  Q_PROPERTY(bool sessionSupported READ sessionSupported NOTIFY sessionChanged)
  Q_PROPERTY(QString sessionLabel READ sessionLabel NOTIFY sessionChanged)
  Q_PROPERTY(bool sessionReusable READ sessionReusable NOTIFY sessionChanged)
  Q_PROPERTY(bool sessionWarming READ sessionWarming NOTIFY sessionChanged)
  Q_PROPERTY(QString sessionState READ sessionState NOTIFY sessionChanged)
  Q_PROPERTY(bool sessionMatches READ sessionMatches NOTIFY sessionChanged)
  Q_PROPERTY(qreal sessionProgress READ sessionProgress NOTIFY sessionChanged)
  Q_PROPERTY(bool sessionReused READ sessionReused NOTIFY sessionChanged)
  Q_PROPERTY(QString sessionTaskId READ sessionTaskId NOTIFY sessionChanged)
  Q_PROPERTY(bool shutdownPending READ shutdownPending NOTIFY stateChanged)
  Q_PROPERTY(bool canRelease READ canRelease NOTIFY sessionChanged)
  Q_PROPERTY(QString sessionHint READ sessionHint NOTIFY sessionChanged)
  // 页头身份行：项目名 · 说话人可读名（与 01/02 页同口径）。
  Q_PROPERTY(QString projectLabel READ projectLabel NOTIFY snapshotChanged)
  Q_PROPERTY(QString statusLabel READ statusLabel NOTIFY stateChanged)
  Q_PROPERTY(qreal progress READ progress NOTIFY stateChanged)
  Q_PROPERTY(int segments READ segments NOTIFY stateChanged)
  Q_PROPERTY(bool hasResult READ hasResult NOTIFY snapshotChanged)
  Q_PROPERTY(QString outputDirectory READ outputDirectory NOTIFY snapshotChanged)
  Q_PROPERTY(QString resultPath READ resultPath NOTIFY snapshotChanged)
  Q_PROPERTY(QString resultName READ resultName NOTIFY snapshotChanged)
  Q_PROPERTY(QString resultDuration READ resultDuration NOTIFY snapshotChanged)
  Q_PROPERTY(QString resultMeta READ resultMeta NOTIFY snapshotChanged)
  Q_PROPERTY(bool resultMissing READ resultMissing NOTIFY snapshotChanged)
  Q_PROPERTY(PlaybackController* player READ player CONSTANT)

  Q_PROPERTY(bool exporting READ exporting NOTIFY exportChanged)
  Q_PROPERTY(qreal exportProgress READ exportProgress NOTIFY exportChanged)
  Q_PROPERTY(QString exportStatus READ exportStatus NOTIFY exportChanged)
  Q_PROPERTY(QString exportedPath READ exportedPath NOTIFY exportChanged)
  Q_PROPERTY(bool canExport READ canExport NOTIFY exportChanged)

  Q_PROPERTY(QString stageValue READ stageValue NOTIFY snapshotChanged)
  Q_PROPERTY(QString stageMeta READ stageMeta NOTIFY snapshotChanged)
  Q_PROPERTY(int stageState READ stageState NOTIFY stateChanged)
  Q_PROPERTY(QString errorLabel READ errorLabel NOTIFY stateChanged)
  Q_PROPERTY(QString errorText READ errorText NOTIFY stateChanged)

 public:
  InferController(ServiceClient* client, I18nCatalog* i18n, QObject* parent = nullptr);
  ~InferController() override;

  InferRefModel* refs() { return &refs_; }
  InferHistoryModel* history() { return &history_; }
  InferCardModel* cards() { return &cards_; }
  ReferenceManagementController* referenceManager() { return reference_manager_; }
  QStringList cardNames() const;
  int selectedCard() const { return selected_card_; }
  bool hasCard() const { return selected_card_ >= 0; }
  QString cardLabel() const;
  QString cardText() const;
  PlaybackController* cardPreview() { return &card_preview_; }
  Q_INVOKABLE void toggleCardPreview();
  QString cardsSummary() const;
  bool canSaveCard() const;
  bool canRemoveCard() const;
  bool cpufastSelectable() const { return cpufast_selectable_; }
  bool cpufastChecked() const { return cpufast_checked_; }
  QString cpufastNote() const;
  SynthesisSettingsModel* synthesis() { return &synthesis_; }
  int synthesisRevision() const { return synthesis_revision_; }
  bool synthesisDirty() const;
  bool canSaveSynthesis() const;
  QString synthesisErrorLabel() const;
  bool debugReady() const { return synthesis_loaded_ && saved_reference_.isEmpty()
      && !synthesis_save_pending_ && !card_applying_ && !model_selecting_
      && !production_speaker_pending_ && !shutdown_pending_; }
  QVariantList sampleStepChoices() const { return sample_step_choices_; }
  QStringList languageChoices() const;
  QStringList languageValues() const;
  QStringList splitChoices() const;
  QStringList splitValues() const;
  QString referenceLanguage() const;
  QVariantMap productionPayload(bool for_generation = false) const;
  bool productionKeepRandom() const { return production_keep_random_; }
  bool productionRandomReady() const { return production_random_loaded_ && !production_random_busy_; }
  bool canLockProductionSeed() const { return production_last_seed_ >= 0; }
  QString productionSeedLabel() const;
  QString productionRandomError() const { return production_random_error_; }
  Q_INVOKABLE void setProductionKeepRandom(bool enabled);
  void reloadProductionRandom();
  void setProductionMode(bool enabled);
  void setProductionPrewarmAllowed(bool allowed);
  bool cardEditActive() const { return card_edit_active_; }
  QString cardEditName() const { return card_edit_name_; }
  QString cardEditText() const { return card_edit_text_; }
  QString cardEditLang() const { return card_edit_lang_; }
  bool canSaveCardEdit() const;
  bool exporting() const { return exporting_; }
  qreal exportProgress() const { return export_progress_; }
  QString exportStatus() const { return export_status_; }
  QString exportedPath() const { return exported_path_; }
  bool canExport() const;
  PlaybackController* player();
  int selectedRef() const { return selected_ref_; }
  QString referenceName() const;
  QString referenceDuration() const;
  QString referenceText() const;
  bool hasReference() const { return missing_card_id_.isEmpty()
      && (selected_ref_ >= 0 || !applied_card_.isEmpty()); }
  QString targetText() const { return target_text_; }
  int targetLength() const { return target_text_.trimmed().length(); }
  bool canGenerate() const;
  QString modelLabel() const { return model_label_; }
  QString productionModelLabel() const;
  bool productionModelMissing() const {
    return production_mode_ && loaded_ && !production_speaker_pending_ && !model_selecting_
        && !production_speaker_id_.isEmpty() && options_load_error_.isEmpty() && !models_ready_;
  }
  QString productionModelVersion() const { return version_; }
  QString productionSpeakerName() const { return production_speaker_name_; }
  QVariantList productionSpeakers() const { return production_speakers_; }
  QString productionSpeakerId() const { return production_speaker_id_; }
  bool productionSpeakerPending() const { return production_speaker_pending_; }
  QString productionGenerationState() const { return production_generation_state_; }
  QString productionGenerationHint() const { return production_generation_hint_; }
  bool productionGenerationAllowed() const {
    return production_generation_state_ == QLatin1String("ready") ||
           production_generation_state_ == QLatin1String("preparing");
  }
  quint64 productionContextGeneration() const { return context_generation_; }
  QVariantMap modelSelection() const { return model_selection_; }
  QString modelSelectionError() const;
  bool modelSelecting() const { return model_selecting_; }
  QVariantMap externalModel() const { return external_model_; }
  QVariantMap externalInspection() const { return external_inspection_; }
  bool externalModelBusy() const { return external_model_busy_; }
  QString externalModelError() const { return external_model_error_; }
  QString projectLabel() const { return project_label_; }
  bool sessionSupported() const { return session_supported_; }
  QString sessionLabel() const { return session_label_; }
  bool sessionReusable() const { return session_reusable_; }
  bool sessionWarming() const { return session_warming_; }
  QString sessionState() const { return session_state_; }
  bool sessionMatches() const { return session_matches_; }
  qreal sessionProgress() const { return session_progress_; }
  bool sessionReused() const { return session_reused_; }
  QString sessionTaskId() const { return session_task_id_; }
  bool shutdownPending() const { return shutdown_pending_; }
  void setShutdownPending(bool pending);
  bool canRelease() const { return session_can_release_; }
  QString sessionHint() const;
  QString deviceLabel() const { return device_label_; }
  QString paramsLabel() const { return params_label_; }
  // 有真实产物目录时显示它；没有才回落到「outputs/infer」这个默认口径。
  // 原来恒显示常量，与同一行按 outputDirectory 决定 enabled 的「打开目录」按钮自相矛盾。
  QString outputLabel() const {
    const QString directory = outputDirectory();
    return directory.isEmpty() ? output_label_ : directory;
  }
  bool modelsReady() const { return models_ready_; }
  bool busy() const { return busy_; }
  bool hasSession() const { return has_session_; }
  QString statusLabel() const { return status_label_; }
  qreal progress() const { return progress_; }
  int segments() const;
  bool hasResult() const { return !result_path_.isEmpty(); }
  QString outputDirectory() const;
  QString resultPath() const { return result_path_; }
  QString resultName() const { return result_name_; }
  QString resultDuration() const { return result_duration_; }
  QString resultMeta() const { return result_meta_; }
  bool resultMissing() const { return result_missing_; }
  QString stageValue() const { return stage_value_; }
  QString stageMeta() const { return stage_meta_; }
  int stageState() const;
  QString errorLabel() const;
  QString errorText() const { return error_text_; }

  void setActive(bool active);
  void bindCanvasSpeaker(const QString& speaker);
  bool active() const { return active_; }

  Q_INVOKABLE void reload();
  Q_INVOKABLE void selectModel(const QString& role, int index);
  Q_INVOKABLE void loadExternalModel(const QString& speakerId, const QString& version);
  Q_INVOKABLE void clearExternalInspection();
  Q_INVOKABLE void inspectExternalModel(const QString& sovits, const QString& base);
  Q_INVOKABLE void saveExternalModel(const QString& gpt, const QString& sovits, const QString& gptId,
                                     const QString& sovitsId, const QString& base = {});
  Q_INVOKABLE void restoreExternalModel();
  Q_INVOKABLE void selectProductionSpeaker(const QString& speaker_id);
  Q_INVOKABLE void selectRef(int row);
  Q_INVOKABLE void selectCard(int index);
  Q_INVOKABLE void openReferenceManager();
  Q_INVOKABLE void setCpufast(bool on);
  Q_INVOKABLE void setSynthesisValue(int row, const QString& value);
  Q_INVOKABLE void setDebugSetting(const QString& key, const QVariant& value);
  Q_INVOKABLE void toggleSynthesisBool(int row);
  Q_INVOKABLE void selectSynthesisChoice(int row, int index);
  Q_INVOKABLE void saveSynthesis();
  using SaveReply = std::function<void(bool, const QString&)>;
  using NavigationOwnerCheck = std::function<bool()>;
  void saveSynthesisForNavigation(SaveReply reply, NavigationOwnerCheck ownerCheck);
  void prepareProductionSettings(SaveReply reply);
  Q_INVOKABLE void revertSynthesis();
  Q_INVOKABLE void beginEditCard();
  Q_INVOKABLE void cancelCardEdit();
  Q_INVOKABLE void saveCardEdit();
  void setCardEditName(const QString& value);
  void setCardEditText(const QString& value);
  void setCardEditLang(const QString& value);
  Q_INVOKABLE void saveReferenceAsCard(const QString& name);
  Q_INVOKABLE void removeSelectedCard();
  Q_INVOKABLE void startExport(const QUrl& destination);
  Q_INVOKABLE void cancelExport();
  Q_INVOKABLE void setTargetText(const QString& value);
  Q_INVOKABLE void generate();
  Q_INVOKABLE void releaseSession();
  Q_INVOKABLE void togglePlay();
  Q_INVOKABLE void playResult(int row);
  Q_INVOKABLE QString label(const QString& key) const;

  void applyEvent(const QString& op, const QVariantMap& payload);
  void applyOptions(const QVariantMap& payload);
  void applyHistory(const QVariantMap& payload);
  void applyRefs(const QVariantMap& payload);
  void applyCards(const QVariantMap& payload);
  void applySession(const QVariantMap& payload);

 signals:
  void productionSpeakerSelected();
  void selectionChanged();
  void targetChanged();
  void snapshotChanged();
  void externalModelChanged();
  void externalInspectionChanged();
  void externalModelCommitted();
  void stateChanged();
  void cardsChanged();
  void cpufastChanged();
  void synthesisChanged();
  void productionRandomChanged();
  void productionGenerationChanged();
  void cardEditChanged();
  void exportChanged();
  void sessionChanged();

 private:
  QString modelSummary(const QVariantMap& selection) const;
  QString externalModelSummary(const QVariantMap& pair) const;
  void commitExternalModel(bool restore, const QString& gpt, const QString& sovits,
                           const QString& gptId = {}, const QString& sovitsId = {}, const QString& base = {});
  QVariantMap externalContext() const;
  QVariantMap inferenceContext() const;
  QVariantMap model_selection_;
  QVariantMap selected_models_;
  QVariantMap device_selection_;
  QString device_key_;
  QString model_bundle_;
  bool model_selecting_ = false;
  QVariantMap external_model_;
  QVariantMap external_inspection_;
  quint64 external_inspection_generation_ = 0;
  QString inspected_sovits_, inspected_base_;
  bool external_model_busy_ = false;
  QString external_model_error_;
  QVariantList production_speakers_;
  QString production_speaker_id_;
  QString production_speaker_name_;
  bool production_speaker_pending_ = false;
  bool shutdown_pending_ = false;
  void saveSynthesisImpl(SaveReply reply, NavigationOwnerCheck ownerCheck);
  QPair<QString, QString> evaluateProductionGeneration() const;
  void refreshProductionGeneration();
  void finishProductionWait(bool ready, const QString& hint);
  void invalidateInferenceContext();
  void request(const QString& op, const QVariantMap& payload,
               std::function<void(bool, const QVariantMap&, const QString&,
                                  const QVariantMap&)> cb);
  void loadSession();
  void refreshSessionState();
  bool sessionContextMatches(const QVariantMap& context) const;
  void setSessionVisible(bool visible);
  // 参考/模型/设备变了才值得重新预热；去抖与 Widgets 制作页同口径（600ms）。
  void scheduleWarm();
  void requestPrewarm();
  void ensureSessionThen(std::function<void()> load);
  void loadAll();
  void loadOptions();
  void resetOwner();
  void loadReferenceRows();
  void loadSynthesis();
  void applySynthesis(const QVariantMap& payload);
  void restoreReference();
  void selectCardImpl(int index, bool userSelection);
  QVariantMap synthesisPayload() const;
  void applyProductionRandom(const QVariantMap& payload);
  void selectResult(const InferHistoryModel::Item& item);
  void clearResults();
  void refreshStageLabels();
  void setError(const QString& code, const QString& detail);
  QVariantMap referencePayload() const;

  ServiceClient* client_ = nullptr;
  I18nCatalog* i18n_ = nullptr;
  InferRefModel refs_;
  InferHistoryModel history_;
  InferCardModel cards_;
  ReferenceManagementController* reference_manager_ = nullptr;
  QVariantMap applied_card_;
  QString applied_card_audio_;
  PlaybackController card_preview_;
  quint64 card_apply_generation_ = 0;
  bool card_applying_ = false;
  SynthesisSettingsModel synthesis_;
  std::unique_ptr<PlaybackController> player_;

  bool active_ = false;
  bool production_mode_ = false;
  quint64 context_generation_ = 0;
  QString production_generation_state_ = QStringLiteral("error");
  QString production_generation_hint_;
  QTimer production_wait_timer_;
  SaveReply production_wait_reply_;
  QString options_load_error_;
  QString refs_load_error_;
  QString card_load_error_;
  quint64 options_request_ = 0;
  quint64 refs_request_ = 0;
  quint64 synthesis_request_ = 0;
  quint64 production_random_request_ = 0;
  bool has_session_ = false;
  bool session_pending_ = false;
  QString session_path_;
  QString applied_path_;
  int selected_ref_ = -1;
  int selected_card_ = -1;
  int cards_revision_ = 0;
  QString cards_error_code_;
  QString cards_error_text_;
  bool cpufast_selectable_ = false;
  bool cpufast_checked_ = false;
  QString cpufast_code_;
  bool synthesis_loaded_ = false;
  bool reference_dirty_ = false;
  bool cards_loaded_ = false;
  bool refs_loaded_ = false;
  QVariantMap saved_reference_;
  QString missing_card_id_;
  QVariantList sample_step_choices_;
  bool synthesis_save_pending_ = false;
  int synthesis_revision_ = 0;
  QMap<QString, QString> synthesis_baseline_;
  bool production_keep_random_ = true;
  bool production_random_loaded_ = false;
  bool production_random_busy_ = false;
  qint64 production_last_seed_ = -1;
  qint64 production_locked_seed_ = -1;
  QString production_random_error_;
  QString synthesis_error_code_;
  QString synthesis_error_text_;
  bool card_edit_active_ = false;
  QString card_edit_id_;
  QString card_edit_name_;
  QString card_edit_text_;
  QString card_edit_lang_;
  bool exporting_ = false;
  qreal export_progress_ = 0.0;
  QString export_status_;
  QString exported_path_;
  quint64 history_request_ = 0;
  QString target_text_;
  QString model_label_;
  QString project_label_;
  QString device_label_;
  QString params_label_;
  QString output_label_;
  QString version_;
  bool session_supported_ = false;
  bool session_reusable_ = false;
  bool session_warming_ = false;
  bool session_can_release_ = false;
  bool session_suppressed_ = false;
  bool production_prewarm_allowed_ = false;
  QString session_label_;
  QString session_state_;
  bool session_matches_ = false;
  bool session_reused_ = false;
  QString session_task_id_;
  qreal session_progress_ = -1;
  QVariantMap session_payload_;
  QString warm_key_;   // 上一次预热请求的身份；未变就不必再发（同 Widgets _last_requested）
  QTimer warm_timer_;
  bool models_ready_ = false;
  bool busy_ = false;
  qreal progress_ = 0.0;
  QString status_label_;
  QString task_id_;
  QString result_path_;
  QString result_task_id_;
  QString latest_result_task_id_;
  int result_duration_ms_ = 0;
  bool result_missing_ = false;
  QString result_name_;
  QString result_duration_;
  QString result_meta_;
  QString stage_value_;
  QString stage_meta_;

  bool loaded_ = false;
  QString error_code_;
  QString error_text_;
};

}  // namespace vocalis::app
