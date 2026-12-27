#include "app/project_wizard_controller.h"

#include <QDir>
#include <QPointer>
#include <QSet>
#include <QVariantMap>
#include <QUuid>

#include "app/i18n_catalog.h"
#include "app/service_client.h"

namespace vocalis::app {
int SpeakerDraftModel::rowCount(const QModelIndex& parent) const {
  return parent.isValid() ? 0 : static_cast<int>(rows_.size());
}
QVariant SpeakerDraftModel::data(const QModelIndex& item, int role) const {
  if (!item.isValid() || item.row() < 0 || item.row() >= rows_.size()) return {};
  const auto& row = rows_.at(item.row());
  switch (role) {
    case SpeakerTextRole: return row.name;
    case SpeakerIdRole: return row.id;
    case VersionRole: return row.version;
    case ReuseNameRole: return row.reuse_name;
    case ReuseRole: return row.reuse;
    default: return {};
  }
}
QHash<int, QByteArray> SpeakerDraftModel::roleNames() const {
  return {{SpeakerTextRole, "speakerText"}, {SpeakerIdRole, "speakerId"},
          {ReuseNameRole, "reuseName"}, {ReuseRole, "reuseBinding"}, {VersionRole, "speakerVersion"}};
}
void SpeakerDraftModel::reset() {
  default_version_.clear();
  useRoster({});
}
void SpeakerDraftModel::useRoster(const QStringList& names) {
  beginResetModel();
  rows_.clear();
  for (const auto& name : names)
    rows_.append(Row{QUuid::createUuid().toString(QUuid::Id128), name, default_version_, name});
  if (rows_.isEmpty())
    rows_.append(Row{QUuid::createUuid().toString(QUuid::Id128), {}, default_version_, {}});
  endResetModel();
  emit optionsChanged();
}
void SpeakerDraftModel::append() {
  const int row = rowCount();
  beginInsertRows({}, row, row);
  rows_.append(Row{QUuid::createUuid().toString(QUuid::Id128), {}, default_version_, {}});
  endInsertRows();
  emit optionsChanged();
}
void SpeakerDraftModel::remove(int row) {
  if (row < 0 || row >= rowCount() || rowCount() <= 1) return;
  beginRemoveRows({}, row, row); rows_.removeAt(row); endRemoveRows();
  emit optionsChanged();
}
void SpeakerDraftModel::edit(int row, const QString& text) {
  if (row < 0 || row >= rowCount() || rows_.at(row).name == text) return;
  rows_[row].name = text;
  emit dataChanged(index(row), index(row), {SpeakerTextRole});
  emit optionsChanged();
}
QStringList SpeakerDraftModel::values() const {
  QStringList result;
  for (const auto& row : rows_) result.append(row.name);
  return result;
}
QVariantList SpeakerDraftModel::options() const {
  QVariantList result;
  for (const auto& row : rows_) {
    QVariantMap option{{QStringLiteral("id"), row.id}, {QStringLiteral("name"), row.name},
                       {QStringLiteral("version"), row.version}};
    if (!row.source_name.isEmpty() && row.source_name != row.name.trimmed())
      option.insert(QStringLiteral("source_speaker_name"), row.source_name);
    if (!row.reuse.isEmpty()) option.insert(QStringLiteral("reuse"), row.reuse);
    result.append(option);
  }
  return result;
}
void SpeakerDraftModel::setDefaultVersion(const QString& version) {
  default_version_ = version;
  for (auto& row : rows_) {
    if (row.version.isEmpty()) row.version = version;
  }
  if (!rows_.isEmpty()) emit dataChanged(index(0), index(rowCount() - 1), {VersionRole});
  emit optionsChanged();
}
bool SpeakerDraftModel::setVersion(const QString& speakerId, const QString& version) {
  for (int i = 0; i < rows_.size(); ++i) {
    auto& row = rows_[i];
    if (row.id != speakerId) continue;
    if (row.version == version) return false;
    row.version = version;
    if (row.reuse.value("include_model").toBool()) {
      row.reuse.insert("include_model", false);
      row.reuse.insert("follow_model", false);
    }
    emit dataChanged(index(i), index(i), {VersionRole, ReuseRole});
    emit optionsChanged();
    return true;
  }
  return false;
}

bool SpeakerDraftModel::setReuse(const QString& id, const QVariantMap& reuse,
                               const QString& sourceName, const QString& version) {
  for (int i = 0; i < rows_.size(); ++i) {
    auto& row = rows_[i];
    if (row.id != id) continue;
    row.reuse = reuse;
    row.reuse_name = sourceName;
    if (!version.isEmpty()) row.version = version;
    if (row.name.trimmed().isEmpty() && row.source_name.isEmpty()) row.name = sourceName;
    emit dataChanged(index(i), index(i), {SpeakerTextRole, ReuseNameRole, ReuseRole, VersionRole});
    emit optionsChanged();
    return true;
  }
  return false;
}

ProjectWizardController::ProjectWizardController(ServiceClient* client, I18nCatalog* i18n,
                                               QObject* parent)
    : QObject(parent), client_(client), i18n_(i18n), speakers_(this) {
  if (i18n_) connect(i18n_, &I18nCatalog::languageChanged, this, &ProjectWizardController::changed);
  if (!client_) return;
  connect(client_, &ServiceClient::busyChanged, this, &ProjectWizardController::changed);
  connect(client_, &ServiceClient::projectOpened, this, [this] {
    if (!creating_) return;
    creating_ = false; active_ = false; dirty_ = false; close_confirm_ = false;
    ++generation_; emit changed();
  });
  connect(client_, &ServiceClient::projectOpenFailed, this, [this] {
    if (!creating_) return;
    creating_ = false; error_ = client_->lastError(); emit changed();
  });
  connect(client_, &ServiceClient::stateChanged, this, [this] {
    if (creating_ && client_->state() == QLatin1String("disconnected")) {
      creating_ = false; error_ = client_->stateLabel();
    }
    emit changed();
  });
}
QString ProjectWizardController::label(const QString& key) const {
  return i18n_ ? i18n_->text(key) : key;
}
QStringList ProjectWizardController::steps() const {
  QStringList out{QStringLiteral("category"), QStringLiteral("name"), QStringLiteral("language")};
  if (workflow_ != QLatin1String("tools")) {
    if (category_ == QLatin1String("land")) out.append(QStringLiteral("lyrics"));
    out.append(QStringLiteral("speakers"));
  }
  return out;
}
int ProjectWizardController::stepCount() const { return static_cast<int>(steps().size()); }
QStringList ProjectWizardController::stepLabels() const {
  QStringList out;
  for (const auto& id : steps()) out.append(label(QStringLiteral("project.wizard.step.") + id));
  return out;
}
QString ProjectWizardController::stepTitle() const { return stepLabels().value(step_); }
QString ProjectWizardController::stepHint() const {
  const QString id = steps().value(step_);
  return label((workflow_ == QLatin1String("tools")
                 && (id == QLatin1String("category") || id == QLatin1String("language"))
                 ? QStringLiteral("project.wizard.hint.tools.") : QStringLiteral("project.wizard.hint.")) + id);
}
QString ProjectWizardController::stepProgress() const {
  return i18n_ ? i18n_->text(QStringLiteral("project.wizard.progress"),
      {{QStringLiteral("step"), step_ + 1}, {QStringLiteral("count"), stepCount()}}) : QString();
}
bool ProjectWizardController::canContinue() const {
  if (!active_ || loading_ || creating_ || validating_ || !client_ || client_->busy()
      || client_->state() != QLatin1String("ready")) return false;
  if (workflow_ == QLatin1String("gsv") && step_ + 1 == stepCount() && tts_loading_) return false;
  const auto id = stepId();
  if (id == QLatin1String("category")) return category_ == QLatin1String("air") || category_ == QLatin1String("land");
  if (id == QLatin1String("name")) return !name_.trimmed().isEmpty() && QDir::isAbsolutePath(parent_path_);
  if (id == QLatin1String("language")) return !language_.trimmed().isEmpty() && (workflow_ != QLatin1String("tools")
                    || QStringList{QStringLiteral("zh"), QStringLiteral("jp"), QStringLiteral("en")}.contains(language_)
                    || (category_ == QLatin1String("air") && language_ == QLatin1String("ru")));
  if (id == QLatin1String("speakers")) {
    QSet<QString> names;
    for (const auto& value : speakers_.values()) {
      const QString name = value.trimmed().toCaseFolded();
      if (name.isEmpty() || names.contains(name)) return false;
      names.insert(name);
    }
    return !names.isEmpty() && (category_ != QLatin1String("land") || names.size() == 1 || !default_speaker_id_.isEmpty());
  }
  if (id == QLatin1String("lyrics")) return lyrics_mode_ == QLatin1String("later")
                   || (lyrics_mode_ == QLatin1String("file") && lyrics_source_.isLocalFile()
                       && lyricsPath().endsWith(QLatin1String(".xlsx"), Qt::CaseInsensitive));
  return false;
}
void ProjectWizardController::begin(const QString& workflow) {
  if (active_ || !client_ || client_->busy() || client_->state() != QLatin1String("ready")
      || (workflow != QLatin1String("gsv") && workflow != QLatin1String("tools"))) return;
  ++generation_;
  const quint64 generation = generation_;
  active_ = true; loading_ = true; creating_ = false; validating_ = false; dirty_ = false; close_confirm_ = false;
  step_ = 0; workflow_ = workflow; category_.clear();
  roster_applied_ = false; roster_source_.clear(); roster_names_.clear(); default_speaker_id_.clear();
  name_.clear(); parent_path_.clear(); error_.clear(); language_.clear();
  tts_engines_.clear(); tts_versions_.clear(); tts_error_.clear();
  tts_loading_ = workflow_ == QLatin1String("gsv");
  lyrics_mode_ = QStringLiteral("later"); lyrics_source_.clear(); cover_source_.clear(); speakers_.reset();
  emit changed();
  QPointer<ProjectWizardController> self(this);
  if (tts_loading_) {
    client_->packRequest(QStringLiteral("project.tts.options"), {},
        [self, generation](bool ok, const QVariantMap& result, const QString& code, const QVariantMap& params) {
      if (!self || !self->active_ || self->generation_ != generation) return;
      self->tts_loading_ = false;
      if (ok) {
        self->tts_engines_ = result.value(QStringLiteral("engines")).toList();
        self->tts_versions_ = result.value(QStringLiteral("versions")).toStringList();
        self->speakers_.setDefaultVersion(self->tts_versions_.value(0));
      } else {
        self->tts_error_ = params.value(QStringLiteral("detail")).toString();
        if (self->tts_error_.isEmpty()) self->tts_error_ = self->i18n_ ? self->i18n_->message(code, params) : code;
      }
      emit self->changed();
    });
  }
  client_->settingsGet([self, generation](bool ok, const QVariantMap& payload,
                                        const QString& code, const QVariantMap& params) {
    if (!self || !self->active_ || self->generation_ != generation) return;
    self->loading_ = false;
    if (ok) {
      if (self->parent_path_.isEmpty()) {
        self->parent_path_ = payload.value(QStringLiteral("general")).toMap()
                                    .value(QStringLiteral("project_parent_effective")).toString();
      }
      if (!QDir::isAbsolutePath(self->parent_path_)) {
        self->error_ = self->label(QStringLiteral("project.wizard.default_failed"));
      }
    } else {
      self->error_ = self->i18n_ ? self->i18n_->message(code, params) : code;
    }
    emit self->changed();
  });
}
void ProjectWizardController::edited() { dirty_ = true; error_.clear(); emit changed(); }
void ProjectWizardController::setCategory(const QString& value) {
  if (!editable() || (value != QLatin1String("air") && value != QLatin1String("land")) || category_ == value) return;
  if (category_ == QLatin1String("air") && language_ == QLatin1String("ru")) language_.clear();
  category_ = value; step_ = qMin(step_, stepCount() - 1); edited();
}
void ProjectWizardController::setName(const QString& value) {
  if (editable() && name_ != value) { name_ = value; edited(); }
}
void ProjectWizardController::setParentUrl(const QUrl& value) {
  if (editable() && value.isLocalFile() && !value.toLocalFile().isEmpty()) {
    parent_path_ = value.toLocalFile(); edited();
  }
}
void ProjectWizardController::setLanguage(const QString& value) {
  if (editable() && language_ != value) { language_ = value; edited(); }
}
void ProjectWizardController::setLyricsMode(const QString& value) {
  if (editable() && (value == QLatin1String("later") || value == QLatin1String("file")) && lyrics_mode_ != value) {
    lyrics_mode_ = value; edited();
  }
}
void ProjectWizardController::setLyricsUrl(const QUrl& value) {
  if (editable() && value.isLocalFile()) { lyrics_source_ = value; lyrics_mode_ = QStringLiteral("file"); edited(); }
}
void ProjectWizardController::setCover(const QUrl& source, qreal x, qreal y, qreal zoom) {
  if (!editable() || !source.isLocalFile()) return;
  cover_source_ = source;
  cover_x_ = x; cover_y_ = y; cover_zoom_ = zoom;
  edited();
}
void ProjectWizardController::clearCover() {
  if (!editable() || cover_source_.isEmpty()) return;
  cover_source_.clear();
  edited();
}
void ProjectWizardController::appendSpeaker() { if (editable()) { speakers_.append(); edited(); } }
void ProjectWizardController::removeSpeaker(int row) {
  if (!editable() || row < 0 || row >= speakers_.rowCount() || speakers_.rowCount() <= 1) return;
  if (speakers_.options().at(row).toMap().value(QStringLiteral("id")) == default_speaker_id_)
    default_speaker_id_.clear();
  speakers_.remove(row);
  edited();
}
void ProjectWizardController::setSpeaker(int row, const QString& text) { if (editable()) { speakers_.edit(row, text); edited(); } }
void ProjectWizardController::setDefaultSpeaker(const QString& id) {
  if (!editable() || category_ != QLatin1String("land") || default_speaker_id_ == id) return;
  for (const auto& option : speakers_.options()) {
    if (option.toMap().value(QStringLiteral("id")) != id) continue;
    default_speaker_id_ = id;
    edited();
    return;
  }
}
void ProjectWizardController::applyRoster(const QUrl& source, const QStringList& names) {
  if (roster_applied_ && source == roster_source_ && names == roster_names_) return;
  roster_applied_ = true;
  roster_source_ = source;
  roster_names_ = names;
  default_speaker_id_.clear();
  speakers_.useRoster(names);
}
void ProjectWizardController::setSpeakerVersion(const QString& speakerId, const QString& version) {
  if (editable() && !tts_engines_.isEmpty() && tts_versions_.contains(version)
      && speakers_.setVersion(speakerId, version)) edited();
}
void ProjectWizardController::openSpeakerImport(const QString& targetId) {
  if (!editable() || workflow_ != "gsv" || stepId() != "speakers" || targetId.isEmpty()) return;
  import_target_ = targetId;
  import_projects_.clear();
  readImport({});
}

void ProjectWizardController::inspectSpeakerSource(const QString& project, const QString& path,
                                                  const QString& speaker) {
  if (import_target_.isEmpty() || !editable() || stepId() != "speakers") return;
  readImport({{"project_id", project}, {"path", path}, {"speaker_id", speaker}});
}

void ProjectWizardController::readImport(const QVariantMap& selection) {
  const auto serial = ++import_serial_;
  const bool listing = selection.isEmpty();
  import_error_.clear();
  import_source_.clear();
  import_busy_ = true;
  emit importChanged();
  QPointer<ProjectWizardController> self(this);
  client_->packRequest(listing ? QStringLiteral("project.speaker_sources") : QStringLiteral("project.speaker_source"),
      selection, [self, serial, listing](bool ok, const QVariantMap& result, const QString& code, const QVariantMap& params) {
    if (!self || !self->active_ || self->import_serial_ != serial) return;
    self->import_busy_ = false;
    if (!ok) {
      self->import_error_ = params.value("detail").toString();
      if (self->import_error_.isEmpty()) self->import_error_ = self->i18n_ ? self->i18n_->message(code, params) : code;
    } else if (listing) self->import_projects_ = result.value("projects").toList();
    else self->import_source_ = result;
    emit self->importChanged();
  });
}

bool ProjectWizardController::adoptSpeakerSource(const QString& cardId, bool useModel, bool follow) {
  if (!editable() || stepId() != "speakers" || import_busy_ || import_source_.isEmpty()) return false;
  const auto version = import_source_.value("version").toString();
  const bool available = tts_versions_.contains(version);
  if (useModel && (!available || !import_source_.value("model_configured").toBool())) return false;
  const QVariantMap reuse{{"project_id",import_source_.value("project_id")}, {"path",import_source_.value("path")},
      {"speaker_id",import_source_.value("speaker_id")}, {"card_id",cardId},
      {"include_model",useModel}, {"follow_model",useModel && follow}};
  if (!speakers_.setReuse(import_target_, reuse, import_source_.value("name").toString(), useModel ? version : QString())) return false;
  edited();
  return true;
}

void ProjectWizardController::clearSpeakerSource(const QString& targetId) {
  if (editable() && stepId() == "speakers" && speakers_.setReuse(targetId, {}, {}, {})) edited();
}

void ProjectWizardController::closeSpeakerImport() {
  ++import_serial_;
  import_target_.clear();
  import_source_.clear();
  import_projects_.clear();
  import_error_.clear();
  import_busy_ = false;
  emit importChanged();
}
void ProjectWizardController::next() {
  if (!canContinue()) return;
  const auto id = stepId();
  if (id == QLatin1String("name") || (id == QLatin1String("lyrics") && lyrics_mode_ == QLatin1String("file"))) {
    validateStepThenAdvance();
    return;
  }
  if (id == QLatin1String("lyrics")) applyRoster({}, {});
  if (step_ + 1 < stepCount()) { ++step_; error_.clear(); emit changed(); } else submit();
}
void ProjectWizardController::validateStepThenAdvance() {
  const quint64 generation = generation_;
  const int step = step_;
  const QString id = stepId();
  QVariantMap payload{{QStringLiteral("step"), id},
                     {QStringLiteral("workflow"), workflow_}, {QStringLiteral("category"), category_}};
  if (id == QLatin1String("name")) {
    payload.insert(QStringLiteral("name"), name_);
    payload.insert(QStringLiteral("parent_dir"), parent_path_);
  } else {
    payload.insert(QStringLiteral("lyrics_mode"), lyrics_mode_);
    payload.insert(QStringLiteral("lyrics_source"), lyricsPath());
  }
  validating_ = true; error_.clear(); emit changed();
  QPointer<ProjectWizardController> self(this);
  client_->validateProjectDraftStep(payload,
      [self, generation, step, id](bool ok, const QVariantMap& reply, const QString& code, const QVariantMap& params) {
    if (!self || !self->active_ || self->generation_ != generation || self->step_ != step) return;
    self->validating_ = false;
    if (!ok) {
      if (self->i18n_ && code == QLatin1String("project_create_failed")) {
        self->error_ = self->i18n_->text(QStringLiteral("project.wizard.check_failed"),
                                       {{QStringLiteral("detail"), params.value(QStringLiteral("detail"))}});
      } else self->error_ = self->i18n_ ? self->i18n_->message(code, params) : code;
      emit self->changed();
      return;
    }
    if (id == QLatin1String("lyrics"))
      self->applyRoster(self->lyrics_source_, reply.value(QStringLiteral("speaker_roster")).toStringList());
    if (step + 1 < self->stepCount()) {
      ++self->step_; emit self->changed();
    } else self->submit();
  });
}
void ProjectWizardController::back() { if (canGoBack()) { --step_; error_.clear(); emit changed(); } }
void ProjectWizardController::requestClose() {
  if (!active_ || creating_) return;
  if (dirty_) { close_confirm_ = true; emit changed(); } else discardClose();
}
void ProjectWizardController::discardClose() {
  if (creating_) return;
  ++generation_; active_ = false; loading_ = false; validating_ = false; close_confirm_ = false; emit changed();
}
void ProjectWizardController::continueEditing() { close_confirm_ = false; emit changed(); }
void ProjectWizardController::submit() {
  if (!canContinue()) return;
  QVariantMap draft{{QStringLiteral("workflow"), workflow_}, {QStringLiteral("category"), category_},
                   {QStringLiteral("name"), name_}, {QStringLiteral("parent_dir"), parent_path_},
                   {QStringLiteral("language"), language_}, {QStringLiteral("layout_version"), 2}};
  QVariantList speakers;
  if (workflow_ == QLatin1String("gsv")) {
    const bool hasTts = !tts_engines_.isEmpty();
    if (hasTts) draft.insert(QStringLiteral("tts_engine"), tts_engines_.first().toMap().value(QStringLiteral("id")));
    for (const auto& option : speakers_.options()) {
      auto speaker = option.toMap();
      if (category_ != QLatin1String("land")) speaker.remove(QStringLiteral("source_speaker_name"));
      const auto version = speaker.take(QStringLiteral("version"));
      if (hasTts) speaker.insert(QStringLiteral("model_training_version"), version);
      speakers.append(speaker);
    }
  }
  draft.insert(QStringLiteral("speakers"), speakers);
  if (!cover_source_.isEmpty())
    draft.insert(QStringLiteral("cover"), QVariantMap {
        {QStringLiteral("source_path"), cover_source_.toLocalFile()},
        {QStringLiteral("crop"), QVariantMap{{QStringLiteral("x"), cover_x_},
                                            {QStringLiteral("y"), cover_y_},
                                            {QStringLiteral("zoom"), cover_zoom_}}}});

  if (workflow_ == QLatin1String("gsv") && category_ == QLatin1String("land")) {
    draft.insert(QStringLiteral("default_speaker_id"), speakers.size() == 1
                 ? speakers.first().toMap().value(QStringLiteral("id")).toString() : default_speaker_id_);
    draft.insert(QStringLiteral("lyrics_mode"), lyrics_mode_);
    if (lyrics_mode_ == QLatin1String("file")) draft.insert(QStringLiteral("lyrics_source"), lyricsPath());
  }
  creating_ = true; error_.clear(); emit changed();
  client_->submitProjectDraft(draft);
}
}  // namespace vocalis::app
