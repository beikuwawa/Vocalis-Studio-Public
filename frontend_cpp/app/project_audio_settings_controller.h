// Project-scoped export/postprocessing UI over the existing settings authority.
// No model/session creation, filesystem persistence, DSP or track invalidation.
#pragma once

#include <QObject>
#include <QString>
#include <QStringList>
#include <QTimer>
#include <QVariantMap>

namespace vocalis::app {

class ServiceClient;
class I18nCatalog;

class ProjectAudioSettingsController : public QObject {
  Q_OBJECT
  Q_PROPERTY(bool hasProject READ hasProject NOTIFY changed)
  Q_PROPERTY(bool loaded READ loaded NOTIFY changed)
  Q_PROPERTY(bool loading READ loading NOTIFY changed)
  Q_PROPERTY(bool saving READ saving NOTIFY changed)
  Q_PROPERTY(bool dirty READ dirty NOTIFY changed)
  Q_PROPERTY(bool ready READ ready NOTIFY changed)
  Q_PROPERTY(int revision READ revision NOTIFY changed)
  Q_PROPERTY(bool loudnessEnabled READ loudnessEnabled NOTIFY changed)
  Q_PROPERTY(QString targetLufsText READ targetLufsText NOTIFY changed)
  Q_PROPERTY(QString toleranceText READ toleranceText NOTIFY changed)
  Q_PROPERTY(QString peakText READ peakText NOTIFY changed)
  Q_PROPERTY(QString targetError READ targetError NOTIFY changed)
  Q_PROPERTY(QString toleranceError READ toleranceError NOTIFY changed)
  Q_PROPERTY(QString peakError READ peakError NOTIFY changed)
  Q_PROPERTY(QString rootError READ rootError NOTIFY changed)
  Q_PROPERTY(QStringList formatOptions READ formatOptions CONSTANT)
  Q_PROPERTY(int formatIndex READ formatIndex NOTIFY changed)
  Q_PROPERTY(QStringList rateOptions READ rateOptions NOTIFY changed)
  Q_PROPERTY(QStringList channelOptions READ channelOptions NOTIFY changed)
  Q_PROPERTY(int rateIndex READ rateIndex NOTIFY changed)
  Q_PROPERTY(int channelIndex READ channelIndex NOTIFY changed)
  Q_PROPERTY(QString exportRoot READ exportRoot NOTIFY changed)
  Q_PROPERTY(QString settingsPath READ settingsPath NOTIFY changed)
  Q_PROPERTY(QString processingSummary READ processingSummary NOTIFY changed)
  Q_PROPERTY(QString exportSummary READ exportSummary NOTIFY changed)
  Q_PROPERTY(QString appliedToolsSummary READ appliedToolsSummary NOTIFY changed)
  Q_PROPERTY(QString statusText READ statusText NOTIFY changed)
  Q_PROPERTY(QString errorLabel READ errorLabel NOTIFY changed)
  Q_PROPERTY(QString errorDetail READ errorDetail NOTIFY changed)

 public:
  ProjectAudioSettingsController(ServiceClient* client, I18nCatalog* i18n,
                                 QObject* parent = nullptr);

  bool hasProject() const { return !project_id_.isEmpty() && !project_path_.isEmpty(); }
  bool loaded() const { return loaded_; }
  bool loading() const { return loading_; }
  bool saving() const { return saving_; }
  bool dirty() const;
  bool ready() const;
  int revision() const { return revision_; }
  bool loudnessEnabled() const { return draft_.value(QStringLiteral("loudness_enabled")).toBool(); }
  QString targetLufsText() const { return target_text_; }
  QString toleranceText() const { return tolerance_text_; }
  QString peakText() const { return peak_text_; }
  QString targetError() const;
  QString toleranceError() const;
  QString peakError() const;
  QString rootError() const;
  QStringList formatOptions() const;
  int formatIndex() const;
  QStringList rateOptions() const;
  QStringList channelOptions() const;
  int rateIndex() const;
  int channelIndex() const;
  QString exportRoot() const;
  QString settingsPath() const { return settings_path_; }
  QString processingSummary() const;
  QString exportSummary() const;
  QString appliedToolsSummary() const;
  QString statusText() const;
  QString errorLabel() const;
  QString errorDetail() const { return error_params_.value(QStringLiteral("detail")).toString(); }

  Q_INVOKABLE void setLoudnessEnabled(bool enabled);
  Q_INVOKABLE void setTargetLufsText(const QString& text);
  Q_INVOKABLE void setToleranceText(const QString& text);
  Q_INVOKABLE void setPeakText(const QString& text);
  Q_INVOKABLE void setFormatIndex(int index);
  Q_INVOKABLE void setRateIndex(int index);
  Q_INVOKABLE void setChannelIndex(int index);
  Q_INVOKABLE void setExportRoot(const QString& path);
  Q_INVOKABLE void reload();
  Q_INVOKABLE void saveNow();
  // Explicit user action only; a passive read never discards the current draft.
  Q_INVOKABLE void revertAndReload();

 signals:
  void changed();
  void saved();

 private:
  void syncProject();
  void edited();
  void setNumericText(QString& destination, const QString& text);
  bool buildSettings(QVariantMap* settings) const;
  bool applySnapshot(const QVariantMap& payload, bool replace_draft);
  bool isCurrent(quint64 generation) const;
  void clearError();
  void fail(const QString& code, const QVariantMap& params);
  void failLocal(const QString& key);
  QString numericError(const QString& text, double minimum, double maximum) const;
  QString label(const QString& key, const QVariantMap& params = {}) const;

  ServiceClient* client_ = nullptr;
  I18nCatalog* i18n_ = nullptr;
  QTimer save_timer_;
  QString project_id_;
  QString project_path_;
  quint64 project_generation_ = 0;
  bool loaded_ = false;
  bool loading_ = false;
  bool saving_ = false;
  bool read_attempted_ = false;
  int revision_ = 0;
  QVariantMap baseline_;
  QVariantMap draft_;
  QString target_text_;
  QString tolerance_text_;
  QString peak_text_;
  QString resolved_root_;
  QString settings_path_;
  QString status_key_ = QStringLiteral("project.audio_settings.no_project");
  QString local_error_key_;
  QString error_code_;
  QVariantMap error_params_;
};

}  // namespace vocalis::app
