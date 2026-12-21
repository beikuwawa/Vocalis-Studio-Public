#include "app/reference_management_controller.h"

#include <QDir>
#include <QFileInfo>
#include <QPointer>
#include <QUrl>
#include <QCryptographicHash>
#include <QUuid>
#include "app/i18n_catalog.h"
#include "app/flow_text.h"

namespace vocalis::app {
namespace {
QString localAudio(const QString& value) {
  const QUrl url(value);
  return url.isLocalFile() ? url.toLocalFile() : value;
}
}

QString ReferenceManagementController::failure(const QString& code, const QVariantMap& params) const {
  return i18n_ ? i18n_->message(code, params) : code;
}

ReferenceManagementController::ReferenceManagementController(ServiceClient* client,
    I18nCatalog* i18n, QObject* parent) : QObject(parent), client_(client), i18n_(i18n) {
  if (!client_) return;
  connect(client_, &ServiceClient::flowEvent, this, &ReferenceManagementController::inspectEvent);
  connect(client_, &ServiceClient::flowEvent, this, &ReferenceManagementController::asrEvent);
  connect(client_, &ServiceClient::toolsEvent, this, [this](const QString& op, const QVariantMap& payload) {
    const auto phase = payload.value(QStringLiteral("phase")).toString();
    if (!active_ || !editor_ || (phase != QLatin1String("done") && phase != QLatin1String("selected"))) return;
    if (op == QLatin1String("components.asr.models.changed") || (op == QLatin1String("tools.installer.state")
        && payload.value(QStringLiteral("operation")).toString() == QLatin1String("asr_runtime")))
      loadAsrOptions(true);
  });
  asr_timer_.setSingleShot(true);
  asr_timer_.setInterval(160);
  connect(&asr_timer_, &QTimer::timeout, this, &ReferenceManagementController::checkAsr);
  connect(client_, &ServiceClient::flowEvent, this, [this](const QString& op, const QVariantMap&) {
    if (active_ && !busy_ && op == QLatin1String("task.changed")) loadLibrary();
  });
  connect(client_, &ServiceClient::trainingEvent, this, [this](const QString& op, const QVariantMap&) {
    if (active_ && !busy_ && op == QLatin1String("task.changed")) loadLibrary();
  });
  connect(client_, &ServiceClient::projectOpened, this, [this] {
    if (!active_) return;
    invalidateAsr();
    ++generation_;
    stopPlayers();
    busy_ = false;
    locked_ = true;
    if (!dirty()) active_ = false;
    else error_ = i18n_ ? i18n_->text(QStringLiteral("reference.context_changed")) : QString();
    emit changed();
  });
}

void ReferenceManagementController::request(const QString& op, QVariantMap payload, Reply reply) {
  if (!client_) return;
  for (auto it = scope_.cbegin(); it != scope_.cend(); ++it) payload.insert(it.key(), it.value());
  const auto generation = generation_;
  QPointer<ReferenceManagementController> guard(this);
  client_->flowRequest(op, payload, [guard, generation, reply](bool ok, const QVariantMap& value,
      const QString& code, const QVariantMap& params) {
    if (!guard || generation != guard->generation_) return;
    reply(ok, value, code, params);
  });
}

void ReferenceManagementController::open(const QVariantMap& prefill) {
  if (active_) return;
  ++generation_;
  active_ = true;
  editor_ = false;
  navigation_ = 0;
  use_after_save_ = false;
  scope_.clear();
  prefill_ = prefill;
  error_.clear(); status_.clear();
  loadLibrary();
}

void ReferenceManagementController::loadLibrary() {
  focus_card_.clear();
  busy_ = true; emit changed();
  request(QStringLiteral("flow.cards.list"), {}, [this](bool ok, const QVariantMap& value,
      const QString& code, const QVariantMap& params) {
    busy_ = false;
    if (!ok) error_ = failure(code, params);
    else applyLibrary(value);
    emit changed();
  });
}

void ReferenceManagementController::applyLibrary(const QVariantMap& value) {
  emit libraryAboutToChange();
  revision_ = value.value(QStringLiteral("revision")).toInt();
  cards_ = value.value(QStringLiteral("cards")).toList();
  scope_ = {{QStringLiteral("project_id"), value.value(QStringLiteral("project_id"))},
            {QStringLiteral("speaker_id"), value.value(QStringLiteral("speaker_id"))},
            {QStringLiteral("project_path"), value.value(QStringLiteral("project_path"))}};
  speaker_name_ = value.value(QStringLiteral("speaker_name")).toString();
  locked_ = value.value(QStringLiteral("locked")).toBool();
  if (locked_) invalidateAsr();
  emit cardsChanged();
  emit libraryChanged(value);
}

QVariantMap ReferenceManagementController::fields() const {
  return {{QStringLiteral("name"), name_}, {QStringLiteral("prompt_text"), text_},
          {QStringLiteral("prompt_lang"), language_}, {QStringLiteral("source_audio"), audio_path_}};
}
bool ReferenceManagementController::dirty() const { return editor_ && fields() != baseline_; }
bool ReferenceManagementController::canSave() const {
  return editor_ && !busy_ && !locked_ && !inspecting_ && audio_valid_
      && !name_.trimmed().isEmpty() && !text_.trimmed().isEmpty() && !language_.isEmpty()
      && (editing_id_.isEmpty() || dirty());
}
bool ReferenceManagementController::canUse() const {
  return canSave() || (editor_ && !editing_id_.isEmpty() && !busy_ && !locked_
      && !inspecting_ && audio_valid_ && !dirty());
}
QString ReferenceManagementController::audioName() const { return QFileInfo(audio_path_).fileName(); }
QString ReferenceManagementController::audioDuration() const {
  return duration_ms_ > 0 ? QString::number(duration_ms_ / 1000.0, 'f', 3) + QStringLiteral(" s") : QStringLiteral("—");
}

void ReferenceManagementController::fill(const QVariantMap& value, bool existing) {
  invalidateAsr();
  asr_intent_ = QUuid::createUuid().toString(QUuid::WithoutBraces);
  asr_settings_.clear(); asr_options_.clear(); asr_options_loaded_ = false;
  stopPlayers();
  ++audio_generation_;
  editing_id_ = existing ? value.value(QStringLiteral("id")).toString() : QString();
  card_revision_ = existing ? value.value(QStringLiteral("card_revision")).toInt() : 0;
  name_ = value.value(QStringLiteral("name")).toString();
  text_ = value.value(QStringLiteral("prompt_text")).toString();
  language_ = value.value(QStringLiteral("prompt_lang"), QStringLiteral("all_zh")).toString();
  audio_path_ = value.value(QStringLiteral("source_audio")).toString();
  duration_ms_ = qRound(value.value(QStringLiteral("duration_seconds")).toDouble() * 1000);
  audio_valid_ = existing && !audio_path_.isEmpty();
  audio_warning_ = false;
  baseline_ = fields();
  editor_ = true;
  error_.clear(); status_.clear();
  if (audio_valid_) player_.load(editing_id_, audio_path_, duration_ms_);
  else if (!audio_path_.isEmpty()) {
    if (inspecting_) request(QStringLiteral("flow.cards.inspect.cancel"), {}, [](bool, const QVariantMap&, const QString&, const QVariantMap&) {});
    else inspectAudio();
  }
  loadAsrOptions();
  emit changed();
}

void ReferenceManagementController::newCard() {
  if (busy_ || locked_) return;
  fill(prefill_, false);
}
void ReferenceManagementController::editCard(const QString& id) {
  if (busy_) return;
  busy_ = true; emit changed();
  request(QStringLiteral("flow.cards.get"), {{QStringLiteral("card_id"), id}},
      [this](bool ok, const QVariantMap& value, const QString& code, const QVariantMap& params) {
    busy_ = false;
    if (!ok) error_ = failure(code, params);
    else {
      revision_ = value.value(QStringLiteral("revision")).toInt();
      auto card = value.value(QStringLiteral("card")).toMap();
      card.insert(QStringLiteral("source_audio"), value.value(QStringLiteral("audio_path")));
      fill(card, true);
    }
    emit changed();
  });
}
void ReferenceManagementController::setName(const QString& value) {
  if (name_ != value) { invalidateAsr(); name_ = value; scheduleAsrCheck(); emit changed(); }
}
void ReferenceManagementController::setText(const QString& value) {
  if (text_ != value) { if (!asr_applying_) invalidateAsr(); text_ = value;
    if (!asr_applying_) scheduleAsrCheck(); emit changed(); }
}
void ReferenceManagementController::setLanguage(const QString& value) {
  if (language_ != value) { invalidateAsr(); language_ = value; scheduleAsrCheck(); emit changed(); }
}
void ReferenceManagementController::chooseAudio(const QString& value) {
  if (busy_ || locked_) return;
  invalidateAsr();
  const QString path = localAudio(value);
  audio_warning_ = !audio_path_.isEmpty() && !text_.trimmed().isEmpty();
  audio_path_ = path; ++audio_generation_; audio_valid_ = false; duration_ms_ = 0;
  player_.clear(); error_.clear();
  if (inspecting_) request(QStringLiteral("flow.cards.inspect.cancel"), {}, [](bool, const QVariantMap&, const QString&, const QVariantMap&) {});
  else inspectAudio();
  emit changed();
}
void ReferenceManagementController::inspectAudio() {
  if (audio_path_.isEmpty() || !editor_ || !active_) return;
  inspecting_ = true;
  inspect_operation_ = QStringLiteral("inspect:") + QString::number(audio_generation_);
  request(QStringLiteral("flow.cards.inspect"), {{QStringLiteral("source_audio"), audio_path_},
      {QStringLiteral("request_id"), QString::number(audio_generation_)}},
      [this](bool ok, const QVariantMap&, const QString& code, const QVariantMap& params) {
    if (!ok) { inspecting_ = false; error_ = failure(code, params); emit changed(); }
  });
}
void ReferenceManagementController::inspectEvent(const QString& op, const QVariantMap& value) {
  if (op != QLatin1String("flow.cards.inspect.state")
      || value.value(QStringLiteral("operation")).toString() != inspect_operation_) return;
  const QString phase = value.value(QStringLiteral("phase")).toString();
  if (phase != QLatin1String("done") && phase != QLatin1String("failed") && phase != QLatin1String("cancelled")) return;
  inspecting_ = false;
  if (!active_ || !editor_) { emit changed(); return; }
  const QVariantMap result = value.value(QStringLiteral("result")).toMap();
  if (phase == QLatin1String("done") && result.value(QStringLiteral("request_id")).toString() == QString::number(audio_generation_)
      && result.value(QStringLiteral("source_audio")).toString() == audio_path_) {
    duration_ms_ = qRound(result.value(QStringLiteral("duration_seconds")).toDouble() * 1000);
    audio_valid_ = true; player_.load(QStringLiteral("reference-draft"), audio_path_, duration_ms_);
    scheduleAsrCheck();
  } else if (inspect_operation_ != QStringLiteral("inspect:") + QString::number(audio_generation_)) {
    if (!audio_valid_) inspectAudio();
  }
  else if (phase == QLatin1String("failed")) error_ = failure(value.value(QStringLiteral("error_code")).toString(),
      value.value(QStringLiteral("params")).toMap());
  emit changed();
}

void ReferenceManagementController::save() {
  if (!canSave()) return;
  invalidateAsr();
  auto payload = fields();
  payload.insert(QStringLiteral("card_id"), editing_id_);
  payload.insert(QStringLiteral("expected_revision"), revision_);
  if (!editing_id_.isEmpty()) payload.insert(QStringLiteral("expected_card_revision"), card_revision_);
  busy_ = true; error_.clear(); emit changed();
  request(QStringLiteral("flow.cards.save"), payload, [this](bool ok, const QVariantMap& value,
      const QString& code, const QVariantMap& params) {
    busy_ = false;
    if (!ok) { error_ = failure(code, params); navigation_ = 0; use_after_save_ = false; emit changed(); return; }
    baseline_ = fields();
    focus_card_ = value.value(QStringLiteral("saved_card_id")).toString();
    applyLibrary(value);
    if (use_after_save_) {
      use_after_save_ = false;
      finishNavigation(2);
      emit cardUseRequested(focus_card_);
      return;
    }
    status_ = i18n_ ? i18n_->text(QStringLiteral("reference.saved_reselect")) : QString();
    const int target = navigation_ == 2 ? 2 : 1;
    navigation_ = 0; finishNavigation(target);
  });
}
void ReferenceManagementController::useAndReturn() {
  if (!canUse()) return;
  if (canSave()) {
    use_after_save_ = true;
    save();
    return;
  }
  const auto id = editing_id_;
  finishNavigation(2);
  emit cardUseRequested(id);
}
void ReferenceManagementController::useCard(const QString& id) {
  if (!active_ || editor_ || busy_ || locked_) return;
  finishNavigation(2);
  emit cardUseRequested(id);
}
void ReferenceManagementController::navigate(int target) {
  if (busy_) return;
  if (dirty()) { navigation_ = target; emit changed(); }
  else finishNavigation(target);
}
void ReferenceManagementController::finishNavigation(int target) {
  invalidateAsr();
  stopPlayers();
  if (inspecting_) request(QStringLiteral("flow.cards.inspect.cancel"), {}, [](bool, const QVariantMap&, const QString&, const QVariantMap&) {});
  ++audio_generation_;
  editor_ = false; navigation_ = 0;
  if (target == 2) { active_ = false; ++generation_; }
  emit changed();
}
void ReferenceManagementController::back() { navigate(1); }
void ReferenceManagementController::requestClose() { navigate(2); }
void ReferenceManagementController::resolveNavigation(const QString& choice) {
  if (choice == QLatin1String("save")) save();
  else if (choice == QLatin1String("discard")) finishNavigation(navigation_);
  else { navigation_ = 0; emit changed(); }
}
void ReferenceManagementController::requestRemove(const QString& id) { if (!busy_ && !locked_) { delete_id_ = id; emit changed(); } }
void ReferenceManagementController::confirmRemove(bool confirmed) {
  const QString id = delete_id_; delete_id_.clear(); emit changed();
  if (!confirmed || id.isEmpty() || busy_ || locked_) return;
  busy_ = true; stopPreview(id); emit changed();
  request(QStringLiteral("flow.cards.remove"), {{QStringLiteral("card_id"), id}, {QStringLiteral("expected_revision"), revision_}},
      [this](bool ok, const QVariantMap& value, const QString& code, const QVariantMap& params) {
    busy_ = false;
    if (ok) applyLibrary(value);
    else error_ = failure(code, params);
    emit changed();
  });
}
QObject* ReferenceManagementController::previewPlayer(const QString& id) {
  if (!previews_.contains(id)) previews_.insert(id, new PlaybackController(this));
  return previews_.value(id);
}
void ReferenceManagementController::loadPreview(const QString& id) {
  request(QStringLiteral("flow.cards.get"), {{QStringLiteral("card_id"), id}},
      [this, id](bool ok, const QVariantMap& value, const QString& code, const QVariantMap& params) {
    if (!active_ || editor_) return;
    if (!ok) { error_ = failure(code, params); emit changed(); return; }
    auto* player = qobject_cast<PlaybackController*>(previewPlayer(id));
    player->load(id, value.value(QStringLiteral("audio_path")).toString(),
        qRound(value.value(QStringLiteral("card")).toMap().value(QStringLiteral("duration_seconds")).toDouble() * 1000));
  });
}
void ReferenceManagementController::stopPreview(const QString& id) { if (previews_.contains(id)) previews_.value(id)->stop(); }
void ReferenceManagementController::stopPlayers() { player_.stop(); for (auto* player : previews_) player->stop(); }

QVariantMap ReferenceManagementController::referenceContext() const {
  return {{QStringLiteral("intent_id"), asr_intent_},
      {QStringLiteral("generation"), static_cast<qint64>(asr_generation_)},
      {QStringLiteral("card_id"), editing_id_}, {QStringLiteral("card_revision"), card_revision_},
      {QStringLiteral("project_id"), scope_.value(QStringLiteral("project_id"))},
      {QStringLiteral("speaker_id"), scope_.value(QStringLiteral("speaker_id"))},
      {QStringLiteral("audio_path"), QFileInfo(audio_path_).absoluteFilePath()},
      {QStringLiteral("prompt_lang"), language_},
      {QStringLiteral("text_sha256"), QString::fromLatin1(QCryptographicHash::hash(text_.toUtf8(), QCryptographicHash::Sha256).toHex())}};
}
QVariantMap ReferenceManagementController::asrPayload() const {
  QVariantMap options = asr_settings_;
  // Each reference precheck derives its language from the current card.
  for (const auto* key : {"engine", "model_size", "language"}) options.remove(QLatin1String(key));
  return {{QStringLiteral("source_audio"), QFileInfo(audio_path_).absoluteFilePath()},
      {QStringLiteral("prompt_lang"), language_}, {QStringLiteral("reference_context"), referenceContext()},
      {QStringLiteral("settings"), options}};
}
QString ReferenceManagementController::asrStatus() const {
  if (i18n_ && asr_phase_ == QLatin1String("running") && asr_stage_ == QLatin1String("asr_model_load"))
    return i18n_->text(QStringLiteral("flow.asr.model_preparing"));
  return asr_phase_.isEmpty() || !i18n_ ? QString() : i18n_->text(QStringLiteral("reference.asr.") + asr_phase_);
}
void ReferenceManagementController::invalidateAsr() {
  asr_timer_.stop();
  if (client_ && !asr_context_.isEmpty()) {
    auto payload = scope_;
    payload.insert(QStringLiteral("reference_context"), asr_context_);
    payload.insert(QStringLiteral("task_id"), asr_task_id_);
    client_->flowRequest(QStringLiteral("flow.reference_asr.cancel"), payload,
        [](bool, const QVariantMap&, const QString&, const QVariantMap&) {});
  }
  ++asr_generation_;
  asr_context_.clear(); asr_task_id_.clear(); asr_candidate_.clear();
  asr_busy_ = false; asr_ready_ = false; asr_phase_.clear(); asr_detail_.clear();
  asr_stage_.clear(); asr_progress_ = -1.0;
}
void ReferenceManagementController::loadAsrOptions(bool preserve_options) {
  const QString intent = asr_intent_;
  request(QStringLiteral("flow.reference_asr.options"), {{QStringLiteral("prompt_lang"), language_}}, [this, intent, preserve_options](bool ok, const QVariantMap& value,
      const QString& code, const QVariantMap& params) {
    if (!editor_ || intent != asr_intent_) return;
    if (!ok) {
      if (!preserve_options) { asr_phase_ = QStringLiteral("unavailable"); asr_detail_ = failure(code, params); }
    } else {
      const auto settings = value.value(QStringLiteral("settings")).toMap();
      if (!preserve_options || !asr_options_loaded_) asr_settings_ = settings;
      asr_options_ = value.value(QStringLiteral("options")).toMap(); asr_options_loaded_ = true;
      if (!preserve_options || asr_candidate_.isEmpty()) scheduleAsrCheck();
    }
    emit changed();
  });
}
void ReferenceManagementController::scheduleAsrCheck() {
  if (active_ && editor_ && audio_valid_ && asr_options_loaded_ && !busy_ && !locked_ && !asr_busy_)
    asr_timer_.start();
}
void ReferenceManagementController::checkAsr() {
  if (!active_ || !editor_ || !audio_valid_ || !asr_options_loaded_ || busy_ || locked_ || asr_busy_) return;
  asr_context_ = referenceContext(); asr_phase_ = QStringLiteral("prechecking");
  const auto context = asr_context_;
  request(QStringLiteral("flow.reference_asr.precheck"), asrPayload(),
      [this, context](bool ok, const QVariantMap&, const QString& code, const QVariantMap& params) {
    if (context != referenceContext()) return;
    if (!ok) { asr_phase_ = QStringLiteral("unavailable"); asr_detail_ = failure(code, params); emit changed(); }
  });
  emit changed();
}
void ReferenceManagementController::setAsrSettings(const QVariantMap& settings) {
  if (busy_ || locked_ || asr_busy_ || !asr_options_loaded_) return;
  auto next = asr_settings_;
  for (const auto* name : {"model_id", "language", "device", "compute_type", "gpu_index"}) {
    const QString key = QLatin1String(name);
    if (settings.contains(key)) next.insert(key, settings.value(key));
  }
  if (next == asr_settings_) return;
  invalidateAsr();
  asr_settings_ = next;
  scheduleAsrCheck();
  emit changed();
}
void ReferenceManagementController::startAsr(const QVariantMap& settings) {
  if (!asrReady()) return;
  asr_context_ = referenceContext(); asr_busy_ = true; asr_ready_ = false;
  asr_phase_ = QStringLiteral("preparing"); asr_detail_.clear(); asr_candidate_.clear();
  const auto context = asr_context_;
  auto payload = asrPayload();
  if (!settings.isEmpty()) payload.insert(QStringLiteral("settings"), settings);
  request(QStringLiteral("flow.reference_asr.start"), payload,
      [this, context](bool ok, const QVariantMap&, const QString& code, const QVariantMap& params) {
    if (context != referenceContext()) return;
    if (!ok) { asr_busy_ = false; asr_phase_ = QStringLiteral("failed");
      asr_detail_ = failure(code, params); emit changed(); }
  });
  emit changed();
}
void ReferenceManagementController::cancelAsr() {
  invalidateAsr(); asr_phase_ = QStringLiteral("cancelled"); scheduleAsrCheck(); emit changed();
}
void ReferenceManagementController::useAsrCandidate() {
  if (asr_candidate_.isEmpty() || asr_busy_ || busy_ || locked_ || asr_context_ != referenceContext()) return;
  auto payload = asrPayload(); payload.insert(QStringLiteral("task_id"), asr_task_id_);
  asr_busy_ = true; asr_phase_ = QStringLiteral("verifying");
  const auto context = asr_context_;
  request(QStringLiteral("flow.reference_asr.accept"), payload,
      [this, context](bool ok, const QVariantMap&, const QString& code, const QVariantMap& params) {
    if (context != referenceContext()) return;
    if (!ok) { asr_busy_ = false; asr_phase_ = QStringLiteral("failed");
      asr_detail_ = failure(code, params); emit changed(); }
  });
  emit changed();
}
void ReferenceManagementController::keepAsrOriginal() {
  invalidateAsr(); asr_phase_ = QStringLiteral("kept"); scheduleAsrCheck(); emit changed();
}
void ReferenceManagementController::asrEvent(const QString& op, const QVariantMap& value) {
  if (op != QLatin1String("flow.reference_asr.state")) return;
  const auto context = value.value(QStringLiteral("reference_context")).toMap();
  const QString phase = value.value(QStringLiteral("phase")).toString();
  if (!active_ || !editor_ || context != referenceContext() || context != asr_context_) {
    if (phase == QLatin1String("cancelled")) scheduleAsrCheck();
    return;
  }
  asr_phase_ = phase;
  asr_stage_ = value.value(QStringLiteral("stage")).toString();
  asr_progress_ = flow_progress(value.value(QStringLiteral("progress")));
  asr_task_id_ = value.value(QStringLiteral("task_id"), asr_task_id_).toString();
  asr_detail_ = value.value(QStringLiteral("params")).toMap().value(QStringLiteral("detail"),
      value.value(QStringLiteral("detail"))).toString();
  asr_busy_ = phase == QLatin1String("preparing") || phase == QLatin1String("queued")
      || phase == QLatin1String("preflighting") || phase == QLatin1String("running")
      || phase == QLatin1String("cancelling") || phase == QLatin1String("verifying");
  asr_ready_ = phase == QLatin1String("available") || phase == QLatin1String("candidate")
      || phase == QLatin1String("failed") || phase == QLatin1String("accepted");
  if (phase == QLatin1String("candidate")) {
    asr_candidate_ = value.value(QStringLiteral("text")).toString();
    if (text_.trimmed().isEmpty()) { useAsrCandidate(); return; }
  } else if (phase == QLatin1String("accepted")) {
    asr_applying_ = true; setText(value.value(QStringLiteral("text")).toString()); asr_applying_ = false;
    asr_candidate_.clear(); asr_context_.clear(); asr_task_id_.clear();
  }
  emit changed();
}
}  // namespace vocalis::app
