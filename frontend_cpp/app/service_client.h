// GUI 侧服务客户端（M1）：QProcess 传输 + 异步请求，不阻塞 GUI 线程。
// 预算门计量（docs/ipc_protocol.md §7）：一次用户动作的两方向消息数与耗时。
#pragma once

#include <QElapsedTimer>
#include <QObject>
#include <QSortFilterProxyModel>
#include <QString>
#include <QStringList>
#include <QTimer>
#include <QUrl>
#include <QVariantMap>

#include <functional>
#include <memory>
#include <utility>

#include "app/audio_model.h"
#include "app/notify_coalescer.h"
#include "app/recent_model.h"
#include "ipc/service_channel.h"

namespace vocalis::json {
class Value;
}

namespace vocalis::app {

class I18nCatalog;

// 协议 rep.params 的全量投影（string/int/bool/double/array/object 都保留）。
// repParams 复用它；单测直接喂 raw params 钉类型保真（same_id_copies.others 是
// 对象数组，只收 string/int 会丢）。非 object 一律回空表。
QVariantMap params_from_payload(const vocalis::json::Value& payload);
QString landSpeakerImportWarning(const QVariantMap& result);

class ServiceClient : public QObject {
  Q_OBJECT
  Q_PROPERTY(QString state READ state NOTIFY stateChanged)
  Q_PROPERTY(QString stateLabel READ stateLabel NOTIFY stateChanged)
  Q_PROPERTY(QString statusDetail READ statusDetail NOTIFY stateChanged)
  Q_PROPERTY(bool busy READ busy NOTIFY busyChanged)
  Q_PROPERTY(QString summaryLabel READ summaryLabel NOTIFY derivedChanged)
  Q_PROPERTY(bool recentEmpty READ recentEmpty NOTIFY derivedChanged)
  Q_PROPERTY(bool canOpen READ canOpen NOTIFY derivedChanged)
  Q_PROPERTY(bool hasError READ hasError NOTIFY lastErrorChanged)
  Q_PROPERTY(QString lastError READ lastError NOTIFY lastErrorChanged)
  Q_PROPERTY(QString lastErrorCode READ lastErrorCode NOTIFY lastErrorChanged)
  Q_PROPERTY(QString lastErrorDetail READ lastErrorDetail NOTIFY lastErrorChanged)
  // 失败码的原始参数（needs_restore 的 project_id / same_id_copies 的 others）：
  // 界面据此给出「恢复 / 打开其它副本」这类真实动作，而不是只显示一段文本。
  Q_PROPERTY(QVariantMap lastErrorParams READ lastErrorParams NOTIFY lastErrorChanged)
  Q_PROPERTY(QString openedPath READ openedPath NOTIFY projectOpened)
  Q_PROPERTY(QString openedName READ openedName NOTIFY projectMetadataChanged)
  Q_PROPERTY(QString openedCategory READ openedCategory NOTIFY projectOpened)
  Q_PROPERTY(QUrl openedCoverUrl READ openedCoverUrl NOTIFY projectMetadataChanged)
  Q_PROPERTY(QVariantMap openedCompletion READ openedCompletion NOTIFY openedCompletionChanged)
  // 只读工作流画布投影（project.workspace.canvas）：服务端聚合的「说话人 × 站点」
  Q_PROPERTY(QVariantMap canvasOverview READ canvasOverview NOTIFY canvasOverviewChanged)
  // 画布投影里只读派生的阻塞项（服务端由持久化记录推导，缺数据不产生条目）
  Q_PROPERTY(QVariantList canvasBlockers READ canvasBlockers NOTIFY canvasOverviewChanged)
  Q_PROPERTY(QString openedWorkflow READ openedWorkflow NOTIFY projectOpened)
  Q_PROPERTY(bool patchProject READ patchProject NOTIFY projectOpened)
  Q_PROPERTY(QString openedProjectId READ openedProjectId NOTIFY projectOpened)
  Q_PROPERTY(QString openedLanguage READ openedLanguage NOTIFY projectOpened)
  Q_PROPERTY(QString openedCreatedAtLabel READ openedCreatedAtLabel NOTIFY projectOpened)
  Q_PROPERTY(QStringList openedSpeakers READ openedSpeakers NOTIFY projectOpened)
  Q_PROPERTY(QStringList openedSpeakerIds READ openedSpeakerIds NOTIFY projectOpened)
  Q_PROPERTY(QString openedResumeSpeakerId READ openedResumeSpeakerId NOTIFY projectOpened)
  Q_PROPERTY(QString openedLyricsStatus READ openedLyricsStatus NOTIFY projectMetadataChanged)
  Q_PROPERTY(QString openedLyricsOriginalFilename READ openedLyricsOriginalFilename NOTIFY projectMetadataChanged)
  Q_PROPERTY(bool lyricsImportBusy READ lyricsImportBusy NOTIFY lyricsImportChanged)
  Q_PROPERTY(QString lyricsImportStatus READ lyricsImportStatus NOTIFY lyricsImportChanged)
  Q_PROPERTY(bool projectLocationConfirmVisible READ projectLocationConfirmVisible NOTIFY projectLocationChanged)
  Q_PROPERTY(QString projectLocationConfirmationText READ projectLocationConfirmationText NOTIFY projectLocationChanged)
  Q_PROPERTY(QUrl projectRelocationFolder READ projectRelocationFolder NOTIFY projectLocationChanged)
  Q_PROPERTY(RecentModel* recentModel READ recentModel CONSTANT)
  Q_PROPERTY(QAbstractItemModel* toolsRecentModel READ toolsRecentModel CONSTANT)
  Q_PROPERTY(QAbstractItemModel* gsvRecentModel READ gsvRecentModel CONSTANT)

  // ---- M3 音频页（audio.* op，协议 §6.2）----
  Q_PROPERTY(AudioItemModel* audioModel READ audioModel CONSTANT)
  Q_PROPERTY(QString audioName READ audioName NOTIFY audioSessionChanged)
  Q_PROPERTY(QString audioWorkflow READ audioWorkflow NOTIFY audioSessionChanged)
  Q_PROPERTY(int audioCount READ audioCount NOTIFY audioSessionChanged)
  // 后端真实条目数（audioCount 是已返回的行数，上限 120，且被行号选择当索引用）。
  Q_PROPERTY(int audioTotal READ audioTotal NOTIFY audioSessionChanged)
  Q_PROPERTY(bool audioTruncated READ audioTruncated NOTIFY audioSessionChanged)
  Q_PROPERTY(QString waveformPath READ waveformPath NOTIFY waveformChanged)
  Q_PROPERTY(QString waveformSha256 READ waveformSha256 NOTIFY waveformChanged)
  Q_PROPERTY(QString waveformItemId READ waveformItemId NOTIFY waveformChanged)
  Q_PROPERTY(QString waveformAudioPath READ waveformAudioPath NOTIFY waveformChanged)
  Q_PROPERTY(int waveformDurationMs READ waveformDurationMs NOTIFY waveformChanged)
  Q_PROPERTY(qint64 lastWaveformElapsedMs READ lastWaveformElapsedMs NOTIFY waveformChanged)

 public:
  // i18n：三语目录（可空——探测/退化路径直接回状态码与原始值，不出中文）。
  ServiceClient(QString serviceCommand, QString workDir, I18nCatalog* i18n = nullptr,
                QObject* parent = nullptr);
  ~ServiceClient() override;
  using OpenGuard = std::function<bool(std::function<void()>)>;
  void setOpenGuard(OpenGuard guard) { open_guard_ = std::move(guard); }

  // M4 B3 设置面（settings.* op）：结果经 QVariantMap 落成精确类型属性，
  // QVariantMap 本体只在 C++ 内部流转，不暴露给 QML（frontend_qml.md §3 纪律）。
  // ok=false 时 code/params 为稳定错误码与插值参数（协议 §2 rep 失败约定）。
  using SettingsReply =
      std::function<void(bool ok, const QVariantMap& payload, const QString& code,
                         const QVariantMap& params)>;
  static int settingsRetryDelay(int attempt);
  void settingsGet(SettingsReply cb, std::function<bool()> current = {});
  void settingsSaveProfile(const QVariantMap& profile, const QVariantMap& avatar,
                           SettingsReply cb);
  // Legacy callers may save general only. The settings form saves its draft
  // language in the same CAS request, for application on the next startup.
  void settingsSaveGeneral(const QVariantMap& general, SettingsReply cb);
  void settingsSaveGeneral(const QVariantMap& general, const QString& uiLanguage,
                           SettingsReply cb);
  void settingsSaveTrainingPresets(const QVariantMap& presets, SettingsReply cb,
                                  const QVariantMap& weight_policy = {});

  // M4 B5 校对打包（pack.* op）：通用发送口。payload 为 C++ 侧构造的原样参数；
  // 结果/错误按 rep 的 ok/code/params 交还（QVariantMap 只在 C++ 内部流转）。
  using PackReply =
      std::function<void(bool ok, const QVariantMap& payload, const QString& code,
                         const QVariantMap& params)>;
  void packRequest(const QString& op, const QVariantMap& payload, PackReply cb);
  void validateProjectDraftStep(const QVariantMap& payload, PackReply cb) {
    packRequest(QStringLiteral("project.draft.validate_step"), payload, std::move(cb));
  }

  // M4 B6 作者适配（author.* op）：通用发送口（同 packRequest 口径）。
  void authorRequest(const QString& op, const QVariantMap& payload, PackReply cb);

  // M4 训练页（train.*/task.* op）：同口径发送口（事件走 trainingEvent）。
  // virtual：无 IPC 单测用替身计数/回放（不启动服务进程）。
  virtual void trainRequest(const QString& op, const QVariantMap& payload, PackReply cb);

  // M5.3 四阶段工作台（flow.* op）：同口径发送口（ASR 事件走 flowEvent）。
  virtual void flowRequest(const QString& op, const QVariantMap& payload, PackReply cb);

  // M6 陆战工作台（land.* op）：同口径发送口（无事件，全部请求/应答）。
  virtual void landRequest(const QString& op, const QVariantMap& payload, PackReply cb);

  // 工具枢纽（tools.* op）：同口径发送口；迁移进度走 toolsEvent。
  virtual void toolsRequest(const QString& op, const QVariantMap& payload, PackReply cb);

  QString workDir() const { return work_dir_; }
  // 设置快照 revision（CAS 基线）；未取过快照时为 -1。
  int settingsRevision() const { return settings_revision_; }

  QString state() const { return state_; }
  // 界面文案：服务回稳定码（state），本地化渲染留在 C++（协议 §10.3 / M4 B2a 目录）。
  QString stateLabel() const;
  QString summaryLabel() const;
  bool recentEmpty() const;
  bool canOpen() const;
  bool hasError() const { return !last_error_.isEmpty(); }
  QString statusDetail() const { return status_detail_; }
  // lastError 是目录渲染后的用户文案；lastErrorCode 是稳定码（探针/日志用）。
  QString lastError() const;
  QString lastErrorCode() const { return last_error_; }
  QString lastErrorDetail() const { return last_error_detail_; }
  const QVariantMap& lastErrorParams() const { return last_error_params_; }
  QString openedPath() const { return opened_path_; }
  QString openedName() const { return opened_name_; }
  QString openedCategory() const { return opened_category_; }
  QUrl openedCoverUrl() const {
    return RecentModel::coverUrl(opened_cover_path_, opened_config_.value(QStringLiteral("cover")).toMap()
                                .value(QStringLiteral("sha256")).toString());
  }
  bool openedForOverview() const { return opened_for_overview_; }
  QVariantMap openedCompletion() const { return recent_model_.completionForPath(opened_path_); }
  QVariantMap canvasOverview() const { return canvas_overview_; }
  QVariantList canvasBlockers() const {
    return canvas_overview_.value(QStringLiteral("blockers")).toList();
  }
  Q_INVOKABLE void refreshCanvasOverview();
  Q_INVOKABLE void setCanvasOverviewVisible(bool visible);
  void applyCanvasPreselection(const QVariantMap& lane);
  QString openedWorkflow() const { return opened_workflow_; }
  bool patchProject() const { return opened_config_.value(QStringLiteral("patch_project")).toBool(); }
  QString openedResumeSpeakerId() const { return opened_resume_speaker_id_; }
  QString openedTrainingTaskId() const { return opened_training_task_id_; }
  QString openedProjectId() const { return opened_config_.value(QStringLiteral("project_id")).toString(); }
  QString openedLanguage() const { return opened_config_.value(QStringLiteral("language")).toString(); }
  QString openedCreatedAtLabel() const;
  QStringList openedSpeakers() const;
  QStringList openedSpeakerIds() const;
  QString openedLyricsStatus() const;
  QString openedLyricsOriginalFilename() const;
  bool lyricsImportBusy() const { return lyrics_import_busy_; }
  QString lyricsImportStatus() const;
  bool projectLocationConfirmVisible() const { return location_confirm_visible_; }
  QString projectLocationConfirmationText() const;
  QUrl projectRelocationFolder() const;
  bool busy() const { return busy_; }
  bool serviceEnded() const { return state_ == QLatin1String("disconnected") && channel_.service_pid() == 0; }
  RecentModel* recentModel() { return &recent_model_; }
  QAbstractItemModel* toolsRecentModel() { return &tools_recent_; }
  QAbstractItemModel* gsvRecentModel() { return &gsv_recent_; }
  QModelIndex workspaceRecentIndex(int row, const QString& workflow) const;

  AudioItemModel* audioModel() { return &audio_model_; }
  QString audioName() const { return audio_name_; }
  QString audioWorkflow() const { return audio_workflow_; }
  int audioCount() const { return audio_model_.count(); }
  int audioTotal() const { return audio_total_; }
  bool audioTruncated() const { return audio_truncated_; }
  QString waveformPath() const { return waveform_path_; }
  QString waveformSha256() const { return waveform_sha_; }
  QString waveformItemId() const { return waveform_item_id_; }
  QString waveformAudioPath() const { return waveform_audio_path_; }
  int waveformDurationMs() const { return waveform_duration_ms_; }
  qint64 lastWaveformElapsedMs() const { return last_waveform_ms_; }

  void start();
  // 退出路径专用：发 app.shutdown 并在有界时间内自旋事件循环等回复。
  void gracefulShutdown(int timeout_ms);

  // M4 B2a：语言权威 = 服务 settings.get.ui_language（协议 §6）。启动路径先取
  // 再装载 UI；on_done 回 ui_language（取不到回空串，调用方回退 zh_CN）。
  void requestUiLanguage(const std::function<void(const QString&)>& on_done);
  // 即时切换后的持久化：settings.save.general（revision CAS）；conflict 重取再试
  // 一次；失败不进 last_error_ 横幅（切语言本地已生效，stderr 记诊断）。
  void saveUiLanguage(const QString& language);

  Q_INVOKABLE void refreshRecent();
  Q_INVOKABLE void watchRecentCompletion(const QString& viewId, int limit, const QString& workflow = {});
  Q_INVOKABLE void stopRecentCompletion(const QString& viewId);
  Q_INVOKABLE void openRecentAt(int row);
  Q_INVOKABLE void openRecentForOverview(int row);
  // 只读展示投影：最近项目一行的界面字段（工作区表格/详情面板绑定）
  Q_INVOKABLE QVariantMap recentProjectRow(int row) const;
  Q_INVOKABLE void requestRecentStages(const QString& path, const QString& projectId);
  Q_INVOKABLE void openWorkspaceRecent(int row, const QString& workflow);
  Q_INVOKABLE void openProject(const QString& path);
  Q_INVOKABLE void requestProjectRelocation(const QString& oldPath, const QString& projectId);
  Q_INVOKABLE void relocateProject(const QUrl& descriptor);
  Q_INVOKABLE void confirmProjectLocation();
  Q_INVOKABLE void cancelProjectLocation();
  Q_INVOKABLE void clearError();
  void adoptMigratedProject(const QVariantMap& project);
  Q_INVOKABLE void adoptPatchProject(const QVariantMap& project);
  // 目录选择器回调：url → 本地路径转换留在 C++（QML 零 JS 纪律）。
  Q_INVOKABLE void openLocalFolder(const QUrl& folder);
  void openLocalProjectOverview(const QUrl& file, const QString& workflow);
  Q_INVOKABLE void importProjectLyrics(const QUrl& source, const QString& speakerId);
  // M5-A 项目生命周期：新建（gsv/tools 同一 op）、移入回收站、恢复、仅从列表移除。
  // 新建把「逗号分隔的说话人」拆分的活留在 C++（QML 零 JS 纪律）。
  // 封面：本地图片绝对路径（空 = 不带）。服务侧归一化并复制进项目，
  // 前端不自己落盘，避免绕过后端的真解码校验。
  Q_INVOKABLE void createProject(const QString& name, const QString& category,
                                 const QString& workflow, const QString& parentDir,
                                 const QString& language, const QString& speakersText,
                                 const QString& lyricsMode, const QUrl& coverUrl);
  Q_INVOKABLE void removeProject(const QString& path, const QString& projectId);
  // A typed draft preserves speaker names containing commas. The original
  // string convenience overload remains compatible with historical callers.
  Q_INVOKABLE void submitProjectDraft(const QVariantMap& draft) { createProject(draft); }
  Q_INVOKABLE void restoreProject(const QString& path, const QString& projectId);
  Q_INVOKABLE void forgetRecent(const QString& path);
  // 换已有项目的封面：与新建同一条服务侧校验（真解码 + 归一化），只是目标已存在，
  // 且写入走项目租约（项目可能正开着）。成功只刷列表，不重开项目。
  Q_INVOKABLE void setProjectCover(const QString& path, const QUrl& coverUrl);
  Q_INVOKABLE void renameToolProject(const QString& path, const QString& projectId, const QString& name);
  // 恢复默认封面：删掉项目内那张并去掉描述符引用，界面回退随包默认图。
  Q_INVOKABLE void resetProjectCover(const QString& path);

  // 音频页（M3）：会话与波形各算一次「用户动作」（协议 §7 口径），分别可测。
  Q_INVOKABLE void openAudioSession(const QString& path);
  Q_INVOKABLE void requestWaveform(const QString& item_id);

  // 预算门读数（协议 §7 口径：不含握手与心跳事件）。
  Q_INVOKABLE int lastActionMessages() const { return last_tx_ + last_rx_; }
  Q_INVOKABLE int lastActionRequests() const { return last_tx_; }
  Q_INVOKABLE int lastActionReplies() const { return last_rx_; }
  Q_INVOKABLE qint64 lastActionElapsedMs() const { return last_elapsed_ms_; }

  // 门牙自检：在 open 动作内注入 N 条 ping（N>0 时预算必然超限）。
  void setInjectedExtraRequests(int n) { injected_extra_ = n; }
  // 测试钩子（同 setInjectedExtraRequests 口径）：直接走一次最近列表失败应答，
  // 不启动 IPC；用于钉「失败要出诊断而不是静默空列表」。
  void injectRecentFailureForTest(const QString& code, const QVariantMap& params);

 signals:
  void shutdownReady();
  void shutdownWaiting(const QString& token, const QString& reason);
  void shutdownPrepared(const QString& token);
  void shutdownFailed(const QString& detail);
  void stateChanged();
  void busyChanged();
  void derivedChanged();  // summaryLabel / recentEmpty / canOpen 的联合通知
  void lastErrorChanged();
  void recentLoaded();
  // 只读监视的某一行完成度刷新（列表表格据此重建展示行；不改变任何项目数据）
  void recentCompletionChanged();
  void recentStagesReady(const QString& path, const QString& projectId, const QVariantList& lanes);
  // 结果落成精确类型属性（openedPath/openedName/…、lastError/lastErrorDetail），
  // 信号本身不带 QVariantMap——QML 若绑定 QVariant 即退化成 var 装箱。
  void projectOpened();
  void openedCompletionChanged();
  void canvasOverviewChanged();
  // Metadata refresh must not navigate or reconstruct a project workspace.
  void projectMetadataChanged();
  void renameFinished(const QString& path, bool success);
  void lyricsImportChanged();
  void projectLocationChanged();
  void projectLocationSelectionRequested();
  void projectLocationConfirmationRequested();
  void projectOpenFailed();
  void audioSessionChanged();
  void audioSessionFailed();
  void waveformChanged();
  void waveformFailed();
  // 打包事件（pack.state / pack.job / pack.log）：只由 PackController 消费，
  // QML 不直接连接（载荷是 QVariantMap，绑定纪律禁 var 装箱）。
  void packEvent(const QString& op, const QVariantMap& payload);
  // 作者适配事件（author.job / author.log）：只由 AuthorController 消费。
  void authorEvent(const QString& op, const QVariantMap& payload);
  // 训练页事件（task.changed / task.log / train.check.* / train.device.inventory）：
  // 只由 TrainingController 消费。
  void trainingEvent(const QString& op, const QVariantMap& payload);
  // 四阶段事件（flow.asr.progress/done/failed）：只由 AnnotateController 消费。
  void flowEvent(const QString& op, const QVariantMap& payload);
  // 陆战音频准备事件（land.audio.changed）：只由 LandController 消费。
  void landEvent(const QString& op, const QVariantMap& payload);
  void deskEvent(const QString& op, const QVariantMap& payload);
  // 工具枢纽事件（tools.migration.state）：只由 ToolsHubController 消费。
  void toolsEvent(const QString& op, const QVariantMap& payload);

 private:
  void settingsGetAttempt(SettingsReply cb, std::function<bool()> current, int attempt);
  bool cleanup_confirmed_ = false;
  bool shutdown_complete_ = false;
  void restartRecentCompletion();
  void pauseRecentCompletion();
  void applyRecentCompletion(const QVariantMap& payload);
  void sendProjectOpen(const QString& op, const QVariantMap& payload);
  void openRecent(int row, bool overview, const QString& workflow = {});
  void openProjectAtPath(const QString& path, bool overview, const QString& workflow = {});
  void createProject(const QVariantMap& draft);
  void applyLyricsImportEvent(const QVariantMap& payload);
  // project.cover.set 的统一发送口：mode=replace 带绝对 source_path，mode=clear 不带。
  void sendCoverRequest(const QString& path, const QString& mode, const QString& sourcePath);
  void setState(const QString& state, const QString& detail);
  void setBusy(bool busy);
  void markAction();
  // settings.* 的统一发送口（M4 B3）：注入 expected_revision = settings_revision_；
  // revision<0 先 settingsGet 再发一次（get 失败直接 cb(false)，避免重试风暴）；
  // ok 时刷新 settings_revision_；settings_conflict 用 params.current_revision
  // 刷新基线并透传给调用方（重取重试的策略归调用方）。
  void sendSettings(const QString& op, const QVariantMap& payload, SettingsReply cb);
  void sendLanguageSave(const QString& language);
  // 无业务回调的请求（最近列表）也要把失败落成可诊断状态。
  void applyRecentFailure(const QString& code, const QVariantMap& params);
  QVariantMap repParams(const vocalis::ipc::Envelope& rep) const;

  I18nCatalog* i18n_ = nullptr;  // 目录派生文案与切语言重发；可空（探测路径）
  QString service_command_;
  QString work_dir_;
  ipc::ServiceChannel channel_;
  RecentModel recent_model_;
  QSortFilterProxyModel tools_recent_, gsv_recent_;
  AudioItemModel audio_model_;
  bool started_ = false;

  QString state_ = QStringLiteral("idle");
  QString status_detail_;
  QString last_error_;          // 稳定错误码（渲染在 lastError() 现做）
  QVariantMap last_error_params_;
  QString last_error_detail_;
  QString opened_path_;
  QString opened_name_;
  QString opened_category_;
  QString opened_cover_path_;
  bool opening_for_overview_ = false, opened_for_overview_ = false;
  QString opened_workflow_;
  QString opened_resume_speaker_id_;  // Service-verified, scoped to this open reply.
  QString opened_training_task_id_;
  QVariantMap opened_config_;  // read-only projection of the same project reply
  QVariantMap canvas_overview_;  // 只读画布投影；切项目后由 refreshCanvasOverview 重取
  void mergeCanvasPreselections(QVariantMap& overview) const;
  QVariantMap canvas_preselections_;  // 仅覆盖本次画布请求发出后已保存的说话人版本
  quint64 canvas_overview_generation_ = 0;
  QTimer canvas_refresh_;
  bool canvas_visible_ = false, canvas_busy_ = false;
  bool canvas_dirty_ = false, canvas_full_ = false;
  void invalidateProduction();
  void fetchCanvasOverview();
  bool currentCanvasProject(const QVariantMap& overview) const;
  QVariantMap mergeProduction(const QVariantMap& update) const;
  bool location_confirm_visible_ = false;
  QString location_op_, location_path_, location_expected_id_;
  QStringList location_others_;
  QVariantMap location_payload_;
  quint64 location_generation_ = 0;
  QString recent_completion_view_, recent_completion_workflow_;
  bool recent_order_changed_ = false;
  int recent_completion_limit_ = 0;
  quint64 recent_completion_generation_ = 0;
  QString removing_recent_path_;
  bool lyrics_import_busy_ = false;
  QString lyrics_import_phase_;
  QString lyrics_import_project_id_;
  QString lyrics_import_path_;
  QString lyrics_import_error_;
  QVariantMap lyrics_import_params_;
  OpenGuard open_guard_;
  void openConfirmedProject(const QString& path, bool overview, const QString& workflow);
  bool busy_ = false;

  int last_tx_ = 0;
  int last_rx_ = 0;
  qint64 last_elapsed_ms_ = 0;
  int injected_extra_ = 0;
  QElapsedTimer action_timer_;
  NotifyCoalescer notifier_;  // 变更信号按事件循环轮次合并

  // 音频页状态（M3）。波形一律「路径 + SHA + 列数」——大块采样不过 IPC。
  QString audio_name_;
  QString audio_workflow_;
  bool audio_truncated_ = false;
  int audio_total_ = 0;
  QString waveform_path_;
  QString waveform_sha_;
  QString waveform_item_id_;
  QString waveform_audio_path_;
  int waveform_duration_ms_ = 0;
  qint64 last_waveform_ms_ = 0;

  // M4 B2a：设置快照 revision（CAS 基线）与语言持久化的单次重试。
  int settings_revision_ = -1;
  int language_save_retries_ = 0;
};

}  // namespace vocalis::app
