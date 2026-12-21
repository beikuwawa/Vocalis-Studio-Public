#pragma once

#include <QObject>
#include <QHash>
#include <QVariantList>
#include <QVariantMap>
#include <QTimer>

#include "app/playback_controller.h"
#include "app/service_client.h"

namespace vocalis::app {
class I18nCatalog;

// UI draft only; all card persistence and reference validation use flow.cards.*.
class ReferenceManagementController : public QObject {
  Q_OBJECT
  Q_PROPERTY(bool active READ active NOTIFY changed)
  Q_PROPERTY(bool editor READ editor NOTIFY changed)
  Q_PROPERTY(bool editingExisting READ editingExisting NOTIFY changed)
  Q_PROPERTY(bool busy READ busy NOTIFY changed)
  Q_PROPERTY(bool locked READ locked NOTIFY changed)
  Q_PROPERTY(bool dirty READ dirty NOTIFY changed)
  Q_PROPERTY(bool canSave READ canSave NOTIFY changed)
  Q_PROPERTY(bool canUse READ canUse NOTIFY changed)
  Q_PROPERTY(QVariantList cards READ cards NOTIFY cardsChanged)
  Q_PROPERTY(QString speakerName READ speakerName NOTIFY changed)
  Q_PROPERTY(QString name READ name WRITE setName NOTIFY changed)
  Q_PROPERTY(QString text READ text WRITE setText NOTIFY changed)
  Q_PROPERTY(QString language READ language WRITE setLanguage NOTIFY changed)
  Q_PROPERTY(QString audioPath READ audioPath NOTIFY changed)
  Q_PROPERTY(QString audioName READ audioName NOTIFY changed)
  Q_PROPERTY(QString audioDuration READ audioDuration NOTIFY changed)
  Q_PROPERTY(bool audioChecking READ audioChecking NOTIFY changed)
  Q_PROPERTY(bool audioWarning READ audioWarning NOTIFY changed)
  Q_PROPERTY(QString error READ error NOTIFY changed)
  Q_PROPERTY(QString status READ status NOTIFY changed)
  Q_PROPERTY(QString focusCard READ focusCard NOTIFY cardsChanged)
  Q_PROPERTY(bool confirmVisible READ confirmVisible NOTIFY changed)
  Q_PROPERTY(bool deleteConfirmVisible READ deleteConfirmVisible NOTIFY changed)
  Q_PROPERTY(PlaybackController* player READ player CONSTANT)
  Q_PROPERTY(bool asrBusy READ asrBusy NOTIFY changed)
  Q_PROPERTY(bool asrHasError READ asrHasError NOTIFY changed)
  Q_PROPERTY(double asrProgress READ asrProgress NOTIFY changed)
  Q_PROPERTY(bool asrReady READ asrReady NOTIFY changed)
  Q_PROPERTY(QString asrStatus READ asrStatus NOTIFY changed)
  Q_PROPERTY(QString asrDetail READ asrDetail NOTIFY changed)
  Q_PROPERTY(QString asrCandidate READ asrCandidate NOTIFY changed)
  Q_PROPERTY(QVariantMap asrSettings READ asrSettings NOTIFY changed)
  Q_PROPERTY(QVariantMap asrOptions READ asrOptions NOTIFY changed)
 public:
  ReferenceManagementController(ServiceClient*, I18nCatalog*, QObject* parent = nullptr);
  bool active() const { return active_; }
  bool editor() const { return editor_; }
  bool editingExisting() const { return !editing_id_.isEmpty(); }
  bool busy() const { return busy_; }
  bool locked() const { return locked_; }
  bool dirty() const;
  bool canSave() const;
  bool canUse() const;
  QVariantList cards() const { return cards_; }
  QString speakerName() const { return speaker_name_; }
  QString name() const { return name_; }
  QString text() const { return text_; }
  QString language() const { return language_; }
  QString audioPath() const { return audio_path_; }
  QString audioName() const;
  QString audioDuration() const;
  bool audioChecking() const { return inspecting_; }
  bool audioWarning() const { return audio_warning_; }
  QString error() const { return error_; }
  QString status() const { return status_; }
  QString focusCard() const { return focus_card_; }
  bool confirmVisible() const { return navigation_ != 0; }
  bool deleteConfirmVisible() const { return !delete_id_.isEmpty(); }
  PlaybackController* player() { return &player_; }
  bool asrBusy() const { return asr_busy_; }
  bool asrHasError() const { return asr_phase_ == "failed" || asr_phase_ == "unavailable"; }
  double asrProgress() const { return asr_busy_ ? asr_progress_ : -1.0; }
  bool asrReady() const { return asr_ready_ && !asr_busy_ && !busy_ && !locked_ && audio_valid_; }
  QString asrStatus() const;
  QString asrDetail() const { return asr_detail_; }
  QString asrCandidate() const { return asr_candidate_; }
  QVariantMap asrSettings() const { return asr_settings_; }
  QVariantMap asrOptions() const { return asr_options_; }
  void open(const QVariantMap& prefill = {});
  Q_INVOKABLE void newCard();
  Q_INVOKABLE void editCard(const QString& id);
  Q_INVOKABLE void chooseAudio(const QString& path);
  Q_INVOKABLE void setName(const QString& value);
  Q_INVOKABLE void setText(const QString& value);
  Q_INVOKABLE void setLanguage(const QString& value);
  Q_INVOKABLE void save();
  Q_INVOKABLE void useAndReturn();
  Q_INVOKABLE void useCard(const QString& id);
  Q_INVOKABLE void back();
  Q_INVOKABLE void requestClose();
  Q_INVOKABLE void resolveNavigation(const QString& choice);
  Q_INVOKABLE void requestRemove(const QString& id);
  Q_INVOKABLE void confirmRemove(bool confirmed);
  Q_INVOKABLE QObject* previewPlayer(const QString& id);
  Q_INVOKABLE void loadPreview(const QString& id);
  Q_INVOKABLE void stopPreview(const QString& id);
  Q_INVOKABLE void setAsrSettings(const QVariantMap& settings);
  Q_INVOKABLE void startAsr(const QVariantMap& settings = {});
  Q_INVOKABLE void cancelAsr();
  Q_INVOKABLE void useAsrCandidate();
  Q_INVOKABLE void keepAsrOriginal();
 signals:
  void changed();
  void cardsChanged();
  void libraryAboutToChange();
  void libraryChanged(QVariantMap document);
  void cardUseRequested(const QString& cardId);
 private:
  using Reply = ServiceClient::PackReply;
  void request(const QString&, QVariantMap, Reply);
  void loadLibrary();
  void applyLibrary(const QVariantMap&);
  void fill(const QVariantMap&, bool existing);
  QVariantMap fields() const;
  void navigate(int target);
  void finishNavigation(int target);
  void inspectAudio();
  void inspectEvent(const QString&, const QVariantMap&);
  void stopPlayers();
  QVariantMap referenceContext() const;
  QVariantMap asrPayload() const;
  void loadAsrOptions(bool preserve_options = false);
  void scheduleAsrCheck();
  void checkAsr();
  void invalidateAsr();
  void asrEvent(const QString&, const QVariantMap&);
  QString failure(const QString& code, const QVariantMap& params) const;
  ServiceClient* client_;
  I18nCatalog* i18n_;
  PlaybackController player_;
  QHash<QString, PlaybackController*> previews_;
  QVariantMap scope_, prefill_, baseline_;
  QVariantList cards_;
  QString speaker_name_, editing_id_, name_, text_, language_, audio_path_;
  QString error_, status_, delete_id_, inspect_operation_, focus_card_;
  quint64 generation_ = 0, audio_generation_ = 0;
  int revision_ = 0, card_revision_ = 0, duration_ms_ = 0, navigation_ = 0;
  bool active_ = false, editor_ = false, busy_ = false, locked_ = false;
  bool use_after_save_ = false;
  bool inspecting_ = false, audio_valid_ = false, audio_warning_ = false;
  QTimer asr_timer_;
  QVariantMap asr_context_, asr_settings_, asr_options_;
  QString asr_intent_, asr_task_id_, asr_candidate_, asr_phase_, asr_detail_;
  QString asr_stage_;
  double asr_progress_ = -1.0;
  quint64 asr_generation_ = 0;
  bool asr_busy_ = false, asr_ready_ = false, asr_options_loaded_ = false, asr_applying_ = false;
};
}  // namespace vocalis::app
