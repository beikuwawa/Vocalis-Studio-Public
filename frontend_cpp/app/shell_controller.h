// 壳控制器（M3）：单窗导航 + 惰性页接管 + 以 QML 单例方式暴露 C++ 侧对象。
//
// 为什么是「单例 + Loader」而不是上下文属性（调研 §14.1）：上下文属性在 Qt 6 被
// 明确标注不推荐（编译器看不到、无法优化、qmllint 报 unqualified）；改成
// `qmlRegisterSingletonInstance` 后 QML 里得到的是**精确类型**的全局对象，
// 既零 `var`，也不需要 `required property` 传参。
//
// 惰性接管：`page` 是唯一真值来源。切页时由 C++ 直接通知页面控制器
// `setActive()`（不经 QML 信号处理器），页面 QML 由 Loader 在首次可见时才实例化。
#pragma once

#include <QObject>
#include <QString>
#include <QStringList>
#include <QUrl>

// 指针属性要求被指类型完整（Qt 6：否则 moc 报
// 「Pointer Meta Types must either point to fully-defined types or be declared with
// Q_DECLARE_OPAQUE_POINTER」）。这几个头都有 Q_OBJECT，不值得为省编译时间去声明
// opaque pointer——那会让 QML 侧拿到的类型信息退化。
#include "app/annotate_controller.h"
#include "app/audio_page_controller.h"
#include "app/audio_desk_controller.h"
#include "app/service_client.h"
#include "app/settings_controller.h"
#include "app/appearance_controller.h"
#include "app/author_controller.h"
#include "app/dataset_controller.h"
#include "app/components_controller.h"
#include "app/frame_monitor.h"
#include "app/infer_controller.h"
#include "app/land_controller.h"
#include "app/training_controller.h"
#include "app/pack_controller.h"
#include "app/page_fx_controller.h"
#include "app/theme.h"
#include "app/tools_hub_controller.h"
#include "app/manual_export_controller.h"
#include "app/tool_packages_controller.h"
#include "app/clip_tool_controller.h"
#include "app/video_download_controller.h"
#include "app/installer_controller.h"
#include "app/project_wizard_controller.h"
#include "app/project_audio_settings_controller.h"

namespace vocalis::app {

class AudioPageController;
class I18nCatalog;
class ServiceClient;
class Theme;

class ShellController : public QObject {
  Q_OBJECT
  Q_PROPERTY(int page READ page WRITE setPage NOTIFY pageChanged)
  // 首次访问即锁定：Loader 用它在**第一次切到该页**时实例化，之后一直保留
  // （切换不销毁，滚动/选中/播放位置都不丢）。这是 QML 侧「惰性 + 保活」的
  // 唯一判据，避免在 QML 里写「曾经访问过」这种需要记忆的逻辑。
  Q_PROPERTY(bool toolsLoaded READ toolsLoaded NOTIFY pageChanged)
  Q_PROPERTY(bool voiceToolsLoaded READ voiceToolsLoaded NOTIFY pageChanged)
  Q_PROPERTY(bool trainingLoaded READ trainingLoaded NOTIFY pageChanged)
  Q_PROPERTY(bool annotateLoaded READ annotateLoaded NOTIFY pageChanged)
  Q_PROPERTY(bool datasetLoaded READ datasetLoaded NOTIFY pageChanged)
  Q_PROPERTY(bool inferLoaded READ inferLoaded NOTIFY pageChanged)
  Q_PROPERTY(bool landLoaded READ landLoaded NOTIFY pageChanged)
  Q_PROPERTY(bool airLoaded READ airLoaded NOTIFY pageChanged)
  // 仅 --ui-drive 走查时为 true；QML 演示注入只在此时生效
  Q_PROPERTY(bool uiDriveEnabled READ uiDriveEnabled CONSTANT)
  Q_PROPERTY(bool packagingLoaded READ packagingLoaded NOTIFY pageChanged)
  // 页签文案随语言切换重算（B2a：pageLabels 不再 CONSTANT）。
  Q_PROPERTY(QStringList pageLabels READ pageLabels NOTIFY pageChanged)
  Q_PROPERTY(QString title READ title NOTIFY pageChanged)
  Q_PROPERTY(QString windowTitle READ windowTitle NOTIFY pageChanged)
  Q_PROPERTY(Theme* theme READ theme CONSTANT)
  Q_PROPERTY(ServiceClient* client READ client CONSTANT)
  Q_PROPERTY(AudioPageController* audio READ audio CONSTANT)
  // 设置覆盖层控制器（M4 B3）：页面数据/文案/保存动作的唯一入口。
  Q_PROPERTY(SettingsController* settings READ settings CONSTANT)
  Q_PROPERTY(ProjectAudioSettingsController* audioSettings READ audioSettings CONSTANT)
  // 外观偏好控制器（M4.1-B）：7 字段 + accent 的唯一真值（Shell.appearance）。
  Q_PROPERTY(AppearanceController* appearance READ appearance CONSTANT)
  // 页面过场状态机（M4.1-C）：页签触发经 Shell.fx.requestPage（Shell.fx）。
  Q_PROPERTY(PageFxController* fx READ fx CONSTANT)
  // 训练页控制器（M4 T5b）：快照/任务/损失的唯一数据入口（Shell.training）。
  Q_PROPERTY(TrainingController* training READ training CONSTANT)
  // 作者适配控制器（M4 B6）：AimerWT 覆盖层的唯一数据入口（Shell.author）。
  Q_PROPERTY(AuthorController* author READ author CONSTANT)
  // 校对打包控制器（M4 B5）：工具页右栏面板的唯一数据入口（Shell.pack）。
  Q_PROPERTY(PackController* pack READ pack CONSTANT)
  // 运行时帧率监测（M5.1）：页头 FPS 徽章的数据源。
  Q_PROPERTY(FrameMonitor* frameRate READ frameRate CONSTANT)
  // M5.3 四阶段工作台控制器（01/02/04）。
  Q_PROPERTY(AnnotateController* annotate READ annotate CONSTANT)
  Q_PROPERTY(DatasetController* dataset READ dataset CONSTANT)
  Q_PROPERTY(InferController* infer READ infer CONSTANT)
  // M6 陆战逐槽工作台（只有 category=land 的项目才可用）。
  Q_PROPERTY(LandController* land READ land CONSTANT)
  Q_PROPERTY(AudioDeskController* audioDesk READ audioDesk CONSTANT)
  Q_PROPERTY(VideoDownloadController* videoDownload READ videoDownload CONSTANT)
  Q_PROPERTY(LandController* air READ air CONSTANT)
  // 失败态预览（参考 GUIDE §9.1）：只影响当前页的呈现，关闭即全部恢复。
  Q_PROPERTY(bool failurePreview READ failurePreview WRITE setFailurePreview
             NOTIFY failurePreviewChanged)
  // M5-A 组件概览（只读）：工具页的「组件」卡数据源。
  Q_PROPERTY(ComponentsController* components READ components CONSTANT)
  // 工具枢纽（2026-11-04）：工具台页六个工具的选中签与数据面（Shell.tools）。
  Q_PROPERTY(ToolsHubController* tools READ tools CONSTANT)
  // 手动调整（原 manual_export_dialog.py）：失败清单与逐条重新导出。
  Q_PROPERTY(ManualExportController* manual READ manual CONSTANT)
  // 工具包管理（原 tool_packages_dialog.py）：注册表 + 安装/启停/卸载。
  Q_PROPERTY(ToolPackagesController* packages READ packages CONSTANT)
  // 视频裁剪（原 clip_tool_page.py）：素材库 / 时间轴 / 台词表 / 导出。
  Q_PROPERTY(ClipToolController* clip READ clip CONSTANT)
  // 组件安装器（原 installer_gui.py）：环境/组件/源/下载/校验。
  Q_PROPERTY(InstallerController* installer READ installer CONSTANT)
  // shell-open 的失败面：只在真失败时出字，成功即清空（不弹模态）。
  Q_PROPERTY(QString openPathError READ openPathError NOTIFY openPathErrorChanged)
  // 有活动任务（ASR/训练/打包/作者/推理/导出）时关窗需显式确认。
  Q_PROPERTY(bool hasActiveWork READ hasActiveWork NOTIFY activeWorkChanged)
  Q_PROPERTY(QString activeWorkSummary READ activeWorkSummary NOTIFY activeWorkChanged)
  Q_PROPERTY(bool generationWorkActive READ generationWorkActive NOTIFY activeWorkChanged)
  Q_PROPERTY(bool residentHomeConfirmOpen READ residentHomeConfirmOpen NOTIFY residentHomeConfirmChanged)
  Q_PROPERTY(bool residentHomeReleasing READ residentHomeReleasing NOTIFY residentHomeConfirmChanged)
  Q_PROPERTY(QString lifecycleError READ lifecycleError NOTIFY lifecycleChanged)
  Q_PROPERTY(bool exitCommitted READ exitCommitted NOTIFY lifecycleChanged)
  Q_PROPERTY(bool exitConfirmable READ exitConfirmable NOTIFY lifecycleChanged)
  Q_PROPERTY(bool exitRetryable READ exitRetryable NOTIFY lifecycleChanged)
  Q_PROPERTY(QString exitStatus READ exitStatus NOTIFY lifecycleChanged)
  Q_PROPERTY(ProjectWizardController* projectWizard READ projectWizard CONSTANT)
  Q_PROPERTY(bool workspaceLoaded READ workspaceLoaded NOTIFY pageChanged)
  Q_PROPERTY(QString workspaceWorkflow READ workspaceWorkflow NOTIFY workspaceChanged)
  Q_PROPERTY(QString workspaceView READ workspaceView NOTIFY workspaceChanged)
  Q_PROPERTY(bool canvasSpeakerReady READ canvasSpeakerReady NOTIFY canvasSpeakerChanged)
  Q_PROPERTY(QVariantMap projectTts READ projectTts NOTIFY projectTtsChanged)
  Q_PROPERTY(bool projectTtsPending READ projectTtsPending NOTIFY projectTtsChanged)
  Q_PROPERTY(QString projectTtsError READ projectTtsError NOTIFY projectTtsChanged)
  Q_PROPERTY(QString preselectionSpeaker READ preselectionSpeaker NOTIFY projectTtsChanged)
  Q_PROPERTY(bool workspaceTabsVisible READ workspaceTabsVisible NOTIFY pageChanged)
  Q_PROPERTY(QStringList workspaceTabLabels READ workspaceTabLabels NOTIFY pageChanged)
  Q_PROPERTY(int workspaceTab READ workspaceTab NOTIFY pageChanged)
  Q_PROPERTY(bool workspaceSwitching READ workspaceSwitching NOTIFY workspaceChanged)
  Q_PROPERTY(QString workspaceError READ workspaceError NOTIFY workspaceChanged)
  Q_PROPERTY(bool toolsSettingsOpen READ toolsSettingsOpen WRITE setToolsSettingsOpen NOTIFY workspaceChanged)
  Q_PROPERTY(bool patchDeskActive READ patchDeskActive WRITE setPatchDeskActive NOTIFY workspaceChanged)
  // 离开工具台时若还有未导出的剪辑：拦一次，同窗弹确认。
  Q_PROPERTY(bool openConfirmOpen READ openConfirmOpen NOTIFY openConfirmChanged)
  Q_PROPERTY(bool leaveConfirmOpen READ leaveConfirmOpen NOTIFY leaveConfirmChanged)
  // 状态条文案（零逻辑：不在 QML 里拼字符串）
  Q_PROPERTY(QString statusLabel READ statusLabel NOTIFY statusChanged)
  Q_PROPERTY(bool statusOk READ statusOk NOTIFY statusChanged)

 public:
  ShellController(ServiceClient* client, Theme* theme, I18nCatalog* i18n,
                  QObject* parent = nullptr);
  ~ShellController() override;

  int page() const { return page_; }
  bool toolsLoaded() const { return tools_loaded_; }
  bool voiceToolsLoaded() const { return voice_tools_loaded_; }
  bool trainingLoaded() const { return training_loaded_; }
  bool annotateLoaded() const { return canvasVisible(); }
  bool datasetLoaded() const { return dataset_loaded_; }
  bool inferLoaded() const { return infer_loaded_; }
  bool landLoaded() const { return land_loaded_; }
  bool airLoaded() const { return air_loaded_; }
  bool uiDriveEnabled() const { return ui_drive_enabled_; }
  void setUiDriveEnabled(bool value) { ui_drive_enabled_ = value; }
  bool packagingLoaded() const { return packaging_loaded_; }
  bool workspaceLoaded() const { return workspace_loaded_; }
  QString workspaceWorkflow() const { return workspace_workflow_; }
  QString workspaceView() const { return workspace_view_; }
  QVariantMap projectTts() const { return project_tts_; }
  bool projectTtsPending() const { return project_tts_pending_; }
  QString projectTtsError() const { return project_tts_error_; }
  QString preselectionSpeaker() const { return preselection_speaker_; }
  bool workspaceTabsVisible() const;
  QStringList workspaceTabLabels() const;
  int workspaceTab() const;
  bool workspaceSwitching() const { return packing_navigation_ || migration_preparing_; }
  QString workspaceError() const { return workspace_error_; }
  bool toolsSettingsOpen() const { return tools_settings_open_; }
  void setToolsSettingsOpen(bool value);
  bool patchDeskActive() const { return patch_desk_active_; }
  void setPatchDeskActive(bool active);
  Q_INVOKABLE void returnToPatch();
  Q_INVOKABLE void openPatchWorkflow();
  ProjectWizardController* projectWizard() const { return project_wizard_; }
  QStringList pageLabels() const;
  QString title() const;
  QString windowTitle() const;
  Theme* theme() const { return theme_; }
  ServiceClient* client() const { return client_; }
  AudioPageController* audio() const { return audio_; }
  SettingsController* settings() const { return settings_; }
  ProjectAudioSettingsController* audioSettings() const { return audio_settings_; }
  AppearanceController* appearance() const { return appearance_; }
  PageFxController* fx() const { return fx_; }
  PackController* pack() const { return pack_; }
  AuthorController* author() const { return author_; }
  TrainingController* training() const { return training_; }
  FrameMonitor* frameRate() const { return frame_rate_; }
  AnnotateController* annotate() const { return annotate_; }
  DatasetController* dataset() const { return dataset_; }
  ComponentsController* components() const { return components_; }
  ToolsHubController* tools() const { return tools_; }
  ManualExportController* manual() const { return manual_; }
  ToolPackagesController* packages() const { return packages_; }
  ClipToolController* clip() const { return clip_; }
  InstallerController* installer() const { return installer_; }
  LandController* land() const { return land_; }
  AudioDeskController* audioDesk() const { return audio_desk_; }
  VideoDownloadController* videoDownload() const { return video_download_; }
  LandController* air() const { return air_; }
  QString openPathError() const { return open_path_error_; }
  InferController* infer() const { return infer_; }
  bool failurePreview() const { return failure_preview_; }
  QString statusLabel() const;
  bool statusOk() const;

  // Q_INVOKABLE：概览画布「打开这一步」复用现有点页导航（不新增能力，只加 QML 入口）
  Q_INVOKABLE void setPage(int page);
  Q_INVOKABLE void setFailurePreview(bool value);
  // 打开项目后自动进入 01 阶段（--page 显式指定时由 main 关掉，避免抢页）。
  void setAutoWorkspace(bool value) { auto_workspace_ = value; }

  // 打开设置覆盖层（顶栏按钮与 --show-settings 共用）：只发信号，QML 侧开 Popup。
  Q_INVOKABLE void openSettings();

  // 打开本地路径（.list / 产物目录 / 结果目录）：只接受真实存在的本地路径，
  // 失败写 openPathError；QML 不做路径判断，也不拼字符串。
  Q_INVOKABLE bool openLocalPath(const QString& path);
  Q_INVOKABLE void showProjectWorkspace(const QString& workflow);
  Q_INVOKABLE void showRecentProjects();
  Q_INVOKABLE void showProjectOverview();
  Q_INVOKABLE void setCanvasActive(bool active);
  Q_INVOKABLE void setCanvasAuditionActive(bool active);
  Q_INVOKABLE void selectCanvasSpeaker(const QString& speakerId);
  bool canvasSpeakerReady() const;
  Q_INVOKABLE void showSpeakerPreselection(const QString& speaker);
  Q_INVOKABLE void returnToExternalModel();
  Q_INVOKABLE void loadProjectTts();
  Q_INVOKABLE void saveProjectTts(const QString& speaker, const QString& version, const QString& expected);
  Q_INVOKABLE void continueOpenedProject();
  Q_INVOKABLE void showProduction();
  Q_PROPERTY(bool productionEntryPending READ productionEntryPending NOTIFY workspaceChanged)
  bool productionEntryPending() const { return production_entry_pending_; }
  Q_PROPERTY(bool trainingWorkflowSaving READ trainingWorkflowSaving NOTIFY workspaceChanged)
  bool trainingWorkflowSaving() const { return training_workflow_saving_; }
  Q_INVOKABLE void saveTrainingWorkflow(const QString& action, const QVariantMap& asrSettings = {});
  Q_INVOKABLE void selectWorkspaceTab(int index);
  Q_INVOKABLE void openWorkspaceExports();
  Q_INVOKABLE void openWorkspaceFolder(const QUrl& folder);
  Q_INVOKABLE void openWorkspaceRecent(int row, const QString& workflow);
  Q_INVOKABLE void beginWorkspaceProject(const QString& workflow);
  Q_INVOKABLE bool deferCloseForProductionText();
  Q_INVOKABLE void returnWorkspaceHome();
  Q_INVOKABLE void returnFromBusinessPage();
  // Legacy keys stay recognizable. Clip has its own project-independent page;
  // package/install navigation goes to Settings; standalone audio/manual are closed.
  Q_INVOKABLE bool showPreviewNotice();
  Q_INVOKABLE void openTool(const QString& key);
  Q_INVOKABLE void openInstaller();
  Q_INVOKABLE void openClassicTool(const QString& tool);
  // 迁移入口可带一个已选目录：带路径时先把它填进向导，再切到迁移签。
  Q_INVOKABLE void openMigrationTool(const QString& path);
  Q_INVOKABLE void requestProjectMigration(bool recovery = false);
  Q_INVOKABLE void finishMigrationDialog();
  bool hasActiveWork() const;
  QString activeWorkSummary() const;
  bool generationWorkActive() const;
  bool residentHomeConfirmOpen() const { return resident_home_confirm_open_; }
  bool residentHomeReleasing() const { return resident_home_releasing_; }
  bool exitCommitted() const { return exit_phase_ == ExitPhase::Releasing; }
  bool exitConfirmable() const { return exit_phase_ == ExitPhase::Confirming; }
  bool exitRetryable() const { return exit_phase_ == ExitPhase::Failed; }
  QString exitStatus() const;
  QString lifecycleError() const { return lifecycle_error_; }
  Q_INVOKABLE void keepResidentAndReturnHome();
  Q_INVOKABLE void releaseResidentAndReturnHome();
  Q_INVOKABLE void cancelResidentHome();
  Q_INVOKABLE void requestApplicationExit();
  Q_INVOKABLE void confirmApplicationExit();
  Q_INVOKABLE void cancelApplicationExit();
  Q_INVOKABLE void checkExitStatus();
  // FileDialog/FolderDialog 的 file: URL → 本地路径（QML 零 JS 纪律）。
  Q_INVOKABLE QString localPath(const QUrl& url) const;
  // 反向：本地路径 → file: URL（FileDialog.currentFile 预选保存位置用）。
  Q_INVOKABLE QUrl urlForPath(const QString& path) const;

  // M4 B2a 即时切换（handoff §10.11 P2-14 裁决落地）：目录切语言 + 字体链重排 +
  // settings.save.general 持久化（CAS，冲突重取重试一次）。不重建窗口、
  // 不 QQmlEngine::retranslate——QML 绑定经目录的 language 属性捕获自动重算。
  Q_INVOKABLE void applyUiLanguage(const QString& language);
  Q_INVOKABLE QString uiLanguage() const;

  // 离开工具台时若裁剪面板还有未导出的改动：setPage 先挂起这次跳转、
  // 置 leaveConfirmOpen，由 QML 同窗确认；confirm 才真的切页，cancel 留在原地。
  bool leaveConfirmOpen() const { return leave_confirm_open_; }
  bool hasDirtyWork() const;
  bool openConfirmOpen() const { return bool(pending_open_); }
  Q_INVOKABLE void confirmOpen();
  Q_INVOKABLE void cancelOpen();
  Q_INVOKABLE void confirmLeave();
  Q_INVOKABLE void cancelLeave();

  // M5.3：落地页 + 参考的四阶段流水线 + 工具台（工具不是阶段）。
  static constexpr int kPageHome = 0;
  static constexpr int kPageAnnotate = 1;
  static constexpr int kPageDataset = 2;
  static constexpr int kPageTraining = 3;
  static constexpr int kPageInfer = 4;
  static constexpr int kPageTools = 5;
  // M6：陆战逐槽工作台（仅 category=land 的项目；从状态条进入，不是第五个阶段）。
  static constexpr int kPageLand = 6;
  static constexpr int kPageWorkspace = 7;
  static constexpr int kPageAir = 8;
  static constexpr int kPagePackaging = 9;
  // Standalone video tools never replace or rebind an opened project.
  static constexpr int kPageVoiceTools = 10;
  // 08 构建·bank（PageBuild）
  static constexpr int kPageBuild = 11;
  static constexpr int kPageCount = 12;

 signals:
  void productionTextReadyToClose();
  void workspaceChanged();
  void canvasSpeakerChanged();
  void projectTtsChanged();
  void projectPreselectionRequested();
  void externalModelRequested(bool resumeDraft);
  void pageChanged();
  void statusChanged();
  // Shell.openSettings() → QML 连接此信号打开设置覆盖层（单窗 Popup，不开新窗）。
  void settingsOpenRequested();
  void settingsToolRequested(const QString& key);
  void migrationOpenRequested(const QString& source, bool recovery);
  void failurePreviewChanged();
  void previewNoticeRequested();
  void openPathErrorChanged();
  void activeWorkChanged();
  void openConfirmChanged();
  void leaveConfirmChanged();
  void residentHomeConfirmChanged();
  void lifecycleChanged();
  void applicationReadyToQuit();
  void exitDialogRequested();

 private:
  enum class ExitPhase { Idle, Checking, Confirming, Waiting, Releasing, Failed };
  void checkHomeRelease(const QVariantMap& state);
  void commitApplicationExit();
  void shutdownError(const QString& detail);
  void applyPageState();
  bool canvasVisible() const;
  void bindCanvasSpeaker();
  void saveCanvasSpeaker(const QString& next, int stage);
  void saveStage(int stage, TrainingController::SaveReply saved, TrainingController::NavigationOwnerCheck owner);
  void updatePackActivation();
  void applyPage(int page);
  LandController* productionController() const;
  void routeToProduction(bool allow_prewarm = false);
  bool deferProductionText(std::function<void()> action);
  void beginPackagingNavigation();
  void advancePackagingNavigation();
  void cancelPackagingNavigation();
  void failWorkspaceSwitch(const QString& detail = QString());
  void beginMigrationPreparation(const QString& source);
  void advanceMigrationPreparation(int stage);
  void completeMigrationPreparation();
  void finishMigrationPreparationCancel();
  bool migrationOwnerCurrent(quint64 generation) const;

  ServiceClient* client_ = nullptr;
  Theme* theme_ = nullptr;
  I18nCatalog* i18n_ = nullptr;
  AudioPageController* audio_ = nullptr;
  SettingsController* settings_ = nullptr;
  ProjectAudioSettingsController* audio_settings_ = nullptr;
  AppearanceController* appearance_ = nullptr;
  PageFxController* fx_ = nullptr;
  PackController* pack_ = nullptr;
  AuthorController* author_ = nullptr;
  TrainingController* training_ = nullptr;
  FrameMonitor* frame_rate_ = nullptr;
  int page_ = kPageHome;
  std::function<void()> pending_open_;
  bool leave_confirm_open_ = false;
  bool resident_home_confirm_open_ = false;
  bool resident_home_releasing_ = false;
  QString resident_home_session_id_;
  quint64 resident_home_attempt_ = 0;
  ExitPhase exit_phase_ = ExitPhase::Idle;
  quint64 exit_generation_ = 0;
  QString exit_reason_;
  bool exit_prepared_ = false;
  bool ui_drive_enabled_ = false;
  QString lifecycle_error_;
  int pending_page_ = -1;
  bool tools_loaded_ = false;
  bool voice_tools_loaded_ = false;
  bool training_loaded_ = false;
  bool dataset_loaded_ = false;
  bool infer_loaded_ = false;
  bool land_loaded_ = false;
  bool air_loaded_ = false;
  bool packaging_loaded_ = false;
  bool tools_settings_open_ = false;
  bool patch_desk_active_ = false;
  bool packing_navigation_ = false;
  bool packing_advancing_ = false;
  // 原实现只会 applyPage(kPagePackaging)，两页拆分后必须记住调用方要去的具体页
  int packaging_target_page_ = kPagePackaging;
  bool packing_waiting_text_ = false;
  bool packing_waiting_settings_ = false;
  bool packing_settings_attempted_ = false;
  bool packing_load_attempted_ = false;
  QString packing_project_id_;
  QString packing_project_path_;
  QString packing_language_;
  bool migration_preparing_ = false;
  bool migration_cancel_requested_ = false;
  bool migration_review_active_ = false;
  quint64 migration_generation_ = 0;
  int migration_return_page_ = kPageWorkspace;
  QString migration_project_id_;
  QString migration_project_path_;
  QString migration_speaker_id_;
  bool training_workflow_saving_ = false;
  bool production_entry_pending_ = false;
  quint64 production_entry_generation_ = 0;
  QString workspace_error_;
  void requestProjectTts(const QString& op, QVariantMap payload);
  QVariantMap project_tts_;
  bool project_tts_pending_ = false;
  quint64 project_tts_generation_ = 0;
  QString project_tts_error_, preselection_speaker_;
  bool workspace_loaded_ = false;
  QString workspace_workflow_ = QStringLiteral("gsv");
  QString workspace_view_ = QStringLiteral("recent");
  bool canvas_active_ = false;
  bool canvas_audition_active_ = false;
  QString canvas_speaker_;
  ProjectWizardController* project_wizard_ = nullptr;
  bool failure_preview_ = false;
  bool auto_workspace_ = true;
  AnnotateController* annotate_ = nullptr;
  ComponentsController* components_ = nullptr;
  ToolsHubController* tools_ = nullptr;
  ManualExportController* manual_ = nullptr;
  ToolPackagesController* packages_ = nullptr;
  ClipToolController* clip_ = nullptr;
  InstallerController* installer_ = nullptr;
  QString open_path_error_;
  DatasetController* dataset_ = nullptr;
  InferController* infer_ = nullptr;
  LandController* land_ = nullptr;
  AudioDeskController* audio_desk_ = nullptr;
  VideoDownloadController* video_download_ = nullptr;
  LandController* air_ = nullptr;
};

}  // namespace vocalis::app
