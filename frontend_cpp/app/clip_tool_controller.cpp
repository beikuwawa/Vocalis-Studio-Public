#include "app/clip_tool_controller.h"

#include <QDir>
#include <QElapsedTimer>
#include <QFileInfo>
#include <QSet>
#include <QTimer>
#include <atomic>
#include <cstdio>

#include "app/i18n_catalog.h"

namespace vocalis::app {
namespace {

QString text_of(const QVariantMap& map, const char* key) {
  return map.value(QLatin1String(key)).toString();
}

int int_of(const QVariantMap& map, const char* key) {
  return map.value(QLatin1String(key)).toInt();
}

bool bool_of(const QVariantMap& map, const char* key) {
  return map.value(QLatin1String(key)).toBool();
}

}  // namespace

ClipAssetModel::ClipAssetModel(QObject* parent) : QAbstractListModel(parent) {}

int ClipAssetModel::rowCount(const QModelIndex& parent) const {
  return parent.isValid() ? 0 : visible_.size();
}

QVariant ClipAssetModel::data(const QModelIndex& index, int role) const {
  if (!index.isValid() || index.row() < 0 || index.row() >= visible_.size()) return {};
  const Item& item = items_.at(visible_.at(index.row()));
  switch (role) {
    case PathRole: return item.path;
    case NameRole: return item.name;
    case FolderRole: return item.folder;
    case DurationRole: return item.duration_ms;
    case SizeRole: return item.size;
    default: return {};
  }
}

QHash<int, QByteArray> ClipAssetModel::roleNames() const {
  return {{PathRole, "assetPath"}, {NameRole, "nameLabel"}, {FolderRole, "folderLabel"},
          {DurationRole, "durationMs"}, {SizeRole, "sizeLabel"}};
}

const ClipAssetModel::Item* ClipAssetModel::at(int row) const {
  if (row < 0 || row >= visible_.size()) return nullptr;
  return &items_.at(visible_.at(row));
}

void ClipAssetModel::setItems(QVector<Item> items) {
  beginResetModel();
  items_ = std::move(items);
  rebuildVisible();
  endResetModel();
  emit countChanged();
}

void ClipAssetModel::rebuildVisible() {
  visible_.clear();
  for (int i = 0; i < items_.size(); ++i) {
    const Item& item = items_.at(i);
    if (filter_.isEmpty()
        || item.name.contains(filter_, Qt::CaseInsensitive)
        || item.folder.contains(filter_, Qt::CaseInsensitive)) {
      visible_.append(i);
    }
  }
}

void ClipAssetModel::setFilter(const QString& text) {
  const QString next = text.trimmed();
  if (filter_ == next) return;
  beginResetModel();
  filter_ = next;
  rebuildVisible();
  endResetModel();
  emit countChanged();
}

void ClipAssetModel::removeAt(int row) {
  if (row < 0 || row >= visible_.size()) return;
  const int source = visible_.at(row);
  beginResetModel();
  items_.removeAt(source);
  rebuildVisible();
  endResetModel();
  emit countChanged();
}

ClipSegmentModel::ClipSegmentModel(QObject* parent) : QAbstractListModel(parent) {}

int ClipSegmentModel::rowCount(const QModelIndex& parent) const {
  return parent.isValid() ? 0 : items_.size();
}

QVariant ClipSegmentModel::data(const QModelIndex& index, int role) const {
  if (!index.isValid() || index.row() < 0 || index.row() >= items_.size()) return {};
  const Item& item = items_.at(index.row());
  switch (role) {
    case StartRole: return item.start;
    case EndRole: return item.end;
    case TextRole: return item.text;
    case ExportRole: return item.export_enabled;
    case LabelRole: return QStringLiteral("%1 – %2").arg(item.start).arg(item.end);
    default: return {};
  }
}

QHash<int, QByteArray> ClipSegmentModel::roleNames() const {
  return {{StartRole, "startMs"}, {EndRole, "endMs"}, {TextRole, "segmentText"},
          {ExportRole, "exportEnabled"}, {LabelRole, "rangeLabel"}};
}

const ClipSegmentModel::Item* ClipSegmentModel::at(int row) const {
  if (row < 0 || row >= items_.size()) return nullptr;
  return &items_.at(row);
}

void ClipSegmentModel::setItems(QVector<Item> items) {
  beginResetModel();
  items_ = std::move(items);
  endResetModel();
  emit countChanged();
}

ClipToolController::ClipToolController(ServiceClient* client, I18nCatalog* i18n,
                                       QObject* parent)
    : QObject(parent), client_(client), i18n_(i18n), timeline_(this) {
  annotations_timer_.setSingleShot(true);
  annotations_timer_.setInterval(600);
  connect(&annotations_timer_, &QTimer::timeout, this,
          [this] { saveAnnotationsNow(); });
  if (client_) {
    connect(client_, &ServiceClient::toolsEvent, this,
            [this](const QString& op, const QVariantMap& payload) {
              if (op == QLatin1String("tools.clip.state")) applyEvent(payload);
            });
  }
  if (i18n_) {
    connect(i18n_, &I18nCatalog::languageChanged, this, [this] { emit stateChanged(); });
  }
}

QString ClipToolController::summary() const {
  if (!i18n_) return QString();
  if (!loaded_) return QString();
  return i18n_->text(QStringLiteral("tools.clip.library_summary"),
                     {{QStringLiteral("assets"), assets_.count()},
                      {QStringLiteral("speakers"), speakers_.size()}});
}

QString ClipToolController::errorLabel() const {
  if (error_code_.isEmpty()) return QString();
  // 整份 params 交给目录插值（bad_params 要 {field}，迁移类要 {path}/{detail}）。
  return i18n_ ? i18n_->message(error_code_, error_params_) : error_code_;
}

QString ClipToolController::sizeLabel(qint64 bytes) const {
  if (bytes >= qint64(1024) * 1024 * 1024) {
    return QStringLiteral("%1 GB").arg(double(bytes) / (1024.0 * 1024.0 * 1024.0), 0, 'f', 2);
  }
  if (bytes >= 1024 * 1024) {
    return QStringLiteral("%1 MB").arg(double(bytes) / (1024.0 * 1024.0), 0, 'f', 1);
  }
  return QStringLiteral("%1 KB").arg(double(bytes) / 1024.0, 0, 'f', 1);
}

void ClipToolController::resetJobState() {
  // B8：busy/job_phase/进度一起复位——终态事件与 setError 共用，
  // 保证任何可见失败都会解锁按钮，不再只靠 tools.clip.state 终态清理。
  busy_ = false;
  job_phase_.clear();
  progress_ = 0.0;
}

void ClipToolController::setError(const QString& code, const QVariantMap& params) {
  error_code_ = code;
  error_detail_ = params.value(QStringLiteral("detail")).toString();
  error_params_ = params;
  resetJobState();
  emit stateChanged();
}

namespace {
// 允许排队的 op：用户主动作业 + 打开素材时的预处理链。其余 op 保持原语义，
// 避免把同步查询也卷进排队（它们的 busy 语义不同）。
bool is_queuable_clip_op(const QString& op) {
  static const QSet<QString> kOps = {
      QStringLiteral("tools.clip.silence"),
      QStringLiteral("tools.clip.export.start"),
      QStringLiteral("tools.clip.probe"),
      QStringLiteral("tools.clip.thumb"),
      QStringLiteral("tools.clip.filmstrip"),
      QStringLiteral("tools.clip.timeline.open"),
      QStringLiteral("tools.clip.waveform")};
  return kOps.contains(op);
}
}  // namespace

void ClipToolController::enqueueUserOp(const QString& op, const QVariantMap& payload) {
  if (!is_queuable_clip_op(op)) return;
  // 同类操作只保留最后一次：用户连点两次导出不该导出两遍。
  for (int i = pending_ops_.size() - 1; i >= 0; --i) {
    if (pending_ops_.at(i).op == op) pending_ops_.removeAt(i);
  }
  pending_ops_.append({op, payload});
  job_phase_ = QStringLiteral("queued");
  emit stateChanged();
  scheduleFlush();
}

void ClipToolController::scheduleFlush() {
  if (flush_scheduled_ || pending_ops_.isEmpty() || !client_) return;
  flush_scheduled_ = true;
  // 定期判定域是否空闲：probe/thumbnail 的 done 会同步发起下一环，不能只
  // 依赖事件触发；域忙时继续轮询，直到能安全补发。
  QTimer::singleShot(250, this, [this] {
    flush_scheduled_ = false;
    flushPendingOps();
  });
}

void ClipToolController::flushPendingOps() {
  if (pending_ops_.isEmpty() || !client_) return;
  if (busy_) {
    scheduleFlush();
    return;
  }
  // 一次只发队首：同域同一时刻只允许一个作业，连发第二个必然被 busy 打回。
  const PendingOp row = pending_ops_.takeFirst();
  emit stateChanged();
  request(row.op, row.payload);
  scheduleFlush();  // 队列还有剩余时继续补发
}

void ClipToolController::request(const QString& op, const QVariantMap& payload, bool busyGate,
                                 int attempt) {
  if (!client_) return;
  if (busyGate && busy_) return;
  // 面板是工具台第一块，创建时正好撞上服务握手：请求会被静默丢掉。
  // 未就绪就退避重发（最多 3 次），不把「首帧空白」留给用户。
  if (client_->state() != QLatin1String("ready") && attempt < 3) {
    QTimer::singleShot(400, this, [this, op, payload, busyGate, attempt] {
      request(op, payload, busyGate, attempt + 1);
    });
    return;
  }
  client_->toolsRequest(op, payload,
                        [this, op, payload](bool ok, const QVariantMap& result,
                                            const QString& code, const QVariantMap& params) {
                          if (!ok) {
                            // 竞态自愈：前端 busy_ 还没跟上服务端作业槽时，
                            // 用户主动作业可能拿到 tools_clip_busy。挂起等下一次
                            // 终态重发，不把「已有作业在跑」抛给用户。
                            if (code == QLatin1String("tools_clip_busy")
                                && is_queuable_clip_op(op)) {
                              enqueueUserOp(op, payload);
                              return;
                            }
                            setError(code, params);
                            return;
                          }
                          if (result.contains(QStringLiteral("assets"))) applyLibrary(result);
                          if (result.contains(QStringLiteral("segments"))) applyTimeline(result);
                          if (result.contains(QStringLiteral("names"))) {
                            preview_names_ = result.value(QStringLiteral("names")).toStringList();
                            emit exportChanged();
                          }
                          // 说话人目录改动后必须重扫：列表与 speakers 都由 library.get 投影。
                          if (op == QLatin1String("tools.clip.folder.add")
                              || op == QLatin1String("tools.clip.folder.rename")
                              || op == QLatin1String("tools.clip.folder.remove")
                              || op == QLatin1String("tools.clip.folder.ensure")) {
                            reloadLibrary();
                          }
                          emit stateChanged();
                        });
}

void ClipToolController::addSpeakerFolder(const QString& name) {
  if (name.trimmed().isEmpty()) return;
  request(QStringLiteral("tools.clip.folder.add"), {{QStringLiteral("name"), name.trimmed()}});
}

void ClipToolController::renameSpeakerFolder(const QString& path, const QString& name) {
  if (path.isEmpty() || name.trimmed().isEmpty()) return;
  request(QStringLiteral("tools.clip.folder.rename"),
          {{QStringLiteral("path"), path}, {QStringLiteral("name"), name.trimmed()}});
}

void ClipToolController::removeSpeakerFolder(const QString& path) {
  if (path.isEmpty()) return;
  request(QStringLiteral("tools.clip.folder.remove"), {{QStringLiteral("path"), path}});
}

void ClipToolController::ensureSpeakerFolders() {
  request(QStringLiteral("tools.clip.folder.ensure"), {});
}

void ClipToolController::reloadLibrary() {
  request(QStringLiteral("tools.clip.library.get"), {});
  refreshSeparation();
  refreshDefaultSpeaker();
}

void ClipToolController::refreshDefaultSpeaker() {
  if (!client_) return;
  client_->toolsRequest(
      QStringLiteral("tools.clip.default_speaker.get"), {},
      [this](bool ok, const QVariantMap& payload, const QString&,
             const QVariantMap&) {
        if (!ok) return;
        default_speaker_ = text_of(payload, "name");
        emit stateChanged();
      });
}

void ClipToolController::setDefaultSpeaker(const QString& name) {
  if (!client_) return;
  client_->toolsRequest(
      QStringLiteral("tools.clip.default_speaker.set"),
      {{QStringLiteral("name"), name.trimmed()}},
      [this](bool ok, const QVariantMap& payload, const QString& code,
             const QVariantMap& params) {
        if (!ok) {
          setError(code, params);
          return;
        }
        default_speaker_ = text_of(payload, "name");
        emit stateChanged();
      });
}

void ClipToolController::applyLibrary(const QVariantMap& payload) {
  QVector<ClipAssetModel::Item> rows;
  for (const QVariant& raw : payload.value(QStringLiteral("assets")).toList()) {
    const QVariantMap row = raw.toMap();
    ClipAssetModel::Item item;
    item.path = text_of(row, "path");
    item.name = text_of(row, "name");
    item.folder = text_of(row, "folder");
    item.duration_ms = int_of(row, "duration_ms");
    item.size = sizeLabel(row.value(QStringLiteral("size")).toLongLong());
    rows.push_back(item);
  }
  assets_.setItems(std::move(rows));
  library_root_ = text_of(payload, "root");
  env_override_ = bool_of(payload, "env_override");
  speakers_ = payload.value(QStringLiteral("speakers")).toStringList();
  // 扫描上限 300 条：超出时服务回报 truncated，界面必须说明看到的是子集。
  truncated_ = bool_of(payload, "truncated");
  if (export_folder_.isEmpty()) export_folder_ = library_root_;
  loaded_ = true;
  syncAssetRow();
  error_code_.clear();
  error_detail_.clear();
  emit stateChanged();
  emit exportChanged();
}

void ClipToolController::syncAssetRow() {
  current_row_ = -1;
  if (current_path_.isEmpty()) return;
  for (int row = 0; row < assets_.count(); ++row) {
    if (assets_.at(row)->path == current_path_) {
      current_row_ = row;
      break;
    }
  }
}

void ClipToolController::setAssetFilter(const QString& value) {
  if (asset_filter_ == value) return;
  asset_filter_ = value;
  assets_.setFilter(value);
  syncAssetRow();
  emit stateChanged();
}

void ClipToolController::removeAsset(int row) {
  // 只从本次会话的列表移除，不删磁盘文件（旧版右键「从列表移除」同语义）。
  assets_.removeAt(row);
  if (current_row_ == row) {
    saveAnnotationsNow();
    current_row_ = -1;
    current_name_.clear();
    current_path_.clear();
    thumb_path_.clear();
  } else if (current_row_ > row) {
    --current_row_;
  }
  emit stateChanged();
}

void ClipToolController::selectAsset(int row) {
  const ClipAssetModel::Item* item = assets_.at(row);
  if (!item) return;
  current_row_ = row;
  openAsset(*item);
  analyze();
}

void ClipToolController::openAsset(const ClipAssetModel::Item& item) {
  // 挂起的操作属于切换前的素材，不能带到新素材上执行。
  saveAnnotationsNow();
  pending_ops_.clear();
  current_name_ = item.name;
  current_path_ = item.path;
  // 目录改名/删除需要知道素材落在哪个说话人目录里：绝对路径由 C++ 算，
  // 不在 QML 里拼字符串。
  current_folder_ = item.folder;
  current_folder_path_ = QFileInfo(item.path).dir().path();
  duration_ms_ = item.duration_ms;
  thumb_path_.clear();
  strip_path_.clear();
  strip_frames_ = 0;
  proposals_.clear();
  playhead_ms_ = 0;
  selected_ = -1;
  segments_.setItems({});
  emit stateChanged();
  emit timelineChanged();
  if (duration_ms_ > 0) {
    expect_open_ = true;
    request(QStringLiteral("tools.clip.timeline.open"),
            {{QStringLiteral("path"), current_path_},
             {QStringLiteral("duration_ms"), duration_ms_}});
  }
}

void ClipToolController::importVideo(const QUrl& url) {
  const QString path = url.isLocalFile() ? url.toLocalFile() : QString();
  if (path.isEmpty()) return;
  job_phase_ = QStringLiteral("importing");
  busy_ = true;
  emit stateChanged();
  request(QStringLiteral("tools.clip.import"), {{QStringLiteral("path"), path}});
}

void ClipToolController::chooseRoot(const QUrl& url) {
  const QString path = url.isLocalFile() ? url.toLocalFile() : QString();
  if (path.isEmpty()) return;
  request(QStringLiteral("tools.clip.library.set_root"), {{QStringLiteral("path"), path}});
  reloadLibrary();
}

void ClipToolController::resetRoot() {
  request(QStringLiteral("tools.clip.library.reset_root"), {});
  reloadLibrary();
}

void ClipToolController::analyze() {
  if (current_path_.isEmpty()) return;
  job_phase_ = QStringLiteral("analyzing");
  pending_after_probe_ = QStringLiteral("thumbnail");
  emit stateChanged();
  request(QStringLiteral("tools.clip.probe"), {{QStringLiteral("path"), current_path_}});
}

void ClipToolController::detectSilence() {
  if (current_path_.isEmpty() || duration_ms_ <= 0) return;
  const QVariantMap payload = {{QStringLiteral("path"), current_path_},
                               {QStringLiteral("start_ms"), 0},
                               {QStringLiteral("end_ms"), duration_ms_}};
  // 长素材首次打开时 probe/thumbnail/filmstrip 链要跑 60s+，此时点检测不该
  // 被 tools_clip_busy 打回，也不该静默丢失：挂起，等终态自动重发。
  if (busy_) {
    enqueueUserOp(QStringLiteral("tools.clip.silence"), payload);
    return;
  }
  job_phase_ = QStringLiteral("silence");
  emit stateChanged();
  request(QStringLiteral("tools.clip.silence"), payload);
}

QVariantList ClipToolController::silenceProposals() const {
  QVariantList rows;
  for (const Proposal& row : proposals_) {
    // 文案在 C++ 用目录渲染，QML 不拼字符串。
    const QString label = i18n_
        ? i18n_->text(QStringLiteral("tools.clip.proposal_label"),
                      {{QStringLiteral("start"), row.start_ms},
                       {QStringLiteral("end"), row.end_ms}})
        : QStringLiteral("%1 – %2 ms").arg(row.start_ms).arg(row.end_ms);
    rows.append(QVariantMap{{QStringLiteral("startMs"), row.start_ms},
                            {QStringLiteral("endMs"), row.end_ms},
                            {QStringLiteral("checked"), row.checked},
                            {QStringLiteral("label"), label}});
  }
  return rows;
}

QVariantList ClipToolController::checkedExportRanges() const {
  QVariantList ranges;
  for (int row = 0; row < segments_.count(); ++row) {
    const ClipSegmentModel::Item* item = segments_.at(row);
    if (item && item->export_enabled) {
      // 同上：每段是 [[start,end]]，不能被 append 的 QList 重载摊平。
      ranges.append(QVariant(QVariantList{item->start, item->end}));
    }
  }
  return ranges;
}

QVariantList ClipToolController::checkedSilenceRanges() const {
  QVariantList ranges;
  for (const Proposal& row : proposals_) {
    if (!row.checked) continue;
    // 必须显式包一层 QVariant：QList<QVariant>::append(const QList<T>&) 这个重载
    // 会把 [[a,b]] 摊平成 [a,b]，服务端的 ranges 校验直接判 bad_params。
    ranges.append(QVariant(QVariantList{row.start_ms, row.end_ms}));
  }
  return ranges;
}

void ClipToolController::toggleProposal(int index) {
  if (index < 0 || index >= proposals_.size()) return;
  proposals_[index].checked = !proposals_[index].checked;
  emit stateChanged();
}

void ClipToolController::applySilenceProposals() {
  // 只应用勾选项：以前是整个候选表一把梭，用户没法留下想要的段落。
  const QVariantList ranges = checkedSilenceRanges();
  if (ranges.isEmpty()) return;
  timelineOp(QStringLiteral("replace"), {{QStringLiteral("ranges"), ranges}});
}

void ClipToolController::clearSilenceProposals() {
  proposals_.clear();
  emit stateChanged();
}

void ClipToolController::setPlayhead(int ms) {
  const int next = clampedMs(ms);
  if (next == playhead_ms_) return;
  // 任务B 第1步：这一句 emit 的同步开销里包含全部 QML 绑定重算（timelineChanged
  // 的接收方），所以它是「回写播放头」这段代价的直接读数。默认零成本。
  const bool prof = qEnvironmentVariableIsSet("VOCALIS_PREVIEW_PROF");
  QElapsedTimer timer;
  if (prof) timer.start();
  playhead_ms_ = next;
  emit timelineChanged();
  if (prof) {
    static std::atomic<qint64> total_us{0};
    static std::atomic<int> samples{0}, worst_us{0};
    const int us = int(timer.nsecsElapsed() / 1000);
    total_us += us;
    if (us > worst_us.load()) worst_us = us;
    if ((samples.fetch_add(1) + 1) % 50 == 0) {
      const int n = samples.load();
      std::fprintf(stderr, "PLAYHEAD_PROF n=%d avg=%.2fms worst=%.1fms\n",
                   n, total_us.load() / 1000.0 / n, worst_us.load() / 1000.0);
      std::fflush(stderr);
    }
  }
}

int ClipToolController::clampedMs(int ms) const {
  if (ms < 0) return 0;
  return duration_ms_ > 0 && ms > duration_ms_ ? duration_ms_ : ms;
}

// 键盘/点击导航走这里：画面要跟着跳，所以除改播放头还要发 seekRequested。
// `seekRequested` 一直没有消费者时，split/undo/切段后画面停在旧位置（M4 已修），
// 现在 Left/Right/Home/End/Shift+arrow 同样不能只动红线不动画面。
void ClipToolController::seekPlayhead(int ms) {
  const int next = clampedMs(ms);
  if (next != playhead_ms_) {
    playhead_ms_ = next;
    emit timelineChanged();
  }
  emit seekRequested(next);
}

void ClipToolController::nudgePlayhead(int delta_ms) {
  qint64 raw = qint64(playhead_ms_) + qint64(delta_ms);
  if (raw < 0) raw = 0;
  if (duration_ms_ > 0 && raw > duration_ms_) raw = duration_ms_;
  seekPlayhead(int(raw));
}

void ClipToolController::jumpToSegment(int direction) {
  if (segments_.count() == 0) return;
  const bool forward = direction >= 0;
  int target = forward ? duration_ms_ : 0;
  for (int row = 0; row < segments_.count(); ++row) {
    const ClipSegmentModel::Item* item = segments_.at(row);
    if (!item) continue;
    if (forward) {
      if (item->start > playhead_ms_) {
        target = item->start;
        break;
      }
    } else if (item->start < playhead_ms_) {
      target = item->start;
    }
  }
  seekPlayhead(target);
}

void ClipToolController::setInPoint(int ms) {
  seekPlayhead(ms);
  trimLeft();
}

void ClipToolController::setOutPoint(int ms) {
  seekPlayhead(ms);
  trimRight();
}

void ClipToolController::clearSelection() { timelineOp(QStringLiteral("clear")); }

void ClipToolController::beginGesture(const QString& kind) {
  gesture_active_ = true;
  timelineOp(QStringLiteral("gesture"),
             {{QStringLiteral("kind"), QStringLiteral("begin")},
              {QStringLiteral("value"), kind.isEmpty() ? QStringLiteral("trim") : kind}});
}

void ClipToolController::endGesture() {
  if (!gesture_active_) return;
  gesture_active_ = false;
  timelineOp(QStringLiteral("gesture"), {{QStringLiteral("kind"), QStringLiteral("end")}});
}

void ClipToolController::abortGesture() {
  if (!gesture_active_) return;
  gesture_active_ = false;
  timelineOp(QStringLiteral("gesture"), {{QStringLiteral("kind"), QStringLiteral("abort")}});
  emit gestureCancelled();
}

void ClipToolController::cancelGestureOrClearSelection() {
  if (gesture_active_) {
    abortGesture();
    return;
  }
  clearSelection();
}

void ClipToolController::addSegment(int start_ms, int end_ms) {
  if (end_ms <= start_ms) return;
  timelineOp(QStringLiteral("add"),
             {{QStringLiteral("start"), start_ms}, {QStringLiteral("end"), end_ms}});
}

void ClipToolController::selectSegment(int index) {
  if (index < 0) return;
  timelineOp(QStringLiteral("selectIndex"), {{QStringLiteral("index"), index}});
}

void ClipToolController::trimLeftAt(int index, int ms) {
  if (index < 0) return;
  timelineOp(QStringLiteral("trimLeft"),
             {{QStringLiteral("index"), index}, {QStringLiteral("value"), ms}});
}

void ClipToolController::trimRightAt(int index, int ms) {
  if (index < 0) return;
  timelineOp(QStringLiteral("trimRight"),
             {{QStringLiteral("index"), index}, {QStringLiteral("value"), ms}});
}

int ClipToolController::stripFrameIndex(int ms) const {
  // 帧序号换算放在视口类里（与缩放/平移同一套显示算术），这里只做投影取数。
  return ClipTimelineView::frameIndexFor(ms, duration_ms_, strip_frames_);
}

void ClipToolController::selectAt(int ms) {
  playhead_ms_ = ms;
  timelineOp(QStringLiteral("select"), {{QStringLiteral("value"), ms}});
}

void ClipToolController::trimLeft() { timelineOp(QStringLiteral("trimLeft"), {{QStringLiteral("value"), playhead_ms_}}); }
void ClipToolController::trimRight() { timelineOp(QStringLiteral("trimRight"), {{QStringLiteral("value"), playhead_ms_}}); }
void ClipToolController::splitAt() { timelineOp(QStringLiteral("split"), {{QStringLiteral("value"), playhead_ms_}}); }
void ClipToolController::deleteSelected() { timelineOp(QStringLiteral("delete"), {{QStringLiteral("value"), playhead_ms_}}); }
void ClipToolController::undo() { timelineOp(QStringLiteral("undo")); }
void ClipToolController::redo() { timelineOp(QStringLiteral("redo")); }

void ClipToolController::setSegmentText(int index, const QString& text) {
  const ClipSegmentModel::Item* item = segments_.at(index);
  if (!item || item->text == text) return;
  timelineOp(QStringLiteral("noop"),
             {{QStringLiteral("index"), index}, {QStringLiteral("text"), text}});
}

void ClipToolController::setSegmentExport(int index, bool enabled) {
  const ClipSegmentModel::Item* item = segments_.at(index);
  if (!item || item->export_enabled == enabled) return;
  if (!client_) return;
  client_->toolsRequest(QStringLiteral("tools.clip.script.set"),
                        {{QStringLiteral("index"), index},
                         {QStringLiteral("export"), enabled}},
                        [this](bool ok, const QVariantMap& result, const QString& code,
                               const QVariantMap& params) {
                          if (!ok) {
                            setError(code, params);
                            return;
                          }
                          applyTimeline(result, false);
                        });
}

void ClipToolController::timelineOp(const QString& op, const QVariantMap& extra) {
  if (!client_ || current_path_.isEmpty()) return;
  if (op == QLatin1String("noop") && !extra.contains(QStringLiteral("text"))) return;
  QVariantMap payload = extra;
  if (op == QLatin1String("noop")) {
    payload.insert(QStringLiteral("op"), QStringLiteral("setText"));
    client_->toolsRequest(QStringLiteral("tools.clip.script.set"), payload,
                          [this](bool ok, const QVariantMap& result, const QString& code,
                                 const QVariantMap& params) {
                            if (!ok) {
                              setError(code, params);
                              return;
                            }
                            applyTimeline(result, false);
                          });
    return;
  }
  payload.insert(QStringLiteral("op"), op);
  client_->toolsRequest(QStringLiteral("tools.clip.timeline.op"), payload,
                        [this, op](bool ok, const QVariantMap& result, const QString& code,
                               const QVariantMap& params) {
                          if (!ok) {
                            setError(code, params);
                            return;
                          }
                          if (op == QLatin1String("replace")) proposals_.clear();
                          applyTimeline(result, false);
                        });
}

bool ClipToolController::segmentsDiffer(const QVector<ClipSegmentModel::Item>& rows) const {
  if (rows.size() != segments_.count()) return true;
  for (int row = 0; row < rows.size(); ++row) {
    const ClipSegmentModel::Item* current = segments_.at(row);
    if (!current || current->start != rows.at(row).start || current->end != rows.at(row).end
        || current->text != rows.at(row).text
        || current->export_enabled != rows.at(row).export_enabled) {
      return true;
    }
  }
  return false;
}

QVariantList ClipToolController::exportFailures() const {
  QVariantList rows;
  for (const ExportFailure& row : export_failures_) {
    rows.append(QVariantMap{{QStringLiteral("filename"), row.filename},
                            {QStringLiteral("reason"), row.reason},
                            {QStringLiteral("nextAction"), row.next_action}});
  }
  return rows;
}

QString ClipToolController::nextActionText(const QString& code) const {
  if (!i18n_) return code;
  if (code == QLatin1String("check_components")) {
    return i18n_->text(QStringLiteral("tools.clip.next.check_components"));
  }
  if (code == QLatin1String("check_folder")) {
    return i18n_->text(QStringLiteral("tools.clip.next.check_folder"));
  }
  if (code == QLatin1String("retry_export")) {
    return i18n_->text(QStringLiteral("tools.clip.next.retry"));
  }
  return code;
}

void ClipToolController::applyTimeline(const QVariantMap& payload, bool requestSeek) {
  const QString asset = text_of(payload, "asset");
  if (!asset.isEmpty() && QDir::cleanPath(asset).compare(
          QDir::cleanPath(current_path_), Qt::CaseInsensitive) != 0) return;
  if (expect_open_ || error_code_ == QLatin1String("tools_clip_timeline_missing")) {
    error_code_.clear();
    error_detail_.clear();
    error_params_.clear();
  }
  QVector<ClipSegmentModel::Item> rows;
  for (const QVariant& raw : payload.value(QStringLiteral("segments")).toList()) {
    const QVariantMap row = raw.toMap();
    ClipSegmentModel::Item item;
    item.start = int_of(row, "start");
    item.end = int_of(row, "end");
    item.text = text_of(row, "text");
    item.export_enabled = bool_of(row, "export");
    rows.push_back(item);
  }
  const bool changed = segmentsDiffer(rows);
  segments_.setItems(std::move(rows));
  if (expect_open_) {
    // timeline.open 的回执是装载：不算编辑，也顺手清掉上一个素材的导出结果。
    expect_open_ = false;
    dirty_ = false;
    exported_files_.clear();
    export_failures_.clear();
  } else if (changed) {
    dirty_ = true;
    scheduleAnnotationsSave();
  }
  selected_ = int_of(payload, "selected");
  playhead_ms_ = int_of(payload, "playhead_ms");
  can_undo_ = bool_of(payload, "can_undo");
  can_redo_ = bool_of(payload, "can_redo");
  if (duration_ms_ <= 0) duration_ms_ = int_of(payload, "duration_ms");
  emit timelineChanged();
  emit stateChanged();
  if (requestSeek) emit seekRequested(playhead_ms_);
  refreshPreview();
}

void ClipToolController::setExportFolder(const QUrl& url) {
  const QString path = url.isLocalFile() ? url.toLocalFile() : QString();
  if (path.isEmpty()) return;
  export_folder_ = path;
  emit exportChanged();
  refreshPreview();
}

void ClipToolController::setExportPrefix(const QString& prefix) {
  if (export_prefix_ == prefix) return;
  export_prefix_ = prefix;
  emit exportChanged();
  refreshPreview();
}

void ClipToolController::setExportFormat(const QString& format) {
  if (export_format_ == format
      || (format != QLatin1String("wav") && format != QLatin1String("stream")
          && format != QLatin1String("wav_separated"))) {
    return;
  }
  export_format_ = format;
  emit exportChanged();
  emit stateChanged();
  refreshPreview();
}

QString ClipToolController::jobStage() const {
  // 分离作业的阶段码映射到目录；其余阶段保持服务端 token 原样（导出/波形等）。
  const struct { const char* token; const char* key; } stages[] = {
      {"separation-cut", "tools.clip.separation.stage.cut"},
      {"separation-loading", "tools.clip.separation.stage.loading"},
      {"separation-running", "tools.clip.separation.stage.separating"},
      {"separation-converting", "tools.clip.separation.stage.converting"},
  };
  for (const auto& row : stages) {
    if (job_stage_ == QLatin1String(row.token) && i18n_)
      return i18n_->text(QString::fromLatin1(row.key));
  }
  return job_stage_;
}

QString ClipToolController::separationReasonLabel() const {
  if (separation_checking_) {
    // B7：探测进行中——显示「检测中」而不是「未配置」。
    return i18n_ ? i18n_->text(QStringLiteral("tools.clip.separation.checking"))
                 : QString();
  }
  if (separation_configured_ || separation_reason_code_.isEmpty() || !i18n_) return {};
  return i18n_->message(separation_reason_code_, {});
}

int ClipToolController::separationEstimateSeconds() const {
  // 批量模式：整批只加载一次模型（一次加载 + Σ段时长 × 系数）。
  int total_ms = 0;
  for (const QVariant& raw : checkedExportRanges()) {
    const QVariantList span = raw.toList();
    if (span.size() != 2) continue;
    total_ms += qMax(0, span.at(1).toInt() - span.at(0).toInt());
  }
  return int(qRound(separation_estimate_load_
                    + separation_estimate_factor_ * total_ms / 1000.0));
}

QString ClipToolController::separationEstimateLabel() const {
  if (!i18n_ || export_format_ != QLatin1String("wav_separated")) return {};
  if (!separation_estimate_known_) {
    // 还没有估算系数的后端：只提示暂无估算，不套用其它后端的系数。
    return i18n_->text(QStringLiteral("tools.clip.separation.estimate_unknown"));
  }
  return i18n_->text(QStringLiteral("tools.clip.separation.estimate"),
                     {{QStringLiteral("seconds"), separationEstimateSeconds()}});
}

bool ClipToolController::exportReady() const {
  return !current_path_.isEmpty()
         && (export_format_ != QLatin1String("wav_separated") || separation_configured_);
}

void ClipToolController::refreshSeparation() {
  separation_poll_pending_ = 0;  // 用户/界面主动刷新：重新给一轮退避额度
  requestSeparation();
}

// 两条链路都不会自己回来：服务端探测是异步的（新环境约 10s 才出结果，完成后不推事件），
// 服务本身又比界面起得晚（先 service_not_ready、约 1s 后才 serving，那一支回执是失败）。
// 此前两者都没有回查，用户填好设置回到裁剪页时「去背景音乐」会一直停在禁用/未配置，
// 直到换页或重开库。这里按退避自查：2.25s 起步、每次加 250ms、4s 封顶，共 15 次（约 53s），
// 之后停手等下一次主动刷新——真机 Mel-Band 的 torch import 冷启动就落在这个区间内，
// 上限是为了探测线程万一卡死时不会无限重发。
void ClipToolController::scheduleSeparationPoll() {
  if (separation_poll_pending_ >= 15) return;
  ++separation_poll_pending_;
  const int delay_ms = qMin(4000, 2000 + 250 * separation_poll_pending_);
  QTimer::singleShot(delay_ms, this, [this] { requestSeparation(); });
}

void ClipToolController::requestSeparation() {
  if (!client_) return;
  client_->toolsRequest(
      QStringLiteral("tools.clip.separation.get"), {},
      [this](bool ok, const QVariantMap& payload, const QString&, const QVariantMap&) {
        if (!ok) {
          scheduleSeparationPoll();
          return;
        }
        separation_checking_ =
            text_of(payload, "code") == QLatin1String("separation_checking");
        separation_configured_ = payload.value(QStringLiteral("configured")).toBool();
        separation_reason_code_ = text_of(payload, "code");
        separation_python_ = text_of(payload, "python");
        separation_model_ = text_of(payload, "model");
        separation_backend_ = text_of(payload, "backend");
        if (separation_backend_.isEmpty())
          separation_backend_ = QStringLiteral("mini_onnx");
        if (payload.contains(QStringLiteral("estimate_factor")))
          separation_estimate_factor_ = payload.value(QStringLiteral("estimate_factor")).toDouble();
        if (payload.contains(QStringLiteral("estimate_load_seconds")))
          separation_estimate_load_ = payload.value(QStringLiteral("estimate_load_seconds")).toDouble();
        // 旧服务不带这个字段 → 按「有估算」处理，行为不变。
        separation_estimate_known_ =
            !payload.contains(QStringLiteral("estimate_known"))
            || payload.value(QStringLiteral("estimate_known")).toBool();
        emit stateChanged();
        emit exportChanged();
        if (separation_checking_) {
          scheduleSeparationPoll();
        } else {
          separation_poll_pending_ = 0;
        }
      });
}

void ClipToolController::setSeparationPaths(const QString& python, const QString& model,
                                            const QString& backend) {
  if (!client_) return;
  QVariantMap params{{QStringLiteral("python"), python.trimmed()},
                     {QStringLiteral("model"), model.trimmed()}};
  // 旧调用（QML 不传 backend）保持服务端缺省语义；显式传值时随请求保存。
  params.insert(QStringLiteral("backend"),
                backend.isEmpty() ? separation_backend_ : backend);
  client_->toolsRequest(
      QStringLiteral("tools.clip.separation.set"), params,
      [this](bool ok, const QVariantMap& payload, const QString& code,
             const QVariantMap& req_params) {
        if (!ok) {
          setError(code, req_params);
          return;
        }
        if (!error_code_.isEmpty()) {
          error_code_.clear();
          error_detail_.clear();
          error_params_.clear();
          emit stateChanged();
        }
        separation_configured_ = payload.value(QStringLiteral("configured")).toBool();
        separation_reason_code_ = text_of(payload, "code");
        separation_python_ = text_of(payload, "python");
        separation_model_ = text_of(payload, "model");
        separation_backend_ = text_of(payload, "backend");
        if (separation_backend_.isEmpty())
          separation_backend_ = QStringLiteral("mini_onnx");
        emit stateChanged();
        emit exportChanged();
      });
}

void ClipToolController::setSeparationBackend(const QString& backend) {
  if (backend.isEmpty()) return;
  separation_backend_ = backend;   // 本地先行，路径框提示随选择即时切换
  emit stateChanged();
  setSeparationPaths(separation_python_, separation_model_, backend);
}

void ClipToolController::setExportNaming(const QString& naming) {
  if (export_naming_ == naming || (naming != QLatin1String("auto") && naming != QLatin1String("source"))) {
    return;
  }
  export_naming_ = naming;
  emit exportChanged();
  refreshPreview();
}

void ClipToolController::setExportWriteList(bool enabled) {
  if (export_write_list_ == enabled) return;
  export_write_list_ = enabled;
  emit exportChanged();
}

void ClipToolController::scheduleAnnotationsSave() {
  if (current_path_.isEmpty()) return;
  annotations_dirty_ = true;
  annotations_timer_.start();
}

void ClipToolController::saveAnnotationsNow() {
  if (!client_ || current_path_.isEmpty() || !annotations_dirty_) return;
  annotations_timer_.stop();
  annotations_dirty_ = false;
  QVariantList rows;
  for (int row = 0; row < segments_.count(); ++row) {
    const ClipSegmentModel::Item* item = segments_.at(row);
    if (!item) continue;
    rows.push_back(QVariantMap{
        {QStringLiteral("start_ms"), item->start},
        {QStringLiteral("end_ms"), item->end},
        {QStringLiteral("text"), item->text},
        {QStringLiteral("export"), item->export_enabled}});
  }
  client_->toolsRequest(
      QStringLiteral("tools.clip.annotations.save"),
      {{QStringLiteral("path"), current_path_},
       {QStringLiteral("duration_ms"), duration_ms_},
       {QStringLiteral("rows"), rows}},
      [this](bool ok, const QVariantMap&, const QString& code,
             const QVariantMap& params) {
        if (!ok) setError(code, params);
      });
}

void ClipToolController::refreshPreview() {
  if (!client_ || current_path_.isEmpty() || segments_.count() == 0) return;
  int checked = 0;
  for (int row = 0; row < segments_.count(); ++row) {
    const ClipSegmentModel::Item* item = segments_.at(row);
    if (item && item->export_enabled) ++checked;
  }
  if (checked == 0) {
    preview_names_.clear();
    emit exportChanged();
    return;
  }
  client_->toolsRequest(QStringLiteral("tools.clip.paths.preview"),
                        {{QStringLiteral("folder"), export_folder_},
                         {QStringLiteral("prefix"), export_prefix_},
                         {QStringLiteral("format"), export_format_},
                         {QStringLiteral("naming"), export_naming_},
                         {QStringLiteral("count"), checked}},
                        [this](bool ok, const QVariantMap& result, const QString& code,
                               const QVariantMap& params) {
                          if (!ok) {
                            setError(code, params);
                            return;
                          }
                          preview_names_ = result.value(QStringLiteral("names")).toStringList();
                          emit exportChanged();
                        });
}

void ClipToolController::exportChecked() {
  if (current_path_.isEmpty()) return;
  // 去背景音乐：未配置环境/权重时明确拒绝并刷新状态（绝不悄悄导出未分离音频）。
  if (export_format_ == QLatin1String("wav_separated") && !separation_configured_) {
    refreshSeparation();
    setError(separation_reason_code_.isEmpty()
                 ? QStringLiteral("separation_python_missing")
                 : separation_reason_code_,
             {});
    return;
  }
  const QVariantList ranges = checkedExportRangesWithTexts();
  if (ranges.isEmpty()) {
    setError(QStringLiteral("tools_clip_nothing_checked"), {});
    return;
  }
  // 与 detectSilence 同口径：域忙时排队而不是静默 return（旧实现的
  // `busy_ return` 会让用户在预处理期间的点击无声消失）。
  if (busy_) {
    enqueueUserOp(QStringLiteral("tools.clip.export.start"), exportPayload(ranges));
    return;
  }
  job_phase_ = QStringLiteral("exporting");
  busy_ = true;
  progress_ = 0.0;
  exported_count_ = 0;
  exported_files_.clear();
  export_failures_.clear();
  emit stateChanged();
  request(QStringLiteral("tools.clip.export.start"), exportPayload(ranges));
}

QVariantMap ClipToolController::exportPayload(const QVariantList& ranges) const {
  // 第 3 件：段行带台词（[start,end,text]）+ .list 开关与语言（服务端写
  // 与导出同名的 .list，空台词段不写）。
  return {{QStringLiteral("ranges"), ranges},
          {QStringLiteral("folder"), export_folder_},
          {QStringLiteral("prefix"), export_prefix_},
          {QStringLiteral("format"), export_format_},
          {QStringLiteral("naming"), export_naming_},
          {QStringLiteral("write_list"), export_write_list_},
          {QStringLiteral("language"), i18n_ ? i18n_->language() : QStringLiteral("zh")}};
}

QVariantList ClipToolController::checkedExportRangesWithTexts() const {
  QVariantList ranges;
  for (int row = 0; row < segments_.count(); ++row) {
    const ClipSegmentModel::Item* item = segments_.at(row);
    if (item && item->export_enabled) {
      // [[start, end, text]] 三元行；服务端按 len>2 取台词，二级行兼容。
      ranges.append(QVariant(QVariantList{item->start, item->end, item->text}));
    }
  }
  return ranges;
}

void ClipToolController::cancel() {
  if (!client_) return;
  // 取消按钮撤销当前作业与挂起的用户操作；否则取消后排队项会被终态补发，
  // 与用户「停下来」的意图相反。
  pending_ops_.clear();
  emit stateChanged();
  client_->toolsRequest(QStringLiteral("tools.clip.export.cancel"), {},
                        [](bool, const QVariantMap&, const QString&, const QVariantMap&) {});
}

void ClipToolController::applyEvent(const QVariantMap& payload) {
  const QString phase = text_of(payload, "phase");
  const QString operation = text_of(payload, "operation");
  if (phase == QLatin1String("starting") || phase == QLatin1String("running")) {
    busy_ = true;
    job_phase_ = QStringLiteral("running");
    if (payload.contains(QStringLiteral("ratio"))) {
      progress_ = payload.value(QStringLiteral("ratio")).toDouble();
    }
    job_stage_ = text_of(payload, "stage");
    if (job_stage_.isEmpty()) job_stage_ = operation;
    emit stateChanged();
    return;
  }
  // 不能在这里直接 flush：probe/thumbnail 的 done 分支会同步发起下一环作业，
  // 此刻补发用户请求又会撞 tools_clip_busy。交给单一重试链统一判定。
  resetJobState();
  scheduleFlush();
  if (phase == QLatin1String("done")) {
    const QVariantMap result = payload.value(QStringLiteral("result")).toMap();
    job_phase_ = QStringLiteral("done");
    if (operation == QLatin1String("import")) {
      const QVariantMap asset = result.value(QStringLiteral("asset")).toMap();
      if (!asset.isEmpty()) {
        // 导入已探测时长。建立与列表点选相同的剪辑上下文，不再重复探测。
        current_row_ = -1;
        openAsset({text_of(asset, "path"), text_of(asset, "name"),
                   text_of(asset, "folder"), int_of(asset, "duration_ms"), {}});
        reloadLibrary();
      }
    } else if (operation == QLatin1String("probe")) {
      const QVariantMap asset = result.value(QStringLiteral("asset")).toMap();
      if (int_of(asset, "duration_ms") > 0) {
        duration_ms_ = int_of(asset, "duration_ms");
        expect_open_ = true;
        request(QStringLiteral("tools.clip.timeline.open"),
                {{QStringLiteral("path"), current_path_},
                 {QStringLiteral("duration_ms"), duration_ms_}});
      }
      if (pending_after_probe_ == QLatin1String("thumbnail")) {
        pending_after_probe_.clear();
        request(QStringLiteral("tools.clip.thumb"),
                {{QStringLiteral("path"), current_path_}});
      }
    } else if (operation == QLatin1String("thumbnail")) {
      thumb_path_ = text_of(result, "path");
      request(QStringLiteral("tools.clip.filmstrip"),
              {{QStringLiteral("path"), current_path_},
               {QStringLiteral("duration_ms"), duration_ms_}});
    } else if (operation == QLatin1String("filmstrip")) {
      strip_path_ = text_of(result, "path");
      // frames 以前被丢掉（只留 strip_path_），擦洗预览因此算不出单格序号。
      strip_frames_ = int_of(result, "frames");
    } else if (operation == QLatin1String("silence")) {
      const QVariantList speech = result.value(QStringLiteral("speech")).toList();
      proposals_.clear();
      for (const QVariant& raw : speech) {
        const QVariantList row = raw.toList();
        if (row.size() != 2) continue;
        // 新检出的候选默认全部勾选：与「应用建议分段」原来的整体语义一致，
        // 想留哪段就关哪行。
        proposals_.append({row.at(0).toInt(), row.at(1).toInt(), true});
      }
    } else if (operation == QLatin1String("export")) {
      const QVariantList files = result.value(QStringLiteral("files")).toList();
      exported_count_ = files.size();
      exported_files_.clear();
      for (const QVariant& raw : files) {
        const QString name = text_of(raw.toMap(), "filename");
        if (!name.isEmpty()) exported_files_.append(name);
      }
      export_failures_.clear();
      for (const QVariant& raw : result.value(QStringLiteral("failures")).toList()) {
        const QVariantMap row = raw.toMap();
        export_failures_.append({text_of(row, "filename"), text_of(row, "reason"),
                                 text_of(row, "next_action")});
      }
      // 导出收尾＝这次改动已经落盘，未导出脏标记清掉。
      dirty_ = false;
    }
    progress_ = 1.0;
    emit stateChanged();
    emit timelineChanged();
    return;
  }
  if (phase == QLatin1String("failed") || phase == QLatin1String("cancelled")) {
    // B8：reset 在 setError 内做（共用 resetJobState）；终态名在复位后
    // 再落（失败时按钮解锁且 jobPhase 保留终态名）。
    if (phase == QLatin1String("failed")) {
      setError(text_of(payload, "error_code"), payload);
    }
    job_phase_ = phase;
    emit stateChanged();
  }
}

}  // namespace vocalis::app
