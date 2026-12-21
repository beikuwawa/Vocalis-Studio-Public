// 视频裁剪控制器（2026-11-04）：原 `voicepack_ui/clip_tool_page.py` 的数据面。
//
// 能力对齐旧页面：素材库（根/说话人文件夹/导入）、探测 + 缩略图 + 胶片带 + 静音检出、
// 时间轴编辑（服务侧复用纯逻辑 `ClipTimelineModel`）、台词表（每段文本 + 导出勾选）、
// 唯一命名预览、导出（WAV / stream copy，可取消）。
//
// 播放器不在这里：QML 的 `MediaPlayer + VideoOutput` 只负责解码显示，播放头经
// `setPlayhead` 回写；QML 不做算术。
#pragma once

#include <QVariantList>
#include <QAbstractListModel>
#include <QObject>
#include <QTimer>
#include <QString>
#include <QStringList>
#include <QUrl>
#include <QVector>

#include "app/clip_timeline_view.h"
#include "app/service_client.h"

namespace vocalis::app {

class I18nCatalog;

class ClipAssetModel : public QAbstractListModel {
  Q_OBJECT
  Q_PROPERTY(int count READ count NOTIFY countChanged)

 public:
  enum Role {
    PathRole = Qt::UserRole + 1,
    NameRole,
    FolderRole,
    DurationRole,
    SizeRole,
  };
  struct Item {
    QString path;
    QString name;
    QString folder;
    int duration_ms = 0;
    QString size;
  };

  explicit ClipAssetModel(QObject* parent = nullptr);
  int rowCount(const QModelIndex& parent = QModelIndex()) const override;
  QVariant data(const QModelIndex& index, int role) const override;
  QHash<int, QByteArray> roleNames() const override;
  int count() const { return visible_.size(); }
  const Item* at(int row) const;
  void setItems(QVector<Item> items);
  // 素材搜索：按 name/folder 过滤，保留全量 items_ 与过滤后索引的映射。
  void setFilter(const QString& text);
  // 「从列表移除」只移本次会话的列表，不删磁盘文件。
  void removeAt(int row);

 signals:
  void countChanged();

 private:
  void rebuildVisible();
  QVector<Item> items_;
  QVector<int> visible_;
  QString filter_;
};

class ClipSegmentModel : public QAbstractListModel {
  Q_OBJECT
  Q_PROPERTY(int count READ count NOTIFY countChanged)

 public:
  enum Role {
    StartRole = Qt::UserRole + 1,
    EndRole,
    TextRole,
    ExportRole,
    LabelRole,
  };
  struct Item {
    int start = 0;
    int end = 0;
    QString text;
    bool export_enabled = true;
  };

  explicit ClipSegmentModel(QObject* parent = nullptr);
  int rowCount(const QModelIndex& parent = QModelIndex()) const override;
  QVariant data(const QModelIndex& index, int role) const override;
  QHash<int, QByteArray> roleNames() const override;
  int count() const { return items_.size(); }
  const Item* at(int row) const;
  void setItems(QVector<Item> items);

 signals:
  void countChanged();

 private:
  QVector<Item> items_;
};

class ClipToolController : public QObject {
  Q_OBJECT
  Q_PROPERTY(ClipAssetModel* assets READ assets CONSTANT)
  Q_PROPERTY(ClipSegmentModel* segments READ segments CONSTANT)
  // 时间轴视口（缩放/平移）：只是显示状态，不进段模型也不发服务端。
  Q_PROPERTY(ClipTimelineView* timeline READ timeline CONSTANT)

  Q_PROPERTY(QString libraryRoot READ libraryRoot NOTIFY stateChanged)
  Q_PROPERTY(bool envOverride READ envOverride NOTIFY stateChanged)
  Q_PROPERTY(QStringList speakers READ speakers NOTIFY stateChanged)
  Q_PROPERTY(bool truncated READ truncated NOTIFY stateChanged)
  // 任务 D · M4：素材搜索（按名字/文件夹过滤，不重扫磁盘）。
  Q_PROPERTY(QString assetFilter READ assetFilter WRITE setAssetFilter NOTIFY stateChanged)
  Q_PROPERTY(bool loaded READ loaded NOTIFY stateChanged)
  Q_PROPERTY(bool busy READ busy NOTIFY stateChanged)
  // 用户主动作业（静音检测 / 导出）在当前作业跑完前挂起，避免 tools_clip_busy
  // 把点击吞掉。真实长素材首次打开时 probe→thumbnail→filmstrip 要 60s+，
  // 期间用户点检测/导出应当排队，而不是收到「已有视频裁剪作业在跑」。
  Q_PROPERTY(bool queued READ queued NOTIFY stateChanged)
  Q_PROPERTY(QString summary READ summary NOTIFY stateChanged)
  Q_PROPERTY(QString errorLabel READ errorLabel NOTIFY stateChanged)

  Q_PROPERTY(int currentRow READ currentRow NOTIFY stateChanged)
  Q_PROPERTY(QString currentName READ currentName NOTIFY stateChanged)
  Q_PROPERTY(QString currentPath READ currentPath NOTIFY stateChanged)
  Q_PROPERTY(QString currentFolder READ currentFolder NOTIFY stateChanged)
  Q_PROPERTY(QString currentFolderPath READ currentFolderPath NOTIFY stateChanged)
  Q_PROPERTY(int durationMs READ durationMs NOTIFY stateChanged)
  Q_PROPERTY(QString thumbPath READ thumbPath NOTIFY stateChanged)
  Q_PROPERTY(QString stripPath READ stripPath NOTIFY stateChanged)
  // 任务 D · M4：胶片带帧数（服务端 filmstrip 的 result.frames）。擦洗播放头时
  // 按帧序号取单格显示，整张胶片带不当视频播放（协议 §2：帧图不进 IPC）。
  Q_PROPERTY(int stripFrames READ stripFrames NOTIFY stateChanged)

  Q_PROPERTY(int playheadMs READ playheadMs NOTIFY timelineChanged)
  Q_PROPERTY(int selected READ selected NOTIFY timelineChanged)
  Q_PROPERTY(bool canUndo READ canUndo NOTIFY timelineChanged)
  Q_PROPERTY(bool canRedo READ canRedo NOTIFY timelineChanged)

  Q_PROPERTY(QString exportFolder READ exportFolder NOTIFY exportChanged)
  Q_PROPERTY(QString exportPrefix READ exportPrefix NOTIFY exportChanged)
  Q_PROPERTY(QString exportFormat READ exportFormat NOTIFY exportChanged)
  Q_PROPERTY(QString exportNaming READ exportNaming NOTIFY exportChanged)
  Q_PROPERTY(QStringList previewNames READ previewNames NOTIFY exportChanged)
  // ---- 素材处理：去背景音乐（BS-RoFormer，一次性子进程）----
  Q_PROPERTY(bool separationConfigured READ separationConfigured NOTIFY stateChanged)
  // B7：探测进行中（separation.get 返回 checking）——UI 显示「检测中」。
  Q_PROPERTY(bool separationChecking READ separationChecking NOTIFY stateChanged)
  Q_PROPERTY(QString separationReasonLabel READ separationReasonLabel NOTIFY stateChanged)
  Q_PROPERTY(QString separationPython READ separationPython NOTIFY stateChanged)
  Q_PROPERTY(QString separationModel READ separationModel NOTIFY stateChanged)
  // 分离模型：mini_onnx（默认）| bs_roformer | mel_band；由 separation.* op 的 backend 字段驱动。
  Q_PROPERTY(QString separationBackend READ separationBackend NOTIFY stateChanged)
  // 选中段的预计耗时（CPU ~22x + 每段 22s 加载）；只在分离格式下显示。
  // estimateKnown=false（新后端尚无估算系数）时 label 走未知估算文案，不编数字。
  Q_PROPERTY(int separationEstimateSeconds READ separationEstimateSeconds NOTIFY exportChanged)
  Q_PROPERTY(QString separationEstimateLabel READ separationEstimateLabel NOTIFY exportChanged)
  Q_PROPERTY(bool separationEstimateKnown READ separationEstimateKnown NOTIFY stateChanged)
  // 导出按钮门：分离格式未配置时禁用（绝不退化成未分离音频）。
  Q_PROPERTY(bool exportReady READ exportReady NOTIFY stateChanged)

  Q_PROPERTY(QString jobPhase READ jobPhase NOTIFY stateChanged)
  Q_PROPERTY(QString jobStage READ jobStage NOTIFY stateChanged)
  Q_PROPERTY(double progress READ progress NOTIFY stateChanged)
  Q_PROPERTY(int exportedCount READ exportedCount NOTIFY stateChanged)
  // 逐文件名结果：成功与失败都逐条列出（以前只有计数 + 一行错误字符串）。
  Q_PROPERTY(QStringList exportedFiles READ exportedFiles NOTIFY stateChanged)
  Q_PROPERTY(QVariantList exportFailures READ exportFailures NOTIFY stateChanged)
  // 未导出脏标记：段/文本/勾选有任何改动置真，导出完成或重开素材清掉。
  Q_PROPERTY(bool dirty READ dirty NOTIFY stateChanged)
  // 静音候选逐条勾选：每项 {startMs,endMs,checked}，只把勾选的转成 ranges。
  Q_PROPERTY(QVariantList silenceProposals READ silenceProposals NOTIFY stateChanged)

 public:
  ClipToolController(ServiceClient* client, I18nCatalog* i18n, QObject* parent = nullptr);

  ClipAssetModel* assets() { return &assets_; }
  ClipSegmentModel* segments() { return &segments_; }
  ClipTimelineView* timeline() { return &timeline_; }

  QString libraryRoot() const { return library_root_; }
  bool envOverride() const { return env_override_; }
  QStringList speakers() const { return speakers_; }
  bool truncated() const { return truncated_; }
  bool loaded() const { return loaded_; }
  bool busy() const { return busy_; }
  bool queued() const { return !pending_ops_.isEmpty(); }
  QString summary() const;
  QString errorLabel() const;

  int currentRow() const { return current_row_; }
  QString assetFilter() const { return asset_filter_; }
  void setAssetFilter(const QString& value);
  QString currentName() const { return current_name_; }
  QString currentPath() const { return current_path_; }
  QString currentFolder() const { return current_folder_; }
  QString currentFolderPath() const { return current_folder_path_; }
  int durationMs() const { return duration_ms_; }
  QString thumbPath() const { return thumb_path_; }
  QString stripPath() const { return strip_path_; }
  int stripFrames() const { return strip_frames_; }

  int playheadMs() const { return playhead_ms_; }
  int selected() const { return selected_; }
  bool canUndo() const { return can_undo_; }
  bool canRedo() const { return can_redo_; }

  QString exportFolder() const { return export_folder_; }
  QString exportPrefix() const { return export_prefix_; }
  QString exportFormat() const { return export_format_; }
  QString exportNaming() const { return export_naming_; }
  QStringList previewNames() const { return preview_names_; }

  bool separationConfigured() const { return separation_configured_; }
  bool separationChecking() const { return separation_checking_; }
  QString separationReasonLabel() const;
  QString separationPython() const { return separation_python_; }
  QString separationModel() const { return separation_model_; }
  QString separationBackend() const { return separation_backend_; }
  bool exportWriteList() const { return export_write_list_; }
  QString defaultSpeaker() const { return default_speaker_; }
  int separationEstimateSeconds() const;
  QString separationEstimateLabel() const;
  bool separationEstimateKnown() const { return separation_estimate_known_; }
  bool exportReady() const;

  QString jobPhase() const { return job_phase_; }
  QString jobStage() const;
  double progress() const { return progress_; }
  int exportedCount() const { return exported_count_; }
  QStringList exportedFiles() const { return exported_files_; }
  QVariantList exportFailures() const;
  bool dirty() const { return dirty_; }
  QVariantList silenceProposals() const;

  Q_INVOKABLE void reloadLibrary();
  Q_INVOKABLE void selectAsset(int row);
  Q_INVOKABLE void removeAsset(int row);
  Q_INVOKABLE void importVideo(const QUrl& url);
  Q_INVOKABLE void chooseRoot(const QUrl& url);
  Q_INVOKABLE void resetRoot();
  // 说话人目录：服务侧四个 op 早就存在（folder.add/rename/remove/ensure），
  // 之前 C++ 没有包装、原版页面的右键菜单在新面板里因此没有替身。
  Q_INVOKABLE void addSpeakerFolder(const QString& name);
  Q_INVOKABLE void renameSpeakerFolder(const QString& path, const QString& name);
  Q_INVOKABLE void removeSpeakerFolder(const QString& path);
  Q_INVOKABLE void ensureSpeakerFolders();
  Q_INVOKABLE void analyze();
  Q_INVOKABLE void detectSilence();
  Q_INVOKABLE void applySilenceProposals();
  Q_INVOKABLE void clearSilenceProposals();

  Q_INVOKABLE void setPlayhead(int ms);
  Q_INVOKABLE void selectAt(int ms);
  // 键盘导航（快捷键走这条，QML 不再自己算像素/毫秒）：
  // seekPlayhead 会连画面一起跳；setPlayhead 是播放器回写，不再反向 seek。
  Q_INVOKABLE void seekPlayhead(int ms);
  Q_INVOKABLE void nudgePlayhead(int delta_ms);
  Q_INVOKABLE void jumpToSegment(int direction);
  Q_INVOKABLE void setInPoint(int ms);
  Q_INVOKABLE void setOutPoint(int ms);
  Q_INVOKABLE void clearSelection();
  // 播放头落在胶片带第几格（擦洗预览用；帧数与时长都由服务端投影，QML 不算）。
  Q_INVOKABLE int stripFrameIndex(int ms) const;
  // 拖拽手势：整次修边只占一个撤销步（服务端 ClipTimelineModel.begin_gesture）。
  Q_INVOKABLE void beginGesture(const QString& kind);
  Q_INVOKABLE void endGesture();
  Q_INVOKABLE void abortGesture();
  // Esc：有进行中的手势就中止（回滚），否则取消选中。
  Q_INVOKABLE void cancelGestureOrClearSelection();
  // 框选新建：空档拖出 >100ms 才建段；服务端负责与相邻段合并。
  Q_INVOKABLE void addSegment(int start_ms, int end_ms);
  Q_INVOKABLE void selectSegment(int index);
  // 一次请求内「按索引选中 + 在 ms 处修边」，修边手柄抬起只发这一条。
  Q_INVOKABLE void trimLeftAt(int index, int ms);
  Q_INVOKABLE void trimRightAt(int index, int ms);
  // 静音候选逐条勾选：applySilenceProposals() 只发勾选项。
  Q_INVOKABLE void toggleProposal(int index);
  Q_INVOKABLE QVariantList checkedSilenceRanges() const;
  Q_INVOKABLE QVariantList checkedExportRanges() const;
  // 导出载荷与带台词的三元段行（第 3 件：服务端按行写同名 .list）。
  QVariantMap exportPayload(const QVariantList& ranges) const;
  QVariantList checkedExportRangesWithTexts() const;
  Q_INVOKABLE void trimLeft();
  Q_INVOKABLE void trimRight();
  Q_INVOKABLE void splitAt();
  Q_INVOKABLE void deleteSelected();
  Q_INVOKABLE void undo();
  Q_INVOKABLE void redo();
  Q_INVOKABLE void setSegmentText(int index, const QString& text);
  Q_INVOKABLE void setSegmentExport(int index, bool enabled);

  Q_INVOKABLE void setExportFolder(const QUrl& url);
  Q_INVOKABLE void setExportPrefix(const QString& prefix);
  Q_INVOKABLE void setExportFormat(const QString& format);
  Q_INVOKABLE void setExportNaming(const QString& naming);
  Q_INVOKABLE void refreshPreview();
  Q_INVOKABLE void exportChecked();
  // 去背景音乐：设置页两路径保存 + 面板打开时刷新状态。
  Q_INVOKABLE void refreshSeparation();
  Q_INVOKABLE void setSeparationPaths(const QString& python, const QString& model,
                                      const QString& backend = {});
  // 设置页「分离模型」下拉：切后端并带上当前两路径一起保存。
  Q_INVOKABLE void setSeparationBackend(const QString& backend);
  // ---- 第 3 件：台词/切点落盘（素材库根索引，防抖保存、装载时恢复） ----
  // 导出普通 WAV 时同目录写同名 .list（默认开；空台词段不写）。
  Q_PROPERTY(bool exportWriteList READ exportWriteList WRITE setExportWriteList
             NOTIFY exportChanged)
  Q_INVOKABLE void setExportWriteList(bool enabled);
  // 第 4 件：list 说话人字段的「默认说话人」（未设置用素材库目录名）。
  Q_PROPERTY(QString defaultSpeaker READ defaultSpeaker NOTIFY stateChanged)
  Q_INVOKABLE void setDefaultSpeaker(const QString& name);
  // 第 4 件：默认说话人刷新（装载素材库时拉取）。
  void refreshDefaultSpeaker();
  Q_INVOKABLE void cancel();
  // 逐条失败的「下一步」文案：按服务端给的动作码查目录，QML 不拼字符串。
  Q_INVOKABLE QString nextActionText(const QString& code) const;

  void applyLibrary(const QVariantMap& payload);
  void applyTimeline(const QVariantMap& payload, bool requestSeek = true);
  void applyEvent(const QVariantMap& payload);

 signals:
  void stateChanged();
  void timelineChanged();
  void exportChanged();
  // 时间轴跳转（QML 据此 seek 播放器；不反向依赖 QML 的播放器状态）。
  void seekRequested(int ms);
  // 拖拽被中止（Esc）：QML 丢弃本地视觉覆盖，回到服务端投影。
  void gestureCancelled();

 private:
  // 分离状态的真实请求与「探测中/服务未就绪」时的退避自查（实现见 .cpp 的注释）。
  void requestSeparation();
  void scheduleSeparationPoll();
  struct Proposal {
    int start_ms = 0;
    int end_ms = 0;
    bool checked = true;
  };
  struct ExportFailure {
    QString filename;
    QString reason;
    QString next_action;
  };

  void request(const QString& op, const QVariantMap& payload, bool busyGate = false,
               int attempt = 0);
  // 第 3 件：台词/切点防抖保存与装载恢复。
  void scheduleAnnotationsSave();
  void saveAnnotationsNow();
  // 用户主动作业排队：仅 silence / export.start 两类；其它 op 保持原语义。
  void enqueueUserOp(const QString& op, const QVariantMap& payload);
  void scheduleFlush();
  void flushPendingOps();
  void setError(const QString& code, const QVariantMap& params);
  void syncAssetRow();
  void openAsset(const ClipAssetModel::Item& asset);
  // B8：终态与可见错误共用同一份忙态复位，避免失败后按钮永久卡忙碌。
  void resetJobState();
  void timelineOp(const QString& op, const QVariantMap& extra = {});
  int clampedMs(int ms) const;
  bool segmentsDiffer(const QVector<ClipSegmentModel::Item>& rows) const;
  QString sizeLabel(qint64 bytes) const;

  ServiceClient* client_ = nullptr;
  I18nCatalog* i18n_ = nullptr;
  ClipAssetModel assets_;
  ClipSegmentModel segments_;
  ClipTimelineView timeline_;

  QString library_root_;
  bool env_override_ = false;
  bool truncated_ = false;
  QStringList speakers_;
  QString export_root_;
  bool loaded_ = false;
  bool busy_ = false;
  QString summary_text_;
  QString error_code_;
  QString error_detail_;
  QVariantMap error_params_;

  int current_row_ = -1;
  QString asset_filter_;
  QString current_name_;
  QString current_path_;
  QString current_folder_;
  QString current_folder_path_;
  int duration_ms_ = 0;
  QString thumb_path_;
  QString strip_path_;
  int strip_frames_ = 0;

  int playhead_ms_ = 0;
  int selected_ = -1;
  bool can_undo_ = false;
  bool can_redo_ = false;

  QString export_folder_;
  QString export_prefix_ = QStringLiteral("clip");
  QString export_format_ = QStringLiteral("wav");
  QString export_naming_ = QStringLiteral("auto");
  QStringList preview_names_;

  // 去背景音乐（BS-RoFormer）
  bool separation_configured_ = false;
  bool separation_checking_ = false;
  // 异步探测/服务未就绪时的退避回查已排队次数（上限见 scheduleSeparationPoll）。
  int separation_poll_pending_ = 0;
  QString separation_reason_code_;
  QString separation_python_;
  QString separation_model_;
  QString separation_backend_ = QStringLiteral("mini_onnx");
  // B6：缺省后端是 mini_onnx → 默认按 mini 系数（1.2x + 1s），不再
  // 预置 revive 的 22.0/22.0；真实值随 separation.get 的 estimate 字段刷新。
  double separation_estimate_factor_ = 1.2;
  double separation_estimate_load_ = 1.0;
  // 新后端（mel_band）有估算系数前为 false：界面写未知估算文案，不沿用旧后端的系数。
  bool separation_estimate_known_ = true;

  QString job_phase_;
  QString job_stage_;
  double progress_ = 0.0;
  int exported_count_ = 0;
  QStringList failures_;
  QStringList exported_files_;
  QVector<ExportFailure> export_failures_;
  bool dirty_ = false;
  // timeline.open 的回执是「装载」而不是「编辑」：那一次 applyTimeline 不能把
  // 素材标脏（否则一打开素材就提示有未导出剪辑）。
  bool expect_open_ = false;
  // 第 3 件：台词/切点落盘（防抖定时器 + 待保存标记）。
  QTimer annotations_timer_;
  bool annotations_dirty_ = false;
  bool export_write_list_ = true;
  QString default_speaker_;
  QVector<Proposal> proposals_;
  bool gesture_active_ = false;
  QString pending_after_probe_;
  // 挂起的用户主动作业（op + payload）。切素材 / 取消时清空，避免把 A 素材的
  // 请求错发到 B 素材上。
  struct PendingOp {
    QString op;
    QVariantMap payload;
  };
  QVector<PendingOp> pending_ops_;
  // 只允许一条重试链在飞：多个入口（事件终态 / 入队 / busy 自愈）都调
  // scheduleFlush()，重复调度会让同域两个作业几乎同时发出，自己撞 busy。
  bool flush_scheduled_ = false;
};

}  // namespace vocalis::app
