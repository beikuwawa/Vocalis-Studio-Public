#include "app/service_client.h"
#include "app/diagnostic.h"
#include <algorithm>
#include <iterator>

#include <QCoreApplication>
#include <QDateTime>
#include <QDir>
#include <QEventLoop>
#include <QFileInfo>
#include <QRegularExpression>
#include <QTimer>
#include <QVariantList>

#include <cstdio>

#include "app/i18n_catalog.h"
#include "ipc/envelope.h"
#include "qt/qprocess_transport.h"

namespace vocalis::app {
namespace {

// 按键取字符串：结果一律落成精确类型，不经 QVariant/var（QML 绑定纪律）。
QString qstr(const vocalis::json::Value& obj, const char* key) {
  const vocalis::json::Value& v = obj.at(key);
  return v.is_string() ? QString::fromStdString(v.as_string()) : QString();
}

QString rep_code(const vocalis::json::Value& payload) {
  return QString::fromStdString(vocalis::ipc::rep_error_code(payload));
}

// QVariant ↔ vocalis::json::Value 双向（M4 B3 settings.* 载荷）。QVariantMap
// 只在 C++ 内部流转；嵌套 object/array 递归，未知类型按字符串收敛（不进协议帧）。
vocalis::json::Value toJsonValue(const QVariant& value) {
  // JSON null becomes an invalid QVariant on read. Preserve that identity on
  // the return trip (e.g. per-source sample_rate); an empty QString is still a
  // string and must not become null just because QString::isNull() is true.
  if (!value.isValid() || value.typeId() == QMetaType::Nullptr)
    return vocalis::json::Value::null();
  switch (value.typeId()) {
    case QMetaType::Bool:
      return vocalis::json::Value::boolean(value.toBool());
    case QMetaType::Int:
    case QMetaType::LongLong:
    case QMetaType::UInt:
    case QMetaType::ULongLong: {
      bool ok = false;
      const qint64 integer = value.toLongLong(&ok);
      return ok ? vocalis::json::Value::integer(integer) : vocalis::json::Value::null();
    }
    case QMetaType::Float:
    case QMetaType::Double:
      return vocalis::json::Value::number(value.toDouble());
    case QMetaType::QString:
      return vocalis::json::Value::str(value.toString().toStdString());
    case QMetaType::QStringList: {
      // QStringList 的元类型不是 QVariantList：漏掉这一支会掉进 default 变成空串
      // （实测 tools.installer.resolve 的 requested 因此变成 ""，服务回 bad_params）。
      vocalis::json::Value::Array items;
      const QStringList list = value.toStringList();
      items.reserve(list.size());
      for (const QString& item : list) items.push_back(toJsonValue(item));
      return vocalis::json::Value::array(std::move(items));
    }
    case QMetaType::QVariantList: {
      vocalis::json::Value::Array items;
      const QVariantList list = value.toList();
      items.reserve(list.size());
      for (const QVariant& item : list) items.push_back(toJsonValue(item));
      return vocalis::json::Value::array(std::move(items));
    }
    case QMetaType::QVariantMap: {
      vocalis::json::Value::Object members;
      const QVariantMap map = value.toMap();
      for (auto it = map.constBegin(); it != map.constEnd(); ++it) {
        members.emplace(it.key().toStdString(), toJsonValue(it.value()));
      }
      return vocalis::json::Value::object(std::move(members));
    }
    default:
      break;
  }
  return vocalis::json::Value::str(value.toString().toStdString());
}

QVariant fromJsonValue(const vocalis::json::Value& value) {
  if (value.is_null()) return QVariant();
  if (value.is_bool()) return value.as_bool();
  if (value.is_int()) return static_cast<qlonglong>(value.as_int());
  if (value.is_double()) return value.as_double();
  if (value.is_string()) return QString::fromStdString(value.as_string());
  if (value.is_array()) {
    QVariantList list;
    list.reserve(static_cast<int>(value.as_array().size()));
    for (const vocalis::json::Value& item : value.as_array()) list.append(fromJsonValue(item));
    return list;
  }
  if (value.is_object()) {
    QVariantMap map;
    for (const auto& [key, member] : value.as_object()) {
      map.insert(QString::fromStdString(key), fromJsonValue(member));
    }
    return map;
  }
  return QVariant();
}

}  // namespace

QVariantMap params_from_payload(const vocalis::json::Value& payload) {
  if (!payload.is_object()) return QVariantMap();
  return fromJsonValue(payload).toMap();
}

ServiceClient::ServiceClient(QString serviceCommand, QString workDir, I18nCatalog* i18n,
                             QObject* parent)
    : QObject(parent),
      i18n_(i18n),
      service_command_(std::move(serviceCommand)),
      work_dir_(std::move(workDir)),
      recent_model_(i18n),
      audio_model_(i18n) {
  const auto filterWorkflow = [this](QSortFilterProxyModel& model, const QString& workflow) {
    model.setFilterRole(RecentModel::WorkflowRole);
    model.setFilterRegularExpression(QRegularExpression::anchoredPattern(workflow));
    model.setSourceModel(&recent_model_);
  };
  filterWorkflow(tools_recent_, QStringLiteral("tools"));
  filterWorkflow(gsv_recent_, QStringLiteral("gsv"));
  canvas_refresh_.setSingleShot(true);
  connect(&canvas_refresh_, &QTimer::timeout, this, &ServiceClient::fetchCanvasOverview);
  // Metadata can trigger the new canvas request before projectOpened is emitted.
  // Only discard a previous project's state, including copies with identical IDs.
  connect(this, &ServiceClient::projectMetadataChanged, this,
          [this, path = QString(), id = QString(), language = QString()]() mutable {
    if (path == opened_path_ && id == openedProjectId() && language == openedLanguage()) return;
    path = opened_path_;
    id = openedProjectId();
    language = openedLanguage();
    ++canvas_overview_generation_;
    refreshCanvasOverview();
    if (recent_completion_view_ == "workspace-overview") restartRecentCompletion();
    canvas_preselections_.clear();
    if (canvas_overview_.isEmpty()) return;
    canvas_overview_ = {{QStringLiteral("available"), false},
                        {QStringLiteral("project"), QVariantMap()},
                        {QStringLiteral("lanes"), QVariantList()}};
    emit canvasOverviewChanged();
  });
  connect(this, &ServiceClient::projectOpened, this, [this] {
    lyrics_import_busy_ = false;
    lyrics_import_phase_.clear();
    lyrics_import_error_.clear();
    lyrics_import_params_.clear();
    emit lyricsImportChanged();
    emit projectMetadataChanged();
  });
  connect(&notifier_, &NotifyCoalescer::fire, this, [this](int flags) {
    if (flags & NotifyCoalescer::State) emit stateChanged();
    if (flags & NotifyCoalescer::Busy) emit busyChanged();
    if (flags & NotifyCoalescer::Derived) emit derivedChanged();
    if (flags & NotifyCoalescer::Error) emit lastErrorChanged();
  });
  // 行数变化只影响派生标签，合并到同一轮再加热下游绑定。
  connect(&recent_model_, &RecentModel::countChanged, this,
          [this] { notifier_.request(NotifyCoalescer::Derived); });
  if (i18n_) {
    // 切语言：状态/汇总/错误文案全部按目录现算，合并进同一轮重发。
    connect(i18n_, &I18nCatalog::languageChanged, this, [this] {
      notifier_.request(NotifyCoalescer::State | NotifyCoalescer::Derived |
                        NotifyCoalescer::Error);
      emit lyricsImportChanged();
      emit projectLocationChanged();
    });
  }
}

ServiceClient::~ServiceClient() = default;

QString ServiceClient::openedCreatedAtLabel() const {
  const QString raw = opened_config_.value(QStringLiteral("created_at")).toString();
  const QDateTime stamp = QDateTime::fromString(raw, Qt::ISODate);
  return stamp.isValid() ? stamp.toLocalTime().toString(QStringLiteral("yyyy-MM-dd HH:mm")) : raw;
}
QStringList ServiceClient::openedSpeakers() const {
  QStringList names;
  for (const auto& entry : opened_config_.value(QStringLiteral("speakers")).toList())
    names.append(entry.toMap().value(QStringLiteral("name")).toString());
  return names;
}
QStringList ServiceClient::openedSpeakerIds() const {
  QStringList ids;
  for (const auto& entry : opened_config_.value(QStringLiteral("speakers")).toList())
    ids.append(entry.toMap().value(QStringLiteral("id")).toString());
  return ids;
}
QString ServiceClient::openedLyricsStatus() const {
  return opened_config_.value(QStringLiteral("lyrics")).toMap().value(QStringLiteral("status")).toString();
}
QString ServiceClient::openedLyricsOriginalFilename() const {
  return opened_config_.value(QStringLiteral("lyrics")).toMap().value(QStringLiteral("original_filename")).toString();
}

QString landSpeakerImportWarning(const QVariantMap& result) {
  const auto errors = result.value(QStringLiteral("speaker_errors")).toList();
  if (errors.isEmpty()) return {};
  const QString first = errors.first().toMap().value(QStringLiteral("message")).toString();
  return QStringLiteral("\n说话人归属有 %1 项需更正。%2").arg(errors.size()).arg(first);
}

QString ServiceClient::lyricsImportStatus() const {
  if (!i18n_) return lyrics_import_phase_;
  if (!lyrics_import_error_.isEmpty()) return i18n_->message(lyrics_import_error_, lyrics_import_params_);
  if (lyrics_import_busy_) return i18n_->text(QStringLiteral("project.workspace.lyrics_importing"));
  if (lyrics_import_phase_ != QLatin1String("done")) return {};
  const bool has_notes = lyrics_import_params_.value(QStringLiteral("notes_written")).toInt() > 0;
  return i18n_->text(has_notes ? QStringLiteral("project.workspace.lyrics_import_summary_notes")
                               : QStringLiteral("project.workspace.lyrics_import_summary"), lyrics_import_params_)
       + lyrics_import_params_.value(QStringLiteral("speaker_warning")).toString();
}

QString ServiceClient::stateLabel() const {
  const char* key = nullptr;
  if (state_ == QLatin1String("ready")) key = "status.ready";
  else if (state_ == QLatin1String("connecting")) key = "status.connecting";
  else if (state_ == QLatin1String("disconnected")) key = "status.disconnected";
  else if (state_ == QLatin1String("stopped")) key = "status.stopped";
  else key = "status.starting";
  // 无目录（探测路径）直接回稳定码；有目录回本地化文案。
  return i18n_ ? i18n_->text(QLatin1String(key)) : state_;
}

QString ServiceClient::summaryLabel() const {
  if (!i18n_) return QString::number(recent_model_.count());
  if (busy_) return i18n_->text(QStringLiteral("status.busy"));
  return i18n_->text(QStringLiteral("status.count"),
                     {{QStringLiteral("count"), recent_model_.count()}});
}

QVariantMap ServiceClient::repParams(const vocalis::ipc::Envelope& rep) const {
  // params 全量转换（bool/double/array/object 都保留）：needs_restore 的
  // project_id 是字符串，same_id_copies 的 others 是对象数组——只收 string/int 会丢。
  return params_from_payload(rep.payload.at("params"));
}

bool ServiceClient::recentEmpty() const {
  return recent_model_.count() == 0 && !busy_;
}

bool ServiceClient::canOpen() const {
  return state_ == QLatin1String("ready") && !busy_;
}

QString ServiceClient::lastError() const {
  // 稳定码 + 原始参数经目录渲染；无目录（探测路径）回稳定码本身。
  return i18n_ ? i18n_->message(last_error_, last_error_params_) : last_error_;
}

void ServiceClient::setState(const QString& state, const QString& detail) {  if (state_ == state && status_detail_ == detail) return;
  state_ = state;
  status_detail_ = detail;
  notifier_.request(NotifyCoalescer::State | NotifyCoalescer::Derived);
}

void ServiceClient::setBusy(bool busy) {
  if (busy_ == busy) return;
  busy_ = busy;
  notifier_.request(NotifyCoalescer::Busy | NotifyCoalescer::Derived);
}

void ServiceClient::markAction() {
  last_tx_ = 0;
  last_rx_ = 0;
  last_elapsed_ms_ = 0;
  action_timer_.restart();
}

void ServiceClient::start() {
  if (started_) return;
  started_ = true;
  setState(QStringLiteral("connecting"), {});

  channel_.set_event_callback([this](const vocalis::ipc::Envelope& env) {
    if (env.op == "service.shutdown.waiting") {
      emit shutdownWaiting(qstr(env.payload, "token"), qstr(env.payload, "reason"));
      return;
    }
    if (env.op == "service.shutdown.prepared") {
      emit shutdownPrepared(qstr(env.payload, "token"));
      return;
    }
    if (env.op == "service.shutdown.ready") {
      cleanup_confirmed_ = true;
      return;
    }
    if (env.op == "service.shutdown.failed") {
      emit shutdownFailed(qstr(env.payload, "detail"));
      return;
    }
    if (env.op == "service.protocol_error") {
      status_detail_ = QStringLiteral("protocol_error: %1")
                           .arg(QString::fromStdString(env.payload.at("code").as_string()));
      notifier_.request(NotifyCoalescer::State);
      return;
    }
    if (env.op == "project.lyrics.import.state") {
      applyLyricsImportEvent(fromJsonValue(env.payload).toMap());
      return;
    }
    // M4 B5：打包事件交给 PackController（state/job/log 三种，单向无应答）。
    if (env.op == "pack.state" || env.op == "pack.job" || env.op == "pack.log" ||
        env.op == "pack.fmod.default") {
      emit packEvent(QString::fromStdString(env.op), fromJsonValue(env.payload).toMap());
      return;
    }
    if (env.op == "audio_desk.speech.state") {
      emit deskEvent(QString::fromStdString(env.op), fromJsonValue(env.payload).toMap());
      return;
    }
    // M4 B6：作者适配事件交给 AuthorController（job/log）。
    if (env.op == "author.job" || env.op == "author.log") {
      emit authorEvent(QString::fromStdString(env.op), fromJsonValue(env.payload).toMap());
      return;
    }
    // M5.3 四阶段：ASR 清单冻结/提交与 04 导出事件交给对应页控制器。
    if (env.op == "flow.asr.progress" || env.op == "flow.asr.done"
        || env.op == "flow.asr.failed" || env.op == "flow.export.progress"
        || env.op == "flow.export.done" || env.op == "flow.export.failed"
        || env.op == "flow.cards.inspect.state" || env.op == "flow.annotation.editor.state"
        || env.op == "flow.reference_asr.state" || env.op == "flow.infer.session.changed") {
      emit flowEvent(QString::fromStdString(env.op), fromJsonValue(env.payload).toMap());
      return;
    }
    // M4 训练页：任务/检查/设备事件交给 TrainingController。
    if (env.op == "task.changed" || env.op == "task.log"
        || env.op == "train.check.partial" || env.op == "train.check.done"
        || env.op == "train.device.inventory"
        || env.op == "flow.models.external.changed"
        || env.op == "train.annotation.changed" || env.op == "train.annotation.error") {
      emit trainingEvent(QString::fromStdString(env.op), fromJsonValue(env.payload).toMap());
      return;
    }
    // M6 陆战：音频准备与导出进度/完成回推交给 LandController。
    if (env.op == "land.revision.changed" || env.op == "land.audio.changed" || env.op == "land.export.progress"
        || env.op == "land.export.done" || env.op == "land.generated"
        || env.op == "air.audio.changed" || env.op == "air.export.progress"
        || env.op == "air.export.done" || env.op == "air.generated"
        || env.op == "land.batch.changed" || env.op == "air.batch.changed"
        || env.op == "air.production_batch.changed"
        || env.op == "land.completion.changed" || env.op == "air.completion.changed") {
      const auto op = QString::fromStdString(env.op);
      const auto event = fromJsonValue(env.payload).toMap();
      const auto state = event.value("state").toString();
      const bool changed = (op.endsWith(".audio.changed") && state == "ready" && event.value("has_track").toBool())
          || (op.endsWith(".batch.changed") && event.value("status").toString() == "adopted")
          || (op.endsWith(".export.done") && event.value("files").toInt() > 0)
          || (op.endsWith(".completion.changed") && ((state == "ready" && event.contains("revision"))
              || (state == "external_updated" && !event.value("updated_ids").toList().isEmpty())));
      if (changed && op.startsWith(opened_category_ + QLatin1Char('.'))
          && event.value("project_id").toString() == openedProjectId()
          && QDir::cleanPath(event.value("project_path").toString()) == QDir::cleanPath(opened_path_)
          && (event.value("language").toString().isEmpty() || event.value("language").toString() == openedLanguage()))
        invalidateProduction();
      emit landEvent(op, event);
      return;
    }
    // 工具枢纽：六个面板的作业状态统一转发（迁移 / 手动调整 / 工具包 / 裁剪 / 安装器）。
    // 各 controller 连 toolsEvent 后按 op 名挑自己那份。2026-11-05 修：原来只转发
    // tools.migration.state，四个新面板的 tools.<域>.state 全被这里吞掉，进度、
    // 完成、失败、取消永远到不了界面（作业看似一直在跑）。
    const bool tools_state_event =
        env.op.size() >= 12 && env.op.compare(0, 6, "tools.") == 0 &&
        env.op.compare(env.op.size() - 6, 6, ".state") == 0;
    if (tools_state_event || env.op == "tools.manual.prepared" || env.op == "components.state"
        || env.op == "components.gsv.changed" || env.op == "components.asr.models.changed") {
      emit toolsEvent(QString::fromStdString(env.op), fromJsonValue(env.payload).toMap());
      return;
    }
    if (env.op == "project.workspace.lanes") {
      const auto values = fromJsonValue(env.payload).toMap();
      if (values.value("generation").toString() != QString::number(canvas_overview_generation_) ||
          values.value("path").toString() != opened_path_) return;
      const auto initial = values.value("overview").toMap();
      if (!canvas_busy_ || canvas_overview_.value("available").toBool() || !currentCanvasProject(initial)) return;
      canvas_overview_ = initial;
      mergeCanvasPreselections(canvas_overview_);
      emit canvasOverviewChanged();
      return;
    }
    if(env.op=="project.completion.changed"){
      applyRecentCompletion(fromJsonValue(env.payload).toMap());return;
    }
    // M1 不消费心跳；其余事件（未来批次）暂不接。
  });
  channel_.set_disconnect_callback([this](const vocalis::ipc::DisconnectInfo& info) {
    if (cleanup_confirmed_ && info.reason == vocalis::ipc::DisconnectReason::CleanEof) {
      shutdown_complete_ = true;
      setState(QStringLiteral("stopped"), {});
      emit shutdownReady();
      return;
    }
    if (lyrics_import_busy_) {
      lyrics_import_busy_ = false;
      lyrics_import_error_ = QStringLiteral("service_not_ready");
      emit lyricsImportChanged();
    }
    setBusy(false);
    setState(QStringLiteral("disconnected"),
             QStringLiteral("%1 %2")
                 .arg(QString::fromUtf8(vocalis::ipc::disconnect_reason_name(info.reason)),
                      QString::fromStdString(info.detail)));
  });

  std::string err;
  if (!channel_.start(std::make_unique<vocalis::qt::QProcessTransport>(),
                      service_command_.toStdString(), work_dir_.toStdString(), &err)) {
    setState(QStringLiteral("disconnected"), QString::fromStdString(err));
    return;
  }

  vocalis::json::Value::Object hello;
  hello["proto"] = vocalis::json::Value::integer(vocalis::ipc::kProtocolVersion);
  hello["client"] = vocalis::json::Value::str("vocalis-cpp-frontend/0.1");
  hello["pid"] = vocalis::json::Value::integer(vocalis::ipc::current_process_id());
  channel_.request("app.hello", vocalis::json::Value::object(std::move(hello)),
                   [this](const vocalis::ipc::Envelope& rep) {
                     if (!rep.ok) {
                       setState(QStringLiteral("disconnected"), rep_code(rep.payload));
                       return;
                     }
                     setState(QStringLiteral("ready"), {});
                     refreshRecent();  // 首屏列表；探针等 recentLoaded 再计打开动作
                   });
}

void ServiceClient::mergeCanvasPreselections(QVariantMap& overview) const {
  if (canvas_preselections_.isEmpty()) return;
  auto lanes = overview.value("lanes").toList();
  for (auto& entry : lanes) {
    auto row = entry.toMap();
    const auto change = canvas_preselections_.value(row.value("id").toString()).toMap();
    if (change.isEmpty()) continue;
    auto stations = row.value("stations").toMap();
    stations.insert(change.value("stations").toMap());
    row.insert(change);
    row.insert("stations", stations);
    entry = row;
  }
  overview.insert("lanes", lanes);
}

void ServiceClient::applyCanvasPreselection(const QVariantMap& lane) {
  if (lane.isEmpty()) return;
  canvas_preselections_.insert(lane.value("id").toString(), lane);
  mergeCanvasPreselections(canvas_overview_);
  emit canvasOverviewChanged();
}

bool ServiceClient::currentCanvasProject(const QVariantMap& overview) const {
  const auto project = overview.value("project").toMap();
  return project.value("id").toString() == openedProjectId()
      && project.value("language").toString() == openedLanguage();
}

// Preserve every editable/training field from the live view. Statistics are
// absolute backend values, never deltas inferred from a job or a progress tick.
QVariantMap ServiceClient::mergeProduction(const QVariantMap& update) const {
  QVariantMap next = canvas_overview_;
  const auto shared = update.value("shared").toMap();
  next.insert("production", update.value("production"));
  next.insert("shared", shared);
  auto lanes = next.value("lanes").toList();
  const auto bySpeaker = shared.value("production_by_speaker").toMap();
  for (auto& entry : lanes) {
    auto row = entry.toMap();
    auto stations = row.value("stations").toMap();
    for (const auto key : {"production", "audit", "build"}) stations.insert(key, shared.value(key));
    row.insert("stations", stations);
    row.insert("production", bySpeaker.value(row.value("id").toString(), shared.value("production")));
    entry = row;
  }
  next.insert("lanes", lanes);
  auto blockers = next.value("blockers").toList();
  blockers.removeIf([](const QVariant& entry) {
    const auto key = entry.toMap().value("key").toString();
    return key == "lyrics" || key == "production" || key == "audit";
  });
  blockers.append(update.value("blockers").toList());
  std::stable_partition(blockers.begin(), blockers.end(), [](const QVariant& item) {
    return item.toMap().value("severity").toString() == "error";
  });
  next.insert("blockers", blockers);
  return next;
}

void ServiceClient::setCanvasOverviewVisible(bool visible) {
  if (visible == canvas_visible_) return;
  canvas_visible_ = visible;
  if (!visible) {
    canvas_refresh_.stop();
    return;
  }
  // The directory watcher was stopped while away. Catch up once on return.
  canvas_dirty_ = true;
  if (!canvas_busy_) canvas_refresh_.start(0);
}

void ServiceClient::refreshCanvasOverview() {
  canvas_full_ = true;
  invalidateProduction();
}

void ServiceClient::invalidateProduction() {
  canvas_dirty_ = true;
  if (canvas_visible_ && !canvas_busy_ && !canvas_refresh_.isActive())
    canvas_refresh_.start(canvas_full_ ? 0 : 160);
}

void ServiceClient::fetchCanvasOverview() {
  if (!canvas_visible_ || !canvas_dirty_ || canvas_busy_) return;
  const bool productionOnly = !canvas_full_ && canvas_overview_.value("available").toBool();
  canvas_dirty_ = canvas_full_ = false;
  if (!productionOnly) canvas_preselections_.clear();
  const QVariantMap unavailable{
      {QStringLiteral("available"), false},
      {QStringLiteral("lanes"), QVariantList()},
      {QStringLiteral("reason"), QStringLiteral("project_not_open")}};
  const QString path = opened_path_;
  if (state_ != QLatin1String("ready") || path.isEmpty()) {
    ++canvas_overview_generation_;
    if (canvas_overview_ != unavailable) {
      canvas_overview_ = unavailable;
      emit canvasOverviewChanged();
    }
    return;
  }
  canvas_busy_ = true;
  const quint64 generation = ++canvas_overview_generation_;
  QVariantMap payload;
  payload.insert(QStringLiteral("path"), path);
  // 训练入口只等本项目说话人和任务。成品汇总由同一次请求稍后补齐。
  payload.insert(QStringLiteral("generation"), QString::number(generation));
  if (productionOnly) payload.insert(QStringLiteral("production_only"), true);
  payload.insert(QStringLiteral("initial"), !canvas_overview_.value("available").toBool());
  // 只读投影：失败/项目未打开都落成 available=false，不弹错误条、不重试
  packRequest(QStringLiteral("project.workspace.canvas"), payload,
              [this, path, generation, productionOnly](bool ok, const QVariantMap& value,
                                                       const QString& code, const QVariantMap&) {
                canvas_busy_ = false;
                if (canvas_dirty_) invalidateProduction();
                if (generation != canvas_overview_generation_ || path != opened_path_) return;
                if (canvas_dirty_ && productionOnly) return;
                if (ok && value.value("available").toBool() && !currentCanvasProject(value)) return;
                QVariantMap next = productionOnly ? mergeProduction(value) : value;
                if (!ok && !productionOnly) {
                  next.clear();
                  next.insert(QStringLiteral("available"), false);
                  next.insert(QStringLiteral("lanes"), QVariantList());
                  next.insert(QStringLiteral("reason"), code);
                }
                // 旧查询可以补齐成品和审计数据，但不能把刚保存的训练版本回滚。
                if (!productionOnly) {
                  mergeCanvasPreselections(next);
                  canvas_preselections_.clear();
                }
                if (canvas_overview_ == next) return;
                canvas_overview_ = next;
                emit canvasOverviewChanged();
              });
}

void ServiceClient::refreshRecent() {
  if (state_ != QLatin1String("ready")) return;
  recent_order_changed_ = false;
  markAction();
  setBusy(true);
  ++last_tx_;
  vocalis::json::Value::Object req;
  req["limit"] = vocalis::json::Value::integer(12);
  channel_.request("project.recent.list", vocalis::json::Value::object(std::move(req)),
                   [this](const vocalis::ipc::Envelope& rep) {
                     ++last_rx_;
                     last_elapsed_ms_ = action_timer_.elapsed();
                     setBusy(false);
                     if (!rep.ok) {
                       // 失败不能只留空列表：落稳定码 + 参数，首页错误条据此出字。
                       applyRecentFailure(rep_code(rep.payload), repParams(rep));
                       return;
                     }
                     if (!last_error_.isEmpty()) clearError();
                     QVector<RecentModel::Entry> rows;
                     const vocalis::json::Value& entries = rep.payload.at("entries");
                     for (const vocalis::json::Value& e : entries.as_array()) {
                       RecentModel::Entry row;
                       row.path = QString::fromStdString(e.at("path").as_string());
                       row.name = QString::fromStdString(e.at("name").as_string());
                       row.project_id = QString::fromStdString(e.at("project_id").as_string());
                       // 原始码进条目；recent.meta 的本地化拼接由 RecentModel 现算
                       // （切语言 dataChanged 即可，不必重拉列表）。
                       row.category = QString::fromStdString(e.at("category").as_string());
                       row.language = QString::fromStdString(e.at("language").as_string());
                       row.workflow = qstr(e, "workflow");
                       row.last_opened_at = qstr(e, "last_opened_at");
                       const QString error = QString::fromStdString(e.at("error").as_string());
                       row.error = error;
                       // 稳定码（M4 批）：主文案按三语目录渲染；error 仅兜底/诊断。
                       row.error_code = QString::fromStdString(e.at("error_code").as_string());
                       const vocalis::json::Value& params = e.at("error_params");
                       for (const auto& [key, value] : params.as_object()) {
                         row.error_params.insert(QString::fromStdString(key),
                                                 QString::fromStdString(value.as_string()));
                       }
                       row.secondary_is_error = !error.isEmpty();
                       row.available = e.at("available").as_bool();
                       // Match ProjectStore's default GSV workflow without
                       // rewriting legacy descriptors or guessing invalid rows.
                       if (row.available && row.workflow.isEmpty()) row.workflow = QStringLiteral("gsv");
                       // 封面绝对路径（服务已验过形态）；空串 = 没有或读不到。
                       row.cover_path = QString::fromStdString(e.at("cover_path").as_string());
                       row.cover_revision = qstr(e, "cover_revision");
                       // 只读展示投影（工作区表格/详情面板）：服务端附加的说话人数与创建时间
                       const vocalis::json::Value& speakers = e.at("speakers");
                       if (speakers.is_int()) row.speakers = static_cast<int>(speakers.as_int());
                       row.created_at = qstr(e, "created_at");
                       rows.push_back(row);
                     }
                     recent_model_.reset(std::move(rows));
                     emit openedCompletionChanged();
                     restartRecentCompletion();
                     emit recentLoaded();
                   });
}

void ServiceClient::watchRecentCompletion(const QString& viewId,int limit,const QString& workflow){
  if(viewId.isEmpty() || limit<1 || limit>(viewId==QLatin1String("home")?5:12))return;
  // 打开项目只登记一次。回到列表或首页时才按已保存的时间重取最近顺序。
  const bool refresh = recent_order_changed_ && (viewId == QLatin1String("home") || workflow.isEmpty());
  if(!refresh && recent_completion_view_==viewId && recent_completion_limit_==limit && recent_completion_workflow_==workflow)return;
  recent_completion_view_=viewId;recent_completion_limit_=limit;recent_completion_workflow_=workflow;
  if (refresh) refreshRecent();
  else restartRecentCompletion();
}
void ServiceClient::stopRecentCompletion(const QString& viewId){
  if(recent_completion_view_!=viewId)return;
  pauseRecentCompletion();recent_completion_view_.clear();recent_completion_limit_=0;recent_completion_workflow_.clear();
}
void ServiceClient::pauseRecentCompletion(){
  if(!recent_completion_view_.isEmpty() && state_==QLatin1String("ready")){
    const QVariantMap request{{QStringLiteral("view_id"),recent_completion_view_},
      {QStringLiteral("generation"),recent_completion_generation_}};
    channel_.request("project.completion.stop",toJsonValue(request),[](const vocalis::ipc::Envelope&){});
  }
  ++recent_completion_generation_;
}
void ServiceClient::restartRecentCompletion(){
  if(recent_completion_view_.isEmpty() || state_!=QLatin1String("ready"))return;
  const auto view=recent_completion_view_;const auto generation=++recent_completion_generation_;
  // The open project may be new, not in recents, or below the first 12 cards.
  // Only watch its own directory here; the list keeps its existing row limit.
  QVariantList targets;
  if (view == "workspace-overview") {
    if (!opened_path_.isEmpty() && !openedProjectId().isEmpty())
      targets.append(QVariantMap{{"path", opened_path_}, {"project_id", openedProjectId()}});
  } else {
    targets = recent_model_.completionTargets(recent_completion_limit_, recent_completion_workflow_);
  }
  if (!removing_recent_path_.isEmpty()) {
    targets.removeIf([this](const QVariant& row) {
      return row.toMap().value(QStringLiteral("path")).toString() == removing_recent_path_;
    });
  }
  const QVariantMap request{{QStringLiteral("view_id"),view},{QStringLiteral("generation"),generation},
    {QStringLiteral("entries"),targets}};
  channel_.request("project.completion.watch",toJsonValue(request),
      [this,view,generation,targets](const vocalis::ipc::Envelope& reply){
        if(reply.ok || view!=recent_completion_view_ || generation!=recent_completion_generation_)return;
        const auto params=repParams(reply);
        const QString detail=params.value(QStringLiteral("detail"),QString::fromStdString(vocalis::ipc::rep_error_code(reply.payload))).toString();
        for(const auto& target:targets){const auto row=target.toMap();recent_model_.setCompletion(row.value(QStringLiteral("path")).toString(),
            row.value(QStringLiteral("project_id")).toString(),{{QStringLiteral("state"),QStringLiteral("unknown")},
            {QStringLiteral("total"),QVariant()},{QStringLiteral("errors"),QVariantMap{{QStringLiteral("context"),detail}}}});}
      });
}
void ServiceClient::applyRecentCompletion(const QVariantMap& payload){
  if(recent_completion_view_.isEmpty() || payload.value(QStringLiteral("view_id")).toString()!=recent_completion_view_
      || payload.value(QStringLiteral("generation")).toULongLong()!=recent_completion_generation_)return;
  const auto path = payload.value(QStringLiteral("path")).toString();
  recent_model_.setCompletion(path,payload.value(QStringLiteral("project_id")).toString(),payload);
  emit recentCompletionChanged();
  if (path == opened_path_ && payload.value("project_id").toString() == openedProjectId()) {
    emit openedCompletionChanged();
    if (payload.value("publications_changed").toBool()) invalidateProduction();
  }
}

void ServiceClient::applyRecentFailure(const QString& code, const QVariantMap& params) {
  last_error_ = code.isEmpty() ? QStringLiteral("internal_error") : code;
  last_error_params_ = params;
  last_error_detail_ = params.value(QStringLiteral("detail")).toString();
  notifier_.request(NotifyCoalescer::Error);
  // 列表已结算（失败也结算），等待 recentLoaded 的启动探针不会空等。
  emit recentLoaded();
}

void ServiceClient::injectRecentFailureForTest(const QString& code,
                                               const QVariantMap& params) {
  applyRecentFailure(code, params);
}

void ServiceClient::openRecentAt(int row) { openRecent(row, false); }
void ServiceClient::openRecentForOverview(int row) { openRecent(row, true); }
QModelIndex ServiceClient::workspaceRecentIndex(int row, const QString& workflow) const {
  if (workflow == QLatin1String("tools")) return tools_recent_.index(row, 0);
  if (workflow == QLatin1String("gsv")) return gsv_recent_.index(row, 0);
  return {};
}
void ServiceClient::openWorkspaceRecent(int row, const QString& workflow) {
  const auto index = workspaceRecentIndex(row, workflow);
  if (!index.isValid()) return;
  const auto& proxy = workflow == QLatin1String("tools") ? tools_recent_ : gsv_recent_;
  openRecent(proxy.mapToSource(index).row(), true, workflow);
}
QVariantMap ServiceClient::recentProjectRow(int row) const {
  QVariantMap out;
  if (row < 0 || row >= recent_model_.rowCount()) return out;
  const QModelIndex index = recent_model_.index(row, 0);
  const auto role = [this, index](int value) { return recent_model_.data(index, value); };
  out.insert(QStringLiteral("path"), role(RecentModel::PathRole));
  out.insert(QStringLiteral("name"), role(RecentModel::NameRole));
  out.insert(QStringLiteral("projectId"), role(RecentModel::ProjectIdRole));
  out.insert(QStringLiteral("category"), role(RecentModel::CategoryRole));
  out.insert(QStringLiteral("language"), role(RecentModel::LanguageRole));
  out.insert(QStringLiteral("workflow"), role(RecentModel::WorkflowRole));
  out.insert(QStringLiteral("available"), role(RecentModel::AvailableRole));
  out.insert(QStringLiteral("errorCode"), role(RecentModel::ErrorCodeRole));
  // 的「最近打开」列是 MM-dd HH:mm；只在列表投影里缩短，共享 role 保持原样
  QString lastOpened = role(RecentModel::LastOpenedLabelRole).toString();
  if (lastOpened.size() == 16 && lastOpened.at(4) == QLatin1Char('-'))
    lastOpened = lastOpened.mid(5);
  out.insert(QStringLiteral("lastOpenedLabel"), lastOpened);
  out.insert(QStringLiteral("completionText"), role(RecentModel::CompletionTextRole));
  out.insert(QStringLiteral("completionState"), role(RecentModel::CompletionStateRole));
  out.insert(QStringLiteral("completionDone"), role(RecentModel::CompletionDoneRole));
  out.insert(QStringLiteral("completionTotal"), role(RecentModel::CompletionTotalRole));
  out.insert(QStringLiteral("speakers"), role(RecentModel::SpeakersRole));
  out.insert(QStringLiteral("createdAtLabel"), role(RecentModel::CreatedAtLabelRole));
  out.insert(QStringLiteral("coverUrl"), role(RecentModel::CoverUrlRole));
  // 行内状态徽标只做投影：已完成 / 进行中 / 等待（未知不猜）
  const QString state = role(RecentModel::CompletionStateRole).toString();
  const int done = role(RecentModel::CompletionDoneRole).toInt();
  const int total = role(RecentModel::CompletionTotalRole).toInt();
  QString status = QStringLiteral("unknown");
  if (!role(RecentModel::AvailableRole).toBool()) status = QStringLiteral("issue");
  else if (state == QLatin1String("ready") && total > 0)
    status = done >= total ? QStringLiteral("done") : QStringLiteral("active");
  else if (state == QLatin1String("checking")) status = QStringLiteral("active");
  out.insert(QStringLiteral("statusKind"), status);
  return out;
}

void ServiceClient::requestRecentStages(const QString& path, const QString& projectId) {
  packRequest(QStringLiteral("project.recent.stages"),
              {{QStringLiteral("path"), path}, {QStringLiteral("project_id"), projectId}},
              [this, path, projectId](bool ok, const QVariantMap& value, const QString&, const QVariantMap&) {
                emit recentStagesReady(path, projectId, ok ? value.value(QStringLiteral("lanes")).toList() : QVariantList{});
              });
}

void ServiceClient::openRecent(int row, bool overview, const QString& workflow) {
  if (busy_) return;
  const QString path = recent_model_.pathAt(row);
  if (!recent_model_.availableAt(row)
      && recent_model_.errorCodeAt(row) == QLatin1String("project_not_found")) {
    requestProjectRelocation(path, recent_model_.idAt(row));
    if (!workflow.isEmpty()) location_payload_.insert(QStringLiteral("expected_workflow"), workflow);
    opening_for_overview_ = overview;
    return;
  }
  if (!path.isEmpty()) openProjectAtPath(path, overview, workflow);
}

void ServiceClient::openLocalFolder(const QUrl& folder) {
  const QString path = folder.isLocalFile() ? folder.toLocalFile() : folder.toString();
  if (!path.isEmpty()) openProject(path);
}

void ServiceClient::importProjectLyrics(const QUrl& source, const QString& speakerId) {
  if (lyrics_import_busy_ || busy_ || state_ != QLatin1String("ready")
      || opened_category_ != QLatin1String("land")
      || openedWorkflow() != QLatin1String("gsv") || !openedSpeakerIds().contains(speakerId)
      || !source.isLocalFile() || source.toLocalFile().isEmpty()) return;
  lyrics_import_project_id_ = openedProjectId();
  lyrics_import_path_ = opened_path_;
  lyrics_import_phase_ = QStringLiteral("starting");
  lyrics_import_error_.clear();
  lyrics_import_params_.clear();
  lyrics_import_busy_ = true;
  setBusy(true);
  emit lyricsImportChanged();
  const QString project_id = lyrics_import_project_id_, path = lyrics_import_path_;
  QVariantMap request{{QStringLiteral("path"), path},
                      {QStringLiteral("project_id"), project_id},
                      {QStringLiteral("speaker_id"), speakerId},
                      {QStringLiteral("language"), openedLanguage()},
                      {QStringLiteral("source_path"), source.toLocalFile()}};
  packRequest(QStringLiteral("project.lyrics.import"), request,
      [this, project_id, path](bool ok, const QVariantMap&, const QString& code, const QVariantMap& params) {
        if (openedProjectId() != project_id || opened_path_ != path) return;
        if (!ok) {
          lyrics_import_busy_ = false;
          lyrics_import_phase_ = QStringLiteral("failed");
          lyrics_import_error_ = code;
          lyrics_import_params_ = params;
          setBusy(false);
          emit lyricsImportChanged();
        }
      });
}

void ServiceClient::applyLyricsImportEvent(const QVariantMap& payload) {
  const QString project_id = payload.value(QStringLiteral("project_id")).toString();
  const QString path = payload.value(QStringLiteral("project_path")).toString();
  if (project_id != lyrics_import_project_id_ || path != lyrics_import_path_
      || openedProjectId() != project_id || opened_path_ != path) return;
  lyrics_import_phase_ = payload.value(QStringLiteral("phase")).toString();
  if (lyrics_import_phase_ == QLatin1String("done")) {
    const QVariantMap result = payload.value(QStringLiteral("result")).toMap();
    const QVariantMap config = result.value(QStringLiteral("config")).toMap();
    if (config.value(QStringLiteral("project_id")).toString() != project_id
        || config.value(QStringLiteral("category")).toString() != QLatin1String("land")) return;
    opened_config_.insert(QStringLiteral("lyrics"), config.value(QStringLiteral("lyrics")));
    opened_config_.insert(QStringLiteral("updated_at"), config.value(QStringLiteral("updated_at")));
    lyrics_import_params_ = result.value(QStringLiteral("import_counts")).toMap();
    lyrics_import_params_.insert(QStringLiteral("speaker_warning"), landSpeakerImportWarning(result));
    lyrics_import_busy_ = false;
    setBusy(false);
    emit projectMetadataChanged();
    emit lyricsImportChanged();
    refreshRecent();
    return;
  }
  if (lyrics_import_phase_ == QLatin1String("failed") || lyrics_import_phase_ == QLatin1String("cancelled")) {
    lyrics_import_busy_ = false;
    lyrics_import_error_ = payload.value(QStringLiteral("error_code")).toString();
    lyrics_import_params_ = payload.value(QStringLiteral("params")).toMap();
    if (!lyrics_import_params_.contains(QStringLiteral("detail")))
      lyrics_import_params_.insert(QStringLiteral("detail"), payload.value(QStringLiteral("detail")));
    setBusy(false);
  }
  emit lyricsImportChanged();
}

void ServiceClient::openLocalProjectOverview(const QUrl& file, const QString& workflow) {
  const QString path = file.isLocalFile() ? file.toLocalFile() : file.toString();
  if (!path.isEmpty() && !busy_) openProjectAtPath(path, true, workflow);
}

void ServiceClient::openProject(const QString& path) { openProjectAtPath(path, false); }

void ServiceClient::openProjectAtPath(const QString& path, bool overview, const QString& workflow) {
  // Keep the resolved path and original entry point even if recent rows reorder.
  if (open_guard_ && open_guard_([this, path, overview, workflow] {
        if (!busy_) openConfirmedProject(path, overview, workflow);
      })) return;
  openConfirmedProject(path, overview, workflow);
}

void ServiceClient::openConfirmedProject(const QString& path, bool overview, const QString& workflow) {
  opening_for_overview_ = overview;
  location_confirm_visible_ = false;
  location_op_.clear(); location_payload_.clear();
  emit projectLocationChanged();
  QVariantMap request{{QStringLiteral("path"), path}};
  if (!workflow.isEmpty()) request.insert(QStringLiteral("expected_workflow"), workflow);
  sendProjectOpen(QStringLiteral("project.open"), request);
}

void ServiceClient::adoptPatchProject(const QVariantMap& project) {
  if (project.value(QStringLiteral("patch_project")).toBool()) adoptMigratedProject(project);
}

void ServiceClient::adoptMigratedProject(const QVariantMap& project) {
  const QString path = project.value(QStringLiteral("path")).toString();
  const QVariantMap config = project.value(QStringLiteral("config")).toMap();
  if (path.isEmpty() || config.value(QStringLiteral("project_id")).toString().isEmpty()) return;
  ++location_generation_;
  location_confirm_visible_ = false;
  location_op_.clear(); location_payload_.clear();
  opened_path_ = path;
  opened_config_ = config;
  if (project.value(QStringLiteral("patch_project")).toBool())
    opened_config_.insert(QStringLiteral("patch_project"), true);
  opened_name_ = config.value(QStringLiteral("name")).toString();
  opened_category_ = config.value(QStringLiteral("category")).toString();
  opened_cover_path_ = project.value(QStringLiteral("cover_path")).toString();
  opened_for_overview_ = false;
  emit projectMetadataChanged();
  emit openedCompletionChanged();
  opened_workflow_ = config.value(QStringLiteral("workflow"), QStringLiteral("gsv")).toString();
  opened_resume_speaker_id_ = project.value(QStringLiteral("resume_speaker_id")).toString();
  opened_training_task_id_ = project.value(QStringLiteral("resume_training_task_id")).toString();
  last_error_.clear(); last_error_params_.clear(); last_error_detail_.clear();
  notifier_.request(NotifyCoalescer::Error);
  emit projectLocationChanged();
  emit projectOpened();
  if (!patchProject()) refreshRecent();
}

QString ServiceClient::projectLocationConfirmationText() const {
  return i18n_ ? i18n_->text(QStringLiteral("project.location.confirm_body"),
      {{QStringLiteral("path"),location_path_},{QStringLiteral("locations"),location_others_.join(QLatin1Char('\n'))}})
      : location_path_ + QLatin1Char('\n') + location_others_.join(QLatin1Char('\n'));
}
QUrl ServiceClient::projectRelocationFolder() const {
  return QUrl::fromLocalFile(QFileInfo(location_payload_.value(QStringLiteral("old_path")).toString()).absolutePath());
}
void ServiceClient::requestProjectRelocation(const QString& oldPath,const QString& projectId) {
  opening_for_overview_ = false;
  if(busy_ || oldPath.isEmpty())return;
  if(projectId.isEmpty()){
    last_error_=QStringLiteral("project_relocation_identity_missing");last_error_params_.clear();last_error_detail_.clear();
    notifier_.request(NotifyCoalescer::Error);emit projectOpenFailed();return;
  }
  location_op_=QStringLiteral("project.relocate");
  location_payload_={{QStringLiteral("old_path"),oldPath},{QStringLiteral("expected_project_id"),projectId}};
  location_confirm_visible_=false;emit projectLocationChanged();emit projectLocationSelectionRequested();
}
void ServiceClient::relocateProject(const QUrl& descriptor) {
  if(busy_ || location_op_!=QLatin1String("project.relocate") || !descriptor.isLocalFile())return;
  auto payload=location_payload_;payload.insert(QStringLiteral("descriptor_path"),descriptor.toLocalFile());
  sendProjectOpen(QStringLiteral("project.relocate"),payload);
}
void ServiceClient::confirmProjectLocation() {
  if(busy_ || !location_confirm_visible_ || location_expected_id_.isEmpty())return;
  auto payload=location_payload_;payload.insert(QStringLiteral("confirmed_project_id"),location_expected_id_);
  const QString operation=location_op_;location_confirm_visible_=false;emit projectLocationChanged();
  sendProjectOpen(operation,payload);
}
void ServiceClient::cancelProjectLocation() {
  if(busy_)return;
  location_confirm_visible_=false;location_op_.clear();location_payload_.clear();
  location_expected_id_.clear();location_path_.clear();location_others_.clear();
  opening_for_overview_ = false;
  if(last_error_==QLatin1String("project_same_id_copies"))clearError();
  emit projectLocationChanged();
}
void ServiceClient::sendProjectOpen(const QString& op,const QVariantMap& payload) {
  if (state_ != QLatin1String("ready")) {
    last_error_ = QStringLiteral("service_not_ready");
    last_error_params_.clear();
    last_error_detail_ = state_;
    notifier_.request(NotifyCoalescer::Error);
    emit projectOpenFailed();
    return;
  }
  markAction();
  const quint64 generation=++location_generation_;
  setBusy(true);
  // 门牙自检：额外请求计入同一动作的消息预算（协议 §7），先发以免落在 open 之后。
  for (int i = 0; i < injected_extra_; ++i) {
    ++last_tx_;
    vocalis::json::Value::Object ping;
    ping["seq"] = vocalis::json::Value::integer(i);
    channel_.request("app.ping", vocalis::json::Value::object(std::move(ping)),
                     [this](const vocalis::ipc::Envelope&) { ++last_rx_; });
  }
  ++last_tx_;
  const bool overview = opening_for_overview_;
  channel_.request(op.toStdString(), toJsonValue(payload),
                   [this,generation,op,payload,overview](const vocalis::ipc::Envelope& rep) {
                     if(generation!=location_generation_)return;
                     ++last_rx_;
                     last_elapsed_ms_ = action_timer_.elapsed();
                     setBusy(false);
                     if (!rep.ok) {
                       last_error_ = rep_code(rep.payload);
                       last_error_params_ = repParams(rep);
                       last_error_detail_ = qstr(rep.payload.at("params"), "detail");
                       if(last_error_==QLatin1String("project_same_id_copies")) {
                         location_op_=op;location_payload_=payload;
                         location_path_=last_error_params_.value(QStringLiteral("path")).toString();
                         location_expected_id_=last_error_params_.value(QStringLiteral("project_id")).toString();
                         location_others_.clear();
                         for(const auto& value:last_error_params_.value(QStringLiteral("others")).toList())location_others_.append(value.toString());
                         location_confirm_visible_=!location_expected_id_.isEmpty();
                         emit projectLocationChanged();
                         if(location_confirm_visible_)emit projectLocationConfirmationRequested();
                       }
                       notifier_.request(NotifyCoalescer::Error);
                       emit projectOpenFailed();
                       return;
                     }
                     const vocalis::json::Value& config = rep.payload.at("config");
                     last_error_.clear();
                     last_error_params_.clear();
                     last_error_detail_.clear();
                     notifier_.request(NotifyCoalescer::Error);
                     opened_config_ = fromJsonValue(config).toMap();
                     opened_path_ = qstr(rep.payload, "path");
                     opened_name_ = qstr(config, "name");
                     opened_category_ = qstr(config, "category");
                     opened_workflow_ = qstr(config, "workflow");
                     if (opened_workflow_.isEmpty()) opened_workflow_ = QStringLiteral("gsv");
                     opened_resume_speaker_id_ = qstr(rep.payload, "resume_speaker_id");
                     opened_training_task_id_ = qstr(rep.payload, "resume_training_task_id");
                     opened_cover_path_ = qstr(rep.payload, "cover_path");
                     opened_for_overview_ = overview;
                     opening_for_overview_ = false;
                     if (rep.payload.at("recent_recorded").as_bool()) recent_order_changed_ = true;
                     emit projectMetadataChanged();
                     emit openedCompletionChanged();
                     location_confirm_visible_=false;location_op_.clear();location_payload_.clear();
                     emit projectLocationChanged();
                     emit projectOpened();
                     if (opened_workflow_ == QLatin1String("tools") &&
                         payload.value(QStringLiteral("expected_workflow")).toString() == opened_workflow_)
                       refreshRecent();
                   });
}

void ServiceClient::createProject(const QString& name, const QString& category,
                                  const QString& workflow, const QString& parentDir,
                                  const QString& language, const QString& speakersText,
                                  const QString& lyricsMode, const QUrl& coverUrl) {
  QVariantMap draft;
  draft.insert(QStringLiteral("name"), name);
  draft.insert(QStringLiteral("category"), category);
  draft.insert(QStringLiteral("workflow"), workflow);
  draft.insert(QStringLiteral("language"), language);
  if (!parentDir.isEmpty()) draft.insert(QStringLiteral("parent_dir"), parentDir);
  if (coverUrl.isLocalFile() && !coverUrl.isEmpty()) {
    QVariantMap cover;
    // 与头像同一口径：QML 交 url，路径在这里落地，解码与校验全在服务侧。
    cover.insert(QStringLiteral("source_path"), coverUrl.toLocalFile());
    draft.insert(QStringLiteral("cover"), cover);
  }
  if (lyricsMode == QLatin1String("later")) {
    draft.insert(QStringLiteral("lyrics_mode"), lyricsMode);
  }
  QVariantList speakers;
  // 半角逗号 + 顿号 + 全角逗号（后两者用码点，避免产品源码里的非注释 CJK）。
  const QString separators = QStringLiteral(",") + QChar(0x3001) + QChar(0xFF0C);
  const QStringList parts = speakersText.split(
      QRegularExpression(QStringLiteral("[") + QRegularExpression::escape(separators)
                         + QStringLiteral("]")),
      Qt::SkipEmptyParts);
  for (const QString& part : parts) {
    const QString trimmed = part.trimmed();
    if (!trimmed.isEmpty()) speakers.append(trimmed);
  }
  draft.insert(QStringLiteral("speakers"), speakers);
  createProject(draft);
}

void ServiceClient::createProject(const QVariantMap& draft) {
  if (state_ != QLatin1String("ready")) {
    last_error_ = QStringLiteral("service_not_ready");
    last_error_params_.clear();
    last_error_detail_ = state_;
    notifier_.request(NotifyCoalescer::Error);
    emit projectOpenFailed();
    return;
  }
  markAction();
  setBusy(true);
  const quint64 generation = ++location_generation_;
  ++last_tx_;
  channel_.request("project.create", toJsonValue(draft),
                   [this, generation](const vocalis::ipc::Envelope& rep) {
                     if (generation != location_generation_) return;
                     ++last_rx_;
                     last_elapsed_ms_ = action_timer_.elapsed();
                     setBusy(false);
                     if (!rep.ok) {
                       last_error_ = rep_code(rep.payload);
                       last_error_params_ = repParams(rep);
                       last_error_detail_ = qstr(rep.payload.at("params"), "detail");
                       notifier_.request(NotifyCoalescer::Error);
                       emit projectOpenFailed();
                       return;
                     }
                     const vocalis::json::Value& config = rep.payload.at("config");
                     last_error_.clear();
                     last_error_params_.clear();
                     last_error_detail_.clear();
                     notifier_.request(NotifyCoalescer::Error);
                     opened_config_ = fromJsonValue(config).toMap();
                     opened_path_ = qstr(rep.payload, "path");
                     opened_name_ = qstr(config, "name");
                     opened_category_ = qstr(config, "category");
                     opened_workflow_ = qstr(config, "workflow");
                     if (opened_workflow_.isEmpty()) opened_workflow_ = QStringLiteral("gsv");
                     opened_resume_speaker_id_ = qstr(rep.payload, "resume_speaker_id");
                     opened_training_task_id_.clear();
                     opened_cover_path_ = qstr(rep.payload, "cover_path");
                     opened_for_overview_ = false;
                     emit projectMetadataChanged();
                     emit openedCompletionChanged();
                     emit projectOpened();
                     refreshRecent();
                   });
}

void ServiceClient::removeProject(const QString& path, const QString& projectId) {
  if (state_ != QLatin1String("ready") || path.isEmpty() || projectId.isEmpty() || !removing_recent_path_.isEmpty()) return;
  removing_recent_path_ = path;
  restartRecentCompletion();
  markAction();
  setBusy(true);
  ++last_tx_;
  vocalis::json::Value::Object req;
  req["path"] = vocalis::json::Value::str(path.toStdString());
  req["expected_project_id"] = vocalis::json::Value::str(projectId.toStdString());
  channel_.request("project.remove", vocalis::json::Value::object(std::move(req)),
                   [this,path,projectId](const vocalis::ipc::Envelope& rep) {
                     ++last_rx_;
                     last_elapsed_ms_ = action_timer_.elapsed();
                     removing_recent_path_.clear();
                     setBusy(false);
                     if (!rep.ok) {
                       last_error_ = rep_code(rep.payload);
                       last_error_params_ = repParams(rep);
                       last_error_detail_ = qstr(rep.payload.at("params"), "detail");
                       notifier_.request(NotifyCoalescer::Error);
                       restartRecentCompletion();
                       return;
                     }
                     last_error_.clear();
                     last_error_params_.clear();
                     last_error_detail_.clear();
                     notifier_.request(NotifyCoalescer::Error);
                     if (rep.payload.at("recent_removed").as_bool()) {
                       recent_model_.remove(path, projectId);
                       emit openedCompletionChanged();
                       restartRecentCompletion();
                     } else {
                       refreshRecent();
                     }
                   });
}

void ServiceClient::restoreProject(const QString& path, const QString& projectId) {
  if (state_ != QLatin1String("ready") || path.isEmpty() || projectId.isEmpty()) return;
  markAction();
  setBusy(true);
  ++last_tx_;
  vocalis::json::Value::Object req;
  req["path"] = vocalis::json::Value::str(path.toStdString());
  req["expected_project_id"] = vocalis::json::Value::str(projectId.toStdString());
  channel_.request("project.restore", vocalis::json::Value::object(std::move(req)),
                   [this, path](const vocalis::ipc::Envelope& rep) {
                     ++last_rx_;
                     last_elapsed_ms_ = action_timer_.elapsed();
                     setBusy(false);
                     if (!rep.ok) {
                       last_error_ = rep_code(rep.payload);
                       last_error_params_ = repParams(rep);
                       last_error_detail_ = qstr(rep.payload.at("params"), "detail");
                       notifier_.request(NotifyCoalescer::Error);
                       return;
                     }
                     last_error_.clear();
                     last_error_params_.clear();
                     last_error_detail_.clear();
                     notifier_.request(NotifyCoalescer::Error);
                     refreshRecent();
                     // 恢复的唯一目的是打开它：直接续上打开走廊。
                     openProject(path);
                   });
}

void ServiceClient::forgetRecent(const QString& path) {
  if (state_ != QLatin1String("ready") || path.isEmpty()) return;
  markAction();
  setBusy(true);
  ++last_tx_;
  vocalis::json::Value::Object req;
  req["path"] = vocalis::json::Value::str(path.toStdString());
  channel_.request("project.recent.remove", vocalis::json::Value::object(std::move(req)),
                   [this](const vocalis::ipc::Envelope& rep) {
                     ++last_rx_;
                     last_elapsed_ms_ = action_timer_.elapsed();
                     setBusy(false);
                     if (!rep.ok) {
                       last_error_ = rep_code(rep.payload);
                       last_error_params_ = repParams(rep);
                       last_error_detail_ = qstr(rep.payload.at("params"), "detail");
                       notifier_.request(NotifyCoalescer::Error);
                       return;
                     }
                     refreshRecent();
                   });
}

void ServiceClient::sendCoverRequest(const QString& path, const QString& mode,
                                     const QString& sourcePath) {
  if (state_ != QLatin1String("ready") || path.isEmpty()) return;
  markAction();
  setBusy(true);
  ++last_tx_;
  vocalis::json::Value::Object req;
  req["path"] = vocalis::json::Value::str(path.toStdString());
  req["mode"] = vocalis::json::Value::str(mode.toStdString());
  if (!sourcePath.isEmpty())
    req["source_path"] = vocalis::json::Value::str(sourcePath.toStdString());
  channel_.request("project.cover.set", vocalis::json::Value::object(std::move(req)),
                   [this, path](const vocalis::ipc::Envelope& rep) {
                     ++last_rx_;
                     last_elapsed_ms_ = action_timer_.elapsed();
                     setBusy(false);
                     if (!rep.ok) {
                       last_error_ = rep_code(rep.payload);
                       last_error_params_ = repParams(rep);
                       last_error_detail_ = qstr(rep.payload.at("params"), "detail");
                       notifier_.request(NotifyCoalescer::Error);
                       return;
                     }
                     if (path == opened_path_) {
                       opened_cover_path_ = qstr(rep.payload, "cover_path");
                       auto cover = opened_config_.value(QStringLiteral("cover")).toMap();
                       cover.insert(QStringLiteral("sha256"), qstr(rep.payload, "cover_revision"));
                       opened_config_.insert(QStringLiteral("cover"), cover);
                       emit projectMetadataChanged();
                     }
                     refreshRecent();
                   });
}

void ServiceClient::setProjectCover(const QString& path, const QUrl& coverUrl) {
  if (!coverUrl.isLocalFile() || coverUrl.isEmpty()) {
    // 挑到非本地文件（网络卷被 Qt 归成别的 scheme 等）：如实报错，
    // 不能静默什么都不做——用户点了「换封面」却毫无反馈。
    last_error_ = QStringLiteral("bad_params");
    last_error_params_.clear();
    last_error_params_.insert(QStringLiteral("field"), QStringLiteral("cover"));
    last_error_detail_.clear();
    notifier_.request(NotifyCoalescer::Error);
    return;
  }
  sendCoverRequest(path, QStringLiteral("replace"), coverUrl.toLocalFile());
}

void ServiceClient::resetProjectCover(const QString& path) {
  sendCoverRequest(path, QStringLiteral("clear"), QString());
}

void ServiceClient::renameToolProject(const QString& path, const QString& projectId, const QString& name) {
  if (state_ != QLatin1String("ready") || busy_ || path.isEmpty() || projectId.isEmpty()) {
    emit renameFinished(path, false);
    return;
  }
  setBusy(true);
  const QVariantMap request{{QStringLiteral("path"), path}, {QStringLiteral("expected_project_id"), projectId},
                            {QStringLiteral("name"), name}};
  channel_.request("project.tools.rename", toJsonValue(request), [this, path, projectId](const auto& rep) {
    setBusy(false);
    if (!rep.ok) {
      last_error_ = rep_code(rep.payload);
      last_error_params_ = repParams(rep);
      last_error_detail_ = qstr(rep.payload.at("params"), "detail");
      notifier_.request(NotifyCoalescer::Error);
      emit renameFinished(path, false);
      return;
    }
    if (opened_path_ == path && openedProjectId() == projectId) {
      opened_name_ = qstr(rep.payload, "name");
      opened_config_.insert(QStringLiteral("name"), opened_name_);
      emit projectMetadataChanged();
    }
    emit renameFinished(path, true);
    refreshRecent();
  });
}

void ServiceClient::openAudioSession(const QString& path) {
  if (state_ != QLatin1String("ready") || path.isEmpty()) {
    last_error_ = QStringLiteral("service_not_ready");
    last_error_params_.clear();
    last_error_detail_ = state_;
    notifier_.request(NotifyCoalescer::Error);
    emit audioSessionFailed();
    return;
  }
  markAction();
  setBusy(true);
  ++last_tx_;
  vocalis::json::Value::Object req;
  req["path"] = vocalis::json::Value::str(path.toStdString());
  channel_.request("audio.session.open", vocalis::json::Value::object(std::move(req)),
                   [this](const vocalis::ipc::Envelope& rep) {
                     ++last_rx_;
                     last_elapsed_ms_ = action_timer_.elapsed();
                     setBusy(false);
                     if (!rep.ok) {
                       last_error_ = rep_code(rep.payload);
                       last_error_params_ = repParams(rep);
                       last_error_detail_ = qstr(rep.payload.at("params"), "detail");
                       notifier_.request(NotifyCoalescer::Error);
                       audio_model_.clear();
                       emit audioSessionChanged();
                       emit audioSessionFailed();
                       return;
                     }
                     last_error_.clear();
                     last_error_params_.clear();
                     last_error_detail_.clear();
                     notifier_.request(NotifyCoalescer::Error);
                     audio_name_ = qstr(rep.payload, "name");
                     audio_workflow_ = qstr(rep.payload, "workflow");
                     audio_truncated_ = rep.payload.at("truncated").as_bool();
                     audio_total_ = static_cast<int>(rep.payload.at("count").as_int());
                     QVector<AudioItemModel::Item> rows;
                     const vocalis::json::Value& items = rep.payload.at("items");
                     for (const vocalis::json::Value& item : items.as_array()) {
                       AudioItemModel::Item row;
                       row.item_id = qstr(item, "item_id");
                       row.label = qstr(item, "label");
                       row.text = qstr(item, "text");
                       row.group = qstr(item, "group");
                       row.has_audio = item.at("has_audio").as_bool();
                       rows.push_back(row);
                     }
                     audio_model_.setItems(std::move(rows));
                     emit audioSessionChanged();
                   });
}

void ServiceClient::requestWaveform(const QString& item_id) {
  if (state_ != QLatin1String("ready") || item_id.isEmpty()) {
    emit waveformFailed();
    return;
  }
  markAction();
  ++last_tx_;
  vocalis::json::Value::Object req;
  req["item_id"] = vocalis::json::Value::str(item_id.toStdString());
  channel_.request("audio.waveform", vocalis::json::Value::object(std::move(req)),
                   [this, item_id](const vocalis::ipc::Envelope& rep) {
                     ++last_rx_;
                     last_waveform_ms_ = action_timer_.elapsed();
                     if (!rep.ok) {
                       last_error_ = rep_code(rep.payload);
                       last_error_params_ = repParams(rep);
                       last_error_detail_ = qstr(rep.payload.at("params"), "detail");
                       notifier_.request(NotifyCoalescer::Error);
                       emit waveformFailed();
                       return;
                     }
                     const vocalis::json::Value& peaks = rep.payload.at("peaks");
                     waveform_item_id_ = item_id;
                     waveform_audio_path_ = qstr(rep.payload, "audio_path");
                     waveform_duration_ms_ = static_cast<int>(rep.payload.at("duration_ms").as_int());
                     waveform_path_ = qstr(peaks, "path");
                     waveform_sha_ = qstr(peaks, "sha256");
                     emit waveformChanged();
                   });
}

void ServiceClient::clearError() {
  if (last_error_.isEmpty()) return;
  last_error_.clear();
  last_error_params_.clear();
  last_error_detail_.clear();
  notifier_.request(NotifyCoalescer::Error);
}

void ServiceClient::requestUiLanguage(
    const std::function<void(const QString&)>& on_done) {
  // 语言权威 = settings.get.ui_language；revision 刷新由 settingsGet 统一做。
  settingsGet([this, on_done](bool ok, const QVariantMap& payload, const QString& code,
                              const QVariantMap&) {
    if (!ok) {
      std::fprintf(stderr, "frontend: settings.get failed code=%s\n",
                   code.toUtf8().constData());
      on_done(QString());
      return;
    }
    const QString language = payload.value(QStringLiteral("ui_language")).toString();
    on_done(I18nCatalog::isSupportedLanguage(language) ? language : QString());
  });
}

void ServiceClient::saveUiLanguage(const QString& language) {
  sendLanguageSave(language);
}

void ServiceClient::sendLanguageSave(const QString& language) {
  // 语言持久化 = settings.save.general 只带 ui_language（不含 general 三键）。
  // 失败不进错误横幅：本地已切换生效，持久化只记录诊断（B2a 契约）。
  QVariantMap payload;
  payload.insert(QStringLiteral("ui_language"), language);
  sendSettings(QStringLiteral("settings.save.general"), payload,
               [this, language](bool ok, const QVariantMap&, const QString& code,
                                const QVariantMap&) {
                 if (ok) {
                   language_save_retries_ = 0;
                   return;
                 }
                 // conflict 重取重试一次：sendSettings 已用 params.current_revision
                 // 刷新基线，直接重发即可（与 B2a 的「重取后再存」同语义）。
                 if (code == QLatin1String("settings_conflict") &&
                     language_save_retries_ == 0) {
                   ++language_save_retries_;
                   sendLanguageSave(language);
                   return;
                 }
                 language_save_retries_ = 0;
                 std::fprintf(stderr, "frontend: ui_language save failed code=%s\n",
                              code.toUtf8().constData());
               });
}

int ServiceClient::settingsRetryDelay(int attempt) {
  static constexpr int delays[] = {50, 100, 200, 400, 700};
  return attempt >= 0 && attempt < int(std::size(delays)) ? delays[attempt] : 0;
}

void ServiceClient::settingsGet(SettingsReply cb, std::function<bool()> current) {
  settingsGetAttempt(std::move(cb), std::move(current), 0);
}

void ServiceClient::settingsGetAttempt(SettingsReply cb, std::function<bool()> current, int attempt) {
  if (current && !current()) return;
  if (state_ != QLatin1String("ready")) {
    if (cb) cb(false, QVariantMap(), QStringLiteral("service_not_ready"), QVariantMap());
    return;
  }
  markAction();
  ++last_tx_;
  channel_.request("settings.get", vocalis::json::Value::object({}),
                   [this, cb, current, attempt](const vocalis::ipc::Envelope& rep) {
                     ++last_rx_;
                     last_elapsed_ms_ = action_timer_.elapsed();
                     // Discard a closed editor's revision as well as its data.
                     if (current && !current()) return;
                     if (!rep.ok) {
                       const auto code = rep_code(rep.payload);
                       const int delay = settingsRetryDelay(attempt);
                       if (code == QLatin1String("settings_busy") && delay) {
                         diagnostic(QStringLiteral("settings.get"), QStringLiteral("settings_busy 第 %1 次重试，等待 %2 ms").arg(attempt+1).arg(delay));
                         QTimer::singleShot(delay, this, [this, cb, current, attempt] {
                           settingsGetAttempt(cb, current, attempt + 1);
                         });
                         return;
                       }
                       if (cb) cb(false, QVariantMap(), code, repParams(rep));
                       return;
                     }
                     if (rep.payload.at("revision").is_int()) {
                       settings_revision_ =
                           static_cast<int>(rep.payload.at("revision").as_int());
                     }
                     if (cb) {
                       cb(true, fromJsonValue(rep.payload).toMap(), QString(),
                          QVariantMap());
                     }
                   });
}

void ServiceClient::settingsSaveProfile(const QVariantMap& profile,
                                        const QVariantMap& avatar, SettingsReply cb) {
  QVariantMap payload;
  payload.insert(QStringLiteral("profile"), profile);
  if (!avatar.isEmpty()) payload.insert(QStringLiteral("avatar"), avatar);
  sendSettings(QStringLiteral("settings.save.profile"), payload, std::move(cb));
}

void ServiceClient::settingsSaveGeneral(const QVariantMap& general, SettingsReply cb) {
  QVariantMap payload;
  payload.insert(QStringLiteral("general"), general);
  sendSettings(QStringLiteral("settings.save.general"), payload, std::move(cb));
}

void ServiceClient::settingsSaveGeneral(const QVariantMap& general,
                                       const QString& uiLanguage, SettingsReply cb) {
  QVariantMap payload{{QStringLiteral("general"), general},
                      {QStringLiteral("ui_language"), uiLanguage}};
  sendSettings(QStringLiteral("settings.save.general"), payload, std::move(cb));
}

void ServiceClient::settingsSaveTrainingPresets(const QVariantMap& presets, SettingsReply cb,
                                               const QVariantMap& weight_policy) {
  QVariantMap payload{{QStringLiteral("training_presets"), presets}};
  if (!weight_policy.isEmpty()) payload.insert(QStringLiteral("training_weight_policy"), weight_policy);
  sendSettings(QStringLiteral("settings.save.training_presets"),
               payload, std::move(cb));
}

void ServiceClient::sendSettings(const QString& op, const QVariantMap& payload,
                                 SettingsReply cb) {
  if (state_ != QLatin1String("ready")) {
    if (cb) cb(false, QVariantMap(), QStringLiteral("service_not_ready"), QVariantMap());
    return;
  }
  if (settings_revision_ < 0) {
    // 没取过设置快照：先取 revision（正常启动路径已取过，兜底防乱序）。
    // settings.get 失败就地放弃——再入会形成「一次失败 rep 一次请求」的重试风暴。
    settingsGet([this, op, payload, cb](bool ok, const QVariantMap&, const QString&,
                                        const QVariantMap&) {
      if (!ok) {
        if (cb) cb(false, QVariantMap(), QStringLiteral("settings_unavailable"),
                   QVariantMap());
        return;
      }
      sendSettings(op, payload, cb);
    });
    return;
  }
  markAction();
  ++last_tx_;
  QVariantMap request = payload;
  request.insert(QStringLiteral("expected_revision"), settings_revision_);
  channel_.request(op.toStdString(), toJsonValue(request),
                   [this, cb](const vocalis::ipc::Envelope& rep) {
                     ++last_rx_;
                     last_elapsed_ms_ = action_timer_.elapsed();
                     if (rep.ok) {
                       if (rep.payload.at("revision").is_int()) {
                         settings_revision_ =
                             static_cast<int>(rep.payload.at("revision").as_int());
                       }
                       if (cb) {
                         cb(true, fromJsonValue(rep.payload).toMap(), QString(),
                            QVariantMap());
                       }
                       return;
                     }
                     const QString code = rep_code(rep.payload);
                     if (code == QLatin1String("settings_conflict")) {
                       // CAS 冲突：先刷新基线再透传（调用方决定是否重试/reload）。
                       const vocalis::json::Value& current =
                           rep.payload.at("params").at("current_revision");
                       if (current.is_int()) {
                         settings_revision_ = static_cast<int>(current.as_int());
                       }
                     }
                     if (cb) {
                       // params 全量转换（settings_invalid.fields 是数组，
                       // repParams 的 string/int 投影会丢）。
                       cb(false, QVariantMap(), code,
                          fromJsonValue(rep.payload.at("params")).toMap());
                     }
                   });
}

void ServiceClient::packRequest(const QString& op, const QVariantMap& payload,
                                PackReply cb) {  if (state_ != QLatin1String("ready")) {
    if (cb) cb(false, QVariantMap(), QStringLiteral("service_not_ready"), QVariantMap());
    return;
  }
  channel_.request(op.toStdString(), toJsonValue(payload),
                   [this, cb](const vocalis::ipc::Envelope& rep) {
                     if (rep.ok) {
                       if (cb) {
                         cb(true, fromJsonValue(rep.payload).toMap(), QString(), QVariantMap());
                       }
                       return;
                     }
                     if (cb) {
                       cb(false, QVariantMap(), rep_code(rep.payload),
                          fromJsonValue(rep.payload.at("params")).toMap());
                     }
                   });
}

void ServiceClient::authorRequest(const QString& op, const QVariantMap& payload,
                                  PackReply cb) {
  // 与 packRequest 同口径；op 名不同（author.*），错误映射已在 rep 里带稳定码。
  if (state_ != QLatin1String("ready")) {
    if (cb) cb(false, QVariantMap(), QStringLiteral("service_not_ready"), QVariantMap());
    return;
  }
  channel_.request(op.toStdString(), toJsonValue(payload),
                   [this, cb](const vocalis::ipc::Envelope& rep) {
                     if (rep.ok) {
                       if (cb) {
                         cb(true, fromJsonValue(rep.payload).toMap(), QString(), QVariantMap());
                       }
                       return;
                     }
                     if (cb) {
                       cb(false, QVariantMap(), rep_code(rep.payload),
                          fromJsonValue(rep.payload.at("params")).toMap());
                     }
                   });
}

void ServiceClient::trainRequest(const QString& op, const QVariantMap& payload,
                                 PackReply cb) {
  // 与 packRequest/authorRequest 同口径；训练 op 的稳定码由服务侧 rep 给出。
  if (state_ != QLatin1String("ready")) {
    if (cb) cb(false, QVariantMap(), QStringLiteral("service_not_ready"), QVariantMap());
    return;
  }
  channel_.request(op.toStdString(), toJsonValue(payload),
                   [this, cb](const vocalis::ipc::Envelope& rep) {
                     if (rep.ok) {
                       if (cb) {
                         cb(true, fromJsonValue(rep.payload).toMap(), QString(), QVariantMap());
                       }
                       return;
                     }
                     if (cb) {
                       cb(false, QVariantMap(), rep_code(rep.payload),
                          fromJsonValue(rep.payload.at("params")).toMap());
                     }
                   });
}

void ServiceClient::flowRequest(const QString& op, const QVariantMap& payload, PackReply cb) {
  // M5.3 四阶段工作台：与 trainRequest 同一发送口（rep 稳定码由服务侧给出）。
  trainRequest(op, payload, std::move(cb));
}

void ServiceClient::landRequest(const QString& op, const QVariantMap& payload, PackReply cb) {
  // Slot operations use the same framed request transport; tools file work
  // does not imply a training session. Context ownership is checked in service.
  // Async import/generation and desk commits report readiness via audio.changed.
  // The transactions below also have direct commits without such an event.
  const bool edit = op.endsWith(".audio.edit");
  if (!edit && !op.endsWith(".audio.silence") && !op.endsWith(".audio.undo")
      && !op.endsWith(".allocation.apply") && !op.contains(".audio.sync_")) {
    trainRequest(op, payload, std::move(cb));
    return;
  }
  const auto language = payload.value("language", openedLanguage()).toString();
  trainRequest(op, payload, [this, path = opened_path_, id = openedProjectId(), language, edit,
                             cb = std::move(cb)](bool ok, const QVariantMap& result,
                                                const QString& code, const QVariantMap& params) {
    if (ok && path == opened_path_ && id == openedProjectId() && language == openedLanguage()
        && ((edit && !result.value("unchanged").toBool()) || result.value("committed").toBool() || !result.value("undone").toList().isEmpty()))
      invalidateProduction();
    if (cb) cb(ok, result, code, params);
  });
}

void ServiceClient::toolsRequest(const QString& op, const QVariantMap& payload, PackReply cb) {
  // 工具枢纽：tools.* 由服务侧 tools_ops 处理，与 flow.* 同一发送口。
  flowRequest(op, payload, std::move(cb));
}

void ServiceClient::gracefulShutdown(int timeout_ms) {
  if (shutdown_complete_) return;
  if (state_ != QLatin1String("ready")) {
    channel_.kill9();
    return;
  }
  channel_.request("app.shutdown", vocalis::json::Value::object({}),
                   [](const vocalis::ipc::Envelope&) {});
  QElapsedTimer wait;
  wait.start();
  while (!shutdown_complete_ && wait.elapsed() < timeout_ms) {
    QCoreApplication::processEvents(QEventLoop::AllEvents, 20);
  }
  setState(QStringLiteral("stopped"), {});
}

}  // namespace vocalis::app
