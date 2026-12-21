#pragma once

#include <QAbstractListModel>
#include <QObject>
#include <QStringList>
#include <QVariantList>
#include <QUrl>

namespace vocalis::app {
class ServiceClient;
class I18nCatalog;

// Ephemeral form rows; project creation still goes through ProjectStore over IPC.
class SpeakerDraftModel : public QAbstractListModel {
  Q_OBJECT
  Q_PROPERTY(QVariantList options READ options NOTIFY optionsChanged)
 public:
  enum Roles { SpeakerTextRole = Qt::UserRole + 1, SpeakerIdRole, ReuseNameRole, ReuseRole, VersionRole };
  explicit SpeakerDraftModel(QObject* parent = nullptr) : QAbstractListModel(parent) {}
  int rowCount(const QModelIndex& parent = {}) const override;
  QVariant data(const QModelIndex& index, int role) const override;
  QHash<int, QByteArray> roleNames() const override;
  QVariantList options() const;
  QStringList values() const;
  void reset();
  void useRoster(const QStringList& names);
  void append();
  void setDefaultVersion(const QString& version);
  void remove(int row);
  void edit(int row, const QString& text);
  bool setVersion(const QString& speakerId, const QString& version);
  bool setReuse(const QString& speakerId, const QVariantMap& reuse, const QString& sourceName,
                const QString& version);
 signals:
  void optionsChanged();
 private:
  struct Row {
    QString id;
    QString name;
    QString version;
    QString source_name;
    QVariantMap reuse;
    QString reuse_name;
  };
  QList<Row> rows_;
  QString default_version_;
};

class ProjectWizardController : public QObject {
  Q_OBJECT
  Q_PROPERTY(bool active READ active NOTIFY changed)
  Q_PROPERTY(bool loading READ loading NOTIFY changed)
  Q_PROPERTY(bool creating READ creating NOTIFY changed)
  Q_PROPERTY(bool validating READ validating NOTIFY changed)
  Q_PROPERTY(bool dirty READ dirty NOTIFY changed)
  Q_PROPERTY(int step READ step NOTIFY changed)
  Q_PROPERTY(QString stepId READ stepId NOTIFY changed)
  Q_PROPERTY(int stepCount READ stepCount NOTIFY changed)
  Q_PROPERTY(QString workflow READ workflow NOTIFY changed)
  Q_PROPERTY(QString category READ category NOTIFY changed)
  Q_PROPERTY(QString name READ name NOTIFY changed)
  Q_PROPERTY(QString parentPath READ parentPath NOTIFY changed)
  Q_PROPERTY(QString language READ language NOTIFY changed)
  Q_PROPERTY(QString lyricsMode READ lyricsMode NOTIFY changed)
  Q_PROPERTY(QUrl coverSource READ coverSource NOTIFY changed)
  Q_PROPERTY(qreal coverX READ coverX NOTIFY changed)
  Q_PROPERTY(qreal coverY READ coverY NOTIFY changed)
  Q_PROPERTY(qreal coverZoom READ coverZoom NOTIFY changed)
  Q_PROPERTY(QString lyricsPath READ lyricsPath NOTIFY changed)
  Q_PROPERTY(QString errorText READ errorText NOTIFY changed)
  Q_PROPERTY(QString stepTitle READ stepTitle NOTIFY changed)
  Q_PROPERTY(QString stepHint READ stepHint NOTIFY changed)
  Q_PROPERTY(QString stepProgress READ stepProgress NOTIFY changed)
  Q_PROPERTY(QStringList stepLabels READ stepLabels NOTIFY changed)
  Q_PROPERTY(bool canGoBack READ canGoBack NOTIFY changed)
  Q_PROPERTY(bool canContinue READ canContinue NOTIFY changed)
  Q_PROPERTY(bool showCloseConfirm READ showCloseConfirm NOTIFY changed)
  Q_PROPERTY(SpeakerDraftModel* speakers READ speakers CONSTANT)
  Q_PROPERTY(QString defaultSpeakerId READ defaultSpeakerId NOTIFY changed)
  Q_PROPERTY(QVariantList ttsEngines READ ttsEngines NOTIFY changed)
  Q_PROPERTY(QStringList ttsVersions READ ttsVersions NOTIFY changed)
  Q_PROPERTY(bool ttsLoading READ ttsLoading NOTIFY changed)
  Q_PROPERTY(QString ttsError READ ttsError NOTIFY changed)
  Q_PROPERTY(QVariantList importProjects READ importProjects NOTIFY importChanged)
  Q_PROPERTY(QVariantMap importSource READ importSource NOTIFY importChanged)
  Q_PROPERTY(bool importBusy READ importBusy NOTIFY importChanged)
  Q_PROPERTY(QString importError READ importError NOTIFY importChanged)
 public:
  ProjectWizardController(ServiceClient* client, I18nCatalog* i18n, QObject* parent = nullptr);
  bool active() const { return active_; }
  bool loading() const { return loading_; }
  bool creating() const { return creating_; }
  bool validating() const { return validating_; }
  bool dirty() const { return dirty_; }
  int step() const { return step_; }
  QString stepId() const { return steps().value(step_); }
  int stepCount() const;
  QString workflow() const { return workflow_; }
  QString category() const { return category_; }
  QString name() const { return name_; }
  QString parentPath() const { return parent_path_; }
  QString language() const { return language_; }
  QString lyricsMode() const { return lyrics_mode_; }
  QString lyricsPath() const { return lyrics_source_.toLocalFile(); }
  QUrl coverSource() const { return cover_source_; }
  qreal coverX() const { return cover_x_; }
  qreal coverY() const { return cover_y_; }
  qreal coverZoom() const { return cover_zoom_; }
  QString errorText() const { return error_; }
  QString stepTitle() const;
  QString stepHint() const;
  QString stepProgress() const;
  QStringList stepLabels() const;
  bool canGoBack() const { return active_ && !loading_ && !creating_ && !validating_ && step_ > 0; }
  bool canContinue() const;
  bool showCloseConfirm() const { return close_confirm_; }
  SpeakerDraftModel* speakers() { return &speakers_; }
  QString defaultSpeakerId() const { return default_speaker_id_; }
  QVariantList ttsEngines() const { return tts_engines_; }
  QStringList ttsVersions() const { return tts_versions_; }
  bool ttsLoading() const { return tts_loading_; }
  QString ttsError() const { return tts_error_; }
  QVariantList importProjects() const { return import_projects_; }
  QVariantMap importSource() const { return import_source_; }
  bool importBusy() const { return import_busy_; }
  QString importError() const { return import_error_; }
  Q_INVOKABLE void openSpeakerImport(const QString& targetId);
  Q_INVOKABLE void inspectSpeakerSource(const QString& project, const QString& path,
                                        const QString& speaker);
  Q_INVOKABLE bool adoptSpeakerSource(const QString& cardId, bool useModel, bool follow);
  Q_INVOKABLE void clearSpeakerSource(const QString& targetId);
  Q_INVOKABLE void closeSpeakerImport();
  Q_INVOKABLE void begin(const QString& workflow);
  Q_INVOKABLE void setCategory(const QString& value);
  Q_INVOKABLE void setName(const QString& value);
  Q_INVOKABLE void setParentUrl(const QUrl& value);
  Q_INVOKABLE void setLanguage(const QString& value);
  Q_INVOKABLE void setLyricsMode(const QString& value);
  Q_INVOKABLE void setLyricsUrl(const QUrl& value);
  Q_INVOKABLE void setCover(const QUrl& source, qreal x, qreal y, qreal zoom);
  Q_INVOKABLE void clearCover();
  Q_INVOKABLE void appendSpeaker();
  Q_INVOKABLE void removeSpeaker(int row);
  Q_INVOKABLE void setSpeaker(int row, const QString& text);
  Q_INVOKABLE void setDefaultSpeaker(const QString& id);
  Q_INVOKABLE void setSpeakerVersion(const QString& speakerId, const QString& version);
  Q_INVOKABLE void next();
  Q_INVOKABLE void back();
  Q_INVOKABLE void requestClose();
  Q_INVOKABLE void discardClose();
  Q_INVOKABLE void continueEditing();
 signals:
  void changed();
  void importChanged();
 private:
  QStringList steps() const;
  QString label(const QString& key) const;
  bool editable() const { return active_ && !creating_ && !validating_; }
  void edited();
  void submit();
  void validateStepThenAdvance();
  void applyRoster(const QUrl& source, const QStringList& names);
  void readImport(const QVariantMap& selection);
  ServiceClient* client_;
  I18nCatalog* i18n_;
  SpeakerDraftModel speakers_;
  QVariantList tts_engines_;
  QStringList tts_versions_;
  QString tts_error_;
  bool tts_loading_ = false;
  quint64 import_serial_ = 0;
  QString import_target_, import_error_;
  QVariantList import_projects_;
  QVariantMap import_source_;
  bool import_busy_ = false;
  bool active_ = false, loading_ = false, creating_ = false, dirty_ = false;
  bool validating_ = false;
  bool close_confirm_ = false;
  quint64 generation_ = 0;
  int step_ = 0;
  QString workflow_, category_, name_, parent_path_, language_, lyrics_mode_, error_;
  QUrl roster_source_;
  QStringList roster_names_;
  QString default_speaker_id_;
  bool roster_applied_ = false;
  QUrl lyrics_source_, cover_source_;
  qreal cover_x_ = .5, cover_y_ = .5, cover_zoom_ = 1;
};
}  // namespace vocalis::app
