#include "app/land_controller.h"

#include <QUrl>
#include <QDir>
#include <QFileInfo>
#include <QPointer>
#include <QDateTime>
#include <QColor>
#include <QUuid>
#include <cstdio>
#include <tuple>

#include "app/i18n_catalog.h"
#include "app/infer_controller.h"
#include "app/waveform_item.h"

namespace vocalis::app {
namespace {

QString text_of(const QVariantMap& map, const char* key) {
  return map.value(QLatin1String(key)).toString();
}

QVariantMap playback_track(const QVariantMap& payload) {
  auto track = payload.value(QStringLiteral("track")).toMap();
  // Live gain changes the signal, not the underlying PCM or its transport identity.
  track.remove(QStringLiteral("gain_db"));
  track.remove(QStringLiteral("gain_source_path"));
  track.remove(QStringLiteral("delivery_path"));
  return track;
}

const QStringList& production_audio_states() {
  static const QStringList states{
      QStringLiteral("not_generated"), QStringLiteral("not_exported"), QStringLiteral("exported")};
  return states;
}

bool has_copy_track(const QVariantMap& state) {
  return !text_of(state, "audio_id").isEmpty() && text_of(state, "audio_status") != QLatin1String("not_generated")
      && !state.value("bound_track").toList().value(0).toString().isEmpty();
}

bool air_target_error(const QString& category, const QString& code) {
  return category == QLatin1String("air")
      && (code == QLatin1String("air_slot_changed") || code == QLatin1String("land_audio_import_failed"));
}

QString trigger_slot_label(const QString& filename, const QString& key, bool multi) {
  QString label = QFileInfo(filename).completeBaseName();
  const QString prefix = key + QLatin1Char('_');
  if (multi && label.startsWith(prefix)) label.remove(0, prefix.size());
  return label;
}

QString local_path(const QString& value) {
  const QString text = value.trimmed();
  return text.startsWith(QLatin1String("file:")) ? QUrl(text).toLocalFile() : text;
}

bool is_importable_audio_url(const QUrl& url) {
  if (!url.isLocalFile()) return false;
  // The importer checks the file itself. Drag-move only checks the local URL.
  static const QSet<QString> extensions{"wav", "flac", "mp3", "m4a", "aac", "ogg", "opus",
                                        "wma", "aiff", "aif", "alac"};
  const QFileInfo info(url.toLocalFile());
  return info.isAbsolute() && extensions.contains(info.suffix().toLower());
}

QString land_status_key(const QString& status) {
  if (status == QLatin1String("incomplete")) return QStringLiteral("land.status.incomplete");
  if (status == QLatin1String("needs_text")) return QStringLiteral("land.status.needs_text");
  if (status == QLatin1String("pending")) return QStringLiteral("land.status.pending");
  if (status == QLatin1String("stale")) return QStringLiteral("land.status.stale");
  if (status == QLatin1String("completed")) return QStringLiteral("land.status.completed");
  return QString();
}

QString format_ms(int ms) {
  const int seconds = qMax(0, ms) / 1000;
  return QStringLiteral("%1:%2.%3").arg(seconds / 60)
      .arg(seconds % 60, 2, 10, QLatin1Char('0'))
      .arg(qMax(0, ms) % 1000, 3, 10, QLatin1Char('0'));
}

}  // namespace

// ---------------------------------------------------------------- groups
LandGroupModel::LandGroupModel(QObject* parent) : QAbstractListModel(parent) {}

int LandGroupModel::rowCount(const QModelIndex& parent) const {
  return parent.isValid() ? 0 : items_.size();
}

QVariant LandGroupModel::data(const QModelIndex& index, int role) const {
  if (!index.isValid() || index.row() < 0 || index.row() >= items_.size()) return {};
  const Item& item = items_.at(index.row());
  switch (role) {
    case GroupIdRole: return item.group_id;
    case LabelRole: return item.label;
    case CountRole: return item.count;
    default: return {};
  }
}

QHash<int, QByteArray> LandGroupModel::roleNames() const {
  return {{GroupIdRole, "groupId"}, {LabelRole, "label"}, {CountRole, "slotCount"}};
}

void LandGroupModel::setItems(QVector<Item> items) {
  beginResetModel();
  items_ = std::move(items);
  endResetModel();
  emit countChanged();
}

QString LandGroupModel::idAt(int row) const {
  return row >= 0 && row < items_.size() ? items_.at(row).group_id : QString();
}

// ---------------------------------------------------------------- rows
LandRowModel::LandRowModel(I18nCatalog* i18n, QObject* parent)
    : QAbstractListModel(parent), i18n_(i18n) {
  if (i18n_) {
    connect(i18n_, &I18nCatalog::languageChanged, this, [this] {
      if (items_.isEmpty()) return;
      emit dataChanged(index(0, 0), index(items_.size() - 1, 0), {StatusLabelRole});
    });
  }
}

int LandRowModel::rowCount(const QModelIndex& parent) const {
  return parent.isValid() ? 0 : items_.size();
}

QVariant LandRowModel::data(const QModelIndex& index, int role) const {
  if (!index.isValid() || index.row() < 0 || index.row() >= items_.size()) return {};
  const Item& item = items_.at(index.row());
  switch (role) {
    case ItemIdRole: return item.item_id;
    case RowWaveRole: return item.row_wave;
    case ManualRecoveryRole: return item.manual_recovery;
    case FilenameRole: return item.filename;
    case DescriptionRole: return item.description;
    case NoteRole: return item.note;
    case SourceSpeakerNameRole: return item.source_speaker_name;
    case SourceSpeakerColorRole:
      if (item.source_speaker_id.isEmpty()) return QColor(Qt::transparent);
      return QColor::fromHsl(qChecksum(item.source_speaker_id.toUtf8()) % 360, 145, 105);
    case TextRole: return item.text;
    case StatusRole: return item.status;
    case StatusLabelRole: {
      if (tools_workflow_ && i18n_) return i18n_->text(item.has_audio
          ? QStringLiteral("workbench.status.has_audio") : QStringLiteral("workbench.status.needs_audio"));
      // 状态文案在模型里现算：切语言只发 dataChanged，不重建行数据。
      const QString key = land_status_key(item.status);
      if (!i18n_) return item.status;
      return key.isEmpty() ? QStringLiteral("—") : i18n_->text(key);
    }
    case HasAudioRole: return item.has_audio;
    case ReadyRole: return item.ready;
    case ErrorRole: return item.error_present;
    case GroupIdRole: return item.group_id;
    case AudioStatusRole: return item.audio_status;
    case HasPreviousFormalRole: return item.has_previous_formal;
    case RowKindRole: return item.row_kind;
    case SourceRowRole: return item.source_row;
    case FamilyIdRole: return item.family_id;
    case ExpandedRole: return item.expanded;
    case MemberCountRole: return item.member_count;
    case DisplayLabelRole: return item.display_label;
    case DepthRole: return item.depth;
    case OrdinalRole: return item.ordinal;
    default: return {};
  }
}

QHash<int, QByteArray> LandRowModel::roleNames() const {
  // 角色名不用 "text"：委托里 `required property string text` 会被 Text 自身的
  // text 属性遮蔽，绑定 `text: text` 直接成环（真窗实测）。
  return {{ItemIdRole, "itemId"},       {FilenameRole, "filename"},
          {DescriptionRole, "description"}, {TextRole, "lineText"}, {NoteRole, "slotNote"},
          {SourceSpeakerNameRole, "sourceSpeakerName"}, {SourceSpeakerColorRole, "sourceSpeakerColor"},
          {StatusRole, "status"},       {StatusLabelRole, "statusLabel"},
          {HasAudioRole, "hasAudio"},   {ReadyRole, "ready"},
          {ErrorRole, "errorPresent"},  {GroupIdRole, "groupId"},
          {RowKindRole, "rowKind"},     {SourceRowRole, "sourceRow"},
          {FamilyIdRole, "familyId"},   {ExpandedRole, "expanded"},
          {MemberCountRole, "memberCount"}, {DisplayLabelRole, "displayLabel"},
          {DepthRole, "depth"}, {RowWaveRole, "rowWave"}, {ManualRecoveryRole, "manualRecovery"},
          {AudioStatusRole, "audioStatus"}, {HasPreviousFormalRole, "hasPreviousFormal"},
          {OrdinalRole, "ordinal"}};
}

QVariantMap LandRowModel::Item::generationGuard() const {
  return {{"item_id", item_id}, {"expected_text_revision", text_revision}, {"expected_audio_id", audio_id}};
}

bool LandRowModel::Item::operator==(const Item& other) const {
  const auto fields = [](const Item& item) {
    return std::tie(item.item_id, item.filename, item.description, item.note, item.source_speaker_id,
                    item.source_speaker_name, item.text, item.text_revision, item.status, item.group_id,
                    item.audio_id, item.has_audio, item.ready, item.error_present, item.audio_status,
                    item.has_previous_formal, item.family_id, item.row_kind, item.display_label,
                    item.source_row, item.member_count, item.depth, item.expanded, item.row_wave, item.manual_recovery,
                    item.ordinal);
  };
  return fields(*this) == fields(other);
}

void LandRowModel::setItems(QVector<Item> items) {
  beginResetModel();
  items_ = std::move(items);
  endResetModel();
  emit countChanged();
}

void LandRowModel::setDisplayItems(QVector<Item> items) {
  // Filtering never reorders slots. Keep every member that stays visible, even
  // when a batch changes non-adjacent members.
  const auto key = [](const Item& item) {
    return item.row_kind + QLatin1Char(':') + item.item_id;
  };
  const int old_count = items_.size();
  const int new_count = items.size();
  QHash<QString, int> positions;
  for (int i = 0; i < new_count; ++i) positions.insert(key(items.at(i)), i);
  int last = -1;
  for (const auto& item : items_) {
    const int position = positions.value(key(item), -1);
    if (position < 0) continue;
    if (position <= last) {
      setItems(std::move(items));
      return;
    }
    last = position;
  }
  for (int i = old_count - 1; i >= 0;) {
    if (positions.contains(key(items_.at(i)))) { --i; continue; }
    const int end = i;
    while (i >= 0 && !positions.contains(key(items_.at(i)))) --i;
    beginRemoveRows({}, i + 1, end);
    items_.remove(i + 1, end - i);
    endRemoveRows();
  }
  for (int i = 0; i < new_count;) {
    const int next = i < items_.size() ? positions.value(key(items_.at(i))) : new_count;
    if (next == i) {
      if (!(items_[i] == items.at(i))) {
        items_[i] = items.at(i);
        emit dataChanged(index(i, 0), index(i, 0));
      }
      ++i;
      continue;
    }
    beginInsertRows({}, i, next - 1);
    for (; i < next; ++i) items_.insert(i, items.at(i));
    endInsertRows();
  }
  if (old_count != new_count) emit countChanged();
}

int LandRowModel::rowForId(const QString& item_id) const {
  for (int row = 0; row < items_.size(); ++row) {
    if (items_.at(row).item_id == item_id) return row;
  }
  return -1;
}

LandRowModel::Item LandRowModel::itemCopy(int row) const {
  return row >= 0 && row < items_.size() ? items_.at(row) : Item{};
}

void LandRowModel::setToolsWorkflow(bool tools) {
  if (tools_workflow_ == tools) return;
  tools_workflow_ = tools;
  if (!items_.isEmpty()) emit dataChanged(index(0, 0), index(items_.size() - 1, 0), {StatusLabelRole});
}

void LandRowModel::patchWave(const QString& id, const QVariantMap& wave) {
  const int row = rowForId(id);
  if (row < 0 || items_[row].row_wave == wave) return;
  items_[row].row_wave = wave;
  emit dataChanged(index(row, 0), index(row, 0), {RowWaveRole});
}

void LandRowModel::patchRecovery(const QString& id, const QVariantMap& recovery) {
  const int row = rowForId(id);
  if (row < 0 || items_[row].manual_recovery == recovery) return;
  items_[row].manual_recovery = recovery;
  emit dataChanged(index(row, 0), index(row, 0), {ManualRecoveryRole});
}

void LandRowModel::patchAudioStates(const QVariantMap& states) {
  int first = -1;
  int last = -1;
  for (int row = 0; row < items_.size(); ++row) {
    Item& item = items_[row];
    const auto state = states.constFind(item.item_id);
    if (state == states.cend()) continue;
    const QVariantMap values = state.value().toMap();
    const QString status = text_of(values, "audio_status");
    const bool has_previous = values.value(QStringLiteral("has_previous_formal")).toBool();
    const bool has_identity = values.contains(QStringLiteral("audio_id"));
    const QString audio_id = has_identity ? text_of(values, "audio_id") : item.audio_id;
    const bool identity_changed = has_identity && item.audio_id != audio_id;
    if (item.audio_status == status && item.has_previous_formal == has_previous && !identity_changed) continue;
    item.audio_status = status;
    item.has_previous_formal = has_previous;
    if (identity_changed) {
      item.audio_id = audio_id;
      item.has_audio = !audio_id.isEmpty();
    }
    if (first < 0) first = row;
    last = row;
  }
  if (first >= 0)
    emit dataChanged(index(first, 0), index(last, 0), {AudioStatusRole, HasPreviousFormalRole, HasAudioRole});
}

void LandRowModel::patchAudioId(const QString& item_id, const QString& audio_id) {
  const int row = rowForId(item_id);
  if (row < 0 || items_[row].audio_id == audio_id) return;
  items_[row].audio_id = audio_id;
  items_[row].has_audio = !audio_id.isEmpty();  // Undo can restore an empty slot.
  emit dataChanged(index(row, 0), index(row, 0), {HasAudioRole, StatusLabelRole});
}

void LandRowModel::patchText(const QString& item_id, const QString& text,
                             const QString& status, bool ready, int text_revision) {
  const int row = rowForId(item_id);
  if (row < 0) return;
  Item& item = items_[row];
  item.text = text;
  if (text_revision > 0) item.text_revision = text_revision;
  item.status = status;
  item.ready = ready;
  item.error_present = false;
  emit dataChanged(index(row, 0), index(row, 0),
                   {TextRole, StatusRole, StatusLabelRole, ReadyRole, ErrorRole});
}

// ---------------------------------------------------------------- controller
LandController::LandController(ServiceClient* client, I18nCatalog* i18n, QObject* parent,
                               const QString& category)
    : QObject(parent), client_(client), i18n_(i18n), category_(category), rows_(i18n),
      display_rows_(i18n), three_column_slots_(i18n) {
  thumbnail_timer_.setSingleShot(true);
  thumbnail_timer_.setInterval(0);
  connect(&thumbnail_timer_, &QTimer::timeout, this, &LandController::readAirThumbnails);
  connect(&rows_, &QAbstractItemModel::modelReset, this, &LandController::rebuildDisplayRows);
  connect(&rows_, &QAbstractItemModel::dataChanged, this,
          [this](const QModelIndex& first, const QModelIndex&, const QList<int>& roles) {
            if (category_ == QLatin1String("land") && roles.contains(LandRowModel::TextRole)) {
              // A line edit changes no family membership, audio, or waveform.
              const auto row = rows_.itemCopy(first.row());
              for (auto* model : {&display_rows_, &three_column_slots_})
                model->patchText(row.item_id, row.text, row.status, row.ready, row.text_revision);
              return;
            }
            const bool status_only = roles.contains(LandRowModel::AudioStatusRole);
            if (category_ == QLatin1String("air") || !status_only) rebuildDisplayRows();
            if (category_ != QLatin1String("land")) return;
            rebuildThreeColumnSlots();
          });
  if (category_ == QLatin1String("land")) {
    connect(&rows_, &QAbstractItemModel::modelReset, this, &LandController::refreshThreeColumnMenus);
    connect(&rows_, &QAbstractItemModel::modelReset, this, &LandController::rebuildThreeColumnSlots);
    connect(this, &LandController::selectionChanged, this, &LandController::rebuildThreeColumnSlots);
  }
  connect(this, &LandController::stateChanged, this, &LandController::selectionGuardChanged);
  connect(this, &LandController::stateChanged, this, &LandController::finishTextNavigation, Qt::QueuedConnection);
  connect(this, &LandController::textWriteFinished, this, [this](bool saved) {
    if (!saved && text_of(production_batch_, "status") == QLatin1String("checking"))
      applyProductionBatch({{"status", "error"}, {"detail", text_save_error_}});
  });
  connect(this, &LandController::selectionChanged, this, &LandController::selectionGuardChanged);
  connect(this, &LandController::textChanged, this, &LandController::selectionGuardChanged);
  connect(this, &LandController::audioChanged, this, &LandController::selectionGuardChanged);
  connect(this, &LandController::lyricsChanged, this, &LandController::selectionGuardChanged);
  connect(this, &LandController::exportChanged, this, &LandController::selectionGuardChanged);
  connect(this, &LandController::allocChanged, this, &LandController::selectionGuardChanged);
  completion_sync_.setSingleShot(true);
  generation_clock_.setInterval(1000);
  connect(&generation_clock_, &QTimer::timeout, this, &LandController::generationChanged);
  completion_sync_.setInterval(0);
  connect(&completion_sync_, &QTimer::timeout, this, &LandController::syncCompletion);
  connect(this, &LandController::selectionGuardChanged, this, &LandController::scheduleCompletionSync);
  connect(this, &LandController::selectionGuardChanged, this, &LandController::recoveryChanged);
  connect(this, &LandController::recoveryChanged, this, [this] {
    if (auto_recovery_id_.isEmpty() || !canManualRecovery()) return;
    const auto recovery = rows_.itemCopy(selected_row_).manual_recovery;
    if (text_of(recovery, "failure_id") != auto_recovery_id_) return;
    const QString id = auto_recovery_id_;
    auto_recovery_id_.clear();
    if (!manual_shown_.contains(id)) {
      manual_shown_.insert(id);
      openManualRecovery();
    }
  }, Qt::QueuedConnection);
  if (client_) {
    connect(client_, &ServiceClient::stateChanged, this, [this] {
      if (client_->state() != QLatin1String("ready")) {
        stopCompletion();
        clearBatchGeneration();
      }
      else scheduleCompletionSync();
    });
    connect(client_, &ServiceClient::projectOpened, this, [this] {
      resetForProject();
      if (active_ && client_->openedCategory() == category_) reload();
    });
    // 音频准备完成：只有当前选中槽要用新音轨，别的行等下次选中再看。
    connect(client_, &ServiceClient::landEvent, this,
            [this](const QString& event_op, const QVariantMap& payload) {
              if (!client_ || client_->openedCategory() != category_
                  || !event_op.startsWith(category_ + QLatin1Char('.'))) return;
              QString op = event_op;
              if (category_ == QLatin1String("air")) op.replace(0, 4, QStringLiteral("land."));
              // Land inference may speak a different language than the project lyrics.
              const QString event_language = text_of(payload, category_ == QLatin1String("air")
                  || payload.contains("material_id") ? "language" : "lyrics_language");
              if (!event_language.isEmpty() && event_language != language_) return;
              const QString project = payload.value(QStringLiteral("project_path")).toString();
              const QString project_id = payload.value(QStringLiteral("project_id")).toString();
              if ((!project.isEmpty() && QDir::cleanPath(project) != QDir::cleanPath(client_->openedPath()))
                  || (!project_id.isEmpty() && project_id != client_->openedProjectId())) return;
              if (op == QLatin1String("land.revision.changed")) {
                // Air revisions are opaque hashes, not ordered counters.
                if (category_ == QLatin1String("land") && rows_.rowForId(text_of(payload, "item_id")) >= 0)
                  adoptRevision(payload.value("revision"));
                return;
              }
              if (op == QLatin1String("land.batch.changed")) {
                acceptBatchState(payload);
                return;
              }
              if (op == QLatin1String("land.production_batch.changed")) {
                applyProductionBatch(payload);
                return;
              }
              if (op == QLatin1String("land.completion.changed")) {
                if (completionMatches(payload)) acceptCompletion(payload);
                return;
              }
              if (op == QLatin1String("land.audio.changed")) {
                if (client_->patchProject() && text_of(payload, "state") == QLatin1String("ready")
                    && payload.value("has_track").toBool())
                  emit patchTrackChanged(text_of(payload, "item_id"));
                if (text_of(payload, "state") == QLatin1String("waveform_ready")) {
                  const auto id = text_of(payload, "item_id");
                  const auto key = text_of(payload, "wave_key");
                  const auto audio = payload.value(QStringLiteral("audio")).toMap();
                  if (key.isEmpty() || audio.isEmpty()) return;
                  if (active_ && selected_id_ == id && wave_key_ == key) {
                    auto resume = std::move(playback_resume_);
                    applyAudio(audio);
                    if (resume && audioReady()) resume();
                  } else if (air_waves_.value(id).value("wave_key").toString() == key) {
                    setAirWaveResult(id, audio);
                  }
                  return;
                }
                if (toolsWorkflow() && !payload.value("targeted_land_update").toBool()
                    && !text_of(payload, "material_id").isEmpty()
                    && text_of(payload, "state") == QLatin1String("ready") && payload.value("has_track").toBool()) {
                  const auto id = text_of(payload, "item_id");
                  if (category_ != QLatin1String("air")) rows_.patchAudioId(id, text_of(payload, "audio_id"));
                  setAirRowWave(id, {});
                  if (active_ && id == selected_id_) loadAudio();
                  return;
                }
                if (category_ == QLatin1String("air") && payload.value("target_changed").toBool())
                  generation_reconfirm_.insert(text_of(payload, "item_id"));
                const bool air_production = category_ == QLatin1String("air") && !toolsWorkflow();
                if (air_production && payload.contains(QStringLiteral("manual_recovery"))) {
                  const QString item = text_of(payload, "item_id");
                  const auto recovery = payload.value(QStringLiteral("manual_recovery")).toMap();
                  rows_.patchRecovery(item, recovery);
                  display_rows_.patchRecovery(item, recovery);
                  if (active_ && item == selected_id_ && item == generation_item_
                      && !generation_task_.isEmpty() && text_of(payload, "task_id") == generation_task_
                      && text_of(payload, "state") == QLatin1String("needs_manual"))
                    auto_recovery_id_ = text_of(recovery, "failure_id");
                  emit recoveryChanged();
                }
                if (category_ == QLatin1String("land") && payload.value("targeted_land_update").toBool()) {
                  const auto state = text_of(payload, "state");
                  adoptRevision(payload.value("revision"));
                  if (generation_running_ && text_of(payload, "item_id") == generation_item_
                      && text_of(payload, "task_id") == generation_task_
                      && (state == QLatin1String("ready") || state == QLatin1String("error")
                          || state == QLatin1String("needs_manual") || state == QLatin1String("pending")
                          || state == QLatin1String("outdated"))) {
                    updateGeneration({{QStringLiteral("status"), state == QLatin1String("ready")
                        ? QStringLiteral("succeeded") : state == QLatin1String("outdated") ? QStringLiteral("failed") : state},
                        {QStringLiteral("stage"), state},
                        {QStringLiteral("message"), text_of(payload, "detail")}});
                  }
                  if (payload.contains("item")) {
                    undo_available_ = true;
                    acceptCommittedLandTracks({payload.value("item")});
                    emit stateChanged();
                  } else if (payload.value("staged_import").toBool() && active_
                             && text_of(payload, "item_id") == selected_id_
                             && (state == QLatin1String("error") || state == QLatin1String("needs_manual")
                                 || state == QLatin1String("outdated"))) {
                    setError(QStringLiteral("land_audio_import_failed"), text_of(payload, "detail"));
                  }
                  return;
                }
                if (category_ == QLatin1String("land") && !toolsWorkflow() && active_
                    && text_of(payload, "source_kind") == QLatin1String("external")
                    && text_of(payload, "item_id") == selected_id_) {
                  const auto state = text_of(payload, "state");
                  if (state == QLatin1String("preparing") && audio_busy_) return;
                  const auto audioId = text_of(payload, "audio_id");
                  const int row = rows_.rowForId(selected_id_);
                  if (state == QLatin1String("ready") && payload.value("has_track").toBool()
                      && row >= 0 && !audioId.isEmpty() && rows_.itemCopy(row).audio_id == audioId) {
                    // Let the selected slot verify its new WAV before reloading other rows.
                    loadAudio();
                    setAirRowWave(selected_id_, {});
                    const auto familyId = rows_.itemCopy(row).family_id;
                    for (auto& value : alloc_families_) {
                      auto family = value.toMap();
                      if (text_of(family, "family_id") != familyId) continue;
                      auto members = family.value("members").toList();
                      for (auto& member : members) {
                        auto slot = member.toMap();
                        if (text_of(slot, "item_id") != selected_id_) continue;
                        slot.insert("has_audio", true);
                        slot.insert("confirmed", true);
                        slot.insert("directory_only", false);
                        member = slot;
                        break;
                      }
                      family.insert("members", members);
                      value = family;
                      break;
                    }
                    if (alloc_visible_ && alloc_family_id_ == familyId && !alloc_applying_ && !alloc_fill_failed_) {
                      rebuildAllocSources(true);
                      requestAllocPreview();
                    }
                    return;
                  }
                }
                if (category_ == QLatin1String("land")
                    && text_of(payload, "state") != QLatin1String("waveform_ready")) {
                  const QString id = text_of(payload, "item_id");
                  if (rows_.rowForId(id) >= 0) completion_refresh_pending_ = true;
                  if (alloc_visible_ && !alloc_applying_ && !alloc_summary_hold_
                      && !alloc_fill_failed_) {
                    const auto members = allocationFamily(alloc_family_id_)
                        .value(QStringLiteral("members")).toList();
                    for (const QVariant& member : members) {
                      if (text_of(member.toMap(), "item_id") != id) continue;
                      requestAllocPreview();
                      break;
                    }
                  }
                  if (active_) scheduleCompletionSync();
                }
                if (generation_running_ && text_of(payload, "item_id") == generation_item_
                    && text_of(payload, "task_id") == generation_task_) {
                  const QString state = text_of(payload, "state");
                  if (state == QLatin1String("ready") || state == QLatin1String("error")
                      || state == QLatin1String("needs_manual") || state == QLatin1String("pending")
                      || state == QLatin1String("outdated"))
                    updateGeneration({{QStringLiteral("status"), state == QLatin1String("ready")
                        ? QStringLiteral("succeeded") : state == QLatin1String("outdated") ? QStringLiteral("failed") : state},
                        {QStringLiteral("stage"), state},
                        {QStringLiteral("message"), text_of(payload, "detail")}});
                }
                if ((category_ != QLatin1String("air")
                    || (text_of(payload, "state") == QLatin1String("ready")
                        && payload.value(QStringLiteral("has_track")).toBool())))
                  setAirRowWave(text_of(payload, "item_id"), {});
                if (text_of(payload, "state") == QLatin1String("ready") && text_of(payload, "task_id") == generation_task_) {
                  completion_refresh_pending_ = true;
                  if (active_) scheduleCompletionSync();
                }
                if (payload.value(QStringLiteral("item_id")).toString() != selected_id_) return;
                if (active_ && text_of(payload, "state") == QLatin1String("ready")
                    && !generation_task_.isEmpty() && text_of(payload, "task_id") == generation_task_) {
                  // A confirmed replacement invalidates the old base's trim selection.
                  // Waiting for that selection to clear would keep the old track displayed.
                  loadAudio();
                  return;
                }
                if (!air_production && active_ && !audio_selection_ && draft_ == draft_base_
                    && payload.value(QStringLiteral("state")).toString() == QLatin1String("needs_manual"))
                  manual_auto_pending_ = true;
                if (!active_) return;
                // Merge with a completion.ready store refresh in this event turn.
                // An in-progress text/trim/operation keeps its current audio.
                audio_refresh_pending_ = true;
                scheduleCompletionSync();
                return;
              }
              if (op == QLatin1String("land.generated")) {
                const QString task = payload.value(QStringLiteral("task_id")).toString();
                if (!task.isEmpty() && task != generate_task_id_) return;
                // 采纳完成（或冲突）：整页重读，行状态与可撤销标志都变了。
                generating_ = false;
                generate_task_id_.clear();
                generate_item_id_.clear();
                QString detail = payload.value(QStringLiteral("detail")).toString();
                if (category_ == QLatin1String("air")
                    && payload.value("conflicts").toList().contains(generation_item_)) {
                  generation_reconfirm_.insert(generation_item_);
                  detail = i18n_->message(QStringLiteral("air_slot_changed"), {});
                }
                const auto preparation_errors = payload.value(QStringLiteral("preparation_errors")).toList();
                if (detail.isEmpty() && !preparation_errors.isEmpty())
                  detail = text_of(preparation_errors.first().toMap(), "detail");
                const auto preparations = payload.value(QStringLiteral("preparations")).toList();
                bool preparing = false;
                for (const auto& raw : preparations)
                  if (raw.toMap().value(QStringLiteral("state")).toString() == QLatin1String("preparing")
                      && !raw.toMap().value(QStringLiteral("job_id")).toString().isEmpty()) preparing = true;
                const bool prepare_failed = !payload.value(QStringLiteral("preparation_errors")).toList().isEmpty();
                generation_loudness_ = payload.value(QStringLiteral("loudness_enabled"), true).toBool();
                updateGeneration({{QStringLiteral("status"), !detail.isEmpty() ? QStringLiteral("failed")
                        : prepare_failed ? QStringLiteral("needs_manual")
                        : preparing ? QStringLiteral("running")
                        : !preparations.isEmpty() ? QStringLiteral("pending") : QStringLiteral("skipped")},
                    {QStringLiteral("stage"), !preparing
                        ? QStringLiteral("registered") : QStringLiteral("audio_processing")},
                    {QStringLiteral("message"), detail}});
                if (!detail.isEmpty()) {
                  setError(QStringLiteral("land_audio_generate_failed"), detail);
                }
                emit audioChanged();
                if (!payload.value("targeted_land_update").toBool()) loadPage(false);
                return;
              }
              if (op == QLatin1String("land.export.progress")) {
                const int done = payload.value(QStringLiteral("done")).toInt();
                const int total = payload.value(QStringLiteral("total")).toInt();
                export_progress_ = total > 0 ? (done * 100) / total : 0;
                export_status_ = i18n_
                                     ? i18n_->text(QStringLiteral("land.export.progress"),
                                                   {{QStringLiteral("done"), done},
                                                    {QStringLiteral("total"), total}})
                                     : QString();
                emit exportChanged();
                return;
              }
              if (op == QLatin1String("land.export.done")) {
                exporting_ = false;
                export_busy_ = false;
                export_progress_ = 100;
                const int files = payload.value(QStringLiteral("files")).toInt();
                if (files > 0 && category_ == QLatin1String("air")) {
                  const QVariantList ids = export_selection_.value(QStringLiteral("item_ids")).toList();
                  if (!selected_id_.isEmpty() && (ids.isEmpty() || ids.contains(selected_id_))) {
                    audio_refresh_pending_ = true;
                    scheduleCompletionSync();
                  }
                }
                export_status_ = exportSummary(payload);
                emit exportChanged();
              }
            });
    connect(client_, &ServiceClient::flowEvent, this,
            [this](const QString& op, const QVariantMap& payload) {
              if (op != QLatin1String("flow.infer.session.changed") || !generating_) return;
              const auto state = payload.value(QStringLiteral("state")).toMap();
              if (text_of(state, "task_id") == generate_task_id_ && !generate_task_id_.isEmpty()) {
                const auto phase = text_of(state, "phase");
                if (phase != QLatin1String("ready") && phase != QLatin1String("request"))
                  updateGeneration({{QStringLiteral("status"), QStringLiteral("running")},
                      {QStringLiteral("stage"), phase}, {QStringLiteral("message"), text_of(state, "message")},
                      {QStringLiteral("progress"), state.value(QStringLiteral("progress"))}});
              } else if (state.value(QStringLiteral("warmup")).toBool()
                         && text_of(generation_detail_, "status") == QLatin1String("queued")) {
                updateGeneration({{QStringLiteral("status"), QStringLiteral("queued")},
                    {QStringLiteral("stage"), QStringLiteral("waiting_warmup")}});
              }
            });
    connect(client_, &ServiceClient::trainingEvent, this,
            [this](const QString& op, const QVariantMap& payload) {
              if (op != QLatin1String("task.changed") || generate_task_id_.isEmpty()) return;
              if (payload.value(QStringLiteral("task_id")).toString() != generate_task_id_) return;
              refreshGeneration();
            });
  }
  if (i18n_) {
    connect(i18n_, &I18nCatalog::languageChanged, this, [this] {
      emit stateChanged();
      emit lyricsChanged();
      emit selectionChanged();
      emit audioChanged();
      emit completionChanged();
      emit generationChanged();
    });
  }
}

QString LandController::projectLabel() const {
  if (!project_name_.isEmpty()) return project_name_;
  return client_ ? client_->openedName() : QString();
}

QString LandController::countsLabel() const {
  if (!initialized_ || !i18n_) return QString();
  if (toolsWorkflow()) {
    return i18n_->text(QStringLiteral("tools.workbench.counts"),
                       {{QStringLiteral("total"), total_},
                        {QStringLiteral("audio"), with_audio_}});
  }
  return i18n_->text(QStringLiteral("land.counts"),
                     {{QStringLiteral("total"), total_},
                      {QStringLiteral("ready"), ready_},
                      {QStringLiteral("audio"), with_audio_}});
}

QString LandController::pageLabel() const {
  if (!initialized_ || !i18n_) return QString();
  const int from = returned_ > 0 ? offset_ + 1 : 0;
  return i18n_->text(QStringLiteral("land.page"),
                     {{QStringLiteral("from"), from},
                      {QStringLiteral("to"), offset_ + returned_},
                      {QStringLiteral("total"), matched_}});
}

QString LandController::emptyLabel() const {
  if (!i18n_) return QString();
  // 没有会话时什么都不说：这时「台词库未载入」是假的（根本还没打开项目）。
  if (!has_session_) return QString();
  if (!initialized_) return i18n_->text(QStringLiteral("land.empty.uninitialized"));
  if (rows_.count() == 0) return i18n_->text(QStringLiteral("land.empty.no_match"));
  return QString();
}

QString LandController::errorLabel() const {
  if (error_code_.isEmpty()) return QString();
  return i18n_ ? i18n_->message(error_code_, {{QStringLiteral("detail"), error_detail_}})
               : error_code_;
}

QString LandController::selectedFilename() const { return selected_filename_; }

QString LandController::selectedMeta() const { return selected_meta_; }

QString LandController::textStatus() const { return text_status_; }

bool LandController::canSaveText() const {
  return selected_row_ >= 0 && !busy_ && draft_ != draft_base_;
}

bool LandController::textDirty() const {
  // 草稿袋里还有别的槽位的未保存编辑也算脏（关窗/切项目门用）。
  if (text_writing_ || !draft_stash_.isEmpty()) return true;
  return selected_row_ >= 0 && draft_ != draft_base_;
}

QString LandController::lyricsConfirmText() const {
  if (!i18n_ || pending_export_path_.isEmpty()) return QString();
  return i18n_->text(QStringLiteral("land.lyrics.confirm_overwrite"),
                     {{QStringLiteral("path"), pending_export_path_}});
}

QString LandController::lyricsPreviewText() const {
  if (!i18n_) return QString();
  const bool has_notes = preview_counts_.value(QStringLiteral("notes_written")).toInt() > 0;
  return i18n_->text(has_notes ? QStringLiteral("land.lyrics.preview_notes")
                               : QStringLiteral("land.lyrics.preview"), preview_counts_)
       + preview_counts_.value(QStringLiteral("speaker_warning")).toString();
}

QString LandController::label(const QString& key) const {
  return i18n_ ? i18n_->text(key) : key;
}

void LandController::setSessionForTest(bool has_session, const QString& path) {
  has_session_ = has_session;
  session_path_ = path;
  emit stateChanged();
}

void LandController::adoptRevision(const QVariant& revision) {
  // A desk publication or rollback may reach us ahead of an older text reply.
  if (revision.isValid() && (category_ != QLatin1String("land") || revision.toLongLong() >= revision_.toLongLong()))
    revision_ = revision;
}

void LandController::request(const QString& op, const QVariantMap& payload, Reply cb) {
  if (!client_) {
    if (cb) cb(false, QVariantMap(), QStringLiteral("service_not_ready"), QVariantMap());
    return;
  }
  const quint64 generation = project_generation_;
  const QPointer<LandController> guard(this);
  QString operation = op;
  if (category_ == QLatin1String("air") && operation.startsWith(QLatin1String("land.")))
    operation.replace(0, 5, QStringLiteral("air."));
  QVariantMap frozen = payload;
  frozen.insert(QStringLiteral("project_id"), client_->openedProjectId());
  if (op == QLatin1String("land.audio.get") && client_->patchProject()
      && text_of(payload, "item_id") == selected_id_)
    frozen.insert(QStringLiteral("patch_preview"), true);
  if (operation == QLatin1String("land.audio.get")
      && category_ == QLatin1String("land"))
    frozen.insert(QStringLiteral("directory_preview_only"), landDirectoryPreviewOnly());
  if (category_ == QLatin1String("air")) {
    frozen.insert(QStringLiteral("language"), language_);
    if ((operation.startsWith(QLatin1String("air.lyrics."))
         || operation == QLatin1String("air.audio.import")
         || (operation == QLatin1String("air.audio.edit") && text_of(payload, "operation") != QLatin1String("gain")
             && !payload.contains("expected_text_revision")))
        && !frozen.contains(QStringLiteral("expected_revision")))
      frozen.insert(QStringLiteral("expected_revision"), revision_);
  }
  client_->landRequest(operation, frozen,
      [guard, generation, cb = std::move(cb)](bool ok, const QVariantMap& result,
                                             const QString& code, const QVariantMap& params) {
        if (!guard || guard->project_generation_ != generation) return;
        if (!ok && code == QLatin1String("land_revision_stale"))
          guard->adoptRevision(params.value("current"));
        if (cb) cb(ok, result, code, params);
      });
}

void LandController::setInferenceController(InferController* controller) {
  inference_ = controller;
  if (!controller || category_ != QLatin1String("land")) return;
  connect(controller, &InferController::productionSpeakerSelected, this, [this] {
    if (!active_ || toolsWorkflow()) return;
    stopCompletion();
    note_speaker_id_.clear();
    emit stateChanged();
    completion_refresh_pending_ = true;
    scheduleCompletionSync();
  });
}

bool LandController::toolsWorkflow() const {
  return client_ && client_->openedWorkflow() == QLatin1String("tools");
}

bool LandController::selectionLocked() const {
  return !canFocusTextRow() || text_writing_ || draft_ != draft_base_;
}

bool LandController::canFocusTextRow() const {
  return !((busy_ && !text_writing_) || audio_selection_ || audioBusy() || lyricsBusy()
      || (toolsWorkflow() && (export_busy_ || exporting_)) || export_confirm_visible_
      || generate_confirm_visible_ || alloc_busy_ || alloc_pending_
      || track_sync_running_ || airDropConfirmVisible());
}

QString LandController::completionLabel() const {
  if (!i18n_ || !loaded_) return QString();
  if (completion_payload_.value(QStringLiteral("state")).toString() == QLatin1String("error"))
    return i18n_->text(QStringLiteral("workbench.completion.failed"));
  if (completion_start_pending_
      || completion_payload_.value(QStringLiteral("checking")).toBool())
    return i18n_->text(QStringLiteral("workbench.completion.checking"));
  if (completion_context_.isEmpty() && completion_payload_.isEmpty()) return QString();
  if (completion_payload_.contains(QStringLiteral("formal_counts")))
    return i18n_->text(QStringLiteral("workbench.completion.counts"),
                       completion_payload_.value(QStringLiteral("formal_counts")).toMap());
  return i18n_->text(QStringLiteral("workbench.completion.counts"),
      {{QStringLiteral("completed"), completion_payload_.value(QStringLiteral("completed_ids")).toList().size()},
       {QStringLiteral("total"), completion_payload_.value(QStringLiteral("total")).toInt()},
       {QStringLiteral("unknown"), completion_payload_.value(QStringLiteral("unknown")).toMap().size()},
       {QStringLiteral("errors"), completion_payload_.value(QStringLiteral("errors")).toMap().size()}});
}

bool LandController::completionCanRetry() const {
  if (!completionEligible() || selectionLocked() || completion_start_pending_
      || completion_select_pending_) return false;
  const QString state = text_of(completion_payload_, "state");
  return state == QLatin1String("error") || state == QLatin1String("unavailable");
}

bool LandController::completionCanRefresh() const {
  return store_read_failed_ || (completionEligible() && !completion_start_pending_
      && !completion_select_pending_ && !completion_rescan_requested_
      && !completion_payload_.value(QStringLiteral("checking")).toBool());
}

void LandController::refreshCompletedFiles() {
  if (!completionCanRefresh()) return;
  if (store_read_failed_) { if (!selectionLocked()) reload(); return; }
  if (completion_context_.isEmpty()) completion_start_attempted_ = false;
  else {
    completion_rescan_requested_ = true;
    if (completionCanRetry()) {
      completion_retry_requested_ = true;
      if (!selected_id_.isEmpty()) loadPage(false);  // Refresh CAS revision after a partial adoption.
    }
  }
  scheduleCompletionSync();
}

void LandController::scheduleCompletionSync() {
  if (!completion_sync_.isActive()) completion_sync_.start();
  // The retry action follows existing busy/dirty state, without a polling loop.
  emit completionChanged();
}

void LandController::refreshCompletionContext() {
  // Native workspaces refresh their product binding after settings_changed.
  // Rebind the directory snapshot only; keep the confirmed audio/base intact.
  if (!completionEligible()) return;
  stopCompletion();
  scheduleCompletionSync();
}

bool LandController::completionEligible() const {
  return client_ && active_ && loaded_ && initialized_ && has_session_
      && client_->state() == QLatin1String("ready")
      && client_->openedCategory() == category_
      && !client_->openedProjectId().isEmpty() && !session_path_.isEmpty()
      && QDir::cleanPath(session_path_) == QDir::cleanPath(client_->openedPath());
}

bool LandController::landDirectoryPreviewOnly() const {
  return category_ == QLatin1String("land") && (land_three_column_active_ || toolsWorkflow());
}

bool LandController::completionContextCurrent(const QVariantMap& context) const {
  return completionEligible()
      && text_of(context, "project_id") == client_->openedProjectId()
      && QDir::cleanPath(text_of(context, "project_path")) == QDir::cleanPath(client_->openedPath())
      && text_of(context, "category") == category_
      && context.value(QStringLiteral("context_generation")).toULongLong() == completion_generation_
      && context.value(QStringLiteral("directory_preview_only")).toBool() == landDirectoryPreviewOnly()
      && (category_ != QLatin1String("air") || text_of(context, "language") == language_);
}

bool LandController::completionMatches(const QVariantMap& payload) const {
  if (completion_context_.isEmpty() || !completionContextCurrent(completion_context_)) return false;
  for (const char* field : {"project_id", "project_path", "category", "language", "speaker_id", "watch_id"}) {
    const QString key = QLatin1String(field);
    if (payload.value(key).toString() != completion_context_.value(key).toString()) return false;
  }
  return payload.value(QStringLiteral("context_generation"))
             == completion_context_.value(QStringLiteral("context_generation"))
      && payload.value(QStringLiteral("directory_preview_only")).toBool() == landDirectoryPreviewOnly();
}

void LandController::sendCompletionStop(const QVariantMap& context) {
  if (!client_ || text_of(context, "watch_id").isEmpty()) return;
  QVariantMap scope{{QStringLiteral("project_id"), context.value(QStringLiteral("project_id"))},
                    {QStringLiteral("context_generation"), context.value(QStringLiteral("context_generation"))},
                    {QStringLiteral("watch_id"), context.value(QStringLiteral("watch_id"))}};
  if (category_ == QLatin1String("air")) scope.insert(QStringLiteral("language"), context.value(QStringLiteral("language")));
  // Do not route this through request(): that intentionally supplies the NEW
  // opened project/language and drops old-generation callbacks.
  client_->landRequest(category_ + QStringLiteral(".completion.stop"), scope, {});
}

void LandController::stopCompletion(bool preserve_display) {
  const QVariantMap previous = completion_context_;
  const bool clear_directory_preview = !preserve_display
      && (landDirectoryPreviewOnly() || previous.value(QStringLiteral("directory_preview_only")).toBool()
          || completion_payload_.value(QStringLiteral("directory_preview_only")).toBool());
  const QStringList directory_ids = clear_directory_preview ? directoryTrackRevisions().keys() : QStringList{};
  ++completion_generation_;
  completion_sync_.stop();
  completion_context_.clear();
  if (!preserve_display) completion_payload_.clear();
  completion_last_select_.clear();
  completion_last_ready_.clear();
  completion_rescan_requested_ = false;
  if (!preserve_display) completion_detail_.clear();
  completion_start_pending_ = completion_start_attempted_ = completion_select_pending_ = false;
  completion_retry_requested_ = completion_refresh_pending_ = audio_refresh_pending_ = false;
  sendCompletionStop(previous);
  if (!preserve_display && !audio_states_.isEmpty()) {
    QVariantMap cleared = std::move(audio_states_);
    audio_states_.clear();
    for (auto& state : cleared) state = QVariantMap{};
    rows_.patchAudioStates(cleared);
    rebuildAudioMenuStates();
    rebuildAudioStateCounts();
  }
  if (clear_directory_preview) {
    for (const QString& id : directory_ids) {
      const auto wave = air_waves_.value(id);
      if (wave.value(QStringLiteral("directory_preview")).toBool() || wave.contains(QStringLiteral("ticket")))
        setAirRowWave(id, {});
    }
    if (audioDirectoryPreview()) {
      clearAudio();
      audio_refresh_pending_ = true;
    }
  }
  emit completionChanged();
}

void LandController::acceptCompletion(const QVariantMap& payload) {
  if (!completionMatches(payload)) return;
  const auto priorDirectory = directoryTrackRevisions();
  const auto newDirectory = payload.value(QStringLiteral("directory_revisions")).toMap();
  const bool preview_only = landDirectoryPreviewOnly();
  const bool payload_changed = completion_payload_ != payload;
  if (preview_only) completion_payload_ = payload;
  bool refresh_selected_preview = false;
  auto changed = priorDirectory;
  for (auto it = newDirectory.cbegin(); it != newDirectory.cend(); ++it)
    changed.insert(it.key(), it.value());
  for (auto it = changed.cbegin(); it != changed.cend(); ++it) {
    const auto& id = it.key();
    if (priorDirectory.value(id) == newDirectory.value(id)) continue;
    if (category_ != QLatin1String("air")) setAirRowWave(id, {});
    if (id == selected_id_) {
      if (preview_only) {
        if (audioDirectoryPreview()) clearAudio();
        else ++audio_seq_;  // A pending read may still describe the previous observation.
        refresh_selected_preview = true;
      }
      audio_refresh_pending_ = true;
      if (!preview_only) scheduleCompletionSync();
    }
  }
  if (payload_changed) {
    if (!preview_only) completion_payload_ = payload;
    completion_detail_ = text_of(payload, "detail");
    if (i18n_ && text_of(payload, "state") == QLatin1String("preserved"))
      completion_detail_ = i18n_->text(QStringLiteral("workbench.completion.preserved"));
    else if (i18n_ && text_of(payload, "state") == QLatin1String("blocked") && selectionLocked())
      completion_detail_ = i18n_->text(QStringLiteral("workbench.completion.deferred"));
    emit completionChanged();
  }
  acceptAudioStates(payload.value(QStringLiteral("audio_states")).toMap());
  if (refresh_selected_preview) scheduleCompletionSync();
  const auto updated = payload.value(QStringLiteral("updated_ids")).toList();
  if (!updated.isEmpty()) {
    for (const auto& id : updated) {
      external_updated_ids_.insert(id.toString());
      if (category_ != QLatin1String("air")) setAirRowWave(id.toString(), {});
    }
    completion_last_select_.clear();  // Ack every batch, even if no row is selected.
    completion_refresh_pending_ = true;
    scheduleCompletionSync();
  }
  if (text_of(payload, "state") == QLatin1String("ready")
      && text_of(payload, "item_id") == selected_id_ && payload.contains(QStringLiteral("revision"))) {
    const QVariantMap ready{{QStringLiteral("item_id"), selected_id_},
                            {QStringLiteral("revision"), payload.value(QStringLiteral("revision"))}};
    if (ready != completion_last_ready_) {
      completion_last_ready_ = ready;
      completion_refresh_pending_ = true;
      scheduleCompletionSync();
    }
  }
}

void LandController::retryCompletion() {
  if (!completionCanRetry()) return;
  if (completion_context_.isEmpty()) completion_start_attempted_ = false;
  else completion_retry_requested_ = true;
  scheduleCompletionSync();
}

void LandController::syncCompletion() {
  if (!completionEligible()) {
    if (!completion_context_.isEmpty() || completion_start_pending_) stopCompletion();
    return;
  }
  if (!selectionLocked() && completion_refresh_pending_) {
    if (busy_) return;
    external_store_refresh_ = !external_updated_ids_.isEmpty() && !audio_refresh_pending_
        && !external_updated_ids_.contains(selected_id_);
    external_updated_ids_.clear();
    completion_refresh_pending_ = audio_refresh_pending_ = false;
    loadPage(false);  // Read the new revision; never ensure/prepare/reprocess.
    return;
  }
  if (!selectionLocked() && audio_refresh_pending_) {
    audio_refresh_pending_ = false;
    loadAudio();
  }
  if (completion_context_.isEmpty()) {
    if (completion_start_pending_ || completion_start_attempted_ || busy_) return;
    completion_start_pending_ = completion_start_attempted_ = true;
    const quint64 project_generation = project_generation_;
    QVariantMap scope{{QStringLiteral("project_id"), client_->openedProjectId()},
                      {QStringLiteral("project_path"), client_->openedPath()},
                      {QStringLiteral("category"), category_},
                      {QStringLiteral("context_generation"), QVariant::fromValue(completion_generation_)}};
    if (category_ == QLatin1String("air")) scope.insert(QStringLiteral("language"), language_);
    if (category_ == QLatin1String("land"))
      scope.insert(QStringLiteral("directory_preview_only"), landDirectoryPreviewOnly());
    const QPointer<LandController> guard(this);
    const QPointer<ServiceClient> service(client_);
    const QString prefix = category_;
    client_->landRequest(prefix + QStringLiteral(".completion.start"), scope,
        [guard, service, scope, prefix, project_generation](bool ok, const QVariantMap& result,
                                                          const QString& code, const QVariantMap& params) {
          if (!guard || guard->project_generation_ != project_generation
              || !guard->completionContextCurrent(scope)) {
            // Even a start reply arriving after navigation must release its own
            // watch, never the new page's monitor. The backend matches old IDs.
            if (ok && service && !text_of(result, "watch_id").isEmpty()) {
              QVariantMap old = scope;
              old.insert(QStringLiteral("watch_id"), result.value(QStringLiteral("watch_id")));
              service->landRequest(prefix + QStringLiteral(".completion.stop"), old, {});
            }
            return;
          }
          guard->completion_start_pending_ = false;
          if (!ok || text_of(result, "watch_id").isEmpty()
              || text_of(result, "speaker_id").isEmpty()
              || !guard->completionContextCurrent(result)) {
            guard->completion_payload_ = {{QStringLiteral("state"), QStringLiteral("error")}};
            guard->completion_detail_ = ok ? QStringLiteral("Invalid completion scope")
                : text_of(params, "detail").isEmpty() ? code : text_of(params, "detail");
            if (ok) guard->sendCompletionStop(result);
            emit guard->completionChanged();
            return;  // No passive restart/retry loop.
          }
          guard->completion_context_ = result;
          guard->acceptCompletion(result);
          guard->scheduleCompletionSync();
        });
    emit completionChanged();
    return;
  }
  if (completion_select_pending_ || (completion_rescan_requested_ && busy_)) return;
  QVariantMap selection{{QStringLiteral("project_id"), completion_context_.value(QStringLiteral("project_id"))},
                         {QStringLiteral("context_generation"), completion_context_.value(QStringLiteral("context_generation"))},
                         {QStringLiteral("watch_id"), completion_context_.value(QStringLiteral("watch_id"))},
                         {QStringLiteral("item_id"), selected_id_},
                         {QStringLiteral("blocked"), selectionLocked()}};
  if (category_ == QLatin1String("air")) selection.insert(QStringLiteral("language"), language_);
  if (category_ == QLatin1String("land"))
    selection.insert(QStringLiteral("directory_preview_only"), landDirectoryPreviewOnly());
  if (!selected_id_.isEmpty()) selection.insert(QStringLiteral("expected_revision"), revision_);
  const bool retry = completion_retry_requested_;
  const bool rescan = completion_rescan_requested_;
  if (!retry && !rescan && selection == completion_last_select_) return;
  completion_last_select_ = selection;
  completion_retry_requested_ = false;
  completion_rescan_requested_ = false;
  if (rescan) selection.insert(QStringLiteral("rescan"), true);
  if (retry) selection.insert(QStringLiteral("retry"), true);
  completion_select_pending_ = true;
  const QVariantMap context = completion_context_;
  const QPointer<LandController> guard(this);
  client_->landRequest(category_ + QStringLiteral(".completion.select"), selection,
      [guard, context](bool ok, const QVariantMap& result, const QString& code, const QVariantMap& params) {
        if (!guard || !guard->completionContextCurrent(context)
            || text_of(guard->completion_context_, "watch_id") != text_of(context, "watch_id")) return;
        guard->completion_select_pending_ = false;
        if (!ok) {
          guard->completion_payload_.insert(QStringLiteral("state"), QStringLiteral("error"));
          guard->completion_detail_ = text_of(params, "detail").isEmpty() ? code : text_of(params, "detail");
          emit guard->completionChanged();
          return;  // Keep the watch; only changed selection or explicit retry resubmits.
        }
        guard->acceptCompletion(result);
        guard->scheduleCompletionSync();  // Merge any edits made while this request was in flight.
      });
  emit completionChanged();
}

void LandController::rebuildGroups() {
  QVector<LandGroupModel::Item> visible;
  for (const auto& group : all_groups_) {
    if (section_.isEmpty() || group.section == section_) visible.push_back(group);
  }
  groups_.setItems(std::move(visible));
}

void LandController::setSection(const QString& section) {
  if (category_ != QLatin1String("land") || section == section_
      || (section != QLatin1String("crew") && section != QLatin1String("radio"))) return;
  if (!land_production_groups_.contains(section)) return;
  if (selectionLocked()) { setError(QStringLiteral("land_selection_pending"), QString()); return; }
  section_ = section;
  if (section_ == QLatin1String("radio")) resetTrackSyncFeedback();
  group_id_.clear();
  for (const auto& group : all_groups_) {
    if (group.section == section_) { group_id_ = group.group_id; break; }
  }
  if (!toolsWorkflow()) {
    remembered_production_group_ = group_id_;
    remembered_production_section_ = section_;
  }
  offset_ = 0;
  rebuildGroups();
  refreshThreeColumnMenus();
  rebuildThreeColumnSlots();
  emit stateChanged();
  refresh();
}

void LandController::setAudioSelection(bool selected) {
  if (audio_selection_ == selected) return;
  audio_selection_ = selected;
  if (!selectionLocked() && error_code_ == QLatin1String("land_selection_pending")) clearError();
  emit selectionChanged();
}

QString LandController::airGenerationRestriction() const {
  if (category_ != QLatin1String("air") || language_ != QLatin1String("ru")
      || toolsWorkflow()) return {};
  const QString code = QStringLiteral("air_russian_gsv_unsupported");
  return i18n_ ? i18n_->message(code) : code;
}

void LandController::setLanguage(const QString& language) {
  if (category_ != QLatin1String("air") || language == language_) return;
  if (language != QLatin1String("zh") && language != QLatin1String("jp")
      && language != QLatin1String("en") && language != QLatin1String("ru")) return;
  if (generating_) { setError(QStringLiteral("service_busy"), QString()); return; }
  if (selectionLocked()) { setError(QStringLiteral("land_selection_pending"), QString()); return; }
  resetForProject();
  language_ = language;
  reload();
}

void LandController::setError(const QString& code, const QString& detail) {
  error_code_ = code;
  error_detail_ = detail;
  emit stateChanged();
}

void LandController::clearError() {
  if (error_code_.isEmpty()) return;
  error_code_.clear();
  error_detail_.clear();
  emit stateChanged();
}

void LandController::resetForProject() {
  track_sync_running_ = false;
  track_sync_failed_ = false;
  track_sync_status_.clear();
  pending_gain_.clear();
  queued_gain_.clear();
  deferred_clip_edit_ = {};
  deferred_export_ = {};
  clip_edit_pending_ = false;
  waiting_reference_item_.clear();
  applyProductionBatch({});
  if (!batch_adopting_) cancelBatchGeneration();
  clearBatchGeneration();
  external_store_refresh_ = false;
  external_updated_ids_.clear();
  generation_clock_.stop();
  generation_detail_.clear(); generation_file_.clear(); generation_item_.clear(); generation_task_.clear(); generation_speaker_.clear();
  generation_running_ = false;
  generation_started_ = generation_finished_ = 0;
  emit generationChanged();
  after_text_saved_ = {};
  text_save_error_.clear();
  store_read_failed_ = false;
  finishAirDrop(false);
  manual_shown_.clear();
  stopCompletion();
  ++project_generation_;
  language_ = client_ ? client_->openedLanguage() : QString();
  note_speaker_id_.clear();
  section_ = category_ == QLatin1String("land") ? QStringLiteral("crew") : QString();
  land_production_groups_ = {QStringLiteral("crew"), QStringLiteral("radio")};
  land_scope_confirmed_ = false;
  land_scope_saving_ = false;
  all_groups_.clear();
  loaded_group_.clear();
  if (!toolsWorkflow() && !remembered_production_section_.isEmpty())
    section_ = remembered_production_section_;
  audio_states_.clear();
  audio_selection_ = false;
  has_session_ = false;
  session_pending_ = false;
  loaded_ = false;
  busy_ = false;
  audio_busy_ = false;
  generating_ = false;
  generate_confirm_visible_ = false;
  generate_confirm_saving_ = false;
  generate_confirm_error_.clear();
  generate_confirm_slot_.clear();
  generation_reconfirm_.clear();
  pending_generate_ = false;
  generate_task_id_.clear();
  generate_item_id_.clear();
  session_path_.clear();
  project_name_.clear();
  group_id_.clear();
  query_.clear();
  offset_ = 0;
  matched_ = 0;
  returned_ = 0;
  revision_ = 0;
  initialized_ = false;
  total_ = ready_ = with_audio_ = groups_count_ = kill_effect_count_ = 0;
  error_code_.clear();
  error_detail_.clear();
  groups_.setItems({});
  expanded_families_.clear();
  expand_search_results_ = false;
  rows_.setToolsWorkflow(toolsWorkflow());
  display_rows_.setToolsWorkflow(toolsWorkflow());
  rows_.setItems({});
  clearRowWaves();
  selected_row_ = -1;
  selected_id_.clear();
  selected_filename_.clear();
  selected_meta_.clear();
  draft_.clear();
  draft_base_.clear();
  text_writing_ = false;
  save_requested_again_ = false;
  draft_stash_.clear();
  text_status_.clear();
  lyrics_path_.clear();
  lyrics_default_path_.clear();
  lyrics_status_.clear();
  lyrics_busy_ = false;
  queued_lyrics_ = false;
  queued_lyrics_request_.clear();
  pending_lyrics_request_.clear();
  lyrics_presets_.clear();
  ++picker_sequence_;
  picker_visible_ = picker_loading_ = picker_remember_ = false;
  switch_confirm_ = restore_pending_ = false;
  lyrics_entry_pending_ = true;
  lyrics_selection_refresh_ = false;
  picker_rows_.clear();
  picker_preview_.clear();
  picker_id_.clear();
  picker_name_.clear();
  picker_error_.clear();
  remembered_preset_.clear();
  current_lyrics_.clear();
  lyrics_preset_error_.clear();
  lyrics_confirm_visible_ = false;
  pending_export_path_.clear();
  pending_export_sha_.clear();
  lyrics_preview_visible_ = false;
  preview_path_.clear();
  preview_sha_.clear();
  preview_revision_ = 0;
  preview_counts_.clear();
  undo_available_ = false;
  exporting_ = false;
  export_busy_ = false;
  export_progress_ = 0;
  export_status_.clear();
  export_confirm_visible_ = false;
  export_conflicts_ = 0;
  export_jobs_ = 0;
  export_selection_.clear();
  copy_sources_.clear();
  audio_can_undo_ = false;
  audio_can_redo_ = false;
  alloc_families_.clear();
  resetAllocation();
  alloc_visible_ = false;
  emit stateChanged();
  emit selectionChanged();
  emit textChanged();
  emit lyricsChanged();
  emit exportChanged();
  emit allocChanged();
  emit copySourcesChanged();
  clearAudio();
}

QVariantMap LandController::storePayload() const {
  QVariantMap payload{{QStringLiteral("limit"), limit_},
                      {QStringLiteral("offset"), offset_}};
  if (!group_id_.isEmpty()) payload.insert(QStringLiteral("display_category"), group_id_);
  if (!query_.isEmpty() && category_ != QLatin1String("air"))
    payload.insert(QStringLiteral("query"), query_);
  return payload;
}

void LandController::ensureSessionThen(std::function<void()> load) {
  const QString path = client_ ? client_->openedPath() : QString();
  if (path.isEmpty() || client_->openedCategory() != category_) {
    has_session_ = false;
    emit stateChanged();
    return;
  }
  if (has_session_ && session_path_ == path) {
    load();
    return;
  }
  if (session_pending_) return;
  // Tool workspaces use the already validated ProjectOps context. They must
  // never initialize a model/training draft just to list or edit audio slots.
  if (toolsWorkflow() || category_ == QLatin1String("air")) {
    session_path_ = path;
    has_session_ = true;
    load();
    return;
  }
  session_pending_ = true;
  session_path_ = path;
  // Preserve the speaker and model pairing selected in the existing model
  // workflow. Calling set_project again would reset them to the first speaker.
  request(QStringLiteral("train.snapshot"), {},
          [this, path, load](bool ok, const QVariantMap& snapshot, const QString& code,
                       const QVariantMap& params) {
            if (ok && QDir::cleanPath(text_of(snapshot, "path")) == QDir::cleanPath(path)) {
              session_pending_ = false;
              has_session_ = true;
              load();
              return;
            }
            if (!ok && code != QLatin1String("session_required")) {
              session_pending_ = false;
              has_session_ = false;
              store_read_failed_ = true;
              setError(code, text_of(params, "detail"));
              return;
            }
            request(QStringLiteral("train.session.set_project"), {{QStringLiteral("path"), path}},
                    [this, load](bool set_ok, const QVariantMap&, const QString& set_code,
                                 const QVariantMap& set_params) {
                      session_pending_ = false;
                      has_session_ = set_ok;
                      if (!set_ok) {
                        store_read_failed_ = true;
                        setError(set_code, text_of(set_params, "detail"));
                        return;
                      }
                      load();
                    });
          });
}

void LandController::reload() {
  if (session_pending_ || busy_) return;
  store_read_failed_ = false;
  emit stateChanged();
  ensureSessionThen([this] { readProductionBatch(); loadPage(true); });
}

void LandController::setActive(bool active) {
  if (active_ == active) return;
  active_ = active;
  if (!active_) {
    waiting_reference_item_.clear();
    pending_generate_ = false;
    generate_confirm_visible_ = false;
    generate_confirm_slot_.clear();
    generation_clock_.stop();
    if (alloc_visible_) closeAllocation();
    cancelLyricsPicker();
    cancelLyricsSwitch();
    finishAirDrop(false);
    if (category_ != QLatin1String("air")) clearRowWaves();
    stopCompletion(true);
    invalidatePlaybackCheck();
    if (player_) player_->pause();
    if (batch_player_) batch_player_->clear();
    emit audioChanged();
    return;
  }
  lyrics_entry_pending_ = (!client_ || !client_->patchProject()) && !(toolsWorkflow() && loaded_);
  if (generation_running_) generation_clock_.start();
  if (!generate_task_id_.isEmpty()) refreshGeneration();
  if (!loaded_) {
    reload();
  } else {
    readProductionBatch();
    refresh();  // 别的进程/页面可能已写：进页重读一次，未保存草稿不会被覆盖
  }
}

void LandController::refresh() {
  if (!has_session_) {
    reload();
    return;
  }
  loadPage(false);
}

void LandController::loadPage(bool ensure) {
  if (busy_) return;
  store_read_failed_ = false;
  busy_ = true;
  emit stateChanged();
  const QString op = ensure ? QStringLiteral("land.store.ensure")
                            : QStringLiteral("land.store.get");
  request(op, storePayload(),
          [this](bool ok, const QVariantMap& payload, const QString& code,
                 const QVariantMap& params) {
            busy_ = false;
            if (!ok) {
              external_store_refresh_ = false;
              if (lyrics_selection_refresh_) {
                lyrics_selection_refresh_ = false;
                lyrics_busy_ = picker_visible_ = switch_confirm_ = restore_pending_ = false;
                emit lyricsChanged();
              }
              loaded_ = false;
              store_read_failed_ = true;
              rebuildAudioStateCounts();
              setError(code, text_of(params, "detail"));
              return;
            }
            // A passive completion refresh acknowledges the store, not a rejected overwrite.
            if (!air_target_error(category_, error_code_)) clearError();
            applyStore(payload);
            if (lyrics_selection_refresh_ && loaded_ && !busy_) {
              lyrics_selection_refresh_ = false;
              lyrics_busy_ = picker_visible_ = switch_confirm_ = restore_pending_ = false;
              emit lyricsChanged();
            }
            if (loaded_ && !busy_) enterLyricsSelection();
          });
}

void LandController::applyStore(const QVariantMap& payload) {
  const int previous_index = selected_row_;
  const QString previous_item_id = selected_id_;
  const QVariant previous_revision = revision_;
  const QVariantMap previous_allocation_family = allocationFamily(alloc_family_id_);
  const bool externalOnly = external_store_refresh_;
  external_store_refresh_ = false;
  adoptRevision(payload.value(QStringLiteral("revision")));
  initialized_ = payload.value(QStringLiteral("initialized")).toBool();
  const bool scopedLand = category_ == QLatin1String("land");
  if (scopedLand && payload.contains(QStringLiteral("land_production_groups"))) {
    land_production_groups_ = payload.value(QStringLiteral("land_production_groups")).toStringList();
    land_scope_confirmed_ = toolsWorkflow() || payload.value(QStringLiteral("land_scope_confirmed")).toBool();
  }
  const QVariantMap counts = payload.value(QStringLiteral("counts")).toMap();
  total_ = counts.value(QStringLiteral("total")).toInt();
  kill_effect_count_ = payload.value(QStringLiteral("kill_effect_count")).toInt();
  ready_ = counts.value(QStringLiteral("ready")).toInt();
  with_audio_ = counts.value(QStringLiteral("with_audio")).toInt();
  offset_ = payload.value(QStringLiteral("offset")).toInt();
  returned_ = payload.value(QStringLiteral("returned")).toInt();
  matched_ = payload.value(QStringLiteral("matched")).toInt();
  const QString previousLyricsPath = lyricsExportPath();
  if (!payload.value(QStringLiteral("lyrics_path")).toString().isEmpty()) {
    lyrics_path_ = payload.value(QStringLiteral("lyrics_path")).toString();
  }
  if (!payload.value(QStringLiteral("lyrics_default_path")).toString().isEmpty()) {
    lyrics_default_path_ = payload.value(QStringLiteral("lyrics_default_path")).toString();
  }
  if (previousLyricsPath != lyricsExportPath()) emit lyricsChanged();

  QVector<LandGroupModel::Item> groups;
  const QVariantList group_rows = payload.value(payload.contains(QStringLiteral("display_groups"))
      ? QStringLiteral("display_groups") : QStringLiteral("groups")).toList();
  groups.reserve(group_rows.size());
  for (const QVariant& raw : group_rows) {
    const QVariantMap row = raw.toMap();
    LandGroupModel::Item item;
    item.group_id = text_of(row, "group_id");
    item.label = text_of(row, "label");
    if (i18n_ && item.group_id == QLatin1String("information"))
      item.label = i18n_->text(QStringLiteral("workbench.category.information"));
    else if (i18n_ && item.group_id == QLatin1String("situation"))
      item.label = i18n_->text(QStringLiteral("workbench.category.situation"));
    item.section = text_of(row, "section");
    if (item.section == QLatin1String("information") || item.section == QLatin1String("situation"))
      item.section = QStringLiteral("radio");
    item.count = row.value(QStringLiteral("count")).toInt();
    groups.push_back(item);
  }
  groups_count_ = groups.size();
  all_groups_ = std::move(groups);
  const bool moveToIncludedGroup = scopedLand && !land_production_groups_.contains(section_)
      && !land_production_groups_.isEmpty();
  if (moveToIncludedGroup) {
    if (alloc_visible_) closeAllocation();
    selectRow(-1);
    section_ = land_production_groups_.first();
    group_id_.clear();
    query_.clear();
    offset_ = 0;
  }
  rebuildGroups();
  if (category_ == QLatin1String("land") && group_id_.isEmpty() && !all_groups_.isEmpty()
      && (!loaded_ || moveToIncludedGroup)) {
    QString first;
    for (const auto& group : all_groups_) {
      if (group.section != section_) continue;
      if (first.isEmpty()) first = group.group_id;
      if (!toolsWorkflow() && group.group_id == remembered_production_group_) {
        first = group.group_id;
        break;
      }
    }
    if (!first.isEmpty()) {
      group_id_ = first;
      if (moveToIncludedGroup) {
        remembered_production_group_ = first;
        remembered_production_section_ = section_;
      }
      offset_ = 0;
      refresh();
      return;
    }
  }

  alloc_families_ = payload.value(QStringLiteral("families")).toList();
  note_speaker_id_ = text_of(payload, "note_speaker_id");
  if (alloc_visible_) {
    const QVariantMap family = allocationFamily(alloc_family_id_);
    if (family.isEmpty()) {
      closeAllocation();
    } else if (!alloc_applying_ && !alloc_fill_failed_
               && (family != previous_allocation_family || revision_ != previous_revision)) {
      // 提交落地自己触发的重读：只把来源清单刷到最新，摘要留给用户看完。
      const bool echo = alloc_summary_hold_;
      alloc_summary_hold_ = false;
      rebuildAllocSources(true);
      if (!echo) requestAllocPreview();
    }
  }
  emit allocChanged();

  const bool land = category_ == QLatin1String("land");
  if (land && group_id_ != loaded_group_) clearRowWaves();
  QVector<LandRowModel::Item> items;
  QStringList changed_audio_ids;
  const QVariantList rows = payload.value(QStringLiteral("items")).toList();
  items.reserve(rows.size());
  for (const QVariant& raw : rows) {
    const QVariantMap row = raw.toMap();
    LandRowModel::Item item;
    item.item_id = text_of(row, "item_id");
    item.filename = text_of(row, "filename");
    item.description = text_of(row, "description");
    item.note = row.value(QStringLiteral("note")).toString();
    item.source_speaker_id = text_of(row, "source_speaker_id");
    item.source_speaker_name = text_of(row, "source_speaker_name");
    item.manual_recovery = row.value(QStringLiteral("manual_recovery")).toMap();
    item.text = text_of(row, "text");
    item.text_revision = row.value(QStringLiteral("text_revision")).toInt();
    item.status = text_of(row, "status");
    item.group_id = text_of(row, "group_id");
    item.audio_id = text_of(row, "audio_id");
    item.family_id = text_of(row, "family_id");
    item.has_audio = row.value(QStringLiteral("has_audio")).toBool();
    item.ready = row.value(QStringLiteral("ready")).toBool();
    item.error_present = row.value(QStringLiteral("error_present")).toBool();
    const QVariantMap state = audio_states_.value(item.item_id).toMap();
    item.audio_status = text_of(state, "audio_status");
    item.has_previous_formal = state.value(QStringLiteral("has_previous_formal")).toBool();
    if (air_waves_.contains(item.item_id)) {
      const int previous = rows_.rowForId(item.item_id);
      if ((previous >= 0 && rows_.itemCopy(previous).audio_id != item.audio_id)
          || (category_ == QLatin1String("air") && air_waves_[item.item_id].contains("audio_id")
              && air_waves_[item.item_id].value("audio_id").toString() != item.audio_id))
        changed_audio_ids.push_back(item.item_id);
    }
    // 只读展示序号（平铺表格）：当前分组页内 offset + 行号 + 1
    item.ordinal = offset_ + items.size() + 1;
    items.push_back(item);
  }
  // Expand a newly requested search, not a background generation refresh.
  if (!toolsWorkflow() && expand_search_results_ && !query_.isEmpty()) {
    for (const auto& item : items) {
      if (!item.family_id.isEmpty()) expanded_families_.insert(item.family_id);
    }
  }
  expand_search_results_ = false;
  const bool had_selection = selected_row_ >= 0;
  loaded_group_ = group_id_;
  loaded_ = true;
  rows_.setItems(std::move(items));
  for (const QString& id : changed_audio_ids) setAirRowWave(id, {});
  undo_available_ = payload.value(QStringLiteral("undo_available")).toBool();
  // 选中项还在本页就保留；草稿未改时跟随最新正文，已改则不覆盖用户输入。
  selected_row_ = selected_id_.isEmpty() ? -1 : rows_.rowForId(selected_id_);
  if (selected_row_ >= 0) {
    const LandRowModel::Item item = rows_.itemCopy(selected_row_);
    selected_filename_ = item.filename;
    const QString status_key = land_status_key(item.status);
    const QString status_label = toolsWorkflow()
                                     ? rows_.data(rows_.index(selected_row_, 0), LandRowModel::StatusLabelRole).toString()
                                     : status_key.isEmpty() ? QStringLiteral("—")
                                     : (i18n_ ? i18n_->text(status_key) : item.status);
    selected_meta_ = i18n_ ? i18n_->text(QStringLiteral("land.selected_meta"),
                                        {{QStringLiteral("description"), item.description},
                                         {QStringLiteral("status"), status_label}})
                           : item.description;
    if (draft_ == draft_base_ || category_ != QLatin1String("air")) {
      // stash：切换槽位保留未保存草稿；revision 随选择同步。
      if (draft_ == draft_base_) draft_ = draft_stash_.contains(selected_id_) ? draft_stash_.value(selected_id_)
                                                   : item.text;
      draft_base_ = item.text;
      draft_text_revision_ = item.text_revision;
    }
  } else {
    selected_id_.clear();
    selected_filename_.clear();
    selected_meta_.clear();
    draft_.clear();
    draft_base_.clear();
  }

  const bool choose_default = category_ == QLatin1String("land") && !client_->patchProject()
      && (!toolsWorkflow() || land_three_column_active_)
      && selected_row_ < 0 && rows_.count() > 0;
  if (choose_default) {
    const int remembered = rows_.rowForId(three_column_selected_items_.value(group_id_));
    selectRow(remembered < 0 ? 0 : remembered);
  }
  emit stateChanged();
  if (had_selection != (selected_row_ >= 0) || previous_index != selected_row_
      || previous_item_id != selected_id_) {
    emit selectionChanged();
  }
  emit textChanged();
  rebuildCopySources();
  // Main workspace keeps an in-progress selection/text edit intact when only
  // another row's status finishes in the background.
  if (!choose_default && !externalOnly && !audio_selection_ && draft_ == draft_base_) {
    audio_refresh_pending_ = false;
    if (completion_refresh_pending_
        && revision_ == completion_last_ready_.value(QStringLiteral("revision")))
      completion_refresh_pending_ = false;
    loadAudio();
  }
  if (externalOnly) scheduleCompletionSync();
}

void LandController::rebuildDisplayRows() {
  if (category_ == QLatin1String("air")) {
    QVector<LandRowModel::Item> visible;
    if (loaded_ && group_id_ == loaded_group_) {
      LandRowModel::Item header;
      header.item_id = QStringLiteral("__air_kill_header");
      header.row_kind = QStringLiteral("kill_header");
      bool addedHeader = false;
      for (int row = 0; row < rows_.count(); ++row) {
        auto item = rows_.itemCopy(row);
        item.source_row = row;
        item.ordinal = offset_ + row + 1;
        item.display_label = item.filename;
        item.row_wave = air_waves_.value(item.item_id);
        if (!query_.isEmpty() && !item.item_id.contains(query_, Qt::CaseInsensitive)
            && !item.filename.contains(query_, Qt::CaseInsensitive)
            && !item.text.contains(query_, Qt::CaseInsensitive)) continue;
        if (audio_filter_ == QLatin1String("all") || audio_filter_ == item.audio_status) {
          if (item.group_id == QLatin1String("air_kill_effects") && !addedHeader) {
            visible.push_back(header);
            addedHeader = true;
          }
          visible.push_back(std::move(item));
        }
      }
      if (!addedHeader && initialized_ && query_.isEmpty() && audio_filter_ == QLatin1String("all"))
        visible.push_back(header);
    }
    rebuildAudioStateCounts();
    display_rows_.setDisplayItems(std::move(visible));
    if (active_) thumbnail_timer_.start();
    return;
  }
  QHash<QString, QVariantMap> families;
  QHash<QString, QVector<int>> members;
  for (const QVariant& raw : alloc_families_) {
    const QVariantMap family = raw.toMap();
    families.insert(family.value(QStringLiteral("family_id")).toString(), family);
  }
  for (int row = 0; row < rows_.count(); ++row) {
    const auto item = rows_.itemCopy(row);
    if (!item.family_id.isEmpty()) members[item.family_id].push_back(row);
  }

  QVector<LandRowModel::Item> display;
  QSet<QString> shown_families;
  for (int row = 0; row < rows_.count(); ++row) {
    auto item = rows_.itemCopy(row);
    item.row_wave = air_waves_.value(item.item_id);
    item.source_row = row;
    item.ordinal = offset_ + row + 1;
    item.display_label = item.filename;
    const QVariantMap family = families.value(item.family_id);
    // Whole authority membership, not the search result or page row count,
    // decides whether this is a family. Never infer one from a filename.
    const bool grouped = category_ == QLatin1String("land")
        && family.value(QStringLiteral("members")).toList().size() > 1;
    if (!grouped) {
      display.push_back(item);
      continue;
    }
    if (shown_families.contains(item.family_id)) continue;
    shown_families.insert(item.family_id);
    LandRowModel::Item header;
    header.item_id = item.family_id;
    header.family_id = item.family_id;
    header.group_id = item.group_id;
    header.row_kind = QStringLiteral("family");
    header.display_label = family.value(QStringLiteral("label")).toString();
    header.member_count = members.value(item.family_id).size();
    header.expanded = expanded_families_.contains(item.family_id);
    display.push_back(header);
    if (!header.expanded) continue;
    for (int source_row : members.value(item.family_id)) {
      auto member = rows_.itemCopy(source_row);
      member.source_row = source_row;
      member.ordinal = offset_ + source_row + 1;
      member.display_label = member.filename;
      member.depth = 1;
      display.push_back(member);
    }
  }
  display_rows_.setDisplayItems(std::move(display));
}

void LandController::toggleFamily(const QString& family_id) {
  for (int row = 0; row < display_rows_.count(); ++row) {
    const auto header = display_rows_.itemCopy(row);
    if (header.row_kind != QLatin1String("family") || header.family_id != family_id) continue;
    if (header.expanded) expanded_families_.remove(family_id);
    else expanded_families_.insert(family_id);
    // Do not select a header or clear the slot, draft, range or current track.
    rebuildDisplayRows();
    return;
  }
}

void LandController::selectGroup(const QString& group_id) {
  if (group_id_ == group_id) return;
  if (category_ == QLatin1String("land"))
    for (const auto& group : all_groups_)
      if (group.group_id == group_id && !land_production_groups_.contains(group.section)) return;
  if (selectionLocked()) { setError(QStringLiteral("land_selection_pending"), QString()); return; }
  group_id_ = group_id;
  if (!toolsWorkflow()) {
    remembered_production_group_ = group_id_;
    remembered_production_section_ = section_;
  }
  offset_ = 0;
  rebuildDisplayRows();
  refreshThreeColumnMenus();
  rebuildThreeColumnSlots();
  emit stateChanged();
  refresh();
}

void LandController::setLandThreeColumnActive(bool active) {
  if (category_ != QLatin1String("land") || active == land_three_column_active_) return;
  land_three_column_active_ = active;
  if (active_) {
    invalidatePlaybackCheck();
    ++audio_seq_;
    stopCompletion();
    for (const QString& id : air_waves_.keys()) {
      if (air_waves_.value(id).contains(QStringLiteral("ticket"))) setAirRowWave(id, {});
    }
    scheduleCompletionSync();
  }
  rebuildThreeColumnSlots();
}

void LandController::saveLandProductionScope(bool crew, bool radio) {
  if (category_ != QLatin1String("land") || !has_session_
      || land_scope_saving_ || selectionLocked() || (!crew && !radio)) return;
  QStringList groups;
  if (crew) groups.append(QStringLiteral("crew"));
  if (radio) groups.append(QStringLiteral("radio"));
  land_scope_saving_ = true;
  clearError();
  emit stateChanged();
  request(QStringLiteral("land.scope.set"), {{QStringLiteral("groups"), groups}},
          [this](bool ok, const QVariantMap& result, const QString& code, const QVariantMap& params) {
    land_scope_saving_ = false;
    if (!ok) {
      setError(code, text_of(params, "detail"));
      return;
    }
    const auto groups = result.value(QStringLiteral("land_production_groups")).toStringList();
    const bool changed = groups != land_production_groups_;
    land_production_groups_ = groups;
    land_scope_confirmed_ = result.value(QStringLiteral("land_scope_confirmed")).toBool();
    if (changed) {
      resetTrackSyncFeedback();
      refreshCompletionContext();
    }
    emit stateChanged();
    emit landScopeSaved();
    refresh();
  });
}

void LandController::refreshThreeColumnMenus() {
  if (category_ != QLatin1String("land")) return;
  QVariantList categories;
  for (const auto& group : all_groups_) {
    categories.push_back(QVariantMap{
        {QStringLiteral("id"), group.group_id},
        {QStringLiteral("title"), group.label},
        {QStringLiteral("section"), group.section},
        {QStringLiteral("count"), group.count}});
  }
  auto triggers = buildThreeColumnTriggers();
  if (categories == three_column_categories_ && triggers == three_column_triggers_) return;
  three_column_categories_ = std::move(categories);
  three_column_triggers_ = std::move(triggers);
  rebuildAudioMenuStates();
  emit threeColumnChanged();
}

QVariantList LandController::buildThreeColumnTriggers() const {
  if (group_id_ != loaded_group_
      || !query_.isEmpty()) return {};
  QHash<QString, QVariantMap> families;
  for (const QVariant& raw : alloc_families_) {
    const auto family = raw.toMap();
    families.insert(text_of(family, "family_id"), family);
  }
  QHash<QString, int> row_by_id;
  for (int row = 0; row < rows_.count(); ++row)
    row_by_id.insert(rows_.itemCopy(row).item_id, row);

  QVariantList result;
  QSet<QString> added_families;
  for (int row = 0; row < rows_.count(); ++row) {
    const auto item = rows_.itemCopy(row);
    const QVariantMap family = families.value(item.family_id);
    const QVariantList members = family.value(QStringLiteral("members")).toList();
    const bool multi = members.size() > 1;
    if (multi && added_families.contains(item.family_id)) continue;
    if (multi) added_families.insert(item.family_id);

    QString key = text_of(family, "source_key");
    if (key.startsWith(QLatin1String("singleton:"))) key.remove(0, 10);
    if (key.isEmpty()) key = QFileInfo(item.filename).completeBaseName();
    QVariantList slot_rows;
    QStringList member_ids;
    const auto append_slot = [this, &slot_rows, &key, multi](int slot_row) {
      const auto slot = rows_.itemCopy(slot_row);
      const QString label = trigger_slot_label(slot.filename, key, multi);
      slot_rows.push_back(QVariantMap{
          {QStringLiteral("id"), slot.item_id},
          {QStringLiteral("label"), label},
          {QStringLiteral("filename"), slot.filename},
          {QStringLiteral("description"), slot.description}});
    };
    if (multi) {
      for (const QVariant& raw : members) {
        const QString id = text_of(raw.toMap(), "item_id");
        member_ids.push_back(id);
        const int slot_row = row_by_id.value(id, -1);
        if (slot_row >= 0) append_slot(slot_row);
      }
    } else {
      member_ids.push_back(item.item_id);
      append_slot(row);
    }
    result.push_back(QVariantMap{
        {QStringLiteral("id"), multi ? item.family_id : item.item_id},
        {QStringLiteral("title"), item.description.isEmpty() ? key : item.description},
        {QStringLiteral("key"), key},
        {QStringLiteral("memberIds"), member_ids},
        {QStringLiteral("slots"), slot_rows}});
  }
  return result;
}

QString LandController::threeColumnTriggerId() const {
  const int row = rows_.rowForId(selected_id_);
  if (row < 0 || group_id_ != loaded_group_) return {};
  const auto item = rows_.itemCopy(row);
  const auto family = allocationFamily(item.family_id);
  return family.value(QStringLiteral("members")).toList().size() > 1 ? item.family_id : item.item_id;
}

void LandController::rebuildThreeColumnSlots() {
  QVector<LandRowModel::Item> visible;
  if (land_three_column_active_ && group_id_ == loaded_group_
      && query_.isEmpty()) {
    const int selected = rows_.rowForId(selected_id_);
    if (selected >= 0) {
      const auto selected_item = rows_.itemCopy(selected);
      const auto family = allocationFamily(selected_item.family_id);
      const auto members = family.value(QStringLiteral("members")).toList();
      const bool multi = members.size() > 1;
      const auto source_key = text_of(family, "source_key");
      const auto append = [this, &visible, &source_key, multi](int row) {
        if (row < 0) return;
        auto item = rows_.itemCopy(row);
        item.source_row = row;
        item.ordinal = offset_ + row + 1;
        item.display_label = trigger_slot_label(item.filename, source_key, multi);
        item.row_wave = air_waves_.value(item.item_id);
        if (audio_filter_ == QLatin1String("all") || audio_filter_ == item.audio_status)
          visible.push_back(std::move(item));
      };
      if (multi) {
        for (const QVariant& member : members)
          append(rows_.rowForId(text_of(member.toMap(), "item_id")));
      } else {
        append(selected);
      }
    }
  }
  rebuildAudioStateCounts();
  three_column_slots_.setDisplayItems(std::move(visible));
  if (active_ && land_three_column_active_) thumbnail_timer_.start();
}

QVariantMap LandController::countsForAudioSlots(const QStringList& ids) const {
  const QSet<QString> unique(ids.cbegin(), ids.cend());
  QVariantMap counts{{QStringLiteral("all"), unique.size()}};
  for (const auto& state : production_audio_states()) counts.insert(state, 0);
  for (const QString& id : unique) {
    const QString state = text_of(audio_states_.value(id).toMap(), "audio_status");
    if (!production_audio_states().contains(state)) return {};
    counts[state] = counts.value(state).toInt() + 1;
  }
  return counts;
}

void LandController::rebuildAudioMenuStates() {
  if (category_ != QLatin1String("land")) return;
  QHash<QString, QStringList> category_slots;
  for (auto it = audio_states_.cbegin(); it != audio_states_.cend(); ++it)
    category_slots[text_of(it.value().toMap(), "display_category")].push_back(it.key());
  QVariantMap categories;
  for (const auto& category : all_groups_) {
    const auto ids = category_slots.value(category.group_id);
    if (category.count > 0 && ids.size() == category.count
        && countsForAudioSlots(ids).value(QStringLiteral("exported")).toInt() == category.count)
      categories.insert(category.group_id, QStringLiteral("exported"));
  }
  QVariantMap triggers;
  for (const QVariant& entry : three_column_triggers_) {
    const QVariantMap trigger = entry.toMap();
    const auto counts = countsForAudioSlots(trigger.value(QStringLiteral("memberIds")).toStringList());
    if (!counts.isEmpty()) triggers.insert(text_of(trigger, "id"), counts);
  }
  if (categories == three_column_category_audio_states_ && triggers == three_column_trigger_audio_counts_) return;
  three_column_category_audio_states_ = std::move(categories);
  three_column_trigger_audio_counts_ = std::move(triggers);
  emit audioMenuStatesChanged();
}

void LandController::rebuildAudioStateCounts() {
  QVariantMap counts;
  if (loaded_ && initialized_ && group_id_ == loaded_group_) {
    if (category_ == QLatin1String("air")) {
      int expected = total_;
      auto ids = audio_states_.keys();
      ids.removeIf([this](const QString& id) {
        return text_of(audio_states_.value(id).toMap(), "display_category") == QLatin1String("air_kill_effects");
      });
      if (!group_id_.isEmpty()) {
        expected = -1;
        for (const auto& group : all_groups_) {
          if (group.group_id == group_id_) { expected = group.count; break; }
        }
        ids.removeIf([this](const QString& id) {
          return text_of(audio_states_.value(id).toMap(), "display_category") != group_id_;
        });
      }
      // The store's authoritative scope count, not the current row window,
      // gates readiness while the directory observer loads the slot states.
      if (ids.size() == expected) counts = countsForAudioSlots(ids);
    } else if (land_three_column_active_) {
      counts = three_column_trigger_audio_counts_.value(threeColumnTriggerId()).toMap();
    }
  }
  // 的状态计数是否变化，都通知一次，避免汇总栏在首次载入后停在空值
  if (counts == audio_state_counts_) { emit audioMenuStatesChanged(); return; }
  audio_state_counts_ = counts;
  emit audioStateCountsChanged();
  emit audioMenuStatesChanged();
}

// 只有「观测到的槽位数 == 分组权威槽位数」时才出数，避免拿半份
QVariantMap LandController::aggregateGroupAudioCounts() const {
  QVariantMap result;
  if (category_ != QLatin1String("land") || !loaded_ || !initialized_) return result;
  QHash<QString, QStringList> ids_by_group;
  for (auto it = audio_states_.cbegin(); it != audio_states_.cend(); ++it)
    ids_by_group[text_of(it.value().toMap(), "display_category")].push_back(it.key());
  for (const auto& group : all_groups_) {
    if (group.count <= 0) continue;
    const auto ids = ids_by_group.value(group.group_id);
    if (ids.size() != group.count) continue;
    const QVariantMap counts = countsForAudioSlots(ids);
    if (!counts.isEmpty()) result.insert(group.group_id, counts);
  }
  return result;
}

QVariantMap LandController::overviewAudioCounts() const {
  QVariantMap total;
  if (category_ != QLatin1String("land") || !loaded_ || !initialized_) return total;
  for (const auto& state : production_audio_states()) total.insert(state, 0);
  int all = 0;
  const QVariantMap groups = aggregateGroupAudioCounts();
  for (auto it = groups.cbegin(); it != groups.cend(); ++it) {
    const QVariantMap counts = it.value().toMap();
    all += counts.value(QStringLiteral("all")).toInt();
    for (const auto& state : production_audio_states())
      total[state] = total.value(state).toInt() + counts.value(state).toInt();
  }
  if (all <= 0) return {};
  total.insert(QStringLiteral("all"), all);
  return total;
}

void LandController::acceptAudioStates(const QVariantMap& states) {
  if (states.isEmpty()) return;
  QVariantMap changed;
  bool copy_sources_changed = false;
  QVector<QPair<QString, QString>> transitions;
  const LandRowModel& visible = category_ == QLatin1String("air") ? display_rows_ : three_column_slots_;
  for (auto it = states.cbegin(); it != states.cend(); ++it) {
    const auto fields = it.value().toMap();
    const auto state = text_of(fields, "audio_status");
    if (!production_audio_states().contains(state)) continue;
    QVariantMap row_state{
        {QStringLiteral("audio_status"), state},
        {QStringLiteral("display_category"), fields.value(QStringLiteral("display_category"))},
        {QStringLiteral("has_previous_formal"), fields.value(QStringLiteral("has_previous_formal")).toBool()}};
    if (fields.contains("wave_source")) {
      row_state.insert("bound_track", fields.value("bound_track"));
      if (category_ == QLatin1String("air")) row_state.insert("gain_db", fields.value("gain_db"));
      row_state.insert("audio_id", fields.value("audio_id"));
      const auto source = fields.value("wave_source");
      const auto old = audio_states_.value(it.key()).toMap();
      if (!copy_sources_changed && category_ == QLatin1String("land") && it.key() != selected_id_
          && has_copy_track(old) != has_copy_track(row_state) && rows_.rowForId(it.key()) >= 0)
        copy_sources_changed = true;
      row_state.insert("wave_source", source);
      row_state.insert("audio_id", fields.value("audio_id"));
      const auto cached = air_waves_.value(it.key());
      // A stale/empty preview for the old revision is not a cache hit.
      const bool wrong_revision = cached.contains("audio_id")
          && cached.value("audio_id") != fields.value("audio_id");
      if (!cached.isEmpty() && (wrong_revision || ((!cached.contains("ticket") || old.contains("wave_source"))
          && old.value("wave_source") != source && cached.value("wave_source") != source)))
        setAirRowWave(it.key(), {});
    }
    if (audio_states_.value(it.key()).toMap() == row_state) continue;
    if (audio_filter_ != QLatin1String("all") && audio_filter_ != state
        && (category_ == QLatin1String("air") || land_three_column_active_)) {
      const int row = visible.rowForId(it.key());
      if (row >= 0) transitions.push_back({visible.itemCopy(row).filename, state});
    }
    audio_states_.insert(it.key(), row_state);
    // A targeted status projection reads the registered track. A delayed
    // preparation/desk notification alone cannot establish the current ID.
    if (category_ == QLatin1String("land") || !row_state.value("bound_track").toList().value(0).toString().isEmpty())
      changed.insert(it.key(), row_state);
    else {
      auto updated = row_state;
      updated.remove(QStringLiteral("audio_id"));
      changed.insert(it.key(), updated);
    }
  }
  if (changed.isEmpty()) return;
  rebuildAudioMenuStates();
  rows_.patchAudioStates(changed);
  if (copy_sources_changed) rebuildCopySources();
  rebuildAudioStateCounts();
  for (const auto& transition : transitions)
    emit audioFilterTransition(transition.first, transition.second);
}

void LandController::selectThreeColumnCategory(const QString& group_id) {
  if (group_id_ == group_id) return;
  for (const auto& group : all_groups_) {
    if (group.group_id != group_id) continue;
    if (!land_production_groups_.contains(group.section)) return;
    if (deferUntilTextSaved([this, group_id] { selectThreeColumnCategory(group_id); })) return;
    if (selectionLocked()) {
      setError(QStringLiteral("land_selection_pending"), QString());
      return;
    }
    if (alloc_visible_) closeAllocation();
    selectRow(-1);
    section_ = group.section;
    if (section_ == QLatin1String("radio")) resetTrackSyncFeedback();
    group_id_ = group_id;
    if (!toolsWorkflow()) {
      remembered_production_group_ = group_id_;
      remembered_production_section_ = section_;
    }
    query_.clear();
    offset_ = 0;
    rebuildGroups();
    emit stateChanged();
    refreshThreeColumnMenus();
    rebuildThreeColumnSlots();
    refresh();
    return;
  }
}

void LandController::selectThreeColumnTrigger(const QString& trigger_id) {
  if (trigger_id == threeColumnTriggerId() || group_id_ != loaded_group_) return;
  const auto members = allocationFamily(trigger_id).value(QStringLiteral("members")).toList();
  if (members.size() <= 1) {
    selectThreeColumnSlot(trigger_id);
    return;
  }
  for (const QVariant& raw : members) {
    const QString id = text_of(raw.toMap(), "item_id");
    if (rows_.rowForId(id) < 0) continue;
    selectThreeColumnSlot(id);
    return;
  }
}

void LandController::selectThreeColumnSlot(const QString& item_id) {
  if (group_id_ != loaded_group_) return;
  const int row = rows_.rowForId(item_id);
  if (row < 0) return;
  selectRow(row);
}

QVariantMap LandController::threeColumnRowWaves() const {
  QVariantMap result;
  for (auto it = air_waves_.cbegin(); it != air_waves_.cend(); ++it)
    result.insert(it.key(), it.value());
  return result;
}

void LandController::requestThreeColumnRowWave(const QString& item_id) {
  if (category_ == QLatin1String("land") && group_id_ == loaded_group_)
    requestAirRowWave(item_id);
}

void LandController::generateThreeColumnSlot(const QString& item_id) {
  if (category_ != QLatin1String("land") || toolsWorkflow() || generating_ || audio_busy_
      || group_id_ != loaded_group_) return;
  if (rows_.rowForId(item_id) < 0) return;
  const auto context = inference_ ? inference_->productionContextGeneration() : 0;
  if (item_id != selected_id_ && deferUntilTextSaved([this, item_id, context] {
    if (active_ && inference_ && context == inference_->productionContextGeneration())
      generateThreeColumnSlot(item_id);
  })) return;
  selectThreeColumnSlot(item_id);
  if (selected_id_ == item_id) generateAudio();
}

void LandController::exportThreeColumnSlot(const QString& item_id) {
  if (category_ != QLatin1String("land") || !has_session_
      || group_id_ != loaded_group_ || rows_.rowForId(item_id) < 0) return;
  if (deferUntilTextSaved([this, item_id] { exportThreeColumnSlot(item_id); })) return;
  if (selectionLocked() || export_busy_ || exporting_) return;
  previewExport({{QStringLiteral("item_ids"), QVariantList{item_id}}});
}

void LandController::setQuery(const QString& query) {
  if (query_ == query) return;
  if (selectionLocked()) { setError(QStringLiteral("land_selection_pending"), QString()); return; }
  query_ = query;
  expand_search_results_ = true;
  offset_ = 0;
  emit stateChanged();
  if (category_ == QLatin1String("air")) {
    rebuildDisplayRows();
    return;
  }
  refresh();
}

void LandController::setAudioFilter(const QString& filter) {
  if (filter == audio_filter_
      || (filter != QLatin1String("all") && !production_audio_states().contains(filter))) return;
  audio_filter_ = filter;
  if (category_ == QLatin1String("air")) rebuildDisplayRows();
  else rebuildThreeColumnSlots();
  emit audioFilterChanged();
}

void LandController::nextPage() {
  if (!canNext()) return;
  if (selectionLocked()) { setError(QStringLiteral("land_selection_pending"), QString()); return; }
  offset_ += limit_;
  refresh();
}

void LandController::prevPage() {
  if (!canPrev()) return;
  if (selectionLocked()) { setError(QStringLiteral("land_selection_pending"), QString()); return; }
  offset_ = offset_ > limit_ ? offset_ - limit_ : 0;
  refresh();
}

void LandController::selectRow(int row) {
  if (row != selected_row_ && row >= 0 && row < rows_.count()) {
    const QString target = rows_.itemCopy(row).item_id;
    if (deferUntilTextSaved([this, target] {
          const int next = rows_.rowForId(target);
          if (next >= 0) selectRow(next);
        })) return;
  }
  if (row != selected_row_ && selectionLocked()) {
    setError(QStringLiteral("land_selection_pending"), QString());
    return;
  }
  if (row != selected_row_ && !batch_state_.isEmpty()) {
    if (batch_adopting_) return;
    cancelBatchGeneration();
  }
  if (row < 0 || row >= rows_.count()) {
    if (selected_row_ < 0) return;
    selected_row_ = -1;
    selected_id_.clear();
    selected_filename_.clear();
    selected_meta_.clear();
    draft_.clear();
    draft_base_.clear();
    text_status_.clear();
    rebuildCopySources();
    emit selectionChanged();
    emit textChanged();
    clearAudio();
    return;
  }
  const LandRowModel::Item item = rows_.itemCopy(row);
  if (!item.family_id.isEmpty() && !expanded_families_.contains(item.family_id)) {
    expanded_families_.insert(item.family_id);
    rebuildDisplayRows();
  }
  if (selected_row_ == row) return;
  if (error_code_ == QLatin1String("land_selection_pending") || air_target_error(category_, error_code_)) clearError();
  // P1.2：换槽不丢编辑——脏草稿按 item_id 收袋，回切恢复（同标注页语义）。
  if (!selected_id_.isEmpty() && draft_ != draft_base_)
    draft_stash_.insert(selected_id_, draft_);
  selected_row_ = row;
  selected_id_ = item.item_id;
  if (category_ == QLatin1String("land")) three_column_selected_items_.insert(group_id_, selected_id_);
  selected_filename_ = item.filename;
  const QString status_key = land_status_key(item.status);
  const QString status_label = toolsWorkflow()
      ? rows_.data(rows_.index(row, 0), LandRowModel::StatusLabelRole).toString()
      : status_key.isEmpty() ? QStringLiteral("—")
                           : (i18n_ ? i18n_->text(status_key) : item.status);
  selected_meta_ = i18n_ ? i18n_->text(QStringLiteral("land.selected_meta"),
                                      {{QStringLiteral("description"), item.description},
                                       {QStringLiteral("status"), status_label}})
                         : item.description;
  // 回切恢复即出袋（与标注页同语义），先 contains 再 take 区分「空串条目」。
  const bool stashed = draft_stash_.contains(item.item_id);
  draft_ = stashed ? draft_stash_.take(item.item_id) : item.text;
  draft_base_ = item.text;
  draft_text_revision_ = item.text_revision;
  text_status_.clear();
  // Match the native workspace: selecting a new slot first stops and clears
  // the previous source. The asynchronous result is never auto-played.
  clearAudio();
  const auto cachedWave = air_waves_.value(selected_id_);
  if (text_of(cachedWave, "state") == QLatin1String("ready")) {
    peaks_path_ = text_of(cachedWave, "path");
    peaks_sha_ = text_of(cachedWave, "sha256");
    audio_duration_ms_ = cachedWave.value(QStringLiteral("duration_ms")).toInt();
    emit audioChanged();
  }
  rebuildCopySources();
  emit selectionChanged();
  emit textChanged();
  loadAudio();
}

void LandController::setTextDraft(const QString& text) {
  if (draft_ == text) return;
  draft_ = text;
  if (draft_ == draft_base_) text_save_error_.clear();
  if (!selectionLocked() && error_code_ == QLatin1String("land_selection_pending")) clearError();
  text_status_.clear();
  emit textChanged();
  if (category_ == QLatin1String("air")) emit selectionChanged();
}

void LandController::saveText() { saveTextInternal(false); }

// At most one navigation runs. A rejected write retains the cell and cancels
// the attempted navigation, including close/open actions. Late callbacks are
// already scoped by project generation; reset also drops this continuation.
bool LandController::deferUntilTextSaved(std::function<void()> action) {
  if (!text_writing_ && !hasUnsavedText()) {
    after_text_saved_ = {};
    return false;
  }
  if (text_save_error_.isEmpty()) {
    after_text_saved_ = std::move(action);
    finishTextNavigation();
  }
  return true;
}

void LandController::finishTextNavigation() {
  if (!after_text_saved_ || text_writing_ || busy_) return;
  if (!text_save_error_.isEmpty()) { after_text_saved_ = {}; return; }
  if (hasUnsavedText()) { saveText(); return; }
  auto action = std::move(after_text_saved_);
  after_text_saved_ = {};
  action();
}

void LandController::retryTextSave() {
  if (text_save_error_.isEmpty() || text_writing_ || busy_) return;
  if (category_ == QLatin1String("land")) {
    // Only an explicit retry adopts the authority returned with a conflict.
    const auto row = rows_.itemCopy(selected_row_);
    draft_base_ = row.text;
    draft_text_revision_ = row.text_revision;
  }
  text_save_error_.clear();
  emit textChanged();
  saveTextInternal(false);
}

void LandController::saveTextInternal(bool then_generate) {
  if (selected_id_.isEmpty() || !text_save_error_.isEmpty()) return;
  if (text_writing_) {
    save_requested_again_ = true;
    pending_generate_ = pending_generate_ || then_generate;
    return;
  }
  if (busy_) return;
  if (!canSaveText()) {
    // 没有脏文本：要生成就直接提交，不必假装保存了一次。
    if (then_generate) generateAudio();
    return;
  }
  pending_generate_ = then_generate;
  text_writing_ = true;
  busy_ = true;
  emit stateChanged();
  const QString item_id = selected_id_;
  const QString text = draft_;
  const auto speaker = note_speaker_id_;
  const auto source = rows_.itemCopy(selected_row_).source_speaker_id;
  QVariantMap change{{"item_id", item_id}, {"text", text}, {"expected_text_revision", draft_text_revision_}};
  if (category_ == QLatin1String("land")) {
    change.insert("expected_revision", revision_);
    change.insert("expected_text", draft_base_);
    change.insert("expected_source_speaker_id", source);
    if (!speaker.isEmpty()) change.insert("speaker_id", speaker);
    if (!language_.isEmpty()) change.insert("language", language_);
  }
  request(QStringLiteral("land.text.set"), change,
          [this, item_id, text, speaker, source](bool ok, const QVariantMap& payload, const QString& code,
                                                const QVariantMap& params) {
            text_writing_ = false;
            busy_ = false;
            const bool again = save_requested_again_;
            save_requested_again_ = false;
            const bool same = item_id == selected_id_ && speaker == note_speaker_id_
                && source == rows_.itemCopy(selected_row_).source_speaker_id;
            if (!ok || !same) {
              after_text_saved_ = {};
              pending_generate_ = false;
              queued_lyrics_ = false;
              queued_lyrics_request_.clear();
              emit lyricsChanged();
              if (!same || code == QLatin1String("land_revision_stale") || code == QLatin1String("air_revision_stale")
                  || code == QLatin1String("air_slot_changed")) {
                const auto current = params.value("item").toMap();
                if (same && code == QLatin1String("air_slot_changed"))
                  draft_text_revision_ = current.value("text_revision").toInt();
                else if (same && code == QLatin1String("air_revision_stale"))
                  adoptRevision(params.value("current"));
                else if (same && text_of(current, "item_id") == item_id
                         && text_of(current, "source_speaker_id") == source) {
                  const auto row = rows_.itemCopy(selected_row_);
                  rows_.patchText(item_id, text_of(current, "text"), row.status,
                                  row.ready, current.value("text_revision").toInt());
                }
                text_save_error_ = i18n_ ? i18n_->text(QStringLiteral("workbench.text.conflict")) : code;
              } else {
                text_save_error_ = i18n_ ? i18n_->message(code, params) : code;
              }
              emit textChanged();
              emit stateChanged();
              emit textWriteFinished(false);
              return;
            }
            clearError();
            adoptRevision(payload.value(QStringLiteral("revision")));
            const QVariantMap item = payload.value(QStringLiteral("item")).toMap();
            const auto row = rows_.itemCopy(selected_row_);
            draft_text_revision_ = item.value("text_revision").toInt();
            draft_base_ = text;
            rows_.patchText(item_id, text, item.value("status", row.status).toString(),
                            item.value("ready", row.ready).toBool(), draft_text_revision_);
            if (draft_stash_.value(item_id) == text) draft_stash_.remove(item_id);
            text_status_ = !hasUnsavedText() && i18n_ ? i18n_->text(QStringLiteral("land.text.saved")) : QString();
            emit textChanged();
            emit stateChanged();
            if (category_ == QLatin1String("air")) emit selectionChanged();
            // An additional save/blur can arrive while the first write is in flight.
            // Never save on each keystroke or continue a failed write.
            if (hasUnsavedText() && (again || pending_generate_ || queued_lyrics_ || after_text_saved_)) {
              saveTextInternal(pending_generate_);
              return;
            }
            emit textWriteFinished(true);
            if (queued_lyrics_) {
              const auto options = queued_lyrics_request_;
              queued_lyrics_ = false;
              queued_lyrics_request_.clear();
              submitLyricsExport(options);
            }
            if (pending_generate_) {
              pending_generate_ = false;
              if (!generationContextCurrent() || selected_id_ != item_id) return;
              generateAudio();
            }
          });
}

QString LandController::resolvedLyricsPath(const QString& path) const {
  const QString local = local_path(path);
  if (!local.isEmpty()) return local;
  if (!lyrics_path_.isEmpty()) return lyrics_path_;
  return lyrics_default_path_;
}

QString LandController::lyricsExportName() const {
  return QFileInfo(lyricsExportPath()).fileName();
}

void LandController::exportLyrics(const QString& path) {
  const QString target = resolvedLyricsPath(path);
  if (target.isEmpty()) { setError(QStringLiteral("bad_params"), QStringLiteral("path")); return; }
  submitLyricsExport({{QStringLiteral("path"), target}});
}

void LandController::saveLyricsPreset(const QString& name) {
  if (lyricsBusy()) return;
  clearLyricsPresetError();
  submitLyricsExport({{QStringLiteral("preset_name"), name}});
}

QString LandController::beginLyricsPreset() {
  clearLyricsPresetError();
  const QString name = QFileInfo(resolvedLyricsPath({})).completeBaseName();
  return i18n_ ? i18n_->text(QStringLiteral("workbench.lyrics.copy_name"),
                            {{QStringLiteral("name"), name}}) : name;
}

void LandController::clearLyricsPresetError() {
  if (lyrics_preset_error_.isEmpty()) return;
  lyrics_preset_error_.clear();
  emit lyricsChanged();
}

void LandController::refreshLyricsPresets() {
  if (!has_session_) return;
  const auto language = language_;
  request(QStringLiteral("land.lyrics.presets"), {},
          [this, language](bool ok, const QVariantMap& result, const QString& code, const QVariantMap& params) {
            if (language != language_) return;
            lyrics_presets_ = ok ? result.value(QStringLiteral("presets")).toList() : QVariantList{};
            if (!ok) setError(code, text_of(params, "detail"));
            emit lyricsChanged();
          });
}

void LandController::beginLyricsPicker() {
  if (!has_session_ || !canFocusTextRow() || text_writing_) return;
  picker_visible_ = picker_loading_ = true;
  restore_pending_ = switch_confirm_ = false;
  picker_rows_.clear();
  picker_preview_.clear();
  picker_id_.clear();
  picker_name_.clear();
  picker_error_.clear();
  const int sequence = ++picker_sequence_;
  emit lyricsChanged();
  request(QStringLiteral("land.lyrics.selection.list"), {},
          [this, sequence](bool ok, const QVariantMap& result, const QString& code,
                           const QVariantMap& params) {
            if (sequence != picker_sequence_ || !picker_visible_) return;
            picker_loading_ = false;
            if (!ok) {
              picker_error_ = i18n_ ? i18n_->message(code, params) : code;
              emit lyricsChanged();
              return;
            }
            picker_rows_ = result.value(QStringLiteral("presets")).toList();
            current_lyrics_ = result.value(QStringLiteral("current")).toMap();
            remembered_preset_ = result.value(QStringLiteral("remembered_id")).toString();
            QString selected;
            const QString current = current_lyrics_.value(QStringLiteral("id")).toString();
            for (const auto& raw : picker_rows_) {
              const QString id = raw.toMap().value(QStringLiteral("id")).toString();
              if (selected.isEmpty() || id == remembered_preset_) selected = id;
              if (id == current) { selected = id; break; }
            }
            emit lyricsChanged();
            if (!selected.isEmpty()) selectLyricsPreset(selected);
          });
}

void LandController::selectLyricsPreset(const QString& id) {
  if (!picker_visible_ || lyrics_busy_ || id.isEmpty()) return;
  picker_id_ = id;
  picker_name_.clear();
  picker_preview_.clear();
  picker_error_.clear();
  picker_remember_ = id == remembered_preset_;
  picker_loading_ = true;
  const int sequence = ++picker_sequence_;
  emit lyricsChanged();
  request(QStringLiteral("land.lyrics.selection.preview"), {{QStringLiteral("id"), id}},
          [this, sequence](bool ok, const QVariantMap& result, const QString& code,
                           const QVariantMap& params) {
            if (sequence != picker_sequence_ || !picker_visible_) return;
            picker_loading_ = false;
            if (ok) {
              picker_preview_ = result.value(QStringLiteral("rows")).toList();
              picker_name_ = result.value(QStringLiteral("name")).toString();
            } else {
              picker_error_ = i18n_ ? i18n_->message(code, params) : code;
            }
            emit lyricsChanged();
          });
}

void LandController::setLyricsPickerRemember(bool remember) {
  if (lyrics_busy_ || picker_remember_ == remember) return;
  picker_remember_ = remember;
  emit lyricsChanged();
}

void LandController::openSelectedLyricsPreset() {
  if (!picker_visible_ || picker_loading_ || lyrics_busy_ || picker_id_.isEmpty()
      || !picker_error_.isEmpty()) return;
  restore_pending_ = false;
  if (hasUnsavedText()) {
    switch_confirm_ = true;
    emit lyricsChanged();
    return;
  }
  confirmLyricsSwitch();
}

void LandController::cancelLyricsPicker() {
  if (lyrics_busy_) return;
  ++picker_sequence_;
  picker_visible_ = picker_loading_ = switch_confirm_ = false;
  emit lyricsChanged();
}

void LandController::beginRestoreLyrics() {
  if (!has_session_ || !canFocusTextRow() || text_writing_) return;
  picker_error_.clear();
  restore_pending_ = switch_confirm_ = true;
  emit lyricsChanged();
}

void LandController::cancelLyricsSwitch() {
  if (lyrics_busy_) return;
  switch_confirm_ = restore_pending_ = false;
  emit lyricsChanged();
}

void LandController::confirmLyricsSwitch() {
  if (lyrics_busy_ || text_writing_) return;
  if (restore_pending_) {
    applyLyricsSelection(QStringLiteral("restore"), {});
  } else if (picker_visible_ && !picker_loading_ && !picker_id_.isEmpty()
             && picker_error_.isEmpty()) {
    applyLyricsSelection(QStringLiteral("open"),
                         {{QStringLiteral("id"), picker_id_},
                          {QStringLiteral("remember"), picker_remember_}});
  }
}

void LandController::applyLyricsSelection(const QString& operation, const QVariantMap& options) {
  auto payload = options;
  payload.insert(QStringLiteral("expected_revision"), revision_);
  lyrics_busy_ = true;
  picker_error_.clear();
  emit lyricsChanged();
  request(QStringLiteral("land.lyrics.selection.") + operation, payload,
          [this, operation](bool ok, const QVariantMap& result, const QString& code,
                            const QVariantMap& params) {
            if (!ok) {
              lyrics_busy_ = false;
              picker_error_ = i18n_ ? i18n_->message(code, params) : code;
              emit lyricsChanged();
              return;
            }
            current_lyrics_ = result.value(QStringLiteral("current")).toMap();
            remembered_preset_ = result.value(QStringLiteral("remembered_id")).toString();
            // Keep the modal focus until the new row text has reached its binding.
            lyrics_selection_refresh_ = true;
            // Discard the text buffer only after both the table and preference commit.
            draft_ = draft_base_;
            text_save_error_.clear();
            lyrics_status_ = i18n_ ? i18n_->text(operation == QLatin1String("restore")
                ? QStringLiteral("lyrics.selection.restored")
                : QStringLiteral("lyrics.selection.opened")) : QString();
            emit lyricsChanged();
            emit textChanged();
            loadPage(false);
          });
}

void LandController::enterLyricsSelection() {
  if (!active_ || !lyrics_entry_pending_) return;
  if (category_ == QLatin1String("land") && !land_scope_confirmed_) return;
  lyrics_entry_pending_ = false;
  if (hasUnsavedText() || text_writing_ || audio_selection_) return;
  lyrics_busy_ = true;
  emit lyricsChanged();
  request(QStringLiteral("land.lyrics.selection.enter"),
          {{QStringLiteral("expected_revision"), revision_}},
          [this](bool ok, const QVariantMap& result, const QString& code,
                 const QVariantMap& params) {
            lyrics_busy_ = false;
            if (!ok) {
              lyrics_status_ = i18n_ ? i18n_->message(code, params) : code;
            } else {
              current_lyrics_ = result.value(QStringLiteral("current")).toMap();
              remembered_preset_ = result.value(QStringLiteral("remembered_id")).toString();
              const QString warning = result.value(QStringLiteral("warning_code")).toString();
              if (!warning.isEmpty()) {
                lyrics_status_ = i18n_ ? i18n_->text(QStringLiteral("lyrics.selection.default_unavailable"))
                                      : warning;
                const QString detail = result.value(QStringLiteral("detail")).toString();
                if (!detail.isEmpty()) lyrics_status_ += QStringLiteral("\n") + detail;
              } else if (result.value(QStringLiteral("applied")).toBool()) {
                lyrics_status_ = i18n_ ? i18n_->text(QStringLiteral("lyrics.selection.entered")) : QString();
                if (active_) loadPage(false);
              }
            }
            emit lyricsChanged();
          });
}

void LandController::submitLyricsExport(QVariantMap options) {
  if (lyrics_busy_ || !text_save_error_.isEmpty()) return;
  if (text_writing_ || hasUnsavedText()) {
    queued_lyrics_ = true;
    queued_lyrics_request_ = options;
    emit lyricsChanged();
    if (!text_writing_) saveTextInternal(false);
    return;
  }
  const bool preset = options.contains(QStringLiteral("preset_name"));
  lyrics_busy_ = true;
  lyrics_status_.clear();
  clearError();
  emit lyricsChanged();
  request(QStringLiteral("land.lyrics.export"), options,
          [this, preset, options](bool ok, const QVariantMap& payload, const QString& code, const QVariantMap& params) {
            lyrics_busy_ = false;
            if (!ok) {
              setError(code, text_of(params, "detail"));
              if (preset) lyrics_preset_error_ = i18n_ ? i18n_->message(code, params) : code;
              emit lyricsChanged();
              return;
            }
            const QString target = payload.value(QStringLiteral("path")).toString();
            if (payload.value(QStringLiteral("exists")).toBool()) {
              // A named copy must never enter the ordinary file overwrite flow,
              // including replies from an older service process.
              if (preset) {
                lyrics_preset_error_ = i18n_ ? i18n_->message(QStringLiteral("lyrics_preset_exists"), {})
                                            : QStringLiteral("lyrics_preset_exists");
                emit lyricsChanged();
                return;
              }
              pending_export_path_ = target;
              pending_export_sha_ = payload.value(QStringLiteral("path_sha256")).toString();
              pending_lyrics_request_ = options;
              lyrics_confirm_visible_ = true;
              emit lyricsChanged();
              return;
            }
            if (!preset) lyrics_path_ = target;
            adoptRevision(payload.value(QStringLiteral("revision")));
            const bool registered = payload.value(QStringLiteral("registered")).toBool();
            const auto statusKey = registered ? QStringLiteral("land.lyrics.saved")
                                              : QStringLiteral("land.lyrics.saved_unregistered");
            lyrics_status_ = i18n_ ? i18n_->text(statusKey, {{QStringLiteral("path"), target}}) : target;
            emit lyricsChanged();
            emit stateChanged();
            if (preset && registered) {
              refreshLyricsPresets();
              emit lyricsPresetAccepted();
            }
          });
}

void LandController::confirmLyricsOverwrite() {
  if (!lyrics_confirm_visible_ || lyrics_busy_) return;
  auto options = pending_lyrics_request_;
  options.insert(QStringLiteral("overwrite"), true);
  options.insert(QStringLiteral("expected_sha256"), pending_export_sha_);
  cancelLyrics();
  submitLyricsExport(options);
}

void LandController::cancelLyrics() {
  lyrics_confirm_visible_ = false;
  pending_lyrics_request_.clear();
  pending_export_path_.clear();
  pending_export_sha_.clear();
  lyrics_preview_visible_ = false;
  preview_path_.clear();
  preview_sha_.clear();
  preview_counts_.clear();
  emit lyricsChanged();
}

void LandController::previewLyrics(const QString& path) {
  if (lyrics_busy_) return;
  const QString target = local_path(path);
  if (target.isEmpty()) return;
  lyrics_busy_ = true;
  lyrics_status_.clear();
  emit lyricsChanged();
  request(QStringLiteral("land.lyrics.preview"), {{QStringLiteral("path"), target}},
          [this, target](bool ok, const QVariantMap& payload, const QString& code,
                         const QVariantMap& params) {
            lyrics_busy_ = false;
            if (!ok) {
              setError(code, text_of(params, "detail"));
              emit lyricsChanged();
              return;
            }
            clearError();
            const int changed = payload.value(QStringLiteral("changed")).toInt();
            if (changed == 0) {
              lyrics_preview_visible_ = false;
              lyrics_status_ =
                  i18n_ ? i18n_->text(QStringLiteral("land.lyrics.same")) : QString();
              lyrics_status_ += landSpeakerImportWarning(payload);
              emit lyricsChanged();
              return;
            }
            preview_path_ = target;
            preview_sha_ = payload.value(QStringLiteral("path_sha256")).toString();
            preview_revision_ = payload.value(QStringLiteral("revision"));
            preview_counts_ = payload.value(QStringLiteral("import_counts")).toMap();
            preview_counts_.insert(QStringLiteral("speaker_warning"), landSpeakerImportWarning(payload));
            preview_counts_.insert(QStringLiteral("count"), changed);
            lyrics_preview_visible_ = true;
            emit lyricsChanged();
          });
}

void LandController::adoptLyrics() {
  if (!canAdoptLyrics()) return;
  lyrics_busy_ = true;
  emit lyricsChanged();
  request(QStringLiteral("land.lyrics.adopt"),
          {{QStringLiteral("path"), preview_path_},
           {QStringLiteral("expected_revision"), preview_revision_},
           {QStringLiteral("expected_sha256"), preview_sha_}},
          [this](bool ok, const QVariantMap& payload, const QString& code,
                 const QVariantMap& params) {
            lyrics_busy_ = false;
            if (!ok) {
              setError(code, text_of(params, "detail"));
              if (code == QLatin1String("land_revision_stale")
                  || code == QLatin1String("land_lyrics_stale")
                  || code == QLatin1String("air_revision_stale")
                  || code == QLatin1String("air_lyrics_stale")) {
                // 表或项目已变：关掉确认条，让用户重新预览，别拿旧差异继续写。
                lyrics_preview_visible_ = false;
                preview_counts_.clear();
                refresh();
              }
              emit lyricsChanged();
              return;
            }
            clearError();
            auto counts = payload.value(QStringLiteral("import_counts")).toMap();
            counts.insert(QStringLiteral("count"), payload.value(QStringLiteral("changed")));
            const bool has_notes = counts.value(QStringLiteral("notes_written")).toInt() > 0;
            lyrics_status_ = i18n_ ? i18n_->text(has_notes ? QStringLiteral("land.lyrics.adopted_notes")
                                                           : QStringLiteral("land.lyrics.adopted"), counts)
                                   : QString();
            lyrics_status_ += landSpeakerImportWarning(payload);
            lyrics_preview_visible_ = false;
            preview_counts_.clear();
            emit lyricsChanged();
            // 整表采用后正文全变：重取当前页与选中行基线。
            draft_ = draft_base_;
            loadPage(false);
          });
}

PlaybackController* LandController::player() {
  if (!player_) player_ = new PlaybackController(this);
  return player_;
}

QString LandController::audioStateLabel() const {
  if (client_ && client_->patchProject() && audioDirectoryPreview() && audio_state_ == QLatin1String("ready"))
    return tr("只读预览");
  if (!has_audio_) return i18n_ ? i18n_->text(QStringLiteral("land.audio.none")) : QString();
  if (!i18n_) return audio_state_;
  if (audio_state_ == QLatin1String("ready")) return i18n_->text(QStringLiteral("land.audio.ready"));
  if (audio_state_ == QLatin1String("preparing") || audio_state_ == QLatin1String("checking")) {
    return i18n_->text(QStringLiteral("land.audio.preparing"));
  }
  if (audio_state_ == QLatin1String("needs_manual")) {
    return i18n_->text(QStringLiteral("land.audio.needs_manual"));
  }
  if (audio_state_ == QLatin1String("error")) return i18n_->text(QStringLiteral("land.audio.failed"));
  if (audio_state_ == QLatin1String("missing")) return i18n_->text(QStringLiteral("land.audio.missing"));
  if (audio_state_ == QLatin1String("outdated")) {
    return i18n_->text(QStringLiteral("land.audio.outdated"));
  }
  return i18n_->text(QStringLiteral("land.audio.pending"));
}

QString LandController::audioDurationLabel() const {
  if (!has_audio_ || audio_duration_ms_ <= 0) return QString();
  return format_ms(audio_duration_ms_);
}

QString LandController::audioFormatLabel() const {
  if (audio_state_ != QLatin1String("ready") || audio_sample_rate_ <= 0 || audio_channels_ <= 0)
    return {};
  QStringList parts{QFileInfo(audio_path_).suffix().toUpper(), QStringLiteral("%1 kHz").arg(audio_sample_rate_ / 1000.0)};
  if (audio_bit_depth_ > 0) parts.append(QStringLiteral("%1 bit").arg(audio_bit_depth_));
  if (i18n_ && audio_channels_ <= 2)
    parts.append(i18n_->text(audio_channels_ == 1 ? QStringLiteral("project.audio_settings.mono")
                                                  : QStringLiteral("project.audio_settings.stereo")));
  parts.append(QStringLiteral("%1 s").arg(audio_duration_ms_ / 1000.0, 0, 'f', 2));
  return parts.join(QStringLiteral(" · "));
}

QString LandController::audioSourceLabel() const {
  if (!i18n_ || !has_audio_) return QString();
  if (client_ && client_->patchProject() && audioDirectoryPreview()) return tr("更新来源");
  if (audio_source_ == QLatin1String("track")) {
    return i18n_->text(QStringLiteral("land.audio.source.track"));
  }
  if (audio_source_ == QLatin1String("export") || audioDirectoryPreview()) {
    return i18n_->text(QStringLiteral("land.audio.source.export"));
  }
  if (audio_source_ == QLatin1String("source")) {
    return i18n_->text(QStringLiteral("land.audio.source.raw"));
  }
  return QString();
}

QString LandController::audioErrorLabel() const {
  if (audio_error_code_.isEmpty()) return QString();
  return i18n_ ? i18n_->message(audio_error_code_,
                                {{QStringLiteral("detail"), audio_error_detail_}})
               : audio_error_code_;
}

void LandController::clearAudio() {
  audio_sample_rate_ = audio_channels_ = audio_bit_depth_ = 0;
  wave_key_.clear();
  normalization_.clear();
  invalidatePlaybackCheck();
  ++audio_seq_;
  preview_gain_db_.reset();
  saved_gain_db_ = 0;
  delivery_path_.clear();
  has_audio_ = false;
  audio_state_.clear();
  audio_detail_.clear();
  audio_source_.clear();
  audio_path_.clear();
  playback_sha_.clear();
  playback_track_.clear();
  audio_error_code_.clear();
  audio_error_detail_.clear();
  peaks_path_.clear();
  peaks_sha_.clear();
  audio_duration_ms_ = 0;
  audio_can_undo_ = false;
  audio_can_redo_ = false;
  audio_identity_.clear();
  audio_owner_.clear();
  preparation_id_.clear();
  auto_recovery_id_.clear();
  manual_auto_pending_ = false;
  if (player_) player_->clear();
  emit trackGainChanged();
  emit audioChanged();
}

void LandController::loadAudio() {
  if (!client_ || !has_session_ || selected_id_.isEmpty()) {
    clearAudio();
    return;
  }
  const int seq = ++audio_seq_;
  request(QStringLiteral("land.audio.get"), {{QStringLiteral("item_id"), selected_id_}},
          [this, seq, prior = revision_](bool ok, const QVariantMap& payload, const QString& code,
                      const QVariantMap& params) {
            if (seq != audio_seq_) return;
            if (!ok) {
              invalidatePlaybackCheck();
              audio_error_code_ = code;
              audio_error_detail_ = text_of(params, "detail");
              audio_state_ = QStringLiteral("error");
              if (category_ == QLatin1String("land"))
                setAirRowWave(selected_id_, {{QStringLiteral("state"), audio_state_},
                                             {QStringLiteral("detail"), audioErrorLabel()}});
              audio_identity_.clear();
              audio_owner_.clear();
              preparation_id_.clear();
              audio_detail_ = audio_error_detail_;
              audio_source_.clear();
              audio_path_.clear();
              playback_sha_.clear();
              playback_track_.clear();
              peaks_path_.clear();
              peaks_sha_.clear();
              audio_duration_ms_ = 0;
              audio_can_undo_ = audio_can_redo_ = false;
              if (player_) player_->clear();
              emit audioChanged();
              return;
            }
            audio_error_code_.clear();
            audio_error_detail_.clear();
            if (category_ == QLatin1String("air") && revision_ == prior
                && text_of(payload, "item_id") == selected_id_ && !text_of(payload, "revision").isEmpty()) {
              adoptRevision(payload.value("revision"));
              if (payload.value("has_audio").toBool() && !text_of(payload, "audio_id").isEmpty())
                rows_.patchAudioId(selected_id_, text_of(payload, "audio_id"));
            }
            wave_key_ = text_of(payload, "wave_key");
            if (waitingForSamePlayback(payload)) return;
            applyAudio(payload);
          });
}

bool LandController::samePlaybackSource(const QVariantMap& payload) const {
  return audio_state_ == QLatin1String("ready") && text_of(payload, "state") == audio_state_
      && !playback_sha_.isEmpty() && text_of(payload, "playback_sha256") == playback_sha_
      && text_of(payload, "audio_path") == audio_path_
      && text_of(payload, "preparation_id") == preparation_id_
      && payload.value(QStringLiteral("source_identity")).toMap() == audio_identity_
      && playback_track(payload) == playback_track_;
}

bool LandController::waitingForSamePlayback(const QVariantMap& payload) const {
  return audio_state_ == QLatin1String("ready") && !audio_path_.isEmpty()
      && text_of(payload, "state") == QLatin1String("pending")
      && text_of(payload, "preparation_id") == preparation_id_
      && payload.value(QStringLiteral("source_identity")).toMap() == audio_identity_
      && playback_track(payload) == playback_track_;
}

void LandController::applyAudio(const QVariantMap& payload) {
  // Completion and export notifications can re-read the selected row while a
  // play request is awaiting verification. Preserve its transport for the
  // same verified revision; changing the source still cancels the old intent.
  const bool same_source = samePlaybackSource(payload);
  wave_key_ = text_of(payload, "wave_key");
  normalization_ = payload.value(QStringLiteral("normalization")).toMap();
  const auto track = playback_track(payload);
  const auto identity = payload.value(QStringLiteral("source_identity")).toMap();
  if (audioBaseId() != text_of(track, "base_id")
      || text_of(identity, "audio_id") != text_of(audio_identity_, "audio_id")) {
    preview_gain_db_.reset();
  }
  const auto fullTrack = payload.value(QStringLiteral("track")).toMap();
  saved_gain_db_ = fullTrack.value(QStringLiteral("gain_db")).toDouble();
  delivery_path_ = text_of(fullTrack, "delivery_path");
  if (!same_source && text_of(payload, "state") == QLatin1String("ready")
      && payload.value(QStringLiteral("source_identity")).toMap().value(QStringLiteral("task_id")).toString() == generation_task_
      && !generation_task_.isEmpty())
    std::fprintf(stderr, "[production_timing] event=playable epoch_ms=%lld task_id=%s item_id=%s\n",
        QDateTime::currentMSecsSinceEpoch(), generation_task_.toUtf8().constData(), selected_id_.toUtf8().constData());
  if (!same_source) invalidatePlaybackCheck();
  audio_identity_ = identity;
  if (category_ == QLatin1String("air") && !toolsWorkflow() && payload.contains(QStringLiteral("manual_recovery"))) {
    const auto recovery = payload.value(QStringLiteral("manual_recovery")).toMap();
    rows_.patchRecovery(selected_id_, recovery);
    display_rows_.patchRecovery(selected_id_, recovery);
  }
  audio_owner_ = text_of(payload, "speaker_id");
  preparation_id_ = text_of(payload, "preparation_id");
  has_audio_ = payload.value(QStringLiteral("has_audio")).toBool();
  audio_state_ = text_of(payload, "state");
  audio_detail_ = text_of(payload, "detail");
  audio_source_ = text_of(payload, "audio_source");
  audio_path_ = text_of(payload, "audio_path");
  playback_sha_ = text_of(payload, "playback_sha256");
  auto peaks = payload.value(QStringLiteral("peaks")).toMap();
  audio_duration_ms_ = payload.value(QStringLiteral("duration_ms")).toInt();
  audio_sample_rate_ = payload.value(QStringLiteral("sample_rate")).toInt();
  audio_channels_ = payload.value(QStringLiteral("channels")).toInt();
  audio_bit_depth_ = payload.value(QStringLiteral("bits_per_sample")).toInt();
  if (peaks.isEmpty() && audio_state_ == QLatin1String("pending") && !wave_key_.isEmpty()
      && !client_->patchProject()) {
    const auto cached = air_waves_.value(selected_id_);
    if (text_of(cached, "state") == QLatin1String("ready")) {
      peaks = cached;
      audio_duration_ms_ = cached.value(QStringLiteral("duration_ms")).toInt();
    }
  }
  peaks_path_ = text_of(peaks, "path");
  peaks_sha_ = text_of(peaks, "sha256");
  if (qEnvironmentVariableIsSet("VOCALIS_PLAYBACK_TRACE") && !same_source)
    std::fprintf(stderr, "[playback] event=track item=%s task=%s path=%s sha=%s peaks=%s peaks_sha=%s\n",
        selected_id_.toUtf8().constData(), audio_identity_.value(QStringLiteral("task_id")).toString().toUtf8().constData(),
        audio_path_.toUtf8().constData(), playback_sha_.toUtf8().constData(),
        peaks_path_.toUtf8().constData(), peaks_sha_.toUtf8().constData());
  playback_track_ = track;
  audio_can_undo_ = track.value(QStringLiteral("can_undo")).toBool();
  audio_can_redo_ = track.value(QStringLiteral("can_redo")).toBool();
  if (category_ == QLatin1String("land")
      && (audio_state_ != QLatin1String("pending") || peaks.isEmpty())) setAirWaveResult(selected_id_, payload);
  if (player_ && (!same_source || !player_->ready() || player_->currentItemId() != selected_id_)) {
    if (!audio_path_.isEmpty()) {
      loadPlaybackSource();
    } else {
      player_->clear();
    }
  } else if (player_ && hasGainTrack()) {
    player_->setTrackGainDb(trackGainDb());
  }
  emit trackGainChanged();
  emit audioChanged();
  if (manual_auto_pending_ && canManualRecovery()) {
    const QString key = preparation_id_ + QLatin1Char('|')
        + audio_identity_.value(QStringLiteral("audio_id")).toString() + QLatin1Char('|')
        + audio_identity_.value(QStringLiteral("sha256")).toString();
    manual_auto_pending_ = false;
    if (!manual_shown_.contains(key)) {
      manual_shown_.insert(key);
      openManualRecovery();
    }
  }
}

bool LandController::canManualRecovery() const {
  if (!active_ || selectionLocked()) return false;
  const auto recovery = rows_.itemCopy(selected_row_).manual_recovery;
  if (!text_of(recovery, "failure_id").isEmpty() && !text_of(recovery, "speaker_id").isEmpty()) return true;
  return has_audio_ && audio_state_ == QLatin1String("needs_manual")
      && !audio_owner_.isEmpty() && !audio_identity_.isEmpty();
}

bool LandController::canRetryAudio() const {
  return active_ && has_audio_ && audio_state_ == QLatin1String("error")
      && !preparation_id_.isEmpty() && !audio_identity_.isEmpty()
      && playback_track_.value(QStringLiteral("base_id")).toString().isEmpty()
      && !selectionLocked();
}

void LandController::openManualRecovery() {
  if (!client_ || !canManualRecovery()) return;
  const auto recovery = rows_.itemCopy(selected_row_).manual_recovery;
  const QString failure = text_of(recovery, "failure_id");
  QVariantMap context{
      {QStringLiteral("project_id"), client_->openedProjectId()},
      {QStringLiteral("project_path"), client_->openedPath()},
      {QStringLiteral("speaker_id"), failure.isEmpty() ? audio_owner_ : text_of(recovery, "speaker_id")},
      {QStringLiteral("scope"), category_},
      {QStringLiteral("language"), category_ == QLatin1String("air") ? language_ : QString()},
      {QStringLiteral("item_id"), selected_id_}};
  if (!failure.isEmpty()) context.insert(QStringLiteral("failure_ids"), QVariantList{failure});
  emit manualPreparationRequested(context);
}

void LandController::openAirRowRecovery(const QString& itemId, const QString& failureId) {
  if (!active_ || category_ != QLatin1String("air") || toolsWorkflow() || failureId.isEmpty()) return;
  if (deferUntilTextSaved([this, itemId, failureId] { openAirRowRecovery(itemId, failureId); })) return;
  if (selectionLocked()) return;
  const int row = rows_.rowForId(itemId);
  if (row < 0 || text_of(rows_.itemCopy(row).manual_recovery, "failure_id") != failureId) {
    setError(QStringLiteral("tools_manual_context_stale"), {});
    return;
  }
  if (display_rows_.rowForId(itemId) < 0) {
    if (!query_.isEmpty()) setQuery({});
    if (display_rows_.rowForId(itemId) < 0) setAudioFilter(QStringLiteral("all"));
  }
  selectRow(row);
  if (selected_id_ != itemId) return;
  emit airRecoveryLocated(display_rows_.rowForId(itemId));
  openManualRecovery();
}

void LandController::adoptManualReady(const QVariantMap& identity) {
  if (!client_ || !active_ || selectionLocked()
      || text_of(identity, "project_id") != client_->openedProjectId()
      || QDir::cleanPath(text_of(identity, "project_path")).compare(
          QDir::cleanPath(client_->openedPath()), Qt::CaseInsensitive) != 0
      || text_of(identity, "scope") != category_
      || text_of(identity, "item_id") != selected_id_
      || (category_ == QLatin1String("air") && text_of(identity, "language") != language_)) return;
  const auto recovery = rows_.itemCopy(selected_row_).manual_recovery;
  const bool matches_candidate = !text_of(recovery, "failure_id").isEmpty()
      && text_of(identity, "failure_id") == text_of(recovery, "failure_id")
      && text_of(identity, "speaker_id") == text_of(recovery, "speaker_id")
      && identity.value(QStringLiteral("source_identity")).toMap() == recovery.value(QStringLiteral("source_identity")).toMap();
  if (!matches_candidate && (text_of(identity, "speaker_id") != audio_owner_
      || identity.value(QStringLiteral("source_identity")).toMap() != audio_identity_)) return;
  // Confirmation has already sealed the immutable base. Only reread it.
  manual_auto_pending_ = false;
  completion_refresh_pending_ = true;
  scheduleCompletionSync();
}

void LandController::retryAudio() {
  if (!canRetryAudio()) return;
  QVariantMap target;
  if (category_ == QLatin1String("air")) {
    if (!takeAirTarget(selected_id_, target)) return;
  } else {
    target = {{"item_id", selected_id_}, {"expected_revision", revision_}};
  }
  audio_busy_ = true;
  emit audioChanged();
  request(QStringLiteral("land.audio.retry"), target,
      [this](bool ok, const QVariantMap&, const QString& code, const QVariantMap& params) {
        audio_busy_ = false;
        if (!ok) { setError(code, text_of(params, "detail")); emit audioChanged(); return; }
        clearError();
        loadAudio();
      });
}

void LandController::clearRowWaves() {
  thumbnail_timer_.stop();
  thumbnail_last_ = -1;
  thumbnails_in_flight_ = false;
  if (air_waves_.isEmpty()) return;
  air_waves_.clear();
  if (category_ == QLatin1String("land")) emit threeColumnWavesChanged();
}

void LandController::setAirRowWave(const QString& id, const QVariantMap& wave) {
  if (id.isEmpty()) return;
  const bool changed = air_waves_.value(id) != wave;
  if (wave.isEmpty()) air_waves_.remove(id);
  else air_waves_.insert(id, wave);
  if (wave.isEmpty() && active_) thumbnail_timer_.start();
  display_rows_.patchWave(id, wave);
  three_column_slots_.patchWave(id, wave);
  if (changed && category_ == QLatin1String("land")) emit threeColumnWavesChanged();
}

void LandController::setAirWaveResult(const QString& id, const QVariantMap& payload) {
  QVariantMap wave = payload.value(QStringLiteral("peaks")).toMap();
  wave.insert(QStringLiteral("state"), text_of(payload, "state"));
  wave.insert(QStringLiteral("wave_key"), text_of(payload, "wave_key"));
  wave.insert(QStringLiteral("detail"), text_of(payload, "detail"));
  wave.insert(QStringLiteral("directory_preview"), text_of(payload, "audio_source") == QLatin1String("directory_preview"));
  wave.insert(QStringLiteral("duration_ms"), payload.value(QStringLiteral("duration_ms")));
  setAirRowWave(id, wave);
}

void LandController::requestAirRowWave(const QString& id) {
  if (!active_ || !has_session_
      || id == selected_id_ || air_waves_.contains(id)) return;
  const int row = rows_.rowForId(id);
  if (row < 0 || (!rows_.itemCopy(row).has_audio && !directoryTrackRevisions().contains(id))) return;
  // Only instantiated visible cells ask. Keep thumbnail reads out of the
  // selected track/player and discard replies invalidated by a newer source.
  const auto ticket = QVariant::fromValue(++next_wave_request_);
  setAirRowWave(id, {{QStringLiteral("ticket"), ticket}, {QStringLiteral("state"), QStringLiteral("loading")}});
  request(QStringLiteral("land.audio.get"), {{QStringLiteral("item_id"), id}},
      [this, id, ticket](bool ok, const QVariantMap& payload, const QString& code, const QVariantMap& params) {
        if (!active_ || air_waves_.value(id).value(QStringLiteral("ticket")) != ticket) return;
        if (ok) setAirWaveResult(id, payload);
        else setAirRowWave(id, {{QStringLiteral("state"), QStringLiteral("error")},
                                {QStringLiteral("detail"), i18n_ ? i18n_->message(code, params) : code}});
      });
}

QVariantMap LandController::deskSlot(const QString& itemId, bool source) const {
  if (!active_ || itemId.isEmpty()) return {};
  const int index = rows_.rowForId(itemId);
  if (index < 0) return {};
  const auto row = rows_.itemCopy(index);
  QVariantMap result{{"category", category_}, {"language", language_}, {"item_id", itemId},
                     {"filename", row.filename}};
  if (!source) {
    if (!toolsWorkflow() && inference_) result.insert("speaker_id", inference_->productionSpeakerId());
    return result;
  }
  if (itemId == selected_id_ && audioDirectoryPreview() && audioReady()) {
    const auto revision = text_of(audio_identity_, "directory_revision");
    if (revision.isEmpty()) return {};
    result.insert("directory_revision", revision);
    result.insert("speaker_id", audio_owner_);
    return result;
  }
  auto binding = audio_states_.value(itemId).toMap().value("bound_track").toList();
  if (itemId == selected_id_ && !audioBaseId().isEmpty()
      && audio_identity_.value("audio_id").toString() == row.audio_id) {
    if (!trackGainSettled() || !canEditAudio() || delivery_path_.isEmpty()) return {};
    binding = {audioBaseId(), playback_track_.value("edit_revision")};
    result.insert("speaker_id", audio_owner_);
    result.insert("expected_gain_db", saved_gain_db_);
    result.insert("expected_delivery_path", delivery_path_);
  }
  if (row.audio_id.isEmpty() || binding.size() != 2 || binding[0].toString().isEmpty()) return {};
  result.insert("base_id", binding[0]);
  result.insert("edit_revision", binding[1]);
  result.insert("expected_audio_id", row.audio_id);
  return result;
}

void LandController::prefetchAirRows(int first, int last) {
  thumbnail_first_ = qMax(0, first);
  thumbnail_last_ = last;
  thumbnail_timer_.start();
}

void LandController::readAirThumbnails() {
  if (!active_ || !has_session_
      || thumbnails_in_flight_ || !loaded_) return;
  const auto& visible = category_ == QLatin1String("land") ? three_column_slots_ : display_rows_;
  QVariantMap items;
  const auto directory = directoryTrackRevisions();
  const int span = thumbnail_last_ - thumbnail_first_ + 1;
  if (span <= 0) return;
  const auto needsPeaks = [&](const LandRowModel::Item& item) {
    return (item.has_audio || directory.contains(item.item_id)) && !air_waves_.contains(item.item_id);
  };
  // Refill two screens when the inner half-screen margin runs low. Extending
  // the window by one row on every wheel tick would undo the batching.
  bool refill = false;
  for (int row = qMax(0, thumbnail_first_ - span / 2);
       row <= thumbnail_last_ + span / 2 && row < visible.count(); ++row) {
    if (needsPeaks(visible.itemCopy(row))) { refill = true; break; }
  }
  if (!refill) return;
  const auto ticket = QVariant::fromValue(++next_wave_request_);
  for (int row = qMax(0, thumbnail_first_ - 2 * span);
       row <= thumbnail_last_ + 2 * span && row < visible.count() && items.size() < 65; ++row) {
    const auto item = visible.itemCopy(row);
    if (!needsPeaks(item)) continue;
    items.insert(item.item_id, item.audio_id);
    setAirRowWave(item.item_id, {{"ticket", ticket}, {"state", "loading"}, {"audio_id", item.audio_id},
        {"wave_source", audio_states_.value(item.item_id).toMap().value("wave_source")}});
  }
  if (items.isEmpty()) return;
  thumbnails_in_flight_ = true;
  request(QStringLiteral("land.audio.thumbnails"), {{"items", items}},
      [this, items, ticket](bool ok, const QVariantMap& result, const QString& code, const QVariantMap& params) {
        thumbnails_in_flight_ = false;
        const auto waves = result.value("rows").toMap();
        for (auto it = items.cbegin(); it != items.cend(); ++it) {
          const auto id = it.key();
          if (air_waves_.value(id).value("ticket") != ticket) continue;
          auto wave = waves.value(id).toMap();
          if (!ok || wave.isEmpty()) {
            wave = {{"state", "error"}, {"detail", i18n_ ? i18n_->message(code, params) : code}};
          } else if (wave.value("audio_id").toString() != it.value().toString()) {
            // The store-change event will refresh this slot. Do not bind another revision.
            wave = {{"state", "stale"}, {"audio_id", it.value()}};
          } else if (const auto state = audio_states_.value(id).toMap();
                     state.contains("wave_source") && state.value("audio_id").toString() == it.value().toString()
                     && state.value("wave_source") != wave.value("wave_source")) {
            setAirRowWave(id, {});
            continue;
          } else {
            WaveformItem::prefetch(text_of(wave, "path"), text_of(wave, "sha256"));
          }
          setAirRowWave(id, wave);
        }
        if (active_) thumbnail_timer_.start();
      });
}

bool LandController::acceptsAirDrop(const QUrl& url) const {
  if (category_ != QLatin1String("air") || !has_session_
      || selectionLocked()) return false;
  return is_importable_audio_url(url);
}

QVariantMap LandController::airManualTarget(const QString& id) {
  if (category_ != QLatin1String("air") || !has_session_) return {};
  if (air_target_error(category_, error_code_)) clearError();
  const int index = rows_.rowForId(id);
  if (index < 0 || pending_gain_.contains(id) || (selected_id_ == id && !trackGainSettled())) {
    setError(QStringLiteral("air_slot_changed"), {});
    return {};
  }
  const auto row = rows_.itemCopy(index);
  // Missing bindings explicitly require no published base, never a wildcard.
  QVariantList binding{QStringLiteral(""), 0};
  double gain = 0;
  if (!row.audio_id.isEmpty()) {
    // A drop on an unselected row precedes its async audio.get reply.
    const auto state = audio_states_.value(id).toMap();
    if (selected_id_ == id && text_of(audio_identity_, "audio_id") == row.audio_id
        && !audioBaseId().isEmpty()) {
      binding = {audioBaseId(), playback_track_.value("edit_revision")};
      gain = saved_gain_db_;
    } else if (const auto bound = state.value("bound_track").toList();
               text_of(state, "audio_id") == row.audio_id && bound.size() == 2) {
      binding = bound;
      gain = state.value("gain_db").toDouble();
    }
  }
  // Keep this exact identity across file pickers and overwrite confirmation.
  // Only the service can compare it with the track under the write lock.
  auto target = row.generationGuard();
  target.insert("expected_track", binding);
  target.insert("expected_gain_db", gain);
  target.insert("expected_revision", revision_);
  target.insert("session", QString::number(project_generation_));
  return target;
}

bool LandController::takeAirTarget(const QString& id, QVariantMap& target) {
  if (target.isEmpty()) target = airManualTarget(id);
  if (target.isEmpty()) return false;
  if (target.take("session").toString() != QString::number(project_generation_)
      || text_of(target, "item_id") != id) {
    setError(QStringLiteral("air_project_stale"), {});
    return false;
  }
  return true;
}

bool LandController::dropAirRow(const QString& id, const QUrl& url, QVariantMap target) {
  if (!acceptsAirDrop(url)) return false;
  const int row = rows_.rowForId(id);
  if (row < 0) return false;
  if (target.isEmpty()) target = airManualTarget(id);
  if (target.isEmpty()) return false;
  selectRow(row);
  if (selected_id_ != id) return false;
  if (rows_.itemCopy(row).has_audio || has_audio_
      || completion_payload_.value(QStringLiteral("completed_ids")).toList().contains(id)) {
    air_drop_id_ = id;
    air_drop_path_ = url.toLocalFile();
    air_drop_target_ = target;
    emit selectionGuardChanged();
  } else {
    importAudio(url.toLocalFile(), false, target);
  }
  return true;
}

bool LandController::acceptsLandDrop(const QString& item_id, const QUrl& url) const {
  return category_ == QLatin1String("land") && active_ && has_session_
      && group_id_ == loaded_group_ && text_save_error_.isEmpty()
      && canFocusTextRow() && !(generation_running_ && generation_item_ == item_id)
      && rows_.rowForId(item_id) >= 0 && is_importable_audio_url(url);
}

bool LandController::dropLandRow(const QString& item_id, const QUrl& url) {
  if (!acceptsLandDrop(item_id, url)) return false;
  if (deferUntilTextSaved([this, item_id, url] { dropLandRow(item_id, url); })) return true;
  const int row = rows_.rowForId(item_id);
  selectRow(row);
  if (selected_id_ != item_id) return false;
  if (rows_.itemCopy(row).has_audio || has_audio_ || directoryTrackRevisions().contains(item_id)
      || completion_payload_.value(QStringLiteral("completed_ids")).toList().contains(item_id)) {
    air_drop_id_ = item_id;
    air_drop_path_ = url.toLocalFile();
    air_drop_target_ = {{"expected_revision", revision_}};
    emit selectionGuardChanged();
  } else {
    importAudio(url.toLocalFile());
  }
  return true;
}

void LandController::finishAirDrop(bool accept) {
  if (!airDropConfirmVisible()) return;
  const QString id = air_drop_id_;
  const QString path = air_drop_path_;
  const auto target = std::move(air_drop_target_);
  const bool same_revision = category_ == QLatin1String("air") || target.value("expected_revision") == revision_;
  air_drop_id_.clear();
  air_drop_path_.clear();
  if (accept && active_ && !selectionLocked() && selected_id_ == id && same_revision)
    importAudio(path, false, target);
  else if (accept)
    setError(category_ == QLatin1String("air") ? QStringLiteral("air_revision_stale")
                                             : QStringLiteral("land_revision_stale"), {});
  emit selectionGuardChanged();
}

void LandController::exportAirRow(const QString& id) {
  if (category_ != QLatin1String("air") || selectionLocked()) return;
  const int row = rows_.rowForId(id);
  if (row < 0) return;
  selectRow(row);
  if (selected_id_ == id) exportScope(QStringLiteral("current"));
}

void LandController::createKillEffect() {
  if (category_ != QLatin1String("air") || !has_session_ || selectionLocked() || kill_effect_count_ >= 10) return;
  audio_busy_ = true;
  emit audioChanged();
  request(QStringLiteral("air.kill.create"), {{"expected_revision", revision_}},
      [this](bool ok, const QVariantMap& result, const QString& code, const QVariantMap& params) {
        audio_busy_ = false;
        emit audioChanged();
        if (!ok) { setError(code, text_of(params, "detail")); return; }
        const auto id = text_of(result, "created_item_id");
        if (!query_.isEmpty() && !(id + QStringLiteral(".wav")).contains(query_, Qt::CaseInsensitive)) {
          query_.clear();
          emit airQueryCleared();
        }
        if (audio_filter_ != QLatin1String("all")) {
          audio_filter_ = QStringLiteral("all");
          emit audioFilterChanged();
        }
        clearError();
        clearAudio();
        selected_id_ = id;
        selected_row_ = -1;
        applyStore(result);
        refreshCompletionContext();
      });
}

void LandController::removeKillEffect(const QString& id, QVariantMap target) {
  if (category_ != QLatin1String("air") || selectionLocked() || id.isEmpty()) return;
  const int index = rows_.rowForId(id);
  if (index < 0 || rows_.itemCopy(index).group_id != QLatin1String("air_kill_effects")) return;
  if (!takeAirTarget(id, target)) return;
  audio_busy_ = true;
  emit audioChanged();
  request(QStringLiteral("air.kill.remove"), target,
      [this, id](bool ok, const QVariantMap& payload, const QString& code, const QVariantMap& params) {
        audio_busy_ = false;
        emit audioChanged();
        if (!ok) { setError(code, text_of(params, "detail")); return; }
        adoptRevision(payload.value(QStringLiteral("revision")));
        setAirRowWave(id, {});
        loadPage(false);
        refreshCompletionContext();
      });
}

void LandController::importAudio(const QString& path, bool addKillEffect, QVariantMap target) {
  if (!has_session_ || audio_busy_ || (addKillEffect
      ? category_ != QLatin1String("air") || selectionLocked() || kill_effect_count_ >= 10
      : selected_id_.isEmpty())) return;
  const QString local = local_path(path);
  if (local.isEmpty()) {
    setError(QStringLiteral("bad_params"), QStringLiteral("path"));
    return;
  }
  const QString item_id = selected_id_;
  if (category_ == QLatin1String("air") && !addKillEffect) {
    if (!takeAirTarget(item_id, target)) return;
  } else {
    target = {{"item_id", item_id}, {"expected_revision", revision_}};
  }
  target.insert("add_kill_effect", addKillEffect);
  target.insert("path", local);
  audio_busy_ = true;
  emit audioChanged();
  request(QStringLiteral("land.audio.import"), target,
          [this, addKillEffect, item_id](bool ok, const QVariantMap& payload, const QString& code,
                 const QVariantMap& params) {
            audio_busy_ = false;
            if (!ok) {
              setError(code, text_of(params, "detail"));
              emit audioChanged();
              return;
            }
            clearError();
            adoptRevision(payload.value(QStringLiteral("revision")));
            if (payload.value("staged_import").toBool()) {
              emit audioChanged();
              emit stateChanged();
              return;
            }
            // 导入/静音都会写一条撤销记录；不必等下一次 read 才允许撤销。
            undo_available_ = true;
            const QVariantMap item = payload.value(QStringLiteral("item")).toMap();
            emit audioChanged();
            emit stateChanged();
            if (category_ == QLatin1String("air")) {
              setAirRowWave(text_of(item, "item_id"), {});
              if (addKillEffect) {
                selected_id_ = text_of(item, "item_id");
                refreshCompletionContext();
              }
              clearAudio();  // The registered source has changed. Stop the previous bytes now.
              loadPage(false);  // Refresh has_audio and the selected track together.
            } else if (!toolsWorkflow() && selected_id_ == item_id) {
              const auto audioId = text_of(item, "audio_id");
              rows_.patchAudioId(item_id, audioId);
              clearAudio();  // The previous audio is no longer the registered source.
              has_audio_ = !audioId.isEmpty();
              audio_state_ = QStringLiteral("pending");
              emit audioChanged();
              if (text_of(payload, "job_id").isEmpty()) loadAudio();
            } else {
              loadPage(false);
            }
          });
}

void LandController::acceptCommittedLandTracks(const QVariantList& updates) {
  bool reloadCurrent = false;
  for (const auto& value : updates) {
    const auto item = value.toMap();
    const auto id = text_of(item, "item_id");
    if (id.isEmpty()) continue;
    rows_.patchAudioId(id, text_of(item, "audio_id"));
    setAirRowWave(id, {});
    const auto familyId = text_of(item, "family_id");
    for (auto& familyValue : alloc_families_) {
      auto family = familyValue.toMap();
      if (text_of(family, "family_id") != familyId) continue;
      auto members = family.value("members").toList();
      for (auto& member : members) {
        auto slot = member.toMap();
        if (text_of(slot, "item_id") != id) continue;
        // Row audio IDs may already have refreshed. Count each committed change
        // against the previous family snapshot, including undo back to empty.
        const bool hasAudio = item.value("has_audio").toBool();
        if (slot.value("has_audio").toBool() != hasAudio)
          with_audio_ += hasAudio ? 1 : -1;
        slot.insert("has_audio", hasAudio);
        slot.insert("confirmed", item.value("confirmed").toBool());
        slot.insert("directory_only", false);
        member = slot;
        break;
      }
      family.insert("members", members);
      familyValue = family;
      break;
    }
    reloadCurrent |= selected_id_ == id;
  }
  rebuildThreeColumnSlots();
  if (reloadCurrent) {
    clearAudio();
    loadAudio();
  }
}

void LandController::insertSilence() {
  if (!has_session_ || selected_id_.isEmpty() || audio_busy_) return;
  audio_busy_ = true;
  emit audioChanged();
  request(QStringLiteral("land.audio.silence"),
          {{QStringLiteral("item_id"), selected_id_},
           {QStringLiteral("expected_revision"), revision_}},
          [this](bool ok, const QVariantMap& payload, const QString& code,
                 const QVariantMap& params) {
            audio_busy_ = false;
            if (!ok) {
              setError(code, text_of(params, "detail"));
              emit audioChanged();
              return;
            }
            clearError();
            adoptRevision(payload.value(QStringLiteral("revision")));
            undo_available_ = true;
            const QVariantMap item = payload.value(QStringLiteral("item")).toMap();
            emit audioChanged();
            if (payload.value("committed").toBool()) acceptCommittedLandTracks({item});
            else if (category_ == QLatin1String("land")) loadPage(false);
            else loadAudio();
            emit stateChanged();
          });
}

void LandController::undoAudio() {
  if (!canUndoAudio()) return;
  audio_busy_ = true;
  emit audioChanged();
  request(QStringLiteral("land.audio.undo"),
          {{QStringLiteral("expected_revision"), revision_}},
          [this](bool ok, const QVariantMap& payload, const QString& code,
                 const QVariantMap& params) {
            audio_busy_ = false;
            if (!ok) {
              setError(code, text_of(params, "detail"));
              emit audioChanged();
              return;
            }
            clearError();
            adoptRevision(payload.value(QStringLiteral("revision")));
            emit audioChanged();
            if (payload.value("committed").toBool()) {
              undo_available_ = payload.value("undo_available").toBool();
              acceptCommittedLandTracks(payload.value("items").toList());
              emit stateChanged();
              return;
            }
            // 撤销可能改了多行（分配）与本页的可撤销标志：重读当前页。
            loadPage(false);
            loadAudio();
          });
}

// ---- 复制音轨 / 波形裁剪（M6 第四批 a）-----------------------------------------

void LandController::rebuildCopySources() {
  QVariantList sources;
  for (int row = 0; row < rows_.count(); ++row) {
    const LandRowModel::Item item = rows_.itemCopy(row);
    if (item.item_id == selected_id_) continue;
    if (category_ == QLatin1String("land")) {
      // "ready" is the lyric projection. A copy needs a confirmed local clip,
      // independent of its line text, speaker, and any directory-only preview.
      const auto state = audio_states_.value(item.item_id).toMap();
      if (!has_copy_track(state) || text_of(state, "audio_id") != item.audio_id) continue;
    } else if (!item.ready) continue;
    QVariantMap entry;
    entry.insert(QStringLiteral("item_id"), item.item_id);
    entry.insert(QStringLiteral("filename"), item.filename);
    sources.push_back(entry);
  }
  if (sources == copy_sources_) return;
  copy_sources_ = std::move(sources);
  emit copySourcesChanged();
}

void LandController::copyAudio(const QString& source_item_id) {
  if (!has_session_ || selected_id_.isEmpty() || audio_busy_ || generating_) return;
  if (source_item_id.isEmpty() || source_item_id == selected_id_) return;
  audio_busy_ = true;
  emit audioChanged();
  request(QStringLiteral("land.audio.copy"),
          {{QStringLiteral("item_id"), selected_id_},
           {QStringLiteral("source_item_id"), source_item_id},
           {QStringLiteral("expected_revision"), revision_}},
          [this](bool ok, const QVariantMap& payload, const QString& code,
                 const QVariantMap& params) {
            audio_busy_ = false;
            if (!ok) {
              setError(code, text_of(params, "detail"));
              emit audioChanged();
              return;
            }
            clearError();
            adoptRevision(payload.value(QStringLiteral("revision")));
            undo_available_ = true;
            emit audioChanged();
            emit stateChanged();
            if (category_ == QLatin1String("land")) loadPage(false);
            else loadAudio();
          });
}

void LandController::editAudio(const QString& operation, qreal start_ratio,
                               qreal end_ratio) {
  if (!canEditAudio() || !has_session_ || selected_id_.isEmpty() || generating_) return;
  if (operation != QLatin1String("keep") && operation != QLatin1String("remove")
      && operation != QLatin1String("undo") && operation != QLatin1String("redo")
      && operation != QLatin1String("restore") && operation != QLatin1String("trim_silence")) {
    return;
  }
  const QString item_id = selected_id_;
  QVariantMap payload{{QStringLiteral("item_id"), item_id},
                      {QStringLiteral("operation"), operation},
                      {QStringLiteral("expected_audio_id"), text_of(audio_identity_, "audio_id")},
                      {QStringLiteral("base_id"), audioBaseId()},
                      {QStringLiteral("edit_revision"), playback_track_.value(QStringLiteral("edit_revision"))}};
  if (operation == QLatin1String("trim_silence")) {
    payload.insert("language", language_);
    payload.insert("track_id", playback_track_.value("track_id"));
  }
  if (category_ == QLatin1String("air")) {
    payload.insert("expected_text_revision", rows_.itemCopy(selected_row_).text_revision);
    // The clip operation is submitted only after any preceding gain write settles.
    const auto gain = queued_gain_.value(item_id, pending_gain_.value(item_id));
    if (operation != QLatin1String("trim_silence"))
      payload.insert("expected_gain_db", gain.value("gain_db", saved_gain_db_));
  }
  if (operation == QLatin1String("keep") || operation == QLatin1String("remove")) {
    if (!(start_ratio >= 0.0 && end_ratio > start_ratio && end_ratio <= 1.0)) return;
    payload.insert(QStringLiteral("selection"),
                   QVariantList{start_ratio, end_ratio});
  }
  audio_busy_ = true;
  emit audioChanged();
  clip_edit_pending_ = true;
  auto submit = [this, item_id, payload] {
    request(QStringLiteral("land.audio.edit"), payload,
          [this, item_id, payload](bool ok, const QVariantMap& reply, const QString& code,
                                   const QVariantMap& params) {
            audio_busy_ = false;
            clip_edit_pending_ = false;
            if (!ok) {
              resumeTrackWrites(false);
              setError(code, text_of(params, "detail"));
              emit audioChanged();
              return;
            }
            clearError();
            if (reply.value("unchanged").toBool()) {
              if (item_id == selected_id_ && audioBaseId() == text_of(payload, "base_id")
                  && playback_track_.value("edit_revision") == payload.value("edit_revision") && i18n_)
                audio_detail_ = i18n_->text("land.audio.trim_unchanged");
              emit audioChanged();
              resumeTrackWrites(true);
              return;
            }
            const auto audio = reply.value(QStringLiteral("audio")).toMap();
            if (text_of(audio, "item_id") != item_id || item_id != selected_id_
                || text_of(audio, "audio_id") != text_of(payload, "expected_audio_id")
                || text_of(audio_identity_, "audio_id") != text_of(payload, "expected_audio_id")
                || audioBaseId() != text_of(payload, "base_id")
                || playback_track_.value("edit_revision").toInt() > reply.value("edit_revision").toInt()) {
              emit audioChanged();
              resumeTrackWrites(true);
              return;
            }
            ++audio_seq_;
            setAirRowWave(item_id, {});
            applyAudio(audio);
            if (client_->patchProject()) emit patchTrackChanged(item_id);
            resumeTrackWrites(true);
          });
  };
  if (pending_gain_.contains(item_id)) deferred_clip_edit_ = std::move(submit);
  else submit();
}

// ---- 分配计划（M6 第四批 b）-----------------------------------------------------

QVariantList LandController::allocFamilyLabels() const {
  QVariantList labels;
  for (const QVariant& raw : alloc_families_) {
    labels.push_back(raw.toMap().value(QStringLiteral("label")).toString());
  }
  return labels;
}

QVariantList LandController::allocModeLabels() const {
  if (!i18n_) return QVariantList{QStringLiteral("fill"), QStringLiteral("rearrange"),
                                  QStringLiteral("average")};
  return QVariantList{i18n_->text(QStringLiteral("land.alloc.mode.fill")),
                      i18n_->text(QStringLiteral("land.alloc.mode.rearrange")),
                      i18n_->text(QStringLiteral("land.alloc.mode.average"))};
}

void LandController::resetAllocation() {
  ++alloc_request_;
  alloc_family_id_.clear();
  alloc_family_index_ = -1;
  alloc_family_locked_ = false;
  alloc_mode_ = QStringLiteral("fill");
  alloc_mode_index_ = 0;
  alloc_sources_.clear();
  invalidateAllocationPreview();
  alloc_fill_failed_ = false;
  alloc_busy_ = alloc_pending_ = alloc_applying_ = false;
  alloc_summary_hold_ = false;
  emit allocChanged();
}

void LandController::openAllocation() {
  if (!has_session_ || alloc_families_.isEmpty()) {
    if (i18n_) {
      alloc_status_ = i18n_->text(QStringLiteral("land.alloc.no_families"));
      emit allocChanged();
    }
    return;
  }
  openAllocationAt(0, false);
}

void LandController::openAllocationForFamily(const QString& family_id) {
  if (!has_session_ || family_id.isEmpty() || family_id != threeColumnTriggerId()) return;
  for (int index = 0; index < alloc_families_.size(); ++index) {
    const auto family = alloc_families_.at(index).toMap();
    if (text_of(family, "family_id") != family_id) continue;
    if (family.value(QStringLiteral("members")).toList().size() <= 1) return;
    openAllocationAt(index, true);
    return;
  }
}

void LandController::openAllocationAt(int index, bool locked) {
  if (alloc_visible_ || selectionLocked()) return;
  resetAllocation();
  alloc_visible_ = true;
  alloc_family_locked_ = locked;
  alloc_family_index_ = index;
  alloc_family_id_ = text_of(alloc_families_.at(index).toMap(), "family_id");
  rebuildAllocSources();
  requestAllocPreview();
}

void LandController::closeAllocation() {
  if (alloc_applying_) return;
  alloc_visible_ = false;
  resetAllocation();
}

QVariantMap LandController::allocationFamily(const QString& family_id) const {
  if (family_id.isEmpty()) return {};
  for (const QVariant& raw : alloc_families_) {
    const auto family = raw.toMap();
    if (text_of(family, "family_id") == family_id) return family;
  }
  return {};
}

void LandController::rebuildAllocSources(bool preserve_selection) {
  const QStringList checked = preserve_selection ? checkedAllocSources() : QStringList{};
  alloc_sources_.clear();
  const auto members = allocationFamily(alloc_family_id_).value(QStringLiteral("members")).toList();
  for (const QVariant& raw : members) {
    const QVariantMap member = raw.toMap();
    if (!member.value(QStringLiteral("confirmed")).toBool()) continue;
    const QString id = text_of(member, "item_id");
    alloc_sources_.push_back(QVariantMap{
        {QStringLiteral("item_id"), id},
        {QStringLiteral("filename"), text_of(member, "filename")},
        {QStringLiteral("eligible"), true},
        {QStringLiteral("checked"), !preserve_selection || checked.contains(id)}});
  }
}

bool LandController::allocAverageAvailable() const {
  return allocAverageUnavailableReason().isEmpty();
}

QString LandController::allocAverageUnavailableReason() const {
  const int member_count = allocationFamily(alloc_family_id_)
      .value(QStringLiteral("members")).toList().size();
  if (member_count < 9 || member_count % 3 != 0)
    return i18n_ ? i18n_->text(QStringLiteral("land.alloc.mode.average"))
                 : tr("平均分配要求至少 9 个槽位，且槽位数是 3 的倍数。");
  if (checkedAllocSources().size() > member_count / 3)
    return i18n_ ? i18n_->text(QStringLiteral("land.alloc.average_source_limit"))
                 : tr("平均分配的来源数量不能超过三槽分组的数量。");
  return {};
}

QStringList LandController::checkedAllocSources() const {
  QStringList ids;
  for (const QVariant& raw : alloc_sources_) {
    const QVariantMap entry = raw.toMap();
    if (entry.value(QStringLiteral("checked")).toBool()) {
      ids.push_back(entry.value(QStringLiteral("item_id")).toString());
    }
  }
  return ids;
}

void LandController::setAllocFamilyIndex(int index) {
  if (!alloc_visible_ || alloc_family_locked_ || alloc_applying_ || index < 0
      || index >= alloc_families_.size() || index == alloc_family_index_) return;
  alloc_family_index_ = index;
  alloc_family_id_ = text_of(alloc_families_.at(index).toMap(), "family_id");
  rebuildAllocSources();
  requestAllocPreview();
}

void LandController::setAllocModeIndex(int index) {
  static const char* kModes[] = {"fill", "rearrange", "average"};
  if (!alloc_visible_ || alloc_applying_ || index < 0 || index > 2
      || index == alloc_mode_index_ || (index == 2 && !allocAverageAvailable())) return;
  alloc_mode_index_ = index;
  alloc_mode_ = QLatin1String(kModes[index]);
  requestAllocPreview();
}

void LandController::toggleAllocSource(int index) {
  if (!alloc_visible_ || alloc_applying_ || index < 0 || index >= alloc_sources_.size()) return;
  QVariantMap entry = alloc_sources_.at(index).toMap();
  entry.insert(QStringLiteral("checked"),
               !entry.value(QStringLiteral("checked")).toBool());
  alloc_sources_[index] = entry;
  requestAllocPreview();
}

void LandController::invalidateAllocationPreview() {
  alloc_plan_rows_.clear();
  alloc_status_.clear();
  alloc_can_apply_ = false;
  alloc_requires_overwrite_ = false;
  alloc_preview_revision_.clear();
  alloc_preview_token_.clear();
}

void LandController::requestAllocPreview() {
  if (!alloc_visible_ || alloc_applying_) return;
  alloc_fill_failed_ = false;
  invalidateAllocationPreview();
  if (alloc_busy_) {
    alloc_pending_ = true;
    emit allocChanged();
    return;
  }
  if (alloc_mode_index_ == 2 && !allocAverageAvailable()) {
    alloc_status_ = allocAverageUnavailableReason();
    emit allocChanged();
    return;
  }
  const QStringList ids = checkedAllocSources();
  if (ids.isEmpty()) {
    alloc_status_ = i18n_ ? i18n_->text(QStringLiteral("land.alloc.no_sources"))
                          : QString();
    emit allocChanged();
    return;
  }
  const quint64 request_id = ++alloc_request_;
  alloc_busy_ = true;
  emit allocChanged();
  QVariantList source_ids;
  for (const QString& id : ids) source_ids.push_back(id);
  request(QStringLiteral("land.allocation.preview"),
          {{QStringLiteral("family_id"), alloc_family_id_},
           {QStringLiteral("source_item_ids"), source_ids},
           {QStringLiteral("mode"), alloc_mode_}},
           [this, request_id](bool ok, const QVariantMap& payload, const QString& code,
                              const QVariantMap& params) {
             if (request_id != alloc_request_) return;
            alloc_busy_ = false;
             if (alloc_pending_) {
               alloc_pending_ = false;
               requestAllocPreview();
               return;
             }
            if (!ok) {
              alloc_status_ = i18n_ ? i18n_->message(code, params) : code;
              emit allocChanged();
              return;
            }
             alloc_preview_revision_ = payload.value(QStringLiteral("revision"));
             alloc_preview_token_ = text_of(payload, "preview_token");
            applyAllocPlan(payload.value(QStringLiteral("plan")).toMap());
          });
}

void LandController::applyAllocPlan(const QVariantMap& plan) {
  alloc_plan_rows_.clear();
  const QVariantList assignments = plan.value(QStringLiteral("assignments")).toList();
  for (const QVariant& raw : assignments) {
    const QVariantMap row = raw.toMap();
    const QString action = row.value(QStringLiteral("action")).toString();
    QString action_label;
    if (i18n_) {
      const QString key = action == QLatin1String("keep")
                              ? QStringLiteral("land.alloc.action.keep")
                              : action == QLatin1String("overwrite")
                                    ? QStringLiteral("land.alloc.action.overwrite")
                                    : QStringLiteral("land.alloc.action.fill");
      action_label = i18n_->text(key);
    }
    if (action_label.isEmpty()) action_label = action;
    QVariantMap entry;
    entry.insert(QStringLiteral("source"),
                 row.value(QStringLiteral("source_filename")).toString());
    entry.insert(QStringLiteral("target"),
                 row.value(QStringLiteral("target_filename")).toString());
    entry.insert(QStringLiteral("action"), action_label);
    alloc_plan_rows_.push_back(entry);
  }
  const int write = plan.value(QStringLiteral("write_count")).toInt();
  const int kept = plan.value(QStringLiteral("preserved_count")).toInt();
  alloc_requires_overwrite_ = plan.value(QStringLiteral("requires_overwrite")).toBool();
  alloc_can_apply_ = write > 0 && !alloc_preview_token_.isEmpty();
  if (i18n_) {
    alloc_status_ = i18n_->text(QStringLiteral("land.alloc.status"),
                                {{QStringLiteral("write"), write},
                                 {QStringLiteral("kept"), kept}})
                    + (alloc_requires_overwrite_
                           ? i18n_->text(QStringLiteral("land.alloc.overwrite_note"))
                           : i18n_->text(QStringLiteral("land.alloc.no_overwrite")));
  } else {
    alloc_status_.clear();
  }
  emit allocChanged();
}

void LandController::applyAllocation(bool confirm_overwrite, const QString& confirmed_token) {
  if (!alloc_visible_ || !allocCanApply()) return;
  if (alloc_requires_overwrite_
      && (!confirm_overwrite || confirmed_token != alloc_preview_token_)) return;
  const QStringList ids = checkedAllocSources();
  if (ids.isEmpty()) return;
  alloc_busy_ = alloc_applying_ = true;
  emit allocChanged();
  QVariantList source_ids;
  for (const QString& id : ids) source_ids.push_back(id);
  request(QStringLiteral("land.allocation.apply"),
          {{QStringLiteral("family_id"), alloc_family_id_},
           {QStringLiteral("source_item_ids"), source_ids},
           {QStringLiteral("mode"), alloc_mode_},
            {QStringLiteral("expected_revision"), alloc_preview_revision_},
            {QStringLiteral("preview_token"), alloc_preview_token_},
            {QStringLiteral("confirm_overwrite"), alloc_requires_overwrite_ && confirm_overwrite}},
          [this](bool ok, const QVariantMap& payload, const QString& code,
                 const QVariantMap& params) {
            alloc_busy_ = alloc_applying_ = false;
            invalidateAllocationPreview();
            if (!ok) {
              alloc_fill_failed_ = alloc_mode_ == QLatin1String("fill");
              alloc_status_ = i18n_ ? i18n_->message(code, params) : code;
              emit allocChanged();
              return;
            }
            clearError();
            adoptRevision(payload.value(QStringLiteral("revision")));
            undo_available_ = true;
            if (alloc_mode_ == QLatin1String("fill")) {
              closeAllocation();
            } else {
              alloc_status_ = i18n_
                                ? i18n_->text(payload.value("committed").toBool()
                                                  ? QStringLiteral("land.alloc.committed")
                                                  : QStringLiteral("land.alloc.applied"),
                                              {{QStringLiteral("count"),
                                                payload.value(QStringLiteral("applied"))
                                                    .toList()
                                                    .size()}})
                                : QString();
              // 本地：非 fill 模式面板不关，摘要留给用户看完（下一次预览请求消费该标志）。
              alloc_summary_hold_ = true;
              emit allocChanged();
            }
            if (payload.value("committed").toBool()) {
              acceptCommittedLandTracks(payload.value("items").toList());
              emit stateChanged();
              return;
            }
            emit stateChanged();
            // 多行状态都变了（含可撤销标志）：重读当前页；选中槽的音频由事件链刷新。
            loadPage(false);
            loadAudio();
          });
}

void LandController::syncArtilleryCoordinates() {
  syncTrackAudio(QStringLiteral("land.audio.sync_artillery_coordinates"),
                 QStringLiteral("land.artillery_sync"), {});
}

void LandController::syncCrewTracks(const QString& event) {
  syncTrackAudio(QStringLiteral("land.audio.sync_crew_tracks"), QStringLiteral("land.crew_sync"),
                 {{QStringLiteral("event"), event}});
}

void LandController::resetTrackSyncFeedback() {
  if (track_sync_running_) return;
  track_sync_status_.clear();
  track_sync_failed_ = false;
  emit stateChanged();
}

void LandController::syncTrackAudio(const QString& operation, const QString& label, QVariantMap payload) {
  if (category_ != QLatin1String("land") || !has_session_
      || !land_scope_confirmed_ || !land_production_groups_.contains(QStringLiteral("crew"))
      || track_sync_running_) return;
  if (selectionLocked()) {
    track_sync_failed_ = true;
    track_sync_status_ = i18n_->text(QStringLiteral("land.quick_sync.wait"));
    emit stateChanged();
    return;
  }
  track_sync_failed_ = false;
  track_sync_running_ = true;
  track_sync_status_ = i18n_->text(label + QStringLiteral(".running"));
  emit selectionGuardChanged();
  emit stateChanged();
  payload.insert(QStringLiteral("expected_revision"), revision_);
  request(operation, payload,
          [this, label](bool ok, const QVariantMap& payload, const QString& code,
                 const QVariantMap& params) {
    track_sync_running_ = false;
    emit selectionGuardChanged();
    if (!ok) {
      track_sync_failed_ = true;
      const QString detail = text_of(params, "detail");
      track_sync_status_ = detail.isEmpty() ? i18n_->message(code, params) : detail;
    } else {
      clearError();
      adoptRevision(payload.value(QStringLiteral("revision")));
      const auto count = payload.value(QStringLiteral("applied")).toList().size();
      if (count > 0) undo_available_ = true;
      track_sync_status_ = count > 0
          ? i18n_->text(label + QStringLiteral(".done"), {{QStringLiteral("count"), count}})
          : i18n_->text(label + QStringLiteral(".none"));
    }
    emit stateChanged();
    loadPage(false);
    loadAudio();
  });
}

void LandController::toggleAudio() {
  toggleAudioRange(0, 1);
}

bool LandController::hasGainTrack() const {
  return audio_state_ == QLatin1String("ready") && !audioBaseId().isEmpty()
      && !audioDirectoryPreview() && !text_of(audio_identity_, "audio_id").isEmpty();
}

void LandController::loadPlaybackSource() {
  if (hasGainTrack())
    player()->loadGainTrack(selected_id_, audio_path_, audio_duration_ms_, trackGainDb());
  else
    player()->load(selected_id_, audio_path_, audio_duration_ms_);
}

void LandController::previewTrackGain(qreal db) {
  if (!hasGainTrack() || clip_edit_pending_ || !qIsFinite(db) || db < -12.0 || db > 12.0) return;
  db = qRound(db * 10.0) / 10.0;
  if (db == trackGainDb()) return;
  preview_gain_db_ = db;
  if (player_ && player_->currentItemId() == selected_id_) player_->setTrackGainDb(db);
  emit trackGainChanged();
}

void LandController::saveTrackGain() {
  if (!hasGainTrack() || !preview_gain_db_) return;
  const QVariantMap change{
      {QStringLiteral("item_id"), selected_id_}, {QStringLiteral("operation"), QStringLiteral("gain")},
      {QStringLiteral("language"), language_},
      {QStringLiteral("expected_audio_id"), text_of(audio_identity_, "audio_id")},
      {QStringLiteral("base_id"), audioBaseId()}, {QStringLiteral("gain_db"), *preview_gain_db_},
      {QStringLiteral("edit_revision"), playback_track_.value(QStringLiteral("edit_revision"))}};
  if (pending_gain_.contains(selected_id_)) {
    if (pending_gain_.value(selected_id_) == change) queued_gain_.remove(selected_id_);
    else queued_gain_.insert(selected_id_, change);
  } else if (*preview_gain_db_ != saved_gain_db_) {
    submitTrackGain(change);
  } else {
    preview_gain_db_.reset();
    emit trackGainChanged();
  }
}

void LandController::submitTrackGain(const QVariantMap& change) {
  const QString id = text_of(change, "item_id");
  pending_gain_.insert(id, change);
  request(QStringLiteral("land.audio.edit"), change,
      [this, id, change](bool ok, const QVariantMap& result, const QString& code, const QVariantMap& params) {
        pending_gain_.remove(id);
        auto next = queued_gain_.take(id);
        if (ok && next.isEmpty() && client_->patchProject()) emit patchTrackChanged(id);
        if (!ok) {
          setError(code, text_of(params, "detail"));
        }
        if (selected_id_ == id && audioBaseId() == text_of(change, "base_id")
            && text_of(audio_identity_, "audio_id") == text_of(change, "expected_audio_id")
            && playback_track_.value("edit_revision") == change.value("edit_revision")) {
          if (ok) {
            ++audio_seq_;  // A passive get submitted before this commit is stale.
            saved_gain_db_ = result.value(QStringLiteral("gain_db")).toDouble();
            delivery_path_ = text_of(result, "delivery_path");
          }
          if (next.isEmpty() && preview_gain_db_ == change.value("gain_db").toDouble())
            preview_gain_db_.reset();
          if (player_ && hasGainTrack()) player_->setTrackGainDb(trackGainDb());
          emit trackGainChanged();
        }
        if (!next.isEmpty()) submitTrackGain(next);
        resumeTrackWrites(ok);
      });
}

void LandController::resumeTrackWrites(bool ok) {
  if (!ok) {
    if (deferred_clip_edit_) {
      deferred_clip_edit_ = {};
      clip_edit_pending_ = audio_busy_ = false;
      emit audioChanged();
    }
    deferred_export_ = {};
    return;
  }
  if (!pending_gain_.isEmpty()) return;
  if (deferred_clip_edit_) {
    auto submit = std::move(deferred_clip_edit_);
    deferred_clip_edit_ = {};
    submit();
  } else if (!clip_edit_pending_ && deferred_export_) {
    auto publish = std::move(deferred_export_);
    deferred_export_ = {};
    publish();
  }
}

void LandController::pauseAudio() {
  const bool was_pending = playback_check_pending_ || bool(playback_resume_);
  invalidatePlaybackCheck();
  if (player_) player_->pause();
  if (was_pending) emit audioChanged();
}

void LandController::toggleAudioRange(qreal start_ratio, qreal end_ratio) {
  if (player_ && player_->playing()) {
    player_->pause();
    return;
  }
  if (!audioReady() || !(start_ratio >= 0 && start_ratio < end_ratio && end_ratio <= 1)) return;
  verifyPlayback(true, -1, start_ratio, end_ratio);
}

void LandController::seekAudio(qreal ratio) {
  if (!audioReady()) return;
  verifyPlayback(player_ && player_->playing(), ratio);
}

void LandController::invalidatePlaybackCheck() {
  ++playback_check_seq_;
  playback_check_pending_ = false;
  playback_resume_ = {};
}

void LandController::verifyPlayback(bool play_after, qreal seek_ratio,
                                    qreal start_ratio, qreal end_ratio) {
  if (playback_check_pending_ || !active_ || !has_session_ || selected_id_.isEmpty() || audio_path_.isEmpty()) return;
  playback_resume_ = {};
  // Reuse the existing service projection at the action boundary. SHA/PCM IO
  // remains in the separate Python service, never the GUI thread; no DSP is
  // scheduled by audio.get. Until it returns, the old source cannot keep playing.
  if (player_) player_->pause();
  const int check_seq = ++playback_check_seq_;
  ++audio_seq_;  // A passive projection submitted before this user action is stale.
  const QString item_id = selected_id_;
  const QString path = audio_path_;
  playback_check_pending_ = true;
  emit audioChanged();
  request(QStringLiteral("land.audio.get"), {{QStringLiteral("item_id"), item_id}},
      [this, check_seq, item_id, path, play_after, seek_ratio, start_ratio, end_ratio]
      (bool ok, const QVariantMap& payload, const QString& code, const QVariantMap& params) {
        if (check_seq != playback_check_seq_ || item_id != selected_id_ || !active_) return;
        playback_check_pending_ = false;
        if (!ok) {
          audio_error_code_ = code;
          audio_error_detail_ = text_of(params, "detail");
          audio_state_ = QStringLiteral("error");
          audio_detail_ = audio_error_detail_;
          audio_source_.clear();
          audio_path_.clear();
          playback_sha_.clear();
          playback_track_.clear();
          peaks_path_.clear();
          peaks_sha_.clear();
          audio_duration_ms_ = 0;
          audio_can_undo_ = audio_can_redo_ = false;
          if (player_) player_->clear();
          emit audioChanged();
          return;
        }
        if (waitingForSamePlayback(payload)) {
          wave_key_ = text_of(payload, "wave_key");
          // A cache miss keeps the current view/selection; only the user's
          // matching playback intent continues after the background read.
          playback_resume_ = [this, check_seq, item_id, path, play_after, seek_ratio, start_ratio, end_ratio] {
            if (check_seq != playback_check_seq_ || !active_ || selected_id_ != item_id || audio_path_ != path) return;
            if (!player()->ready() || player()->currentItemId() != item_id) loadPlaybackSource();
            if (seek_ratio >= 0) player()->seekRatio(seek_ratio);
            if (play_after) player()->playRange(start_ratio, end_ratio);
          };
          emit audioChanged();
          return;
        }
        if (!samePlaybackSource(payload)) {
          // A missing/changed file is an explicit error from the same authority.
          // A valid newer revision refreshes the wave/player but does not inherit
          // an old click's play intent.
          applyAudio(payload);
          return;
        }
        audio_error_code_.clear();
        audio_error_detail_.clear();
        auto* playback = player();
        if (!playback->ready() || playback->currentItemId() != item_id)
          loadPlaybackSource();
        if (seek_ratio >= 0) playback->seekRatio(seek_ratio);
        emit audioChanged();
        if (play_after) playback->playRange(start_ratio, end_ratio);
      });
}

void LandController::generateAudio() {
  if (toolsWorkflow()) return;
  if (!has_session_ || selected_id_.isEmpty() || audio_busy_ || generating_ || !batch_state_.isEmpty()) return;
  withGenerationReference(selected_id_, [this, target = selected_id_] {
    if (selected_id_ == target) generateSelectedAudio();
  });
}

bool LandController::generationContextCurrent() const {
  return active_ && inference_ && generation_context_ == inference_->productionContextGeneration()
      && generation_language_ == language_;
}

void LandController::withGenerationReference(const QString& item_id, std::function<void()> action) {
  if (!active_ || !inference_ || !inference_->productionGenerationAllowed()) return;
  const auto context = inference_->productionContextGeneration();
  if (!waiting_reference_item_.isEmpty() && generationContextCurrent()) return;
  generation_context_ = context;
  generation_language_ = language_;
  waiting_reference_item_ = item_id;
  inference_->prepareProductionSettings(
      [this, item_id, context, action = std::move(action)](bool ready, const QString& reason) {
        if (context != generation_context_ || waiting_reference_item_ != item_id) return;
        waiting_reference_item_.clear();
        if (!generationContextCurrent()) return;
        if (ready) action();
        else if (!reason.isEmpty() && reason != inference_->productionGenerationHint())
          setError(QStringLiteral("land_audio_generate_failed"), reason);
      });
}

void LandController::generateSelectedAudio() {
  if (text_writing_ || draft_ != draft_base_) {
    saveTextInternal(true);  // 生成必须对着已提交的台词：先存再提交
    return;
  }
  if (batch_enabled_) {
    startBatchGeneration();
    return;
  }
  const auto row = rows_.itemCopy(selected_row_);
  const bool air = category_ == QLatin1String("air");
  if (air) {
    generate_confirm_slot_ = row.generationGuard();
    const auto state = audio_states_.value(row.item_id).toMap();
    if (state.value("audio_id").toString() == row.audio_id && state.value("bound_track").isValid())
      generate_confirm_slot_.insert("expected_track", state.value("bound_track"));
  }
  if (air && generation_reconfirm_.contains(selected_id_)) {
    generate_confirm_error_ = i18n_->message(QStringLiteral("air_slot_changed"), {});
    generate_confirm_visible_ = true;
    emit audioChanged();
    return;
  }
  if (has_audio_ || row.has_audio || directoryTrackRevisions().contains(selected_id_)) {
    audio_busy_ = true;
    emit audioChanged();
    request(QStringLiteral("settings.regeneration.get"), {},
        [this, context = generation_context_, target = selected_id_](bool ok, const QVariantMap& result, const QString& code, const QVariantMap& params) {
          audio_busy_ = false;
          if (context != generation_context_ || !generationContextCurrent() || selected_id_ != target) {
            emit audioChanged();
            return;
          }
          if (ok && result.value(QStringLiteral("skip_regeneration_confirmation")).toBool()) {
            submitGenerate(true);
            return;
          }
          generate_confirm_error_ = ok ? QString() : (i18n_ ? i18n_->message(code, params) : code);
          generate_confirm_visible_ = true;
          emit audioChanged();
        });
    return;
  }
  submitGenerate(false);
}

void LandController::generateRow(int row) {
  if (toolsWorkflow() || generating_ || audio_busy_ || !batch_state_.isEmpty()) return;
  if (row != selected_row_) selectRow(row);
  if (row == selected_row_ && row >= 0) generateAudio();
}

void LandController::setBatchEnabled(bool enabled) {
  if (batch_enabled_ == enabled) return;
  batch_enabled_ = enabled;
  emit batchChanged();
}

void LandController::setBatchCount(int count) {
  if (count < 2 || count > 10 || count == batch_count_) return;
  batch_count_ = count;
  emit batchChanged();
}

void LandController::applyProductionBatch(const QVariantMap& state) {
  ++production_batch_seq_;
  if (state == production_batch_) return;
  production_batch_ = state;
  emit productionBatchChanged();
  const auto written = text_of(state, "last_item_id");
  if (!written.isEmpty()) {
    external_updated_ids_.insert(written);
    completion_refresh_pending_ = true;
    if (active_) scheduleCompletionSync();
  }
}

void LandController::readProductionBatch() {
  if (category_ != QLatin1String("air") || toolsWorkflow()) return;
  const auto status = text_of(production_batch_, "status");
  if (status == QLatin1String("checking") || status == QLatin1String("confirm")
      || status == QLatin1String("starting")) return;
  const auto sequence = production_batch_seq_;
  request(QStringLiteral("air.production_batch.state"), {},
      [this, sequence](bool ok, const QVariantMap& state, const QString&, const QVariantMap&) {
        if (ok && sequence == production_batch_seq_) applyProductionBatch(state);
      });
}

void LandController::previewProductionBatch() {
  if (category_ != QLatin1String("air") || toolsWorkflow() || !has_session_) return;
  const auto status = text_of(production_batch_, "status");
  if (status == QLatin1String("running") || status == QLatin1String("stopping")
      || status == QLatin1String("starting") || status == QLatin1String("checking")) return;
  if (hasUnsavedText() && !text_save_error_.isEmpty()) {
    applyProductionBatch({{"status", "error"}, {"detail", text_save_error_}});
    return;
  }
  applyProductionBatch({{"status", "checking"}});
  const auto sequence = production_batch_seq_;
  auto preview = [this, sequence] {
    if (sequence != production_batch_seq_) return;
    request(QStringLiteral("air.production_batch.preview"), {},
      [this, sequence](bool ok, QVariantMap plan, const QString& code, const QVariantMap& params) {
        if (sequence != production_batch_seq_) return;
        plan.insert("status", ok ? "confirm" : "error");
        if (!ok) plan.insert("detail", i18n_ ? i18n_->message(code, params) : code);
        applyProductionBatch(plan);
      });
  };
  if (!deferUntilTextSaved(preview)) preview();
}

void LandController::dismissProductionPreview() {
  const auto status = text_of(production_batch_, "status");
  if (status == QLatin1String("checking") || status == QLatin1String("confirm")
      || status == QLatin1String("error")) applyProductionBatch({});
}

void LandController::confirmProductionBatch() {
  if (text_of(production_batch_, "status") != QLatin1String("confirm") || !inference_) return;
  if (!inference_->productionRandomReady() || !inference_->debugReady()) {
    applyProductionBatch({{"status", "error"}, {"detail", inference_->synthesisErrorLabel().isEmpty()
        ? i18n_->message("service_not_ready", {}) : inference_->synthesisErrorLabel()}});
    return;
  }
  const QVariantMap payload{{"expected_revision", production_batch_.value("revision")},
                            {"replace_count", production_batch_.value("replace_count")},
                            {"confirm_replace", true}, {"speaker_id", production_batch_.value("speaker_id")},
                            {"synthesis", inference_->productionPayload(true)}};
  applyProductionBatch({{"status", "starting"}, {"total", production_batch_.value("total")}});
  const auto sequence = production_batch_seq_;
  const auto current = [this, sequence] { return sequence == production_batch_seq_; };
  inference_->saveSynthesisForNavigation([this, current, payload](bool saved, const QString& reason) {
    if (!current()) return;
    if (!saved) {
      applyProductionBatch({{"status", "error"}, {"detail", reason}});
      return;
    }
    request(QStringLiteral("air.production_batch.start"), payload,
        [this, current](bool ok, const QVariantMap& state, const QString& code, const QVariantMap& params) {
          if (!current()) return;  // An earlier event can already contain a newer slot.
          if (ok) applyProductionBatch(state);
          else applyProductionBatch({{"status", "error"}, {"detail", i18n_ ? i18n_->message(code, params) : code}});
        });
  }, current);
}

void LandController::stopProductionBatch() {
  if (text_of(production_batch_, "status") != QLatin1String("running")) return;
  const auto id = text_of(production_batch_, "batch_id");
  const auto sequence = production_batch_seq_;
  request(QStringLiteral("air.production_batch.stop"), {{"batch_id", id}},
      [this, sequence](bool ok, const QVariantMap& state, const QString& code, const QVariantMap& params) {
        if (!ok) setError(code, text_of(params, "detail"));
        else if (sequence == production_batch_seq_) applyProductionBatch(state);
      });
}

void LandController::startBatchGeneration() {
  if (!batch_state_.isEmpty()) return;
  if (!inference_ || !inference_->debugReady()) {
    setError(QStringLiteral("service_not_ready"), inference_ ? inference_->synthesisErrorLabel() : QString());
    return;
  }
  if (!trackGainSettled()) {
    setError(QStringLiteral("service_busy"), {});
    return;
  }
  if (player_) player_->pause();
  const auto item = rows_.itemCopy(selected_row_);
  const QString batch_id = QUuid::createUuid().toString(QUuid::WithoutBraces);
  batch_state_ = {{QStringLiteral("batch_id"), batch_id}, {QStringLiteral("item_id"), selected_id_},
                  {QStringLiteral("filename"), item.filename}, {QStringLiteral("text"), draft_base_},
                  {QStringLiteral("requested"), batch_count_}, {QStringLiteral("completed"), 0},
                  {QStringLiteral("failed"), 0}, {QStringLiteral("status"), QStringLiteral("starting")}};
  emit batchChanged();

  auto frozen = item.generationGuard();
  if (category_ == QLatin1String("land")) {
    frozen.insert("expected_revision", revision_);
    frozen.insert("expected_text", draft_base_);
    frozen.insert("expected_source_speaker_id", item.source_speaker_id);
  }
  if (hasGainTrack()) {
    frozen.insert("expected_track", QVariantList{audioBaseId(), playback_track_.value("edit_revision")});
    frozen.insert("expected_gain_db", saved_gain_db_);
  }
  frozen.insert("batch_id", batch_id);
  frozen.insert("count", batch_count_);
  frozen.insert("synthesis", inference_->productionPayload());
  const auto still_current = [this, batch_id, target = selected_id_] {
    return text_of(batch_state_, "batch_id") == batch_id && selected_id_ == target;
  };
  inference_->saveSynthesisForNavigation(
      [this, frozen, still_current](bool saved, const QString& reason) {
        if (!still_current()) return;
        if (!saved) {
          batch_state_.insert(QStringLiteral("status"), QStringLiteral("failed"));
          batch_error_ = reason;
          emit batchChanged();
          return;
        }
        request(QStringLiteral("land.batch.start"), frozen,
            [this, still_current](bool ok, const QVariantMap& state, const QString& code, const QVariantMap& params) {
              if (!still_current()) return;
              if (!ok) {
                batch_state_.insert(QStringLiteral("status"), QStringLiteral("failed"));
                batch_error_ = text_of(params, "detail");
                if (batch_error_.isEmpty()) batch_error_ = i18n_ ? i18n_->message(code, params) : code;
                emit batchChanged();
              } else if (text_of(batch_state_, "status") == QLatin1String("starting")) {
                acceptBatchState(state);
              }
            });
      }, still_current);
}

void LandController::acceptBatchState(const QVariantMap& state) {
  if (batch_state_.isEmpty() || text_of(state, "batch_id") != text_of(batch_state_, "batch_id")) return;
  const QString status = text_of(state, "status");
  const QString item = text_of(batch_state_, "item_id");
  if (text_of(state, "item_id") != item || text_of(state, "language") != language_
      || text_of(state, "project_id") != client_->openedProjectId()) return;
  if (category_ == QLatin1String("land")) adoptRevision(state.value("revision"));
  if (status == QLatin1String("adopted")) {
    clearBatchGeneration();
    if (category_ == QLatin1String("land") && state.contains("item")) {
      undo_available_ = true;
      acceptCommittedLandTracks({state.value("item")});
      emit stateChanged();
    } else {
      if (category_ == QLatin1String("air")) setAirRowWave(item, {});
      if (item == selected_id_) {
        clearAudio();
        loadAudio();
      }
    }
    return;
  }
  if (status == QLatin1String("cancelled")) {
    clearBatchGeneration();
    return;
  }
  batch_state_ = state;
  if (!batch_selection_ || batchCandidate(batch_selection_).isEmpty())
    batch_selection_ = state.value("current_track").toMap().value("number").toInt();
  batch_adopting_ = status == QLatin1String("adopting");
  batch_error_ = text_of(state, "detail");
  emit batchChanged();
}

QVariantMap LandController::batchCandidate(int number) const {
  if (number < 0) {
    const auto current = batch_state_.value("current_track").toMap();
    return current.value("number").toInt() == number ? current : QVariantMap{};
  }
  const auto candidates = batch_state_.value(QStringLiteral("candidates")).toList();
  for (const QVariant& value : candidates) {
    const auto candidate = value.toMap();
    if (candidate.value(QStringLiteral("number")).toInt() == number) return candidate;
  }
  return {};
}

void LandController::selectBatchCandidate(int number) {
  if (batch_adopting_ || batchCandidate(number).isEmpty() || batch_selection_ == number) return;
  batch_selection_ = number;
  emit batchChanged();
}

int LandController::batchPlaying() const {
  return batch_player_ && batch_player_->playing() ? batch_player_->currentItemId().toInt() : 0;
}

void LandController::playBatchCandidate(int number) {
  const auto candidate = batchCandidate(number);
  if (batch_adopting_ || candidate.isEmpty() || text_of(batch_state_, "status") != QLatin1String("ready")) return;
  if (!batch_player_) {
    batch_player_ = new PlaybackController(this);
    connect(batch_player_, &PlaybackController::playingChanged, this, &LandController::batchChanged);
    connect(batch_player_, &PlaybackController::lastErrorChanged, this, [this] {
      const QString code = batch_player_->lastErrorCode();
      if (code.isEmpty()) return;
      batch_error_ = batch_player_->lastErrorDetail();
      if (batch_error_.isEmpty()) batch_error_ = i18n_ ? i18n_->message(code, {}) : code;
      emit batchChanged();
    });
  }
  if (batchPlaying() == number) {
    batch_player_->stop();
    return;
  }
  if (player_) player_->pause();
  batch_error_.clear();
  // Both preview WAVs already contain their final level. Reuse the audio
  // thread for PCM playback without applying the track fader a second time.
  batch_player_->loadGainTrack(QString::number(number), text_of(candidate, "path"),
                               candidate.value(QStringLiteral("duration_ms")).toInt(), 0.0);
  batch_player_->play();
}

void LandController::adoptBatchCandidate() {
  if (batch_adopting_ || batch_selection_ <= 0 || selected_id_ != text_of(batch_state_, "item_id")
      || text_of(batch_state_, "status") != QLatin1String("ready")
      || batchCandidate(batch_selection_).isEmpty()) return;
  if (batch_player_) batch_player_->clear();
  batch_adopting_ = true;
  batch_error_.clear();
  emit batchChanged();
  const QString batch_id = text_of(batch_state_, "batch_id");
  request(QStringLiteral("land.batch.adopt"),
      {{"batch_id", batch_id}, {"number", batch_selection_}, {"item_id", selected_id_}, {"language", language_}},
      [this, batch_id](bool ok, const QVariantMap& state, const QString& code, const QVariantMap& params) {
        if (text_of(batch_state_, "batch_id") != batch_id) return;
        if (ok) {
          if (text_of(batch_state_, "status") == QLatin1String("ready")) acceptBatchState(state);
          return;
        }
        batch_adopting_ = false;
        batch_error_ = text_of(params, "detail");
        if (batch_error_.isEmpty()) batch_error_ = i18n_ ? i18n_->message(code, params) : code;
        emit batchChanged();
      });
}

void LandController::cancelBatchGeneration() {
  if (batch_state_.isEmpty() || batch_adopting_) return;
  const QString batch_id = text_of(batch_state_, "batch_id");
  clearBatchGeneration();
  request(QStringLiteral("land.batch.cancel"), {{QStringLiteral("batch_id"), batch_id}}, {});
}

void LandController::clearBatchGeneration() {
  if (batch_state_.isEmpty()) return;
  if (batch_player_) batch_player_->clear();
  batch_state_.clear();
  batch_selection_ = 0;
  batch_adopting_ = false;
  batch_error_.clear();
  emit batchChanged();
}

void LandController::confirmGenerate(bool remember) {
  if (!generate_confirm_visible_ || generate_confirm_saving_) return;
  if (!remember) {
    generate_confirm_visible_ = false;
    submitGenerate(true);
    return;
  }
  generate_confirm_saving_ = true;
  generate_confirm_error_.clear();
  emit audioChanged();
  request(QStringLiteral("settings.regeneration.acknowledge"), {},
      [this, context = generation_context_, target = selected_id_](bool ok, const QVariantMap&, const QString& code, const QVariantMap& params) {
        generate_confirm_saving_ = false;
        if (context != generation_context_ || !generationContextCurrent() || selected_id_ != target) {
          generate_confirm_visible_ = false;
          emit audioChanged();
          return;
        }
        if (!ok) {
          generate_confirm_error_ = i18n_ ? i18n_->message(code, params) : code;
          emit audioChanged();
          return;
        }
        generate_confirm_visible_ = false;
        submitGenerate(true);
      });
}

void LandController::cancelGenerate() {
  if (!generate_confirm_visible_ || generate_confirm_saving_) return;
  generate_confirm_visible_ = false;
  generate_confirm_slot_.clear();
  emit audioChanged();
}

void LandController::retryGeneration(const QString& item_id) {
  if (item_id != generation_item_ || generation_running_ || selectionLocked() || !inference_
      || inference_->productionSpeakerId() != generation_speaker_) return;
  // A submitted inference owns a frozen request. Failures before submission
  // or during track adoption still use the existing slot confirmation path.
  if (!generation_task_.isEmpty() && text_of(generation_detail_, "task_id") == generation_task_
      && generationPhase() == QLatin1String("failed")) {
    if (generation_language_ != language_ || !generate_confirm_slot_.isEmpty()) return;
    generation_context_ = inference_->productionContextGeneration();
    submitGenerate(true, item_id, generation_task_);
  } else if (category_ == QLatin1String("air")) {
    generateRow(rows_.rowForId(item_id));
  } else withGenerationReference(item_id, [this, item_id] { submitGenerate(true, item_id); });
}

void LandController::submitGenerate(bool confirm_replace, const QString& item_id, const QString& retry_task) {
  if (!generationContextCurrent() || !inference_->productionGenerationAllowed()) {
    generate_confirm_slot_.clear();
    emit audioChanged();
    return;
  }
  const QString target = !generate_confirm_slot_.isEmpty() ? text_of(generate_confirm_slot_, "item_id")
      : item_id.isEmpty() ? selected_id_ : item_id;
  const int target_row = rows_.rowForId(target);
  if (target.isEmpty() || target_row < 0 || generating_) return;
  if (retry_task.isEmpty() && inference_->productionGenerationState() == QLatin1String("preparing")) {
    withGenerationReference(target, [this, confirm_replace, target] { submitGenerate(confirm_replace, target); });
    return;
  }
  const QString speaker = inference_->productionSpeakerId();
  const QString filename = rows_.itemCopy(target_row).filename;
  generate_confirm_visible_ = false;
  waiting_reference_item_ = target;
  QVariantMap frozen;
  if (!retry_task.isEmpty()) {
    frozen.insert(QStringLiteral("task_id"), retry_task);
  } else {
    frozen = category_ == QLatin1String("air") ? generate_confirm_slot_
        : QVariantMap{{"item_id", target}, {"expected_revision", revision_}};
    generate_confirm_slot_.clear();
    frozen.insert("confirm_replace", confirm_replace);
    frozen.insert(QStringLiteral("synthesis"), inference_->productionPayload(true));
  }
  const auto owner = project_generation_;
  const QString project = client_ ? client_->openedPath() : QString();
  const auto still_current = [this, owner, project, context = generation_context_] {
    return client_ && project_generation_ == owner && client_->openedPath() == project
        && context == generation_context_ && generationContextCurrent();
  };
  auto submit = [this, frozen, target, filename, speaker, still_current](bool saved, const QString& reason) {
    if (!still_current() || waiting_reference_item_ != target) return;
    waiting_reference_item_.clear();
    if (!saved) {
      if (!reason.isEmpty() && reason != inference_->productionGenerationHint())
        setError(QStringLiteral("land_audio_generate_failed"), reason);
      emit audioChanged(); emit stateChanged();
      return;
    }
    generating_ = true;
    generate_item_id_ = generation_item_ = target;
    generation_speaker_ = speaker;
    generation_task_.clear();
    generation_loudness_ = true;
    generation_file_ = filename;
    generation_started_ = QDateTime::currentMSecsSinceEpoch();
    generation_finished_ = 0;
    std::fprintf(stderr, "[production_timing] event=submit epoch_ms=%lld task_id=pending item_id=%s\n",
        generation_started_, target.toUtf8().constData());
    updateGeneration({{QStringLiteral("status"), QStringLiteral("running")},
                      {QStringLiteral("stage"), QStringLiteral("preparing")}});
    emit audioChanged(); emit stateChanged();
    request(frozen.contains(QStringLiteral("task_id")) ? QStringLiteral("task.retry")
                                                      : QStringLiteral("land.audio.generate"), frozen,
          [this, frozen, item_id = target](bool ok, const QVariantMap& payload, const QString& code,
                 const QVariantMap& params) {
            if (!ok) {
              generating_ = false;
              generate_item_id_.clear();
              updateGeneration({{QStringLiteral("status"), QStringLiteral("failed")},
                                {QStringLiteral("message"), text_of(params, "detail").isEmpty() || code.endsWith(QLatin1String("_audio_reference_missing"))
                                    ? (i18n_ ? i18n_->message(code, params) : code) : text_of(params, "detail")}});
              if (code == QLatin1String("land_audio_replace_requires_confirm") && selected_id_ == item_id) {
                // 提交期间别处给这个槽加了音频：摆确认条，不静默覆盖。
                if (category_ == QLatin1String("air")) generate_confirm_slot_ = frozen;
                generate_confirm_visible_ = true;
                emit audioChanged();
                emit stateChanged();
                return;
              }
              if (code == QLatin1String("air_slot_changed")) {
                generation_reconfirm_.insert(item_id);
                if (active_) loadPage(false);
              }
              setError(code, text_of(params, "detail"));
              emit audioChanged();
              emit stateChanged();
              return;
            }
            clearError();
            generation_reconfirm_.remove(item_id);
            generate_task_id_ = payload.value(QStringLiteral("task_id")).toString();
            generation_task_ = generate_task_id_;
            std::fprintf(stderr, "[production_timing] event=accepted epoch_ms=%lld task_id=%s item_id=%s\n",
                QDateTime::currentMSecsSinceEpoch(), generation_task_.toUtf8().constData(), generation_item_.toUtf8().constData());
            updateGeneration({{QStringLiteral("status"), QStringLiteral("queued")},
                              {QStringLiteral("stage"), QStringLiteral("queued")}});
            refreshGeneration();
            emit audioChanged();
            emit stateChanged();
          });
  };
  if (retry_task.isEmpty()) inference_->saveSynthesisForNavigation(std::move(submit), still_current);
  else submit(true, {});
}

void LandController::refreshGeneration() {
  const QString task = generate_task_id_;
  if (task.isEmpty()) return;
  request(QStringLiteral("task.detail"), {{QStringLiteral("task_id"), task}},
      [this, task](bool ok, const QVariantMap& detail, const QString&, const QVariantMap&) {
    if (!ok || generate_task_id_ != task) return;
    const QString status = text_of(detail, "status");
    if (status == QLatin1String("succeeded")) {
      updateGeneration({{QStringLiteral("status"), QStringLiteral("running")},
                        {QStringLiteral("stage"), QStringLiteral("registering_audio")}});
    } else updateGeneration(detail);
    if (status != QLatin1String("failed") && status != QLatin1String("cancelled")
        && status != QLatin1String("interrupted") && status != QLatin1String("paused")) return;
    generating_ = false;
    generate_task_id_.clear(); generate_item_id_.clear();
    setError(QStringLiteral("land_audio_generate_failed"), text_of(detail, "error").isEmpty()
        ? text_of(detail, "message") : text_of(detail, "error"));
    emit audioChanged(); emit stateChanged();
    if (active_) loadPage(false);
  });
}

void LandController::updateGeneration(const QVariantMap& detail) {
  generation_detail_ = detail;
  const QString status = text_of(detail, "status");
  generation_running_ = status == QLatin1String("queued") || status == QLatin1String("preflighting")
      || status == QLatin1String("running") || status == QLatin1String("cancelling");
  if (!generation_running_) generation_finished_ = QDateTime::currentMSecsSinceEpoch();
  if (generation_running_ && active_) generation_clock_.start();
  else generation_clock_.stop();
  emit generationChanged();
}

QString LandController::generationPhase() const {
  if (!generation_started_) return {};
  const QString status = text_of(generation_detail_, "status");
  const QString stage = text_of(generation_detail_, "stage");
  QString phase = QStringLiteral("preparing");
  if (status == QLatin1String("paused")) phase = QStringLiteral("failed");
  else if (stage == QLatin1String("waiting_warmup")) phase = stage;
  else if (status == QLatin1String("queued")) phase = QStringLiteral("queued");
  else if (status == QLatin1String("failed") || status == QLatin1String("interrupted")
           || status == QLatin1String("error")) phase = QStringLiteral("failed");
  else if (status == QLatin1String("cancelled")) phase = status;
  else if (status == QLatin1String("needs_manual")) phase = QStringLiteral("needs_manual");
  else if (status == QLatin1String("succeeded")) phase = QStringLiteral("completed");
  else if (status == QLatin1String("skipped")) phase = QStringLiteral("skipped");
  else if (status == QLatin1String("pending")) phase = QStringLiteral("track_pending");
  else if (stage.contains(QLatin1String("checkpoint")) || stage.contains(QLatin1String("saving"))
           || stage == QLatin1String("registering_audio") || stage.endsWith(QLatin1String("item_completed"))) phase = QStringLiteral("saving");
  else if (stage == QLatin1String("audio_processing")) phase = generation_loudness_
      ? QStringLiteral("processing") : QStringLiteral("preparing_no_loudness");
  else if (stage.contains(QLatin1String("synthesis"))) phase = QStringLiteral("synthesis");
  else if (stage.contains(QLatin1String("reference"))) phase = QStringLiteral("reference");
  else if (stage.contains(QLatin1String("loading")) || stage.contains(QLatin1String("import"))
           || stage.contains(QLatin1String("frontend")) || stage.contains(QLatin1String("device"))) phase = QStringLiteral("warming");
  return phase;
}

QString LandController::generationStageLabel() const {
  const QString phase = generationPhase();
  if (i18n_ && text_of(generation_detail_, "status") == QLatin1String("paused"))
    return i18n_->text(QStringLiteral("training.task.status.paused"));
  return !i18n_ || phase.isEmpty() ? QString() : i18n_->text(QStringLiteral("production.generation.") + phase);
}

double LandController::generationProgress() const {
  const auto progress = generation_detail_.value(QStringLiteral("progress"));
  return progress.isValid() && !progress.isNull() ? progress.toDouble() : -1;
}

QString LandController::generationError() const {
  if (generation_running_ || generationPhase() == QLatin1String("completed")) return {};
  const QString error = text_of(generation_detail_, "error");
  return error.isEmpty() ? text_of(generation_detail_, "message") : error;
}

QString LandController::generationLabel() const {
  if (!generation_started_ || !i18n_) return {};
  const qint64 now = generation_running_ ? QDateTime::currentMSecsSinceEpoch() : generation_finished_;
  return i18n_->text(QStringLiteral("production.generation.summary"),
      {{QStringLiteral("file"), generation_file_},
       {QStringLiteral("stage"), generationStageLabel()},
       {QStringLiteral("seconds"), qMax<qint64>(0, (now - generation_started_) / 1000)}});
}

QString LandController::exportConfirmText() const {
  if (!i18n_) return QString();
  return i18n_->text(QStringLiteral("land.export.confirm_text"),
                     {{QStringLiteral("count"), export_conflicts_}});
}

void LandController::generateExport() { exportScope(QStringLiteral("all")); }

void LandController::exportScope(const QString& scope) {
  if (!has_session_ || export_busy_ || exporting_) return;
  QVariantMap selection;
  if (scope == QLatin1String("current")) {
    if (selected_id_.isEmpty()) return;
    selection.insert(QStringLiteral("item_ids"), QVariantList{selected_id_});
  } else if (scope == QLatin1String("group")) {
    if (category_ != QLatin1String("land") || group_id_.isEmpty()) return;
    selection.insert(QStringLiteral("display_category"), group_id_);
  } else if (scope != QLatin1String("all")) {
    return;
  }
  previewExport(selection);
}

void LandController::previewExport(const QVariantMap& selection) {
  saveTrackGain();
  if (!pending_gain_.isEmpty() || clip_edit_pending_) {
    if (!deferred_export_) deferred_export_ = [this, selection] { previewExport(selection); };
    return;
  }
  export_selection_ = selection;
  if (!toolsWorkflow()) {
    // The production start request also reports conflicts before writing.
    startExport(false);
    return;
  }
  export_busy_ = true;
  export_confirm_visible_ = false;
  export_status_.clear();
  emit exportChanged();
  request(QStringLiteral("land.export.preview"), export_selection_,
          [this](bool ok, const QVariantMap& payload, const QString& code,
                 const QVariantMap& params) {
            export_busy_ = false;
            if (!ok) {
              setError(code, text_of(params, "detail"));
              emit exportChanged();
              return;
            }
            clearError();
            if (payload.value(QStringLiteral("ready")).toInt() == 0) {
              export_status_ = i18n_ ? i18n_->text(QStringLiteral("land.export.none"))
                                     : QString();
              emit exportChanged();
              return;
            }
            export_conflicts_ = payload.value(QStringLiteral("conflicts")).toInt();
            if (export_conflicts_ > 0) {
              export_selection_.insert(QStringLiteral("target_token"), payload.value(QStringLiteral("target_token")));
              export_confirm_visible_ = true;
              emit exportChanged();
              return;
            }
            startExport(false);
          });
}

QString LandController::exportSummary(const QVariantMap& payload) const {
  if (!i18n_) return {};
  auto message = i18n_->text(QStringLiteral("land.export.done"),
      {{QStringLiteral("added"), payload.value(QStringLiteral("added")).toInt()},
       {QStringLiteral("overwritten"), payload.value(QStringLiteral("overwritten")).toInt()},
       {QStringLiteral("skipped"), payload.value(QStringLiteral("skipped")).toInt()},
       {QStringLiteral("failures"), payload.value(QStringLiteral("failures")).toInt()}});
  if (payload.value(QStringLiteral("cancelled")).toBool())
    message.prepend(i18n_->text(QStringLiteral("land.export.cancelled")) + QStringLiteral(" · "));
  const auto detail = text_of(payload, "detail");
  const auto suffix = detail.isEmpty() ? text_of(payload, "destination") : detail;
  if (!suffix.isEmpty()) message += QStringLiteral(" · ") + suffix;
  return message;
}

void LandController::startExport(bool overwrite, bool skipExisting) {
  saveTrackGain();
  if (!pending_gain_.isEmpty() || clip_edit_pending_) {
    if (!deferred_export_) deferred_export_ = [this, overwrite, skipExisting] { startExport(overwrite, skipExisting); };
    return;
  }
  export_confirm_visible_ = false;
  export_busy_ = true;
  export_progress_ = 0;
  export_status_ = i18n_ ? i18n_->text(QStringLiteral("land.export.running")) : QString();
  emit exportChanged();
  QVariantMap payload = export_selection_;
  payload.insert(QStringLiteral("overwrite"), overwrite);
  if (skipExisting) payload.insert(QStringLiteral("skip_existing"), true);
  request(QStringLiteral("land.export.start"), payload,
          [this](bool ok, const QVariantMap& payload, const QString& code,
                 const QVariantMap& params) {
            export_busy_ = false;
            if (!ok) {
              exporting_ = false;
              export_status_.clear();
              setError(code, text_of(params, "detail"));
              emit exportChanged();
              return;
            }
            clearError();
            if (!payload.value(QStringLiteral("started")).toBool()) {
              const int conflicts = payload.value(QStringLiteral("conflicts")).toInt();
              if (payload.value(QStringLiteral("skipped")).toInt() > 0) {
                export_progress_ = 100;
                export_status_ = exportSummary(payload);
              } else if (conflicts > 0) {
                export_status_.clear();
                // 预览之后目标才出现：回到确认条，不静默覆盖。
                export_conflicts_ = conflicts;
                export_selection_.insert(QStringLiteral("target_token"), payload.value(QStringLiteral("target_token")));
                export_confirm_visible_ = true;
              } else {
                export_status_ = i18n_ ? i18n_->text(QStringLiteral("land.export.none"))
                                       : QString();
              }
              emit exportChanged();
              return;
            }
            exporting_ = true;
            export_jobs_ = payload.value(QStringLiteral("jobs")).toList().size();
            export_status_ = i18n_ ? i18n_->text(QStringLiteral("land.export.running"))
                                   : QString();
            emit exportChanged();
          });
}

void LandController::confirmExport() {
  if (!export_confirm_visible_ || export_busy_) return;
  startExport(true);
}

void LandController::skipExistingExports() {
  if (!export_confirm_visible_ || export_busy_) return;
  startExport(false, true);
}

void LandController::cancelExport() {
  if (export_confirm_visible_) {
    deferred_export_ = {};
    export_confirm_visible_ = false;
    emit exportChanged();
    return;
  }
  if (!exporting_) return;
  request(QStringLiteral("land.export.cancel"), {},
          [this](bool ok, const QVariantMap& payload, const QString&, const QVariantMap&) {
            if (!ok) return;
            if (payload.value(QStringLiteral("cancelled")).toInt() > 0) {
              export_status_ = i18n_ ? i18n_->text(QStringLiteral("land.export.cancelled"))
                                     : QString();
              emit exportChanged();
            }
          });
}

}  // namespace vocalis::app
