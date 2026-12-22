#include "app/infer_controller.h"

#include <QDateTime>
#include <QDir>
#include <QFileInfo>
#include <cstdio>

#include "app/annotate_controller.h"
#include "app/flow_text.h"
#include "app/i18n_catalog.h"
#include "app/playback_controller.h"

namespace vocalis::app {
namespace {

QString text_of(const QVariantMap& map, const char* key) {
  return map.value(QLatin1String(key)).toString();
}

// ISO8601（UTC）→ 页面时间列（本地时区秒）；解析失败原样交回，不编造时间。
QString clock_of(const QString& iso) {
  if (iso.isEmpty()) return QStringLiteral("—");
  const QDateTime parsed = QDateTime::fromString(iso, Qt::ISODateWithMs);
  const QDateTime local = parsed.isValid() ? parsed.toLocalTime() : QDateTime();
  return local.isValid() ? local.toString(QStringLiteral("HH:mm:ss")) : iso;
}

struct SynthFieldSpec {
  const char* key;
  SynthesisSettingsModel::Kind kind;
};

//: 与 Widgets 高级合成面板同一字段集；顺序即页面顺序。
const SynthFieldSpec kSynthFields[] = {
    {"text_lang", SynthesisSettingsModel::Choice},
    {"top_k", SynthesisSettingsModel::Integer},
    {"top_p", SynthesisSettingsModel::Number},
    {"temperature", SynthesisSettingsModel::Number},
    {"repetition_penalty", SynthesisSettingsModel::Number},
    {"speed_factor", SynthesisSettingsModel::Number},
    {"batch_size", SynthesisSettingsModel::Integer},
    {"batch_threshold", SynthesisSettingsModel::Number},
    {"fragment_interval", SynthesisSettingsModel::Number},
    {"text_split_method", SynthesisSettingsModel::Choice},
    {"split_bucket", SynthesisSettingsModel::Boolean},
    {"parallel_infer", SynthesisSettingsModel::Boolean},
    {"is_half", SynthesisSettingsModel::Boolean},
    {"seed", SynthesisSettingsModel::Integer},
    {"sample_steps", SynthesisSettingsModel::Integer},
    {"cfg_rate", SynthesisSettingsModel::Number},
    {"use_cuda_graph", SynthesisSettingsModel::Boolean},
    {"use_flash_attention", SynthesisSettingsModel::Boolean},
};

bool is_v5_version(const QString& version) {
  return version == QLatin1String("v5dev") || version == QLatin1String("v5turbo");
}

QString value_text(const QVariant& value, SynthesisSettingsModel::Kind kind) {
  if (kind == SynthesisSettingsModel::Boolean) return value.toBool() ? QStringLiteral("1")
                                                                     : QStringLiteral("0");
  switch (value.typeId()) {
    case QMetaType::Int:
    case QMetaType::LongLong:
      return QString::number(value.toLongLong());
    case QMetaType::Double:
      return QString::number(value.toDouble(), 'g', 6);
    default:
      return value.toString();
  }
}

}  // namespace

InferRefModel::InferRefModel(QObject* parent) : QAbstractListModel(parent) {}

int InferRefModel::rowCount(const QModelIndex& parent) const {
  return parent.isValid() ? 0 : items_.size();
}

QVariant InferRefModel::data(const QModelIndex& index, int role) const {
  if (!index.isValid() || index.row() < 0 || index.row() >= items_.size()) return {};
  const Item& item = items_.at(index.row());
  switch (role) {
    case ItemIdRole: return item.item_id;
    case NameRole: return item.name;
    case DurationRole: return item.duration;
    case TextRole: return item.text;
    default: return {};
  }
}

QHash<int, QByteArray> InferRefModel::roleNames() const {
  return {{ItemIdRole, "itemId"}, {NameRole, "nameLabel"},
          {DurationRole, "durationLabel"}, {TextRole, "textLabel"}};
}

void InferRefModel::setItems(QVector<Item> items) {
  beginResetModel();
  items_ = std::move(items);
  endResetModel();
  emit countChanged();
}

InferRefModel::Item InferRefModel::itemCopy(int row) const {
  return row >= 0 && row < items_.size() ? items_.at(row) : Item();
}

InferHistoryModel::InferHistoryModel(QObject* parent) : QAbstractListModel(parent) {}

int InferHistoryModel::rowCount(const QModelIndex& parent) const {
  return parent.isValid() ? 0 : items_.size();
}

QVariant InferHistoryModel::data(const QModelIndex& index, int role) const {
  if (!index.isValid() || index.row() < 0 || index.row() >= items_.size()) return {};
  const Item& item = items_.at(index.row());
  switch (role) {
    case TaskIdRole: return item.task_id;
    case TimeRole: return item.time;
    case DurationRole: return item.duration;
    case StatusRole: return item.status;
    case OutputRole: return item.output;
    case FailedRole: return item.failed;
    case ModelsRole: return item.models;
    default: return {};
  }
}

QHash<int, QByteArray> InferHistoryModel::roleNames() const {
  return {{TaskIdRole, "taskId"}, {TimeRole, "timeLabel"}, {DurationRole, "durationLabel"},
          {StatusRole, "statusLabel"}, {OutputRole, "outputPath"}, {FailedRole, "failed"},
          {ModelsRole, "modelLabel"}};
}

void InferHistoryModel::setItems(QVector<Item> items) {
  beginResetModel();
  items_ = std::move(items);
  endResetModel();
  emit countChanged();
}

InferCardModel::InferCardModel(QObject* parent) : QAbstractListModel(parent) {}

int InferCardModel::rowCount(const QModelIndex& parent) const {
  return parent.isValid() ? 0 : items_.size();
}

QVariant InferCardModel::data(const QModelIndex& index, int role) const {
  if (!index.isValid() || index.row() < 0 || index.row() >= items_.size()) return {};
  const Item& item = items_.at(index.row());
  switch (role) {
    case CardIdRole: return item.card_id;
    case NameRole: return item.name;
    case TextRole: return item.text;
    case DurationRole: return item.duration;
    case AvailableRole: return item.available;
    case LangRole: return item.lang;
    default: return {};
  }
}

QHash<int, QByteArray> InferCardModel::roleNames() const {
  return {{CardIdRole, "cardId"}, {NameRole, "nameLabel"}, {TextRole, "textLabel"},
          {DurationRole, "durationLabel"}, {AvailableRole, "available"},
          {LangRole, "langLabel"}};
}

void InferCardModel::setItems(QVector<Item> items) {
  beginResetModel();
  items_ = std::move(items);
  endResetModel();
  emit countChanged();
}

InferCardModel::Item InferCardModel::itemCopy(int row) const {
  return row >= 0 && row < items_.size() ? items_.at(row) : Item();
}

SynthesisSettingsModel::SynthesisSettingsModel(QObject* parent) : QAbstractListModel(parent) {}

int SynthesisSettingsModel::rowCount(const QModelIndex& parent) const {
  return parent.isValid() ? 0 : items_.size();
}

QVariant SynthesisSettingsModel::data(const QModelIndex& index, int role) const {
  if (!index.isValid() || index.row() < 0 || index.row() >= items_.size()) return {};
  const Item& item = items_.at(index.row());
  switch (role) {
    case KeyRole: return item.key;
    case LabelRole: return item.label;
    case ValueRole: return item.value;
    case KindRole: return static_cast<int>(item.kind);
    case ChoicesRole: return item.choices;
    case ChoiceValuesRole: return item.choice_values;
    case ChoiceIndexRole: return item.choice_index;
    default: return {};
  }
}

QHash<int, QByteArray> SynthesisSettingsModel::roleNames() const {
  return {{KeyRole, "fieldKey"}, {LabelRole, "fieldLabel"}, {ValueRole, "fieldValue"},
          {KindRole, "fieldKind"}, {ChoicesRole, "fieldChoices"},
          {ChoiceValuesRole, "fieldChoiceValues"},
          {ChoiceIndexRole, "fieldChoiceIndex"}};
}

void SynthesisSettingsModel::setItems(QVector<Item> items) {
  beginResetModel();
  items_ = std::move(items);
  endResetModel();
  emit countChanged();
}

SynthesisSettingsModel::Item SynthesisSettingsModel::itemCopy(int row) const {
  return row >= 0 && row < items_.size() ? items_.at(row) : Item();
}

void SynthesisSettingsModel::setValueText(int row, const QString& value) {
  if (row < 0 || row >= items_.size() || items_.at(row).value == value) return;
  items_[row].value = value;
  emit dataChanged(index(row), index(row), {ValueRole});
}

void SynthesisSettingsModel::setChoiceIndex(int row, int choice_index) {
  if (row < 0 || row >= items_.size()) return;
  Item& item = items_[row];
  if (choice_index < 0 || choice_index >= item.choice_values.size()) return;
  item.choice_index = choice_index;
  item.value = item.choice_values.at(choice_index);
  emit dataChanged(index(row), index(row), {ValueRole, ChoiceIndexRole});
}


// ------------------------------------------------------------------ 控制器

InferController::InferController(ServiceClient* client, I18nCatalog* i18n, QObject* parent)
    : QObject(parent), client_(client), i18n_(i18n) {
  reference_manager_ = new ReferenceManagementController(client, i18n, this);
  connect(this, &InferController::cardsChanged, &card_preview_, &PlaybackController::clear);
  connect(reference_manager_, &ReferenceManagementController::libraryChanged,
          this, &InferController::applyCards);
  connect(reference_manager_, &ReferenceManagementController::cardUseRequested, this,
          [this](const QString& id) {
            for (int row = 0; row < cards_.count(); ++row)
              if (cards_.itemCopy(row).card_id == id) { selectCard(row); return; }
          });
  warm_timer_.setSingleShot(true);
  warm_timer_.setInterval(600);   // 与 Widgets 制作页 InferenceSessionControls 同去抖
  connect(&warm_timer_, &QTimer::timeout, this, &InferController::requestPrewarm);
  connect(this, &InferController::selectionChanged, this, &InferController::scheduleWarm);
  connect(this, &InferController::synthesisChanged, this, &InferController::scheduleWarm);
  connect(this, &InferController::selectionChanged, this, &InferController::refreshSessionState);
  connect(this, &InferController::synthesisChanged, this, &InferController::refreshSessionState);
  connect(this, &InferController::snapshotChanged, this, &InferController::refreshSessionState);
  production_wait_timer_.setSingleShot(true);
  production_wait_timer_.setInterval(30000);
  connect(&production_wait_timer_, &QTimer::timeout, this, [this] {
    finishProductionWait(false, label(QStringLiteral("production.settings_timeout")));
  });
  for (auto changed : {&InferController::selectionChanged, &InferController::synthesisChanged,
                       &InferController::productionRandomChanged, &InferController::cardsChanged,
                       &InferController::snapshotChanged, &InferController::stateChanged})
    connect(this, changed, this, &InferController::refreshProductionGeneration);
  if (client_) {
    connect(client_, &ServiceClient::stateChanged, this, [this] {
      if (production_mode_ && client_->state() == QLatin1String("ready")) reloadProductionRandom();
      refreshProductionGeneration();
    });
    connect(client_, &ServiceClient::landEvent, this, [this](const QString& op, const QVariantMap& payload) {
      if (!op.endsWith(QLatin1String(".audio.changed"))) return;
      if (payload.contains(QStringLiteral("actual_seed"))) reloadProductionRandom();
      if (!text_of(payload, "production_seed_error").isEmpty()) {
        production_random_error_ = text_of(payload, "production_seed_error");
        emit productionRandomChanged();
      }
    });
    connect(client_, &ServiceClient::projectOpened, this, [this] {
      resetOwner();
      if (active_) reload();
    });
    connect(client_, &ServiceClient::trainingEvent, this, &InferController::applyEvent);
    connect(client_, &ServiceClient::flowEvent, this, &InferController::applyEvent);
  }
  if (i18n_) {
    connect(i18n_, &I18nCatalog::languageChanged, this, [this] {
      refreshStageLabels();
      emit snapshotChanged();
      emit stateChanged();
      emit cardsChanged();
      emit cpufastChanged();
      emit synthesisChanged();
      if (synthesis_loaded_ && has_session_ && !synthesisDirty()) loadSynthesis();
    });
  }
}

InferController::~InferController() = default;

PlaybackController* InferController::player() {
  if (!player_) player_ = std::make_unique<PlaybackController>(this);
  return player_.get();
}

void InferController::resetOwner() {
  task_id_.clear();
  busy_ = false;
  invalidateInferenceContext();
  loaded_ = false;
  options_load_error_.clear(); refs_load_error_.clear();
  synthesis_error_code_.clear(); synthesis_error_text_.clear();
  clearResults();
  has_session_ = false;
  session_pending_ = synthesis_save_pending_ = false;
  model_selection_.clear(); model_selecting_ = models_ready_ = false;
  external_model_.clear(); external_model_error_.clear(); external_model_busy_ = false;
  selected_models_.clear(); production_speakers_.clear();
  production_speaker_id_.clear(); production_speaker_name_.clear();
  production_speaker_pending_ = session_reusable_ = session_warming_ = false;
  emit snapshotChanged(); emit targetChanged();
  emit externalModelChanged();
  applied_path_.clear();
  session_path_.clear();
  warm_timer_.stop();
  warm_key_.clear();
  session_supported_ = false;
  session_can_release_ = false;
  session_suppressed_ = false;
  session_label_.clear();
  session_state_.clear();
  session_payload_.clear();
  emit sessionChanged();
  // 卡片属于项目+说话人：换项目必须清空，不能拿上一个项目的卡片继续生成。
  cards_.setItems({});
  applied_card_.clear();
  applied_card_audio_.clear();
  ++card_apply_generation_;
  card_applying_ = false;
  selected_card_ = -1;
  cards_revision_ = 0;
  cards_error_code_.clear();
  synthesis_loaded_ = false;
  reference_dirty_ = cards_loaded_ = refs_loaded_ = false;
  saved_reference_.clear();
  missing_card_id_.clear();
  sample_step_choices_.clear();
  refs_.setItems({}); selected_ref_ = -1;
  synthesis_baseline_.clear();
  synthesis_.setItems({});
  card_edit_active_ = false;
  emit cardsChanged();
  emit synthesisChanged();
  emit cardEditChanged();
}

void InferController::bindCanvasSpeaker(const QString& speaker) {
  setActive(false);
  if (speaker.isEmpty() || speaker != production_speaker_id_ || session_path_ != client_->openedPath())
    resetOwner();
  if (speaker.isEmpty()) return;
  has_session_ = true;
  session_path_ = client_->openedPath();
  loadOptions();
}

void InferController::setActive(bool active) {
  if (active_ == active) return;
  active_ = active;
  invalidateInferenceContext();
  if (active_) {
    loaded_ = false;
    session_pending_ = synthesis_save_pending_ = production_speaker_pending_ = false;
    ++card_apply_generation_; card_applying_ = false;
    options_load_error_.clear(); refs_load_error_.clear();
    clearResults();
    external_model_.clear(); external_model_error_.clear(); external_model_busy_ = false;
    emit externalModelChanged();
    session_suppressed_ = false;
    warm_key_.clear();
    model_selection_.clear(); models_ready_ = model_selecting_ = false;
    emit snapshotChanged(); emit targetChanged();
    if (production_mode_) {
      production_speaker_id_.clear(); version_.clear();
      error_code_.clear(); error_text_.clear();
      synthesis_error_code_.clear(); synthesis_error_text_.clear();
      cards_error_code_.clear(); cards_error_text_.clear();
      applied_card_.clear(); applied_card_audio_.clear();
      selected_card_ = selected_ref_ = -1;
      cards_.setItems({}); refs_.setItems({});
      synthesis_loaded_ = reference_dirty_ = cards_loaded_ = refs_loaded_ = false;
      saved_reference_.clear(); sample_step_choices_.clear();
      missing_card_id_.clear();
      emit cardsChanged(); emit selectionChanged(); emit synthesisChanged();
      reload();
      return;
    }
    reload();
  } else {
    warm_timer_.stop();
    // 可见性 owner 必须成对注销：不注销后端既不进空闲释放、也判不出页面在前景。
    if (!applied_path_.isEmpty()) setSessionVisible(false);
  }
  if (!active_ && player_) player_->pause();
  if (!active_) card_preview_.stop();
  refreshProductionGeneration();
}

void InferController::setProductionMode(bool enabled) {
  if (production_mode_ != enabled && active_) setActive(false);
  production_mode_ = enabled;
  if (enabled) reloadProductionRandom();
  refreshProductionGeneration();
}

void InferController::setProductionPrewarmAllowed(bool allowed) {
  if (production_prewarm_allowed_ == allowed) return;
  production_prewarm_allowed_ = allowed;
  scheduleWarm();
}

void InferController::reloadProductionRandom() {
  if (!client_ || client_->state() != QLatin1String("ready") || production_random_busy_) return;
  const auto serial = ++production_random_request_;
  client_->flowRequest(QStringLiteral("settings.production_random.get"), {},
      [this, serial](bool ok, const QVariantMap& payload, const QString& code, const QVariantMap& params) {
        if (serial != production_random_request_) return;
        if (!ok) {
          production_random_loaded_ = false;
          production_random_error_ = i18n_ ? i18n_->message(code, params) : code;
          emit productionRandomChanged();
          return;
        }
        applyProductionRandom(payload);
      });
}

void InferController::applyProductionRandom(const QVariantMap& payload) {
  production_random_loaded_ = true;
  production_keep_random_ = payload.value(QStringLiteral("keep_random")).toBool();
  const auto last = payload.value(QStringLiteral("last_seed"));
  const auto locked = payload.value(QStringLiteral("locked_seed"));
  production_last_seed_ = last.isNull() ? -1 : last.toLongLong();
  production_locked_seed_ = locked.isNull() ? -1 : locked.toLongLong();
  production_random_error_.clear();
  emit productionRandomChanged();
}

QString InferController::productionSeedLabel() const {
  const qint64 seed = production_keep_random_ ? production_last_seed_ : production_locked_seed_;
  if (seed < 0) return label(QStringLiteral("production.random.after_generation"));
  return i18n_ ? i18n_->text(production_keep_random_
      ? QStringLiteral("production.random.current") : QStringLiteral("production.random.locked"),
      {{QStringLiteral("seed"), QString::number(seed)}}) : QString::number(seed);
}

void InferController::setProductionKeepRandom(bool enabled) {
  if (!productionRandomReady() || enabled == production_keep_random_) return;
  production_random_busy_ = true;
  ++production_random_request_;
  production_random_error_.clear();
  emit productionRandomChanged();
  client_->flowRequest(QStringLiteral("settings.production_random.save"), {{QStringLiteral("keep_random"), enabled}},
      [this](bool ok, const QVariantMap& payload, const QString& code, const QVariantMap& params) {
        production_random_busy_ = false;
        if (ok) { applyProductionRandom(payload); return; }
        production_random_error_ = i18n_ ? i18n_->message(code, params) : code;
        emit productionRandomChanged();
      });
}

void InferController::request(const QString& op, const QVariantMap& payload,
                              std::function<void(bool, const QVariantMap&, const QString&,
                                                 const QVariantMap&)> cb) {
  if (!client_) {
    if (cb) cb(false, QVariantMap(), QStringLiteral("service_not_ready"), QVariantMap());
    return;
  }
  const auto generation = context_generation_;
  client_->flowRequest(op, payload, [this, generation, cb = std::move(cb)](
      bool ok, const QVariantMap& result, const QString& code, const QVariantMap& params) {
    if (generation == context_generation_ && cb) cb(ok, result, code, params);
  });
}

void InferController::ensureSessionThen(std::function<void()> load) {
  const QString path = client_ ? client_->openedPath() : QString();
  if (path.isEmpty()) {
    has_session_ = false;
    emit stateChanged();
    return;
  }
  if (has_session_ && session_path_ == path) {
    load();
    return;
  }
  if (session_pending_) return;
  session_pending_ = true;
  session_path_ = path;
  request(QStringLiteral("train.snapshot"), {},
          [this, path, load](bool ok, const QVariantMap& payload, const QString& code,
                       const QVariantMap& params) {
            if (ok && payload.value(QStringLiteral("path")).toString() == path) {
              session_pending_ = false;
              has_session_ = true;
              load();
              return;
            }
            if (!ok && code != QLatin1String("session_required")) {
              session_pending_ = false;
              options_load_error_ = i18n_ ? i18n_->message(code, params) : code;
              setError(code, params.value(QStringLiteral("detail")).toString());
              has_session_ = false;
              emit stateChanged();
              return;
            }
            request(QStringLiteral("train.session.set_project"), {{QStringLiteral("path"), path}},
                    [this, load](bool ready, const QVariantMap&, const QString& error, const QVariantMap& details) {
              session_pending_ = false;
              has_session_ = ready;
              if (ready) load();
              else {
                options_load_error_ = i18n_ ? i18n_->message(error, details) : error;
                setError(error, details.value(I18nCatalog::errorParameter(error)).toString()); emit stateChanged();
              }
            });
          });
}

void InferController::reload() { ensureSessionThen([this] { loadAll(); }); }

void InferController::selectProductionSpeaker(const QString& speaker_id) {
  if (!production_mode_ || production_speaker_pending_ || shutdown_pending_
      || synthesis_save_pending_ || model_selecting_ || reference_manager_->active()
      || speaker_id == production_speaker_id_) return;
  const QString previous = production_speaker_id_;
  const QString project = session_path_;
  invalidateInferenceContext();
  production_speaker_pending_ = true;
  warm_timer_.stop();
  emit snapshotChanged(); emit synthesisChanged();
  saveSynthesisForNavigation([this, speaker_id](bool saved, const QString& error) {
    if (!saved) {
      production_speaker_pending_ = false;
      setError(QStringLiteral("draft_invalid"), error);
      emit snapshotChanged(); emit synthesisChanged();
      return;
    }
    request(QStringLiteral("train.session.select_speaker"), {{QStringLiteral("speaker_id"), speaker_id}},
        [this](bool ok, const QVariantMap&, const QString& code, const QVariantMap& params) {
      production_speaker_pending_ = false;
      if (!ok) {
        setError(code, params.value(QStringLiteral("detail")).toString());
        emit snapshotChanged(); emit synthesisChanged();
        return;
      }
      warm_key_.clear();
      session_reusable_ = session_warming_ = false;
      session_state_ = QStringLiteral("idle");
      selected_models_.clear();
      emit productionSpeakerSelected();
      emit sessionChanged();
      if (active_) {
        setActive(false);
        setActive(true);
      }
    });
  }, [this, project, previous] {
    return session_path_ == project && production_speaker_id_ == previous;
  });
}

void InferController::setShutdownPending(bool pending) {
  if (shutdown_pending_ == pending) return;
  shutdown_pending_ = pending;
  if (pending) warm_timer_.stop();
  else scheduleWarm();
  emit stateChanged(); emit synthesisChanged(); emit targetChanged();
}

void InferController::selectModel(const QString& role, int index) {
  if (model_selecting_ || !has_session_ || (role != QLatin1String("gpt") && role != QLatin1String("sovits"))) return;
  if (model_selection_.value(QStringLiteral("external")).toMap().value(QStringLiteral("configured")).toBool()) return;
  const auto candidates = model_selection_.value(role).toList();
  if (index < 0 || index >= candidates.size()) return;
  const auto id = candidates.at(index).toMap().value(QStringLiteral("id")).toString();
  model_selecting_ = true;
  warm_timer_.stop();
  emit snapshotChanged(); emit targetChanged(); emit synthesisChanged();
  request(QStringLiteral("flow.models.select"),
      {{QStringLiteral("role"), role}, {QStringLiteral("model_id"), id}},
      [this](bool ok, const QVariantMap& result, const QString& code, const QVariantMap& params) {
    model_selecting_ = false;
    if (ok) {
      error_code_.clear(); error_text_.clear();
      warm_key_.clear();
      applyOptions(result);
    } else {
      setError(code, params.value(QStringLiteral("detail")).toString());
      emit snapshotChanged();
    }
    emit targetChanged(); emit synthesisChanged();
  });
}

void InferController::loadExternalModel(const QString& speaker_id, const QString& version) {
  if (external_model_busy_ || speaker_id.isEmpty() || version.isEmpty()) return;
  clearExternalInspection();
  external_model_.clear();
  external_model_error_.clear();
  external_model_busy_ = true;
  emit externalModelChanged();
  request(QStringLiteral("flow.models.external"), {},
      [this, speaker_id, version](bool ok, const QVariantMap& result, const QString& code, const QVariantMap& params) {
    external_model_busy_ = false;
    if (!ok) {
      external_model_error_ = i18n_ ? i18n_->message(code, params) : code;
    } else if (text_of(result.value(QStringLiteral("project")).toMap(), "speaker_id") != speaker_id
               || text_of(result, "version") != version) {
      external_model_error_ = label(QStringLiteral("flow.models.external.context_changed"));
    } else {
      external_model_ = result;
      external_model_error_ = text_of(result, "error_detail");
    }
    emit externalModelChanged();
  });
}

QVariantMap InferController::externalContext() const {
  const auto project = external_model_.value(QStringLiteral("project")).toMap();
  return {{QStringLiteral("speaker_id"), project.value(QStringLiteral("speaker_id"))},
          {QStringLiteral("project_id"), project.value(QStringLiteral("project_id"))},
          {QStringLiteral("project_path"), project.value(QStringLiteral("path"))},
          {QStringLiteral("version"), external_model_.value(QStringLiteral("version"))}};
}

void InferController::clearExternalInspection() {
  ++external_inspection_generation_;
  inspected_sovits_.clear();
  inspected_base_.clear();
  external_inspection_.clear();
  emit externalInspectionChanged();
}

void InferController::inspectExternalModel(const QString& sovits, const QString& base) {
  if (external_model_busy_ || external_model_.isEmpty() || sovits.trimmed().isEmpty()) return;
  auto payload = externalContext();
  const auto generation = ++external_inspection_generation_;
  inspected_sovits_ = sovits.trimmed();
  inspected_base_ = base.trimmed();
  payload.insert(QStringLiteral("sovits_path"), inspected_sovits_);
  payload.insert(QStringLiteral("base_path"), inspected_base_);
  request(QStringLiteral("flow.models.external.inspect"), payload,
      [this, generation](bool ok, const QVariantMap& result, const QString& code, const QVariantMap& params) {
    if (generation != external_inspection_generation_) return;
    if (ok) {
      external_inspection_ = result;
    } else {
      const auto message = params.value(QStringLiteral("detail")).toString();
      external_inspection_ = {{QStringLiteral("ready"), false},
                              {QStringLiteral("error_detail"), message.isEmpty() && i18n_ ? i18n_->message(code, params) : message}};
    }
    external_model_error_.clear();
    emit externalModelChanged();
    emit externalInspectionChanged();
  });
}

void InferController::saveExternalModel(const QString& gpt, const QString& sovits,
                                        const QString& gptId, const QString& sovitsId, const QString& base) {
  if (gptId.isEmpty() && gpt.trimmed().isEmpty()) return;
  if ((sovitsId.isEmpty() || gptId.isEmpty()) && (!external_inspection_.value(QStringLiteral("ready")).toBool()
      || inspected_sovits_ != sovits.trimmed() || inspected_base_ != base.trimmed())) return;
  commitExternalModel(false, gpt.trimmed(), sovits.trimmed(), gptId, sovitsId, base.trimmed());
}

void InferController::restoreExternalModel() {
  if (external_model_.value(QStringLiteral("configured")).toBool()) commitExternalModel(true, {}, {});
}

void InferController::commitExternalModel(bool restore, const QString& gpt, const QString& sovits,
                                          const QString& gptId, const QString& sovitsId, const QString& base) {
  if (external_model_busy_ || external_model_.isEmpty()) return;
  auto payload = externalContext();
  payload.insert(QStringLiteral("binding_revision"), external_model_.value(QStringLiteral("binding_revision")));
  if (!restore) {
    payload.insert(QStringLiteral("base_path"), base);
    payload.insert(QStringLiteral("correction_from"), external_model_.value(QStringLiteral("correction_from")));
    payload.insert(QStringLiteral("gpt_path"), gpt);
    payload.insert(QStringLiteral("sovits_path"), sovits);
    if (!gptId.isEmpty()) payload.insert(QStringLiteral("gpt_model_id"), gptId);
    if (!sovitsId.isEmpty()) payload.insert(QStringLiteral("sovits_model_id"), sovitsId);
  }
  external_model_busy_ = true;
  external_model_error_.clear();
  emit externalModelChanged();
  request(restore ? QStringLiteral("flow.models.external.restore") : QStringLiteral("flow.models.external.save"), payload,
      [this](bool ok, const QVariantMap& result, const QString& code, const QVariantMap& params) {
    external_model_busy_ = false;
    if (!ok) {
      external_model_error_ = i18n_ ? i18n_->message(code, params) : code;
      emit externalModelChanged();
      return;
    }
    warm_key_.clear();
    applyOptions(result);
    emit externalModelChanged();
    emit externalModelCommitted();
  });
}

QString InferController::modelSelectionError() const {
  const auto external = model_selection_.value(QStringLiteral("external")).toMap();
  const auto external_error = text_of(external, "error_detail");
  if (!external_error.isEmpty()) return external_error;
  const auto code = model_selection_.value(QStringLiteral("error_code")).toString();
  if (code.isEmpty()) return {};
  const auto detail = model_selection_.value(QStringLiteral("error_detail")).toString();
  return i18n_ ? i18n_->message(code, {{QStringLiteral("detail"), detail}}) : detail;
}

QString InferController::modelSummary(const QVariantMap& selection) const {
  const auto gpt = selection.value(QStringLiteral("gpt")).toMap();
  const auto sovits = selection.value(QStringLiteral("sovits")).toMap();
  if (text_of(gpt, "model_source") == QLatin1String("external")
      && text_of(sovits, "model_source") == QLatin1String("external")) {
    return externalModelSummary({{QStringLiteral("gpt_path"), gpt.value(QStringLiteral("path"))},
                                 {QStringLiteral("sovits_path"), sovits.value(QStringLiteral("path"))}});
  }
  QStringList parts;
  for (const auto& role : {QStringLiteral("gpt"), QStringLiteral("sovits")}) {
    const auto item = selection.value(role).toMap();
    if (item.isEmpty()) continue;
    const auto epoch = item.value(QStringLiteral("epoch")).toInt();
    const auto source = item.value(QStringLiteral("task_id")).toString();
    parts << QStringLiteral("%1 · %2 · %3%4").arg(role == QLatin1String("gpt") ? QStringLiteral("GPT") : QStringLiteral("SoVITS"),
        item.value(QStringLiteral("gsv_version"), selection.value(QStringLiteral("gsv_version"))).toString(),
        epoch > 0 ? QStringLiteral("Epoch %1").arg(epoch) : label(QStringLiteral("flow.models.epoch_unknown")),
        source.isEmpty() ? QString() : QStringLiteral(" · %1").arg(source.left(8)));
  }
  return parts.join(QStringLiteral(" / "));
}

QString InferController::externalModelSummary(const QVariantMap& pair) const {
  return QStringLiteral("%1 · GPT %2 / SoVITS %3")
      .arg(label(QStringLiteral("flow.models.external.source")),
           QFileInfo(text_of(pair, "gpt_path")).fileName(),
           QFileInfo(text_of(pair, "sovits_path")).fileName());
}

QString InferController::productionModelLabel() const {
  if (productionModelMissing()) {
    const auto missing = label(QStringLiteral("flow.infer.no_model"));
    return production_speaker_name_.isEmpty() ? missing : production_speaker_name_ + QStringLiteral(" · ") + missing;
  }
  const auto external = model_selection_.value(QStringLiteral("external")).toMap();
  if (external.value(QStringLiteral("configured")).toBool()) {
    const auto models = externalModelSummary(external);
    return production_speaker_name_.isEmpty() ? models : production_speaker_name_ + QStringLiteral(" · ") + models;
  }
  QStringList parts;
  for (const auto& role : {QStringLiteral("gpt"), QStringLiteral("sovits")}) {
    const auto item = selected_models_.value(role).toMap();
    if (item.isEmpty()) continue;
    const QString model = role == QLatin1String("gpt") ? QStringLiteral("GPT") : QStringLiteral("SoVITS");
    const int epoch = item.value(QStringLiteral("epoch")).toInt();
    const QString value = epoch > 0 && i18n_
        ? i18n_->text(QStringLiteral("production.model.epoch"), {{QStringLiteral("epoch"), epoch}})
        : QFileInfo(item.value(QStringLiteral("path")).toString()).fileName();
    parts << model + QLatin1Char(' ') + (value.isEmpty() ? item.value(QStringLiteral("model_source")).toString() : value);
  }
  const QString models = parts.isEmpty() ? label(QStringLiteral("flow.infer.no_model"))
                                        : parts.join(QStringLiteral(" / "));
  return production_speaker_name_.isEmpty() ? models : production_speaker_name_ + QStringLiteral(" · ") + models;
}

void InferController::loadOptions() {
  request(QStringLiteral("flow.infer.options"), {},
          [this, serial = ++options_request_](bool ok, const QVariantMap& payload, const QString& code,
                 const QVariantMap& params) {
            if (serial != options_request_) return;
            if (!ok) {
              options_load_error_ = i18n_ ? i18n_->message(code, params) : code;
              setError(code, params.value(QStringLiteral("detail")).toString());
              emit snapshotChanged();
              return;
            }
            if (error_code_ != QLatin1String("land_audio_generate_failed")) {
              error_code_.clear();
              error_text_.clear();
            }
            applyOptions(payload);
          });
}

void InferController::loadAll() {
  applied_path_ = client_ ? client_->openedPath() : QString();
  loadOptions();
  if (!production_mode_) request(QStringLiteral("flow.infer.history"), {},
          [this, serial = ++history_request_](bool ok, const QVariantMap& payload, const QString&, const QVariantMap&) {
            if (!ok || serial != history_request_) return;
            applyHistory(payload);
          });
  setSessionVisible(true);
  loadSession();
  loadReferenceRows();
  request(QStringLiteral("flow.cards.list"), {},
          [this](bool ok, const QVariantMap& payload, const QString& code,
                 const QVariantMap& params) {
            if (!ok) {
              cards_error_code_ = code;
              cards_error_text_ = params.value(QStringLiteral("detail")).toString();
              emit cardsChanged();
              return;
            }
            cards_error_code_.clear();
            applyCards(payload);
          });
}

void InferController::loadReferenceRows() {
  request(QStringLiteral("flow.annotation.get"), {},
          [this, serial = ++refs_request_](bool ok, const QVariantMap& payload, const QString& code,
                                           const QVariantMap& params) {
            if (serial != refs_request_) return;
            if (!ok) {
              refs_load_error_ = i18n_ ? i18n_->message(code, params) : code;
              emit selectionChanged();
              return;
            }
            applyRefs(payload);
          });
}

void InferController::loadSynthesis() {
  request(QStringLiteral("flow.synthesis.get"), {},
          [this, serial = ++synthesis_request_](bool ok, const QVariantMap& payload, const QString& code,
                 const QVariantMap& params) {
            if (serial != synthesis_request_ || (synthesis_loaded_ && synthesisDirty()) || synthesis_save_pending_) return;
            if (!ok) {
              synthesis_error_code_ = code;
              synthesis_error_text_ = params.value(QStringLiteral("detail")).toString();
              emit synthesisChanged();
              return;
            }
            applySynthesis(payload);
          });
}

void InferController::applySynthesis(const QVariantMap& payload) {
  const bool selectingReference = !synthesis_loaded_ && (reference_dirty_ || card_applying_);
  synthesis_loaded_ = true;
  synthesis_error_code_.clear();
  synthesis_error_text_.clear();
  synthesis_revision_ = payload.value(QStringLiteral("revision")).toInt();
  sample_step_choices_ = payload.value(QStringLiteral("sample_step_choices")).toList();
  if (!selectingReference) {
    saved_reference_ = payload.value(QStringLiteral("reference")).toMap();
    reference_dirty_ = false;
  }
  const QVariantMap settings = payload.value(QStringLiteral("settings")).toMap();
  const bool v5 = is_v5_version(version_);
  QVector<SynthesisSettingsModel::Item> items;
  synthesis_baseline_.clear();
  for (const SynthFieldSpec& spec : kSynthFields) {
    const QString key = QLatin1String(spec.key);
    if (!v5 && (key == QLatin1String("cfg_rate") || key == QLatin1String("use_cuda_graph")
                || key == QLatin1String("use_flash_attention"))) {
      continue;
    }
    SynthesisSettingsModel::Item item;
    item.key = key;
    item.kind = spec.kind;
    item.label = i18n_ ? i18n_->text(QStringLiteral("flow.synth.field.") + key) : key;
    item.value = value_text(settings.value(key), spec.kind);
    if (key == QLatin1String("text_lang")) {
      item.choice_values = {QStringLiteral("all_zh"), QStringLiteral("all_ja"), QStringLiteral("en")};
      for (const auto* code : {"zh", "jp", "en"})
        item.choices << (i18n_ ? i18n_->text(QStringLiteral("air.language.") + QLatin1String(code)) : QLatin1String(code));
      if (!item.value.isEmpty() && !item.choice_values.contains(item.value)) {
        item.choice_values << item.value;
        item.choices << item.value;
      }
    } else if (spec.kind == SynthesisSettingsModel::Choice) {
      static const char* kCuts[] = {"cut0", "cut1", "cut2", "cut3", "cut4", "cut5"};
      for (const char* cut : kCuts) {
        const QString value = QLatin1String(cut);
        item.choice_values << value;
        item.choices << (i18n_ ? i18n_->text(QStringLiteral("flow.synth.") + value) : value);
      }
    }
    item.choice_index = item.choice_values.indexOf(item.value);
    if (item.choice_index < 0) item.choice_index = 0;
    synthesis_baseline_.insert(key, item.value);
    items.push_back(item);
  }
  synthesis_.setItems(items);
  restoreReference();
  emit synthesisChanged();
}

bool InferController::synthesisDirty() const {
  if (reference_dirty_) return true;
  for (int row = 0; row < synthesis_.count(); ++row) {
    const auto item = synthesis_.itemCopy(row);
    if (synthesis_baseline_.value(item.key) != item.value) return true;
  }
  return false;
}

bool InferController::canSaveSynthesis() const {
  return client_ && client_->state() == QLatin1String("ready") && has_session_
         && synthesis_loaded_ && synthesisDirty() && !busy_ && !exporting_;
}

QString InferController::synthesisErrorLabel() const {
  if (!synthesis_error_text_.isEmpty()) return synthesis_error_text_;
  if (!synthesis_error_code_.isEmpty() && i18n_) {
    return i18n_->message(synthesis_error_code_, {});
  }
  return synthesis_error_code_;
}

QVariantMap InferController::synthesisPayload() const {
  QVariantMap settings;
  for (int row = 0; row < synthesis_.count(); ++row) {
    const auto item = synthesis_.itemCopy(row);
    switch (item.kind) {
      case SynthesisSettingsModel::Integer:
        settings.insert(item.key, item.value.toInt());
        break;
      case SynthesisSettingsModel::Number:
        settings.insert(item.key, item.value.toDouble());
        break;
      case SynthesisSettingsModel::Boolean:
        settings.insert(item.key, item.value == QLatin1String("1"));
        break;
      case SynthesisSettingsModel::Choice:
        settings.insert(item.key, item.value);
        break;
    }
  }
  return settings;
}

QStringList InferController::languageChoices() const {
  for (int row = 0; row < synthesis_.count(); ++row)
    if (synthesis_.itemCopy(row).key == QLatin1String("text_lang")) return synthesis_.itemCopy(row).choices;
  return {};
}

QStringList InferController::languageValues() const {
  for (int row = 0; row < synthesis_.count(); ++row)
    if (synthesis_.itemCopy(row).key == QLatin1String("text_lang")) return synthesis_.itemCopy(row).choice_values;
  return {};
}

QStringList InferController::splitChoices() const {
  for (int row = 0; row < synthesis_.count(); ++row)
    if (synthesis_.itemCopy(row).key == QLatin1String("text_split_method")) return synthesis_.itemCopy(row).choices;
  return {};
}

QStringList InferController::splitValues() const {
  for (int row = 0; row < synthesis_.count(); ++row)
    if (synthesis_.itemCopy(row).key == QLatin1String("text_split_method")) return synthesis_.itemCopy(row).choice_values;
  return {};
}

void InferController::setDebugSetting(const QString& key, const QVariant& value) {
  if (!debugReady()) return;
  for (int row = 0; row < synthesis_.count(); ++row) {
    const auto item = synthesis_.itemCopy(row);
    if (item.key != key) continue;
    if (item.kind == SynthesisSettingsModel::Choice)
      selectSynthesisChoice(row, item.choice_values.indexOf(value.toString()));
    else setSynthesisValue(row, value.toString());
    return;
  }
}

QVariantMap InferController::inferenceContext() const {
  return {{QStringLiteral("project_path"), session_path_},
          {QStringLiteral("speaker_id"), production_speaker_id_},
          {QStringLiteral("gsv_version"), version_}};
}

QVariantMap InferController::productionPayload(bool for_generation) const {
  auto payload = inferenceContext();
  payload.insert(synthesisPayload());
  if (for_generation)
    payload.insert(QStringLiteral("seed"), production_keep_random_ ? qint64(-1) : production_locked_seed_);
  const auto reference = referencePayload();
  for (auto it = reference.cbegin(); it != reference.cend(); ++it) payload.insert(it.key(), it.value());
  return payload;
}

void InferController::setSynthesisValue(int row, const QString& value) {
  synthesis_.setValueText(row, value);
  emit synthesisChanged();
}

void InferController::toggleSynthesisBool(int row) {
  const auto item = synthesis_.itemCopy(row);
  if (item.kind != SynthesisSettingsModel::Boolean) return;
  synthesis_.setValueText(row, item.value == QLatin1String("1") ? QStringLiteral("0")
                                                               : QStringLiteral("1"));
  emit synthesisChanged();
}

void InferController::selectSynthesisChoice(int row, int index) {
  const auto item = synthesis_.itemCopy(row);
  if (item.kind != SynthesisSettingsModel::Choice) return;
  if (index < 0 || index >= item.choice_values.size()) return;
  synthesis_.setChoiceIndex(row, index);
  emit synthesisChanged();
}

void InferController::saveSynthesis() {
  saveSynthesisImpl({}, {});
}

void InferController::saveSynthesisForNavigation(SaveReply reply, NavigationOwnerCheck ownerCheck) {
  saveSynthesisImpl(std::move(reply), std::move(ownerCheck));
}

QPair<QString, QString> InferController::evaluateProductionGeneration() const {
  const auto preparing = [this] {
    return qMakePair(QStringLiteral("preparing"), label(QStringLiteral("production.reference.preparing")));
  };
  const auto error = [](const QString& reason) {
    return qMakePair(QStringLiteral("error"), reason);
  };
  if (!active_ || !production_mode_ || shutdown_pending_)
    return error(QString());
  if (!client_ || client_->state() != QLatin1String("ready"))
    return error(label(QStringLiteral("service_not_ready")));
  if (production_speaker_pending_ || model_selecting_) return preparing();
  if (!options_load_error_.isEmpty()) return error(options_load_error_);
  if (!loaded_) return preparing();
  if (!models_ready_) {
    const auto why = modelSelectionError();
    return error(why.isEmpty() ? label(QStringLiteral("flow.infer.no_model")) : why);
  }

  const auto synthError = synthesisErrorLabel();
  if (!synthError.isEmpty()) return error(synthError);
  if (!productionRandomReady() && !production_random_error_.isEmpty())
    return error(production_random_error_);
  if (!synthesis_loaded_ || synthesis_save_pending_ || card_applying_ || !productionRandomReady())
    return preparing();

  if (!saved_reference_.isEmpty()) {
    if (!text_of(saved_reference_, "card_id").isEmpty()) {
      if (!cards_error_code_.isEmpty())
        return error(cards_error_text_.isEmpty() ? label(cards_error_code_) : cards_error_text_);
    } else if (!refs_load_error_.isEmpty()) {
      return error(refs_load_error_);
    }
    return preparing();
  }

  const auto row = refs_.itemCopy(selected_ref_);
  const bool bound = !applied_card_.isEmpty()
      ? !text_of(applied_card_, "id").isEmpty() && !applied_card_audio_.isEmpty()
      : !row.item_id.isEmpty() && !row.audio_path.isEmpty();
  if (!card_load_error_.isEmpty()) return error(card_load_error_);
  if (!bound || !hasReference() || referenceText().trimmed().isEmpty())
    return {QStringLiteral("missing"), label(QStringLiteral("production.reference.missing"))};
  return {QStringLiteral("ready"), {}};
}

void InferController::refreshProductionGeneration() {
  const auto [state, hint] = evaluateProductionGeneration();
  if (state == production_generation_state_ && hint == production_generation_hint_) return;
  production_generation_state_ = state;
  production_generation_hint_ = hint;
  emit productionGenerationChanged();
  if (production_wait_reply_ && production_generation_state_ != QLatin1String("preparing"))
    finishProductionWait(production_generation_state_ == QLatin1String("ready"), production_generation_hint_);
}

void InferController::finishProductionWait(bool ready, const QString& hint) {
  if (!production_wait_reply_) return;
  production_wait_timer_.stop();
  auto reply = std::move(production_wait_reply_);
  production_wait_reply_ = {};
  reply(ready, hint);
}

void InferController::invalidateInferenceContext() {
  ++context_generation_;
  card_load_error_.clear();
  finishProductionWait(false, label(QStringLiteral("navigation.context_changed")));
}

void InferController::prepareProductionSettings(SaveReply reply) {
  refreshProductionGeneration();
  if (production_generation_state_ != QLatin1String("preparing")) {
    reply(production_generation_state_ == QLatin1String("ready"), production_generation_hint_);
    return;
  }
  if (production_wait_reply_) {
    reply(false, production_generation_hint_);
    return;
  }
  production_wait_reply_ = std::move(reply);
  production_wait_timer_.start();
}

void InferController::saveSynthesisImpl(SaveReply reply, NavigationOwnerCheck ownerCheck) {
  if (reply) {
    if (synthesis_save_pending_) { reply(false, label(QStringLiteral("navigation.save_pending"))); return; }
    if (ownerCheck && !ownerCheck()) { reply(false, label(QStringLiteral("navigation.context_changed"))); return; }
    if (!synthesisDirty()) { reply(true, {}); return; }
    if (!canSaveSynthesis()) { reply(false, label(QStringLiteral("navigation.save_unavailable"))); return; }
  }
  if (!canSaveSynthesis()) return;
  synthesis_save_pending_ = true;
  emit synthesisChanged();
  QVariantMap update{{QStringLiteral("expected_revision"), synthesis_revision_},
                     {QStringLiteral("settings"), synthesisPayload()}};
  if (hasReference() || reference_dirty_)
    update.insert(QStringLiteral("reference"), hasReference() ? referencePayload() : QVariantMap{});
  request(QStringLiteral("flow.synthesis.save"),
          update,
          [this, update, reply = std::move(reply), ownerCheck = std::move(ownerCheck)](bool ok, const QVariantMap& payload, const QString& code,
                 const QVariantMap& params) {
            synthesis_save_pending_ = false;
            if (reply && ownerCheck && !ownerCheck()) {
              reply(false, label(QStringLiteral("navigation.context_changed"))); return;
            }
            if (!ok) {
              synthesis_error_code_ = code;
              synthesis_error_text_ = params.value(QStringLiteral("detail")).toString();
              emit synthesisChanged();
              if (reply) reply(false, synthesisErrorLabel());
              return;
            }
            // A response acknowledges the submitted values only. Edits made while
            // saving stay in the form, with the new revision for the next save.
            if (synthesisPayload() != update.value("settings").toMap()
                || ((hasReference() || reference_dirty_) && (hasReference() ? referencePayload() : QVariantMap{})
                    != update.value("reference").toMap())) {
              synthesis_revision_ = payload.value("revision").toInt();
              emit synthesisChanged();
              emit stateChanged();
              if (reply) reply(false, label(QStringLiteral("navigation.context_changed")));
              return;
            }
            applySynthesis(payload);
            emit stateChanged();
            if (reply) reply(true, {});
          });
}

void InferController::revertSynthesis() { loadSynthesis(); }

void InferController::beginEditCard() {
  const auto card = cards_.itemCopy(selected_card_);
  if (card.card_id.isEmpty()) return;
  card_edit_active_ = true;
  card_edit_id_ = card.card_id;
  card_edit_name_ = card.name;
  card_edit_text_ = card.text;
  card_edit_lang_ = card.lang;
  emit cardEditChanged();
}

void InferController::cancelCardEdit() {
  if (!card_edit_active_) return;
  card_edit_active_ = false;
  emit cardEditChanged();
}

bool InferController::canSaveCardEdit() const {
  return card_edit_active_ && !card_edit_id_.isEmpty() && !card_edit_name_.trimmed().isEmpty()
         && client_ && client_->state() == QLatin1String("ready") && has_session_ && !busy_;
}

void InferController::saveCardEdit() {
  if (!canSaveCardEdit()) return;
  request(QStringLiteral("flow.cards.save"),
          {{QStringLiteral("card_id"), card_edit_id_},
           {QStringLiteral("name"), card_edit_name_.trimmed()},
           {QStringLiteral("prompt_text"), card_edit_text_},
           {QStringLiteral("prompt_lang"), card_edit_lang_},
           {QStringLiteral("expected_revision"), cards_revision_}},
          [this](bool ok, const QVariantMap& payload, const QString& code,
                 const QVariantMap& params) {
            if (!ok) {
              cards_error_code_ = code;
              cards_error_text_ = params.value(QStringLiteral("detail")).toString();
              emit cardsChanged();
              return;
            }
            cards_error_code_.clear();
            cards_error_text_.clear();
            applyCards(payload);
            card_edit_active_ = false;
            emit cardEditChanged();
          });
}

void InferController::setCardEditName(const QString& value) {
  if (card_edit_name_ == value) return;
  card_edit_name_ = value;
  emit cardEditChanged();
}

void InferController::setCardEditText(const QString& value) {
  if (card_edit_text_ == value) return;
  card_edit_text_ = value;
  emit cardEditChanged();
}

void InferController::setCardEditLang(const QString& value) {
  if (card_edit_lang_ == value) return;
  card_edit_lang_ = value;
  emit cardEditChanged();
}

void InferController::applyOptions(const QVariantMap& payload) {
  const auto project = payload.value(QStringLiteral("project")).toMap();
  if (production_mode_ && loaded_ &&
      (text_of(project, "speaker_id") != production_speaker_id_ || text_of(payload, "version") != version_)) {
    // The service context changed outside the speaker picker. Restore its own draft and cards.
    setActive(false);
    setActive(true);
    return;
  }
  options_load_error_.clear();
  loaded_ = true;
  version_ = text_of(payload, "version");
  models_ready_ = payload.value(QStringLiteral("ready")).toBool();
  model_selection_ = payload.value(QStringLiteral("model_selection")).toMap();
  selected_models_ = payload.value(QStringLiteral("selected_models")).toMap();
  device_selection_ = payload.value(QStringLiteral("device_selection")).toMap();
  device_key_ = text_of(payload, "device_key");
  model_bundle_ = payload.value(QStringLiteral("backend_bundle_id")).toString();
  const QVariantList models = payload.value(QStringLiteral("models")).toList();
  if (models.isEmpty()) {
    model_label_ = i18n_ ? i18n_->text(QStringLiteral("flow.infer.no_model")) : QStringLiteral("—");
  } else {
    const QVariantMap first = models.first().toMap();
    model_label_ = QStringLiteral("%1 · %2").arg(version_, text_of(first, "model_source"));
  }
  QVariantMap selected;
  for (const auto& role : {QStringLiteral("gpt"), QStringLiteral("sovits")}) {
    const auto id = model_selection_.value(QStringLiteral("selected_") + role).toString();
    for (const auto& candidate : model_selection_.value(role).toList())
      if (candidate.toMap().value(QStringLiteral("id")).toString() == id) selected.insert(role, candidate);
  }
  if (!selected.isEmpty()) model_label_ = modelSummary(selected);
  const auto external = model_selection_.value(QStringLiteral("external")).toMap();
  if (external.value(QStringLiteral("configured")).toBool()) model_label_ = externalModelSummary(external);
  device_label_ = text_of(payload, "device");
  if (device_label_.isEmpty()) device_label_ = QStringLiteral("—");
  const QVariantMap cpufast = payload.value(QStringLiteral("cpufast")).toMap();
  cpufast_selectable_ = cpufast.value(QStringLiteral("selectable")).toBool();
  cpufast_code_ = text_of(cpufast, "code");
  if (!cpufast_selectable_) cpufast_checked_ = false;
  const QVariantMap cards = payload.value(QStringLiteral("cards")).toMap();
  cards_error_code_ = text_of(cards, "code");
  cards_error_text_.clear();
  const QVariantMap synthesis = payload.value(QStringLiteral("synthesis")).toMap();
  params_label_ = i18n_
                      ? i18n_->text(QStringLiteral("flow.infer.params"),
                                    {{QStringLiteral("top_k"),
                                      synthesis.value(QStringLiteral("top_k")).toInt()},
                                     {QStringLiteral("temperature"),
                                      synthesis.value(QStringLiteral("temperature")).toDouble()},
                                     {QStringLiteral("speed"),
                                      synthesis.value(QStringLiteral("speed_factor")).toDouble()}})
                      : QStringLiteral("top_k %1").arg(
                            synthesis.value(QStringLiteral("top_k")).toInt());
  output_label_ = i18n_ ? i18n_->text(QStringLiteral("flow.infer.output_dir"))
                        : QStringLiteral("outputs/infer");
  production_speakers_ = project.value(QStringLiteral("speakers")).toList();
  production_speaker_id_ = project.value(QStringLiteral("speaker_id")).toString();
  production_speaker_name_ = project.value(QStringLiteral("speaker_name")).toString();
  project_label_ = flow_identity(client_ ? client_->openedName()
                                         : project.value(QStringLiteral("name")).toString(),
                                 project.value(QStringLiteral("speaker_name")).toString());
  refreshStageLabels();
  emit snapshotChanged();
  emit stateChanged();
  emit cardsChanged();
  emit cpufastChanged();
  emit targetChanged();
  // 合成草稿要按当前版本过滤 V5 字段，必须等 options 的 version 落地后再取。
  if (active_ && (!synthesis_loaded_ || !synthesisDirty()) && !synthesis_save_pending_) loadSynthesis();
  // 模型对/设备/参考是会话身份的一部分：这批值落定后才值得预热一次。
  scheduleWarm();
}

void InferController::applyHistory(const QVariantMap& payload) {
  QVector<InferHistoryModel::Item> items;
  const QVariantList rows = payload.value(QStringLiteral("items")).toList();
  items.reserve(rows.size());
  bool active_row = false;
  int latest = -1;
  int selected = -1;
  for (const QVariant& raw : rows) {
    const QVariantMap row = raw.toMap();
    InferHistoryModel::Item item;
    item.task_id = text_of(row, "task_id");
    item.models = modelSummary(row.value(QStringLiteral("model_selection")).toMap());
    item.time = clock_of(text_of(row, "updated_at"));
    const QVariantList outputs = row.value(QStringLiteral("outputs")).toList();
    for (const auto& rawOutput : outputs) {
      const QVariantMap output = rawOutput.toMap();
      const QString path = text_of(output, "path");
      if (!path.endsWith(QLatin1String(".wav"), Qt::CaseInsensitive)) continue;
      item.output = path;
      item.duration_ms = output.value(QStringLiteral("duration_ms")).toInt();
      if (latest < 0) latest = items.size();
      if (item.task_id == result_task_id_ && path == result_path_) selected = items.size();
      break;
    }
    const QString status = text_of(row, "status");
    if (status == QLatin1String("queued") || status == QLatin1String("preflighting")
        || status == QLatin1String("running") || status == QLatin1String("cancelling")) {
      active_row = true;
    }
    const bool paused = status == QLatin1String("paused");
    item.failed = paused || status == QLatin1String("failed") || status == QLatin1String("interrupted");
    if (item.failed && !task_id_.isEmpty() && item.task_id == task_id_ && !text_of(row, "error").isEmpty())
      setError(QStringLiteral("land_audio_generate_failed"), text_of(row, "error"));
    item.duration = item.duration_ms > 0 ? flow_duration(item.duration_ms) : QStringLiteral("—");
    item.status = i18n_ ? i18n_->text(paused ? QStringLiteral("training.task.status.paused")
                                               : AnnotateController::statusKeyFor(status)) : status;
    items.push_back(item);
  }
  history_.setItems(items);
  busy_ = active_row;
  status_label_ = busy_
                      ? (i18n_ ? i18n_->text(QStringLiteral("flow.infer.generating"))
                               : QStringLiteral("generating"))
                      : (i18n_ ? i18n_->text(QStringLiteral("flow.infer.ready"))
                               : QStringLiteral("ready"));
  const auto newest = history_.itemCopy(latest);
  if (selected < 0 || newest.task_id != latest_result_task_id_) selected = latest;
  latest_result_task_id_ = newest.task_id;
  selectResult(history_.itemCopy(selected));
  refreshStageLabels();
  emit snapshotChanged();
  emit stateChanged();
  emit exportChanged();
}

void InferController::applyRefs(const QVariantMap& payload) {
  const auto owner = text_of(payload.value(QStringLiteral("project")).toMap(), "speaker_id");
  if (production_mode_ && loaded_ && !owner.isEmpty() && owner != production_speaker_id_) return;
  refs_load_error_.clear();
  const QString keep = selected_ref_ >= 0 ? refs_.itemCopy(selected_ref_).item_id : QString();
  const QString keep_text = target_text_;
  QVector<InferRefModel::Item> items;
  const QVariantList rows = payload.value(QStringLiteral("rows")).toList();
  for (const QVariant& raw : rows) {
    const QVariantMap row = raw.toMap();
    if (!row.value(QStringLiteral("reviewed")).toBool()) continue;
    if (production_mode_ && !row.value(QStringLiteral("audio_available")).toBool()) continue;
    InferRefModel::Item item;
    item.item_id = text_of(row, "item_id");
    item.name = text_of(row, "name");
    item.text = text_of(row, "text");
    item.audio_path = text_of(row, "audio_path");
    item.language = text_of(row, "language");
    if (item.language.isEmpty()) item.language = text_of(row, "prompt_lang");
    item.duration = flow_duration(row.value(QStringLiteral("duration_ms")).toInt());
    if (item.text.trimmed().isEmpty() || item.audio_path.isEmpty()) continue;
    items.push_back(item);
  }
  refs_.setItems(items);
  // Production uses an explicitly selected/saved reference. Loading a library is not a selection.
  const int fallback = items.isEmpty() || production_mode_ ? -1 : 0;
  int index = fallback;
  if (!keep.isEmpty()) {
    index = -1;
    for (int i = 0; i < items.size(); ++i) {
      if (items.at(i).item_id == keep) index = i;
    }
    if (index < 0) index = fallback;
  }
  if (items.isEmpty()) index = -1;
  selected_ref_ = missing_card_id_.isEmpty() ? index : -1;
  refs_loaded_ = true;
  restoreReference();
  target_text_ = keep_text;
  emit selectionChanged();
  emit targetChanged();
}

QString InferController::referenceName() const {
  return applied_card_.isEmpty() ? refs_.itemCopy(selected_ref_).name
                                : applied_card_.value(QStringLiteral("name")).toString();
}
QString InferController::referenceDuration() const {
  if (!applied_card_.isEmpty()) return flow_duration(qRound(applied_card_.value(QStringLiteral("duration_seconds")).toDouble() * 1000));
  return refs_.itemCopy(selected_ref_).duration;
}
QString InferController::referenceText() const {
  return applied_card_.isEmpty() ? refs_.itemCopy(selected_ref_).text
                                : applied_card_.value(QStringLiteral("prompt_text")).toString();
}

QString InferController::referenceLanguage() const {
  return applied_card_.isEmpty() ? refs_.itemCopy(selected_ref_).language
                                : applied_card_.value(QStringLiteral("prompt_lang")).toString();
}

void InferController::restoreReference() {
  if (saved_reference_.isEmpty()) return;
  const QString card = saved_reference_.value(QStringLiteral("card_id")).toString();
  const QString annotation = text_of(saved_reference_, "annotation_item_id");
  const QString path = text_of(saved_reference_, "ref_audio_path");
  if (card.isEmpty() && annotation.isEmpty() && path.isEmpty()) {
    saved_reference_.clear();
    return;
  }
  if (card.isEmpty() ? !refs_loaded_ : !cards_loaded_) return;
  const auto saved = saved_reference_;
  saved_reference_.clear();
  if (!card.isEmpty()) {
    if (applied_card_.value(QStringLiteral("id")).toString() == card
        && applied_card_.value(QStringLiteral("card_revision")).toInt()
            == saved.value(QStringLiteral("card_revision")).toInt()) return;
    selected_ref_ = -1;
    for (int row = 0; row < cards_.count(); ++row)
      if (cards_.itemCopy(row).card_id == card) { selectCardImpl(row, false); return; }
    // A missing saved card must not silently become somebody else's reference.
    missing_card_id_ = card;
    applied_card_.clear(); applied_card_audio_.clear();
    setError(QStringLiteral("cards_card_unknown"), card);
  } else {
    if (production_mode_) selected_ref_ = -1;
    const auto clean = [](const QString& value) { return QDir::cleanPath(QDir::fromNativeSeparators(value)); };
    for (int row = 0; row < refs_.count(); ++row) {
      const auto item = refs_.itemCopy(row);
      if (!annotation.isEmpty() ? item.item_id == annotation
                                : clean(item.audio_path).compare(clean(path), Qt::CaseInsensitive) == 0) {
        selected_ref_ = row;
        break;
      }
    }
  }
  emit synthesisChanged(); emit selectionChanged(); emit targetChanged();
}

void InferController::applyCards(const QVariantMap& payload) {
  if (production_mode_ && loaded_ && !text_of(payload, "speaker_id").isEmpty() &&
      text_of(payload, "speaker_id") != production_speaker_id_) return;
  if (!applied_card_.isEmpty()
      && ((payload.contains(QStringLiteral("project_id"))
           && payload.value(QStringLiteral("project_id")) != applied_card_.value(QStringLiteral("project_id")))
          || (payload.contains(QStringLiteral("speaker_id"))
              && payload.value(QStringLiteral("speaker_id")) != applied_card_.value(QStringLiteral("speaker_id"))))) {
    applied_card_.clear(); applied_card_audio_.clear(); ++card_apply_generation_; card_applying_ = false;
    emit selectionChanged();
  }
  const QString keep = applied_card_.isEmpty() ? cards_.itemCopy(selected_card_).card_id
      : applied_card_.value(QStringLiteral("id")).toString();
  QVector<InferCardModel::Item> items;
  const QVariantList rows = payload.value(QStringLiteral("cards")).toList();
  items.reserve(rows.size());
  for (const QVariant& raw : rows) {
    const QVariantMap row = raw.toMap();
    InferCardModel::Item item;
    item.card_id = text_of(row, "id");
    item.name = text_of(row, "name");
    item.text = text_of(row, "prompt_text");
    item.lang = text_of(row, "prompt_lang");
    item.available = row.value(QStringLiteral("available")).toBool();
    const double seconds = row.value(QStringLiteral("duration_seconds")).toDouble();
    item.duration = seconds > 0 ? flow_duration(qRound(seconds * 1000.0)) : QStringLiteral("—");
    items.push_back(item);
  }
  cards_.setItems(items);
  cards_revision_ = payload.value(QStringLiteral("revision")).toInt();
  int index = -1;
  for (int i = 0; i < items.size(); ++i) {
    if (!keep.isEmpty() && items.at(i).card_id == keep) index = i;
  }
  selected_card_ = index;
  if (production_mode_ && !applied_card_.isEmpty() && (index < 0 || !items.at(index).available)) {
    missing_card_id_ = keep;
    applied_card_.clear(); applied_card_audio_.clear(); selected_card_ = selected_ref_ = -1;
    emit selectionChanged();
  }
  cards_loaded_ = true;
  restoreReference();
  emit cardsChanged();
  emit targetChanged();  // 生成输入（参考来源）变了，主按钮可用性跟着变
}

QStringList InferController::cardNames() const {
  QStringList names;
  names << (i18n_ ? i18n_->text(QStringLiteral("flow.infer.card_none"))
                  : QStringLiteral("—"));
  for (int row = 0; row < cards_.count(); ++row) {
    const InferCardModel::Item item = cards_.itemCopy(row);
    names << (item.available ? item.name
                             : QStringLiteral("%1 (%2)").arg(
                                   item.name, i18n_
                                                  ? i18n_->text(QStringLiteral("flow.infer.card_missing"))
                                                  : QStringLiteral("missing")));
  }
  return names;
}

QString InferController::cardLabel() const {
  if (hasCard() && !applied_card_.isEmpty()) return applied_card_.value(QStringLiteral("name")).toString();
  const int index = selected_card_ + 1;
  const QStringList names = cardNames();
  return index >= 0 && index < names.size() ? names.at(index) : QString();
}

QString InferController::cardText() const { return !applied_card_.isEmpty()
    ? applied_card_.value(QStringLiteral("prompt_text")).toString() : cards_.itemCopy(selected_card_).text; }

QString InferController::cardsSummary() const {
  if (!cards_error_code_.isEmpty()) {
    return i18n_ ? i18n_->text(QStringLiteral("flow.stage.not_loaded"))
                 : QStringLiteral("—");
  }
  return i18n_ ? i18n_->text(QStringLiteral("flow.infer.cards_count"),
                             {{QStringLiteral("count"), cards_.count()}})
               : QString::number(cards_.count());
}

bool InferController::canSaveCard() const {
  return client_ && client_->state() == QLatin1String("ready") && has_session_ && !busy_
         && hasReference() && !referenceText().isEmpty();
}

bool InferController::canRemoveCard() const { return hasCard() && !busy_; }

QString InferController::cpufastNote() const {
  if (cpufast_selectable_ || cpufast_code_.isEmpty() || !i18n_) return QString();
  QString key = QStringLiteral("flow.cpufast.reason.unavailable");
  if (cpufast_code_ == QLatin1String("cpufast_version")) {
    key = QStringLiteral("flow.cpufast.reason.version");
  } else if (cpufast_code_ == QLatin1String("cpufast_needs_cpu")) {
    key = QStringLiteral("flow.cpufast.reason.cpu");
  }
  return i18n_->text(key);
}

void InferController::selectRef(int row) {
  if (row < 0 || row >= refs_.count() || (row == selected_ref_ && applied_card_.isEmpty())) return;
  ++card_apply_generation_; card_applying_ = false;
  card_load_error_.clear();
  applied_card_.clear(); applied_card_audio_.clear(); selected_card_ = -1;
  selected_ref_ = row;
  saved_reference_.clear(); reference_dirty_ = true;
  missing_card_id_.clear();
  emit synthesisChanged();
  emit cardsChanged();
  emit selectionChanged();
  emit targetChanged();
}

void InferController::selectCard(int index) {
  selectCardImpl(index, true);
}

void InferController::selectCardImpl(int index, bool userSelection) {
  if (busy_ && !production_mode_) return;
  card_load_error_.clear();
  if (userSelection) {
    saved_reference_.clear();
    if (!missing_card_id_.isEmpty()) {
      missing_card_id_.clear(); error_code_.clear(); error_text_.clear(); emit stateChanged();
    }
  }
  const int next = index >= 0 && index < cards_.count() ? index : -1;
  const auto intent = ++card_apply_generation_;
  if (next < 0) {
    selected_card_ = -1; applied_card_.clear(); applied_card_audio_.clear(); card_applying_ = false;
    if (!production_mode_ && selected_ref_ < 0 && refs_.count() > 0) selected_ref_ = 0;
    reference_dirty_ = userSelection;
    emit synthesisChanged(); emit cardsChanged(); emit selectionChanged(); emit targetChanged(); return;
  }
  const QString id = cards_.itemCopy(next).card_id;
  card_applying_ = true;
  emit synthesisChanged();
  emit targetChanged();
  request(QStringLiteral("flow.cards.get"), {{QStringLiteral("card_id"), id}},
      [this, intent, id, userSelection](bool ok, const QVariantMap& value, const QString& code, const QVariantMap& params) {
    if (intent != card_apply_generation_) return;
    card_applying_ = false;
    if (!ok) {
      if (production_mode_ || !userSelection) {
        missing_card_id_ = id; selected_card_ = selected_ref_ = -1;
        applied_card_.clear(); applied_card_audio_.clear();
        card_load_error_ = i18n_ ? i18n_->message(code, params) : code;
      }
      setError(code, params.value(QStringLiteral("detail")).toString());
      emit synthesisChanged(); emit cardsChanged(); emit selectionChanged(); emit targetChanged(); return;
    }
    missing_card_id_.clear();
    applied_card_ = value.value(QStringLiteral("card")).toMap();
    applied_card_audio_ = value.value(QStringLiteral("audio_path")).toString();
    reference_dirty_ = userSelection;
    selected_card_ = -1;
    for (int row = 0; row < cards_.count(); ++row)
      if (cards_.itemCopy(row).card_id == id) selected_card_ = row;
    emit synthesisChanged(); emit cardsChanged(); emit selectionChanged(); emit targetChanged();
  });
}

void InferController::toggleCardPreview() {
  if (!hasCard() || applied_card_audio_.isEmpty()) return;
  if (player_ && player_->playing()) player_->pause();
  if (!card_preview_.ready()) {
    card_preview_.load(text_of(applied_card_, "id"), applied_card_audio_,
        qRound(applied_card_.value(QStringLiteral("duration_seconds")).toDouble() * 1000));
  }
  card_preview_.toggle();
}

void InferController::openReferenceManager() {
  card_preview_.stop();
  ensureSessionThen([this] {
    QVariantMap prefill{{QStringLiteral("source_audio"), applied_card_.isEmpty()
        ? refs_.itemCopy(selected_ref_).audio_path : applied_card_audio_},
        {QStringLiteral("prompt_text"), referenceText()}};
    prefill.insert(QStringLiteral("prompt_lang"), referenceLanguage());
    reference_manager_->open(prefill);
  });
}

QVariantMap InferController::referencePayload() const {
  if (!applied_card_.isEmpty()) return {
      {QStringLiteral("card_id"), applied_card_.value(QStringLiteral("id"))},
      {QStringLiteral("reference_card_snapshot"), applied_card_}};
  const auto reference = refs_.itemCopy(selected_ref_);
  return {{QStringLiteral("annotation_item_id"), reference.item_id},
          {QStringLiteral("ref_audio_path"), reference.audio_path},
          {QStringLiteral("prompt_text"), reference.text}, {QStringLiteral("prompt_lang"), reference.language}};
}

void InferController::setCpufast(bool on) {
  const bool next = on && cpufast_selectable_;
  if (next == cpufast_checked_) return;
  cpufast_checked_ = next;
  emit cpufastChanged();
}

void InferController::saveReferenceAsCard(const QString& name) {
  if (!canSaveCard()) return;
  QVariantMap prefill{{QStringLiteral("source_audio"), applied_card_.isEmpty()
        ? refs_.itemCopy(selected_ref_).audio_path : applied_card_audio_},
      {QStringLiteral("prompt_text"), referenceText()}, {QStringLiteral("name"), name}};
  if (!applied_card_.isEmpty()) prefill.insert(QStringLiteral("prompt_lang"), applied_card_.value(QStringLiteral("prompt_lang")));
  reference_manager_->open(prefill);
  reference_manager_->newCard();
}

void InferController::removeSelectedCard() {
  if (!canRemoveCard()) return;
  const QString card_id = cards_.itemCopy(selected_card_).card_id;
  request(QStringLiteral("flow.cards.remove"),
          {{QStringLiteral("card_id"), card_id},
           {QStringLiteral("expected_revision"), cards_revision_}},
          [this](bool ok, const QVariantMap& payload, const QString& code,
                 const QVariantMap& params) {
            if (!ok) {
              setError(code, params.value(QStringLiteral("detail")).toString());
              return;
            }
            error_code_.clear();
            error_text_.clear();
            cards_error_code_.clear();
            cards_error_text_.clear();
            applyCards(payload);
          });
}

void InferController::setTargetText(const QString& value) {
  if (target_text_ == value) return;
  target_text_ = value;
  emit targetChanged();
}

bool InferController::canGenerate() const {
  const bool has_source = !applied_card_.isEmpty() || hasReference();
  return client_ && client_->state() == QLatin1String("ready") && has_session_ && !busy_
         && !card_applying_ && !model_selecting_ && !production_speaker_pending_ && !shutdown_pending_
         && models_ready_ && has_source && !target_text_.trimmed().isEmpty();
}

int InferController::segments() const { return flow_segments(progress_); }

void InferController::generate() {
  if (!canGenerate()) return;
  // 真实提交自己驱动 GPU 队列：手动释放后允许再次预热，但这次不再补发冗余预热。
  warm_timer_.stop();
  session_suppressed_ = false;
  busy_ = true;
  progress_ = 0.0;
  status_label_ = i18n_ ? i18n_->text(QStringLiteral("flow.task.submitting"))
                        : QStringLiteral("submitting");
  emit stateChanged();
  auto payload = inferenceContext();
  payload.insert(QStringLiteral("text"), target_text_.trimmed());
  const auto reference_payload = referencePayload();
  for (auto it = reference_payload.cbegin(); it != reference_payload.cend(); ++it) payload.insert(it.key(), it.value());
  if (cpufast_checked_ && cpufast_selectable_) payload.insert(QStringLiteral("cpufast"), true);
  if (synthesis_loaded_) {
    const QVariantMap synthesis = synthesisPayload();
    for (auto it = synthesis.constBegin(); it != synthesis.constEnd(); ++it) {
      payload.insert(it.key(), it.value());
    }
  }
  request(QStringLiteral("flow.infer.start"), payload,
          [this](bool ok, const QVariantMap& payload, const QString& code,
                 const QVariantMap& params) {
            if (!ok) {
              busy_ = false;
              setError(code, params.value(QStringLiteral("detail")).toString());
              emit stateChanged();
              return;
            }
            error_code_.clear();
            error_text_.clear();
            task_id_ = text_of(payload, "task_id");
            status_label_ = i18n_ ? i18n_->text(QStringLiteral("flow.infer.generating"))
                                  : QStringLiteral("generating");
            emit stateChanged();
          });
}

void InferController::togglePlay() {
  if (result_path_.isEmpty()) return;
  card_preview_.stop();
  result_missing_ = !QFileInfo(result_path_).isFile();
  auto* transport = player();
  if (result_missing_) {
    transport->clear();
  } else {
    if (transport->currentItemId() != result_path_)
      transport->load(result_path_, result_path_, result_duration_ms_);
    transport->toggle();
  }
  emit snapshotChanged();
  emit exportChanged();
}

void InferController::playResult(int row) {
  const auto item = history_.itemCopy(row);
  if (item.output.isEmpty()) return;
  selectResult(item);
  togglePlay();
}

// ---------------------------------------------------------- 常驻推理会话控制面

namespace {
// 后端 17 个会话状态全部有中文源（与 voicepack_ui/inference_session_controls.py 的
// names 表同口径）：一个都不该把原始码丢给用户看。
const QHash<QString, const char*>& sessionStateKeys() {
  static const QHash<QString, const char*> keys = {
      {QStringLiteral("starting"), "flow.infer.session.starting"},
      {QStringLiteral("warming"), "flow.infer.session.warming"},
      {QStringLiteral("preflighting"), "flow.infer.session.preflighting"},
      {QStringLiteral("checking"), "flow.infer.session.checking"},
      {QStringLiteral("loading"), "flow.infer.session.loading"},
      {QStringLiteral("ready"), "flow.infer.ready"},
      {QStringLiteral("running"), "flow.infer.generating"},
      {QStringLiteral("busy"), "flow.infer.session.busy"},
      {QStringLiteral("releasing"), "flow.infer.session.releasing"},
      {QStringLiteral("closing"), "flow.infer.session.releasing"},
      {QStringLiteral("released"), "flow.infer.session.released"},
      {QStringLiteral("closed"), "flow.infer.session.not_warmed"},
      {QStringLiteral("stopped"), "flow.infer.session.not_warmed"},
      {QStringLiteral("unprepared"), "flow.infer.session.not_warmed"},
      {QStringLiteral("failed"), "flow.infer.session.failed"},
      {QStringLiteral("error"), "flow.infer.session.failed"},
      {QStringLiteral("unhealthy"), "flow.infer.session.unhealthy"},
      {QStringLiteral("queued"), "flow.infer.session.queued"},
      {QStringLiteral("waiting"), "flow.infer.session.queued"},
      {QStringLiteral("idle"), "flow.infer.session.idle"},
  };
  return keys;
}
}  // namespace

void InferController::loadSession() {
  request(QStringLiteral("flow.infer.session"), {},
          [this](bool ok, const QVariantMap& payload, const QString&, const QVariantMap&) {
            if (!ok) return;
            applySession(payload);
          });
}

void InferController::applySession(const QVariantMap& payload) {
  session_payload_ = payload;
  refreshSessionState();
  scheduleWarm();
}

bool InferController::sessionContextMatches(const QVariantMap& context) const {
  if (!models_ready_ || !hasReference() || selected_models_.isEmpty()) return false;
  const auto path = [](const QString& value) { return QDir::cleanPath(QDir::fromNativeSeparators(value)); };
  const auto inputs = context.value(QStringLiteral("inputs")).toMap();
  const auto params = context.value(QStringLiteral("parameters")).toMap();
  const bool sameDevice = (params.value(QStringLiteral("device")).toString() == device_label_
      && params.value(QStringLiteral("device_selection")).toMap() == device_selection_)
      || session_payload_.value(QStringLiteral("state")).toMap()
             .value(QStringLiteral("device_aliases")).toStringList().contains(device_key_);
  if (path(context.value(QStringLiteral("project_path")).toString()) != path(session_path_)
      || context.value(QStringLiteral("speaker_id")).toString() != production_speaker_id_
      || context.value(QStringLiteral("gsv_version")).toString() != version_
      || context.value(QStringLiteral("backend_bundle_id")).toString() != model_bundle_
      || !sameDevice
      || params.value(QStringLiteral("is_half")).toBool()
          != (synthesisPayload().value(QStringLiteral("is_half")).toBool() && device_label_ != QLatin1String("cpu"))) return false;
  for (const auto& role : {QStringLiteral("gpt"), QStringLiteral("sovits")})
    if (path(inputs.value(role + QStringLiteral("_export")).toString())
        != path(selected_models_.value(role).toMap().value(QStringLiteral("path")).toString())) return false;
  const QString source = inputs.value(QStringLiteral("source_ref_audio_path"), inputs.value(QStringLiteral("ref_audio_path"))).toString();
  const QString reference = applied_card_.isEmpty() ? refs_.itemCopy(selected_ref_).audio_path : applied_card_audio_;
  const auto auxiliaries = inputs.value(QStringLiteral("source_aux_ref_audio_paths"), params.value(QStringLiteral("aux_ref_audio_paths"))).toStringList();
  const auto current_auxiliaries = synthesisPayload().value(QStringLiteral("aux_ref_audio_paths")).toStringList();
  if (auxiliaries.size() != current_auxiliaries.size()) return false;
  for (int index = 0; index < auxiliaries.size(); ++index)
    if (path(auxiliaries.at(index)) != path(current_auxiliaries.at(index))) return false;
  return path(source) == path(reference)
      && params.value(QStringLiteral("prompt_text")).toString() == referenceText().trimmed()
      && params.value(QStringLiteral("prompt_lang")).toString() == referenceLanguage();
}

void InferController::refreshSessionState() {
  const QString previous_state = session_state_;
  const bool previous_reusable = session_reusable_;
  const auto& payload = session_payload_;
  session_supported_ = payload.value(QStringLiteral("supported")).toBool();
  session_can_release_ = payload.value(QStringLiteral("can_release")).toBool();
  const QVariantMap state = payload.value(QStringLiteral("state")).toMap();
  session_state_ = state.value(QStringLiteral("state")).toString();
  if (session_state_.isEmpty())
    session_state_ = state.value(QStringLiteral("status")).toString();
  const auto current_context = state.value(state.value(QStringLiteral("busy")).toBool()
      ? QStringLiteral("request_context") : QStringLiteral("verified_context")).toMap();
  session_matches_ = sessionContextMatches(current_context.isEmpty()
      ? state.value(QStringLiteral("released_context")).toMap() : current_context);
  session_task_id_ = session_matches_ ? current_context.value(QStringLiteral("task_id")).toString() : QString();
  const auto progress = state.value(QStringLiteral("progress"));
  session_progress_ = session_matches_ && !progress.isNull() && progress.isValid()
      ? progress.toDouble() : -1;
  session_reused_ = session_matches_ && state.value(QStringLiteral("model_reused")).toBool();
  session_reusable_ = state.value(QStringLiteral("live")).toBool()
      && (session_state_ == QLatin1String("ready") || session_state_ == QLatin1String("idle"))
      && sessionContextMatches(state.value(QStringLiteral("verified_context")).toMap());
  session_warming_ = payload.value(QStringLiteral("warming")).toBool()
      && sessionContextMatches(state.value(QStringLiteral("request_context")).toMap());
  if (production_mode_ && !session_matches_)
    session_state_ = QStringLiteral("unprepared");

  QStringList pieces;
  if (!session_supported_) {
    if (i18n_) pieces << i18n_->text(QStringLiteral("flow.infer.session.unsupported"));
  } else {
    if (i18n_) pieces << i18n_->text(QStringLiteral("flow.infer.session"));
    const auto keys = sessionStateKeys();
    const auto found = keys.constFind(session_state_);
    if (found != keys.constEnd() && i18n_) {
      const QString key = production_mode_ && session_reusable_
          ? QStringLiteral("production.session.reusable")
          : production_mode_ && session_state_ == QLatin1String("stopped")
                && state.value(QStringLiteral("phase")).toString() == QLatin1String("released")
              ? QStringLiteral("flow.infer.session.released") : QString::fromLatin1(found.value());
      pieces << i18n_->text(key);
    } else {
      // 后端新增了没登记的状态：退回它自己的说明文字，不猜一个也不静默吞掉。
      const QString message = state.value(QStringLiteral("message")).toString();
      if (!message.isEmpty()) pieces << message;
    }
  }
  session_label_ = pieces.join(QStringLiteral(" · "));
  if (production_mode_ && (previous_state != session_state_ || previous_reusable != session_reusable_)) {
    std::fprintf(stderr, "[production_timing] event=session_state epoch_ms=%lld state=%s reusable=%d task_id=%s\n",
        QDateTime::currentMSecsSinceEpoch(), session_state_.toUtf8().constData(), session_reusable_ ? 1 : 0,
        session_task_id_.toUtf8().constData());
    std::fflush(stderr);
  }
  emit sessionChanged();
}

QString InferController::sessionHint() const {
  if (!session_supported_ || !i18n_) return QString();
  return i18n_->text(QStringLiteral("flow.infer.release_hint"));
}

void InferController::setSessionVisible(bool visible) {
  request(QStringLiteral("flow.infer.visible"), {{QStringLiteral("visible"), visible}},
          [](bool, const QVariantMap&, const QString&, const QVariantMap&) {});
}

void InferController::scheduleWarm() {
  if (!production_mode_ || !production_prewarm_allowed_ || !active_ || shutdown_pending_
      || !session_supported_ || session_suppressed_ || !models_ready_
      || !debugReady() || !hasReference() || referenceText().trimmed().isEmpty()) {
    warm_timer_.stop();
    return;
  }
  warm_timer_.start();
}

void InferController::requestPrewarm() {
  if (!production_mode_ || !production_prewarm_allowed_ || !active_ || shutdown_pending_
      || !session_supported_ || session_suppressed_ || !models_ready_
      || !debugReady() || !hasReference() || referenceText().trimmed().isEmpty()) return;
  if (session_reusable_) return;
  const auto reference = refs_.itemCopy(selected_ref_);
  if (card_applying_ || (applied_card_.isEmpty() && reference.item_id.isEmpty())) return;
  QVariantMap payload = productionPayload();
  if (!production_mode_ && cpufast_checked_ && cpufast_selectable_)
    payload.insert(QStringLiteral("cpufast"), true);
  const QString reference_key = applied_card_.isEmpty() ? reference.item_id
      : applied_card_.value(QStringLiteral("id")).toString() + QLatin1Char(':')
        + applied_card_.value(QStringLiteral("card_revision")).toString();
  const QString key = QStringLiteral("%1|%2|%3|%4|%5|%6|%7|%8")
                          .arg(version_, device_label_)
                          .arg(payload.value(QStringLiteral("cpufast")).toBool() ? u'1' : u'0')
                          .arg(reference_key)
                          .arg(payload.value(QStringLiteral("is_half")).toBool() ? u'1' : u'0')
                          .arg(model_selection_.value(QStringLiteral("selected_gpt")).toString(),
                               model_selection_.value(QStringLiteral("selected_sovits")).toString(),
                               payload.value(QStringLiteral("aux_ref_audio_paths")).toStringList().join(QLatin1Char('|')));
  if (key == warm_key_) return;
  warm_key_ = key;
  if (production_mode_) {
    std::fprintf(stderr, "[production_timing] event=prewarm_request epoch_ms=%lld speaker_id=%s\n",
        QDateTime::currentMSecsSinceEpoch(), production_speaker_id_.toUtf8().constData());
    std::fflush(stderr);
  }
  request(QStringLiteral("flow.infer.prewarm"), payload,
          [this, key](bool ok, const QVariantMap& rep_payload, const QString&,
                      const QVariantMap&) {
            if (!ok || !rep_payload.value(QStringLiteral("accepted")).toBool()) {
              warm_key_.clear();   // 没预热成，下次改动还要再试
              return;
            }
            loadSession();
          });
}

void InferController::releaseSession() {
  if (!session_can_release_) return;
  warm_timer_.stop();
  warm_key_.clear();
  request(QStringLiteral("flow.infer.release"), {},
          [this](bool ok, const QVariantMap& payload, const QString&, const QVariantMap&) {
            if (!ok) return;
            // 后端在有任务占用会话时会拒绝释放：那时不能标记为已抑制，
            // 否则用户看到「已释放」而显存其实还占着。
            session_suppressed_ = payload.value(QStringLiteral("accepted")).toBool();
            loadSession();
          });
}

QString InferController::outputDirectory() const {
  return result_path_.isEmpty() ? QString() : QFileInfo(result_path_).absolutePath();
}

void InferController::selectResult(const InferHistoryModel::Item& item) {
  if (player_ && (result_task_id_ != item.task_id || result_path_ != item.output))
    player_->clear();
  result_task_id_ = item.task_id;
  result_path_ = item.output;
  const QFileInfo file(result_path_);
  result_name_ = file.fileName();
  result_duration_ms_ = item.duration_ms;
  result_duration_ = item.duration;
  result_missing_ = !result_path_.isEmpty() && !file.isFile();
  if (result_missing_ && player_ && player_->ready()) player_->clear();
  result_meta_.clear();
  if (!result_path_.isEmpty()) {
    if (i18n_) result_meta_ = i18n_->text(QStringLiteral("flow.infer.result_at"), {{QStringLiteral("time"), item.time}});
    if (!item.models.isEmpty()) result_meta_ += QStringLiteral("\n") + item.models;
  }
}

void InferController::clearResults() {
  history_.setItems({});
  latest_result_task_id_.clear();
  selectResult({});
  emit exportChanged();
}

int InferController::stageState() const {
  if (busy_) return 1;
  if (!result_path_.isEmpty()) return 0;
  return 2;
}

void InferController::refreshStageLabels() {
  if (!loaded_) {
    stage_value_ = i18n_ ? i18n_->text(QStringLiteral("flow.stage.not_loaded"))
                         : QStringLiteral("-");
    stage_meta_ = QString();
    return;
  }
  if (result_path_.isEmpty()) {
    stage_value_ = i18n_ ? i18n_->text(QStringLiteral("flow.stage.not_started"))
                         : QStringLiteral("—");
  } else {
    stage_value_ = i18n_ ? i18n_->text(QStringLiteral("flow.stage.results"),
                                       {{QStringLiteral("count"), history_.count()}})
                         : QString::number(history_.count());
  }
  stage_meta_ = i18n_ ? i18n_->text(QStringLiteral("flow.infer.stage_meta"),
                                    {{QStringLiteral("device"), device_label_},
                                     {QStringLiteral("version"), version_}})
                      : QStringLiteral("%1 · %2").arg(version_, device_label_);
}

void InferController::startExport(const QUrl& destination) {
  const QString base = destination.isLocalFile() ? destination.toLocalFile() : QString();
  if (base.isEmpty() || !canExport()) return;
  // 后端契约：导出目标是「一个还不存在的新文件夹」，不覆盖用户已有目录；
  // 所以选中的目录下再建一个带时间戳的子目录。
  const QString target = base + QStringLiteral("/export-")
                         + QDateTime::currentDateTime().toString(QStringLiteral("yyyyMMdd-HHmmss"));
  exporting_ = true;
  export_progress_ = 0.0;
  export_status_ = i18n_ ? i18n_->text(QStringLiteral("flow.infer.export_starting"))
                         : QStringLiteral("exporting");
  emit exportChanged();
  request(QStringLiteral("flow.export.start"),
          {{QStringLiteral("destination"), target}, {QStringLiteral("task_id"), result_task_id_},
           {QStringLiteral("audio_path"), result_path_}},
          [this](bool ok, const QVariantMap&, const QString& code, const QVariantMap& params) {
            if (!ok) {
              exporting_ = false;
              export_status_.clear();
              setError(code, params.value(QStringLiteral("detail")).toString());
              emit exportChanged();
            }
          });
}

void InferController::cancelExport() {
  if (!exporting_) return;
  request(QStringLiteral("flow.export.cancel"), {}, {});
}

bool InferController::canExport() const {
  return client_ && client_->state() == QLatin1String("ready") && has_session_ && !busy_
         && !exporting_ && !result_task_id_.isEmpty() && !result_missing_ && hasResult();
}

void InferController::applyEvent(const QString& op, const QVariantMap& payload) {
  if (op == QLatin1String("train.annotation.changed")) {
    if (active_ && production_mode_ && text_of(payload, "speaker_id") == production_speaker_id_ &&
        text_of(payload, "application") == QLatin1String("applied"))
      loadReferenceRows();
    return;
  }
  if (op == QLatin1String("flow.infer.session.changed")) {
    Q_UNUSED(payload);
    // 事件只带原始快照：warming/can_release 的判定留在服务侧一处，回读投影即可，
    // 不在 C++ 复刻一份状态机（那会和 Widgets 制作页分叉）。
    loadSession();
    return;
  }
  if (op == QLatin1String("flow.export.progress")) {
    const int done = payload.value(QStringLiteral("done")).toInt();
    const int total = payload.value(QStringLiteral("total")).toInt();
    export_progress_ = total > 0 ? double(done) / double(total) : 0.0;
    export_status_ = i18n_ ? i18n_->text(QStringLiteral("flow.infer.export_progress"),
                                         {{QStringLiteral("done"), done},
                                          {QStringLiteral("total"), total}})
                           : QStringLiteral("%1/%2").arg(done).arg(total);
    emit exportChanged();
    return;
  }
  if (op == QLatin1String("flow.export.done")) {
    exporting_ = false;
    export_progress_ = 1.0;
    exported_path_ = text_of(payload, "destination");
    export_status_ = i18n_ ? i18n_->text(QStringLiteral("flow.infer.export_done"),
                                         {{QStringLiteral("files"),
                                           payload.value(QStringLiteral("files")).toInt()},
                                          {QStringLiteral("path"), exported_path_}})
                           : exported_path_;
    emit exportChanged();
    return;
  }
  if (op == QLatin1String("flow.export.failed")) {
    exporting_ = false;
    export_status_.clear();
    setError(text_of(payload, "code"), text_of(payload, "detail"));
    emit exportChanged();
    return;
  }
  if (op != QLatin1String("task.changed")) return;
  if (payload.contains(QStringLiteral("speaker_id")) &&
      (text_of(payload, "speaker_id") != production_speaker_id_ || text_of(payload, "project_id") != client_->openedProjectId())) return;
  if (!active_) {
    if (has_session_ && payload.contains(QStringLiteral("production"))) loadOptions();
    return;
  }
  const QString id = text_of(payload, "task_id");
  if (!id.isEmpty() && !task_id_.isEmpty() && id != task_id_) return;
  reload();
}

void InferController::setError(const QString& code, const QString& detail) {
  error_code_ = code;
  error_text_ = detail;
  emit stateChanged();
}

QString InferController::errorLabel() const {
  if (error_code_.isEmpty()) return QString();
  return i18n_ ? i18n_->message(error_code_, {{I18nCatalog::errorParameter(error_code_), error_text_}})
               : error_code_;
}

QString InferController::label(const QString& key) const {
  return i18n_ ? i18n_->text(key) : key;
}

}  // namespace vocalis::app
