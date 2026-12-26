#include "app/project_audio_settings_controller.h"

#include <QDir>
#include <QLocale>
#include <QPointer>

#include <cmath>

#include "app/i18n_catalog.h"
#include "app/service_client.h"

namespace vocalis::app {
namespace {
const QStringList kEncodings{QStringLiteral("pcm_s16le"), QStringLiteral("pcm_s24le"), QStringLiteral("pcm_s32le")};
const QStringList kPcmLabels{QStringLiteral("PCM16"), QStringLiteral("PCM24"), QStringLiteral("PCM32")};
constexpr int kRates[] = {16000, 22050, 32000, 44100, 48000};

bool number_in_range(const QString& text, double minimum, double maximum, double* out) {
  bool ok = false;
  const double value = QLocale::c().toDouble(text.trimmed(), &ok);
  if (!ok || !std::isfinite(value) || value < minimum || value > maximum) return false;
  if (out) *out = value;
  return true;
}

bool rate_supported(const QVariant& rate) {
  if (!rate.isValid() || rate.isNull()) return true;
  bool ok = false;
  const int value = rate.toInt(&ok);
  if (!ok) return false;
  for (const int candidate : kRates) if (candidate == value) return true;
  return false;
}

bool snapshot_settings_valid(const QVariantMap& settings) {
  static const char* keys[] = {"format", "encoding", "sample_rate", "channels", "loudness_enabled",
                              "target_lufs", "tolerance_lu", "max_true_peak_dbtp", "export_root"};
  for (const char* key : keys) if (!settings.contains(QLatin1String(key))) return false;
  const int channels = settings.value(QStringLiteral("channels")).toInt();
  return settings.value(QStringLiteral("format")).toString() == QLatin1String("wav")
      && kEncodings.contains(settings.value(QStringLiteral("encoding")).toString())
      && rate_supported(settings.value(QStringLiteral("sample_rate")))
      && (channels == 1 || channels == 2)
      && settings.value(QStringLiteral("loudness_enabled")).typeId() == QMetaType::Bool
      && !settings.value(QStringLiteral("export_root")).toString().trimmed().isEmpty()
      && number_in_range(settings.value(QStringLiteral("target_lufs")).toString(), -70, -5, nullptr)
      && number_in_range(settings.value(QStringLiteral("tolerance_lu")).toString(), .01, 5, nullptr)
      && number_in_range(settings.value(QStringLiteral("max_true_peak_dbtp")).toString(), -9, 0, nullptr);
}
}  // namespace

ProjectAudioSettingsController::ProjectAudioSettingsController(ServiceClient* client,
    I18nCatalog* i18n, QObject* parent) : QObject(parent), client_(client), i18n_(i18n) {
  save_timer_.setSingleShot(true);
  save_timer_.setInterval(220);
  connect(&save_timer_, &QTimer::timeout, this, &ProjectAudioSettingsController::saveNow);
  if (client_) {
    connect(client_, &ServiceClient::projectOpened, this, &ProjectAudioSettingsController::syncProject);
    connect(client_, &ServiceClient::stateChanged, this, [this] {
      if (client_->state() == QLatin1String("ready") && hasProject()
          && !loaded_ && !loading_ && !read_attempted_) reload();
      emit changed();
    });
  }
  if (i18n_) connect(i18n_, &I18nCatalog::languageChanged, this, &ProjectAudioSettingsController::changed);
  syncProject();
}

QString ProjectAudioSettingsController::label(const QString& key, const QVariantMap& params) const {
  return i18n_ ? i18n_->text(key, params) : key;
}

void ProjectAudioSettingsController::syncProject() {
  const QString id = client_ ? client_->openedProjectId() : QString();
  const QString path = client_ ? client_->openedPath() : QString();
  if (id == project_id_ && path == project_path_) {
    if (hasProject() && !dirty() && !loading_ && !saving_) reload();
    return;
  }
  ++project_generation_;
  save_timer_.stop();
  project_id_ = id;
  project_path_ = path;
  loaded_ = loading_ = saving_ = read_attempted_ = false;
  revision_ = 0;
  baseline_.clear();
  draft_.clear();
  target_text_.clear();
  tolerance_text_.clear();
  peak_text_.clear();
  resolved_root_.clear();
  settings_path_.clear();
  clearError();
  status_key_ = QStringLiteral("project.audio_settings.no_project");
  emit changed();
  if (hasProject()) reload();
}

bool ProjectAudioSettingsController::isCurrent(quint64 generation) const {
  return generation == project_generation_ && client_
      && client_->openedProjectId() == project_id_ && client_->openedPath() == project_path_;
}

void ProjectAudioSettingsController::clearError() {
  error_code_.clear();
  error_params_.clear();
  local_error_key_.clear();
}

void ProjectAudioSettingsController::fail(const QString& code, const QVariantMap& params) {
  error_code_ = code;
  error_params_ = params;
  local_error_key_.clear();
  status_key_ = QStringLiteral("project.audio_settings.failed");
  emit changed();
}

void ProjectAudioSettingsController::failLocal(const QString& key) {
  clearError();
  local_error_key_ = key;
  status_key_ = QStringLiteral("project.audio_settings.failed");
  emit changed();
}

QString ProjectAudioSettingsController::errorLabel() const {
  if (!local_error_key_.isEmpty()) return label(local_error_key_);
  return error_code_.isEmpty() ? QString() : i18n_ ? i18n_->message(error_code_, error_params_) : error_code_;
}

QString ProjectAudioSettingsController::statusText() const { return label(status_key_); }

bool ProjectAudioSettingsController::buildSettings(QVariantMap* settings) const {
  if (!loaded_) return false;
  double target = 0, tolerance = 0, peak = 0;
  if (!number_in_range(target_text_, -70, -5, &target)
      || !number_in_range(tolerance_text_, .01, 5, &tolerance)
      || !number_in_range(peak_text_, -9, 0, &peak)) return false;
  QVariantMap result = draft_;
  result.insert(QStringLiteral("target_lufs"), target);
  result.insert(QStringLiteral("tolerance_lu"), tolerance);
  result.insert(QStringLiteral("max_true_peak_dbtp"), peak);
  result.insert(QStringLiteral("export_root"), result.value(QStringLiteral("export_root")).toString().trimmed());
  if (!snapshot_settings_valid(result)) return false;
  if (settings) *settings = result;
  return true;
}

bool ProjectAudioSettingsController::dirty() const {
  if (!loaded_) return false;
  QVariantMap current;
  return !buildSettings(&current) || current != baseline_;
}

bool ProjectAudioSettingsController::ready() const {
  return loaded_ && !loading_ && !saving_ && !dirty()
      && error_code_.isEmpty() && local_error_key_.isEmpty()
      && client_ && client_->state() == QLatin1String("ready");
}

bool ProjectAudioSettingsController::applySnapshot(const QVariantMap& payload, bool replace_draft) {
  bool ok = false;
  const int revision = payload.value(QStringLiteral("revision")).toInt(&ok);
  const QVariantMap settings = payload.value(QStringLiteral("settings")).toMap();
  if (payload.value(QStringLiteral("project_id")).toString() != project_id_
      || !ok || revision < 0 || !snapshot_settings_valid(settings)
      || payload.value(QStringLiteral("export_root")).toString().isEmpty()) return false;
  baseline_ = settings;
  revision_ = revision;
  resolved_root_ = payload.value(QStringLiteral("export_root")).toString();
  settings_path_ = payload.value(QStringLiteral("settings_path")).toString();
  loaded_ = true;
  if (replace_draft) {
    draft_ = settings;
    target_text_ = QString::number(settings.value(QStringLiteral("target_lufs")).toDouble(), 'g', 12);
    tolerance_text_ = QString::number(settings.value(QStringLiteral("tolerance_lu")).toDouble(), 'g', 12);
    peak_text_ = QString::number(settings.value(QStringLiteral("max_true_peak_dbtp")).toDouble(), 'g', 12);
  }
  return true;
}

void ProjectAudioSettingsController::reload() {
  if (!hasProject() || !client_ || loading_ || saving_) return;
  if (dirty()) { failLocal(QStringLiteral("project.audio_settings.reload_guard")); return; }
  if (client_->state() != QLatin1String("ready")) return;
  const quint64 generation = project_generation_;
  read_attempted_ = loading_ = true;
  clearError();
  status_key_ = QStringLiteral("project.audio_settings.loading");
  emit changed();
  QPointer<ProjectAudioSettingsController> guard(this);
  client_->trainRequest(QStringLiteral("project.audio_settings.get"),
      {{QStringLiteral("project_id"), project_id_}},
      [guard, generation](bool ok, const QVariantMap& payload, const QString& code, const QVariantMap& params) {
        if (!guard || !guard->isCurrent(generation)) return;
        guard->loading_ = false;
        if (!ok) { guard->fail(code, params); return; }
        if (!guard->applySnapshot(payload, true)) {
          guard->failLocal(QStringLiteral("project.audio_settings.invalid_reply")); return;
        }
        guard->status_key_.clear();
        guard->clearError();
        emit guard->changed();
      });
}

void ProjectAudioSettingsController::saveNow() {
  save_timer_.stop();
  if (!hasProject() || !loaded_ || loading_ || saving_ || !dirty()) return;
  QVariantMap frozen;
  if (!buildSettings(&frozen)) { failLocal(QStringLiteral("project.audio_settings.invalid_fields")); return; }
  if (!client_ || client_->state() != QLatin1String("ready")) {
    fail(QStringLiteral("service_not_ready"), {}); return;
  }
  const quint64 generation = project_generation_;
  saving_ = true;
  clearError();
  status_key_ = QStringLiteral("project.audio_settings.saving");
  emit changed();
  QPointer<ProjectAudioSettingsController> guard(this);
  client_->trainRequest(QStringLiteral("project.audio_settings.save"),
      {{QStringLiteral("project_id"), project_id_}, {QStringLiteral("expected_revision"), revision_},
       {QStringLiteral("settings"), frozen}},
      [guard, generation, frozen](bool ok, const QVariantMap& payload, const QString& code, const QVariantMap& params) {
        if (!guard || !guard->isCurrent(generation)) return;
        guard->saving_ = false;
        // Failure retains the draft/CAS baseline and never restarts the timer.
        if (!ok) { guard->fail(code, params); return; }
        QVariantMap current;
        const bool unchanged = guard->buildSettings(&current) && current == frozen;
        if (!guard->applySnapshot(payload, unchanged)) {
          guard->failLocal(QStringLiteral("project.audio_settings.invalid_reply")); return;
        }
        guard->clearError();
        guard->status_key_ = guard->dirty() ? QStringLiteral("project.audio_settings.pending")
                                         : QStringLiteral("project.audio_settings.saved");
        emit guard->changed();
        emit guard->saved();
        // Only real edits made during this successful write continue autosave.
        if (guard->dirty() && guard->buildSettings(nullptr)) guard->save_timer_.start();
      });
}

void ProjectAudioSettingsController::edited() {
  clearError();
  status_key_ = dirty() ? QStringLiteral("project.audio_settings.pending") : QStringLiteral("project.audio_settings.saved");
  emit changed();
  save_timer_.stop();
  if (loaded_ && dirty() && !loading_ && !saving_ && buildSettings(nullptr)) save_timer_.start();
}

void ProjectAudioSettingsController::setNumericText(QString& destination, const QString& text) {
  if (!loaded_ || loading_ || destination == text) return;
  destination = text;
  edited();
}
void ProjectAudioSettingsController::setTargetLufsText(const QString& text) { setNumericText(target_text_, text); }
void ProjectAudioSettingsController::setToleranceText(const QString& text) { setNumericText(tolerance_text_, text); }
void ProjectAudioSettingsController::setPeakText(const QString& text) { setNumericText(peak_text_, text); }

void ProjectAudioSettingsController::setLoudnessEnabled(bool enabled) {
  if (!loaded_ || loading_ || loudnessEnabled() == enabled) return;
  draft_.insert(QStringLiteral("loudness_enabled"), enabled);
  edited();
}
void ProjectAudioSettingsController::setFormatIndex(int index) {
  if (!loaded_ || loading_ || index == formatIndex()) return;
  if (index < 0 || index >= kEncodings.size()) { failLocal(QStringLiteral("project.audio_settings.invalid_fields")); return; }
  draft_.insert(QStringLiteral("encoding"), kEncodings.at(index));
  edited();
}
void ProjectAudioSettingsController::setRateIndex(int index) {
  if (!loaded_ || loading_ || index == rateIndex()) return;
  if (index < 0 || index > 5) { failLocal(QStringLiteral("project.audio_settings.invalid_fields")); return; }
  draft_.insert(QStringLiteral("sample_rate"), index == 0 ? QVariant() : QVariant(kRates[index - 1]));
  edited();
}
void ProjectAudioSettingsController::setChannelIndex(int index) {
  if (!loaded_ || loading_ || index == channelIndex()) return;
  if (index < 0 || index > 1) { failLocal(QStringLiteral("project.audio_settings.invalid_fields")); return; }
  draft_.insert(QStringLiteral("channels"), index + 1);
  edited();
}
void ProjectAudioSettingsController::setExportRoot(const QString& path) {
  if (!loaded_ || loading_ || draft_.value(QStringLiteral("export_root")).toString() == path) return;
  draft_.insert(QStringLiteral("export_root"), path);
  edited();
}
void ProjectAudioSettingsController::revertAndReload() {
  if (!loaded_ || loading_ || saving_) return;
  save_timer_.stop();
  draft_ = baseline_;
  target_text_ = QString::number(baseline_.value(QStringLiteral("target_lufs")).toDouble(), 'g', 12);
  tolerance_text_ = QString::number(baseline_.value(QStringLiteral("tolerance_lu")).toDouble(), 'g', 12);
  peak_text_ = QString::number(baseline_.value(QStringLiteral("max_true_peak_dbtp")).toDouble(), 'g', 12);
  emit changed();
  reload();
}

QString ProjectAudioSettingsController::numericError(const QString& text, double minimum, double maximum) const {
  return !loaded_ || number_in_range(text, minimum, maximum, nullptr) ? QString()
      : label(QStringLiteral("project.audio_settings.numeric_range"),
              {{QStringLiteral("minimum"), minimum}, {QStringLiteral("maximum"), maximum}});
}
QString ProjectAudioSettingsController::targetError() const { return numericError(target_text_, -70, -5); }
QString ProjectAudioSettingsController::toleranceError() const { return numericError(tolerance_text_, .01, 5); }
QString ProjectAudioSettingsController::peakError() const { return numericError(peak_text_, -9, 0); }
QString ProjectAudioSettingsController::rootError() const {
  return loaded_ && draft_.value(QStringLiteral("export_root")).toString().trimmed().isEmpty()
      ? label(QStringLiteral("project.audio_settings.root_required")) : QString();
}

int ProjectAudioSettingsController::formatIndex() const {
  return int(kEncodings.indexOf(draft_.value(QStringLiteral("encoding")).toString()));
}
QStringList ProjectAudioSettingsController::formatOptions() const {
  QStringList options;
  for (const auto& label : kPcmLabels) options << QStringLiteral("WAV · ") + label;
  return options;
}
int ProjectAudioSettingsController::rateIndex() const {
  const QVariant value = draft_.value(QStringLiteral("sample_rate"));
  if (!value.isValid() || value.isNull()) return 0;
  for (int i = 0; i < 5; ++i) if (value.toInt() == kRates[i]) return i + 1;
  return -1;
}
int ProjectAudioSettingsController::channelIndex() const { return loaded_ ? draft_.value(QStringLiteral("channels")).toInt() - 1 : -1; }
QStringList ProjectAudioSettingsController::rateOptions() const {
  QStringList options{label(QStringLiteral("project.audio_settings.source_rate"))};
  for (const int rate : kRates) options << QString::number(rate) + QStringLiteral(" Hz");
  return options;
}
QStringList ProjectAudioSettingsController::channelOptions() const {
  return {label(QStringLiteral("project.audio_settings.mono")), label(QStringLiteral("project.audio_settings.stereo"))};
}
QString ProjectAudioSettingsController::exportRoot() const {
  if (!loaded_) return QString();
  const QString root = draft_.value(QStringLiteral("export_root")).toString().trimmed();
  if (root.isEmpty()) return QString();
  if (root == baseline_.value(QStringLiteral("export_root")).toString()) return QDir::toNativeSeparators(resolved_root_);
  return QDir::toNativeSeparators(QDir::cleanPath(QDir(project_path_).absoluteFilePath(root)));
}
QString ProjectAudioSettingsController::processingSummary() const {
  return loudnessEnabled() ? label(QStringLiteral("project.audio_settings.processing_on"),
                                  {{QStringLiteral("target"), target_text_}})
                           : label(QStringLiteral("project.audio_settings.processing_off"));
}
QString ProjectAudioSettingsController::appliedToolsSummary() const {
  if (!loaded_) return errorLabel().isEmpty() ? statusText() : errorLabel();
  const QString loudness = baseline_.value(QStringLiteral("loudness_enabled")).toBool()
      ? label(QStringLiteral("tools.audio_settings.loudness_on"),
              {{QStringLiteral("target"), baseline_.value(QStringLiteral("target_lufs")).toString()}})
      : label(QStringLiteral("tools.audio_settings.loudness_off"));
  const QVariant rate = baseline_.value(QStringLiteral("sample_rate"));
  const QString rateText = rate.isNull() ? label(QStringLiteral("project.audio_settings.source_rate"))
      : QString::number(rate.toInt() / 1000.0) + QStringLiteral(" kHz");
  const auto encoding = kEncodings.indexOf(baseline_.value(QStringLiteral("encoding")).toString());
  return loudness + QStringLiteral(" · ") + kPcmLabels.at(encoding) + QStringLiteral(" · ") + rateText + QStringLiteral(" · ")
      + channelOptions().at(baseline_.value(QStringLiteral("channels")).toInt() - 1);
}

QString ProjectAudioSettingsController::exportSummary() const {
  return label(QStringLiteral("project.audio_settings.export_summary"),
               {{QStringLiteral("encoding"), kPcmLabels.value(formatIndex(), QStringLiteral("…"))}});
}

}  // namespace vocalis::app
