#include "app/shell_controller.h"

#include <QDesktopServices>
#include <QFileInfo>
#include <QMetaObject>
#include <QPointer>
#include <QTimer>
#include <QUrl>

#include "app/audio_page_controller.h"
#include "app/fonts.h"
#include "app/i18n_catalog.h"
#include "app/author_controller.h"
#include "app/pack_controller.h"
#include "app/training_controller.h"
#include "app/service_client.h"
#include "app/theme.h"

namespace vocalis::app {

ShellController::ShellController(ServiceClient* client, Theme* theme, I18nCatalog* i18n,
                                 QObject* parent)
    : QObject(parent), client_(client), theme_(theme), i18n_(i18n) {
  audio_ = new AudioPageController(client_, i18n_, this);
  settings_ = new SettingsController(client_, theme_, i18n_, this);
  audio_settings_ = new ProjectAudioSettingsController(client_, i18n_, this);
  project_wizard_ = new ProjectWizardController(client_, i18n_, this);
  appearance_ = new AppearanceController(theme_, i18n_, this);
  fx_ = new PageFxController(this, this);
  pack_ = new PackController(client_, i18n_, this);
  author_ = new AuthorController(client_, i18n_, this);
  training_ = new TrainingController(client_, i18n_, this);
  annotate_ = new AnnotateController(client_, i18n_, this);
  dataset_ = new DatasetController(client_, i18n_, this);
  infer_ = new InferController(client_, i18n_, this);
  connect(training_, &TrainingController::speakerSessionChanged, this, &ShellController::bindCanvasSpeaker);
  connect(infer_, &InferController::productionSpeakerSelected, training_, &TrainingController::productionSpeakerChanged);
  land_ = new LandController(client_, i18n_, this);
  audio_desk_ = new AudioDeskController(client_, this);
  air_ = new LandController(client_, i18n_, this, QStringLiteral("air"));
  land_->setInferenceController(infer_);
  air_->setInferenceController(infer_);
  components_ = new ComponentsController(client_, i18n_, this);
  tools_ = new ToolsHubController(client_, i18n_, this);
  connect(tools_, &ToolsHubController::migrationPreparationRequested, this,
          &ShellController::beginMigrationPreparation);
  connect(tools_, &ToolsHubController::migrationPreparationCancelled, this, [this] {
    migration_cancel_requested_ = true;
    if (!migration_preparing_) tools_->migrationPreparationCancelFinished();
  });
  manual_ = new ManualExportController(client_, i18n_, this);
  for (LandController* controller : {land_, air_}) {
    connect(controller, &LandController::manualPreparationRequested, manual_,
        [this](const QVariantMap& context) { manual_->openPreparation(context); });
    connect(manual_, &ManualExportController::preparationReady, controller,
        &LandController::adoptManualReady);
    connect(audio_settings_, &ProjectAudioSettingsController::saved, controller,
        &LandController::refreshCompletionContext);
    connect(controller, &LandController::textWriteFinished, this,
        [this, controller](bool success) {
          if (!packing_navigation_ || !packing_waiting_text_ || controller != productionController()) return;
          packing_waiting_text_ = false;
          if (!success) { failWorkspaceSwitch(controller->errorLabel()); return; }
          // Finish the current controller callback before deactivating its page.
          QMetaObject::invokeMethod(this, &ShellController::advancePackagingNavigation, Qt::QueuedConnection);
        });
  }
  connect(audio_settings_, &ProjectAudioSettingsController::changed, this, [this] {
    if (packing_navigation_ && packing_waiting_settings_ && !audio_settings_->saving()
        && !audio_settings_->loading())
      QMetaObject::invokeMethod(this, &ShellController::advancePackagingNavigation, Qt::QueuedConnection);
  });
  packages_ = new ToolPackagesController(client_, i18n_, this);
  clip_ = new ClipToolController(client_, i18n_, this);
  video_download_ = new VideoDownloadController(client_, i18n_, clip_, this);
  installer_ = new InstallerController(client_, i18n_, this);
  frame_rate_ = new FrameMonitor(this);
  if (client_) {
    client_->setOpenGuard([self = QPointer<ShellController>(this)](std::function<void()> open) {
      if (!self) return false;
      if (self->pending_open_ || self->exit_phase_ != ExitPhase::Idle) return true;
      if (!self->hasDirtyWork()) return false;
      self->pending_open_ = std::move(open);
      emit self->openConfirmChanged();
      return true;
    });
    connect(client_, &ServiceClient::flowEvent, this, [this](const QString& op, const QVariantMap& event) {
      if (resident_home_releasing_ && !resident_home_session_id_.isEmpty()
          && op == QLatin1String("flow.infer.session.changed"))
        checkHomeRelease(event.value(QStringLiteral("state")).toMap());
    });
    connect(client_, &ServiceClient::shutdownWaiting, this, [this](const QString& token, const QString& reason) {
      if (token != QString::number(exit_generation_) || exit_phase_ == ExitPhase::Idle || exitCommitted()) return;
      exit_prepared_ = false;
      if (exit_reason_ != QStringLiteral("dirty")) exit_reason_ = reason;
      if (exit_phase_ == ExitPhase::Checking) exit_phase_ = ExitPhase::Confirming;
      emit lifecycleChanged();
      emit exitDialogRequested();
    });
    connect(client_, &ServiceClient::shutdownPrepared, this, [this](const QString& token) {
      if (token != QString::number(exit_generation_) || exit_phase_ == ExitPhase::Idle || exitCommitted()) return;
      exit_prepared_ = true;
      if (exit_phase_ == ExitPhase::Confirming) {
        if (exit_reason_ != QStringLiteral("edits") && exit_reason_ != QStringLiteral("dirty")) exit_reason_ = QStringLiteral("finished");
        emit lifecycleChanged();
      } else {
        commitApplicationExit();
      }
    });
    connect(client_, &ServiceClient::shutdownReady, this, [this] {
      if (exitCommitted()) emit applicationReadyToQuit();
    });
    connect(client_, &ServiceClient::shutdownFailed, this, &ShellController::shutdownError);
    connect(client_, &ServiceClient::stateChanged, this,
            [this] {
              emit statusChanged();
              if (exit_phase_ != ExitPhase::Idle && client_->state() == QLatin1String("disconnected"))
                shutdownError(i18n_->text(QStringLiteral("production.exit.disconnected")));
              if (resident_home_releasing_ && client_->state() == QLatin1String("disconnected")) {
                resident_home_releasing_ = false;
                lifecycle_error_ = i18n_->text(QStringLiteral("production.exit.disconnected"));
                emit residentHomeConfirmChanged();
                emit lifecycleChanged();
              }
            });
    connect(client_, &ServiceClient::projectOpened, this, [this] {
      ++production_entry_generation_;
      training_workflow_saving_ = false;
      ++project_tts_generation_;
      project_tts_.clear();
      preselection_speaker_.clear();
      project_tts_error_.clear();
      project_tts_pending_ = false;
      emit projectTtsChanged();
      if (infer_) infer_->setProductionPrewarmAllowed(false);
      production_entry_pending_ = false;
      cancelPackagingNavigation();
      tools_settings_open_ = false;
      workspace_error_.clear();
      emit workspaceChanged();
      emit pageChanged();
    });
    connect(client_, &ServiceClient::projectOpened, this, [this] {
      if (!auto_workspace_ || migration_preparing_ || migration_review_active_ || client_->patchProject()) return;
      if (client_->openedForOverview())
        showProjectOverview();
      else
        continueOpenedProject();
    });
  }
  if (i18n_) {
    // 即时切换：页签/标题随语言重算（pageLabels 不再 CONSTANT）。
    connect(i18n_, &I18nCatalog::languageChanged, this, [this] {
      emit pageChanged();
      emit statusChanged();
    });
  }
  // 退出保护：任何长任务状态变化都要重算「有活动任务」。
  connect(training_, &TrainingController::stateChanged, this,
          &ShellController::activeWorkChanged);
  connect(dataset_, &DatasetController::taskChanged, this,
          &ShellController::activeWorkChanged);
  connect(pack_, &PackController::jobChanged, this, &ShellController::activeWorkChanged);
  connect(pack_, &PackController::stateChanged, this, &ShellController::activeWorkChanged);
  connect(author_, &AuthorController::stateChanged, this,
          &ShellController::activeWorkChanged);
  connect(annotate_, &AnnotateController::asrChanged, this,
          &ShellController::activeWorkChanged);
  connect(annotate_, &AnnotateController::stateChanged, this,
          &ShellController::activeWorkChanged);
  connect(infer_, &InferController::stateChanged, this,
          &ShellController::activeWorkChanged);
  connect(infer_, &InferController::exportChanged, this,
          &ShellController::activeWorkChanged);
  for (LandController* controller : {land_, air_}) {
    connect(controller, &LandController::selectionGuardChanged, this, &ShellController::activeWorkChanged);
    connect(controller, &LandController::exportChanged, this, &ShellController::activeWorkChanged);
    connect(controller, &LandController::audioChanged, this, &ShellController::activeWorkChanged);
    connect(controller, &LandController::generationChanged, this, &ShellController::activeWorkChanged);
  }
  connect(audio_settings_, &ProjectAudioSettingsController::changed, this, &ShellController::activeWorkChanged);
  // 任务 D 的四个面板也走同一个作业核：它们的状态变化必须重算退出保护，
  // 否则作业在跑时关窗不弹确认，服务被 os._exit 收掉、安装子进程留在外面写树。
  connect(tools_, &ToolsHubController::stateChanged, this,
          &ShellController::activeWorkChanged);
  connect(manual_, &ManualExportController::stateChanged, this,
          &ShellController::activeWorkChanged);
  connect(packages_, &ToolPackagesController::stateChanged, this,
          &ShellController::activeWorkChanged);
  connect(clip_, &ClipToolController::stateChanged, this,
          &ShellController::activeWorkChanged);
  connect(video_download_, &VideoDownloadController::stateChanged, this,
          &ShellController::activeWorkChanged);
  connect(installer_, &InstallerController::stateChanged, this,
          &ShellController::activeWorkChanged);
}

ShellController::~ShellController() = default;

QStringList ShellController::pageLabels() const {
  if (!i18n_) {
    return {QStringLiteral("home"), QStringLiteral("annotate"), QStringLiteral("dataset"),
            QStringLiteral("training"), QStringLiteral("infer"), QStringLiteral("tools"),
            QStringLiteral("land"), QStringLiteral("projects"), QStringLiteral("air"), QStringLiteral("packaging"),
            QStringLiteral("voice tools"), QStringLiteral("build")};
  }
  return {i18n_->text(QStringLiteral("nav.home")),
          i18n_->text(QStringLiteral("nav.annotate")),
          i18n_->text(QStringLiteral("nav.dataset")),
          i18n_->text(QStringLiteral("nav.training")),
          i18n_->text(QStringLiteral("nav.infer")),
          i18n_->text(QStringLiteral("nav.tools")),
          i18n_->text(QStringLiteral("nav.land")),
          i18n_->text(QStringLiteral("home.card.project_title")),
          i18n_->text(QStringLiteral("air.page.production")),
          i18n_->text(QStringLiteral("workspace.tabs.packaging")),
          i18n_->text(QStringLiteral("home.card.voice_title")),
          i18n_->text(QStringLiteral("project.workspace.canvas.station.build"))};
}

QString ShellController::title() const {
  if (!i18n_) {
    switch (page_) {
      case kPageAnnotate: return QStringLiteral("annotate");
      case kPageDataset: return QStringLiteral("dataset");
      case kPageTraining: return QStringLiteral("training");
      case kPageInfer: return QStringLiteral("infer");
      case kPageTools: return QStringLiteral("tools");
      case kPageLand: return QStringLiteral("land");
      case kPageWorkspace: return QStringLiteral("projects");
      case kPageAir: return QStringLiteral("air");
      case kPagePackaging: return QStringLiteral("packaging");
      case kPageBuild: return QStringLiteral("build");
      case kPageVoiceTools: return QStringLiteral("voice tools");
      default: return QStringLiteral("Vocalis Studio");
    }
  }
  switch (page_) {
    case kPageAnnotate:
      return i18n_->text(QStringLiteral("flow.page.annotate"));
    case kPageDataset:
      return i18n_->text(QStringLiteral("flow.page.dataset"));
    case kPageTraining:
      return i18n_->text(QStringLiteral("training.page_title"));
    case kPageInfer:
      return i18n_->text(QStringLiteral("flow.page.infer"));
    case kPageTools:
      return i18n_->text(QStringLiteral("tools.title"));
    case kPageLand:
      return i18n_->text(QStringLiteral("land.page_title"));
    case kPageAir:
      return i18n_->text(QStringLiteral("air.page.production"));
    case kPagePackaging:
      return i18n_->text(QStringLiteral("workspace.tabs.packaging"));
    case kPageBuild:
      return i18n_->text(QStringLiteral("project.workspace.canvas.station.build"));
    case kPageVoiceTools:
      return i18n_->text(QStringLiteral("home.card.voice_title"));
    case kPageWorkspace:
      return i18n_->text(workspace_workflow_ == QLatin1String("tools")
                        ? QStringLiteral("home.card.tools_title") : QStringLiteral("home.card.project_title"));
    default:
      return QStringLiteral("Vocalis Studio");
  }
}

QString ShellController::windowTitle() const {
  // 窗口标题在 C++ 拼好（零逻辑：QML 里不拼接字符串）。
  return QStringLiteral("Vocalis Studio ver 1 · ") + title();
}

QString ShellController::statusLabel() const {
  if (client_) return client_->stateLabel();
  return i18n_ ? i18n_->text(QStringLiteral("status.idle")) : QStringLiteral("idle");
}

bool ShellController::statusOk() const {
  return client_ && client_->state() == QLatin1String("ready");
}

void ShellController::openSettings() { emit settingsOpenRequested(); }

void ShellController::showProjectWorkspace(const QString& workflow) {
  if (workflow != QLatin1String("gsv") && workflow != QLatin1String("tools")) return;
  workspace_workflow_ = workflow;
  workspace_view_ = QStringLiteral("recent");
  emit workspaceChanged();
  setPage(kPageWorkspace);
  if (client_ && client_->canOpen()) client_->refreshRecent();
}
void ShellController::showRecentProjects() {
  if (deferProductionText([this] { showRecentProjects(); })) return;
  workspace_view_ = workspace_workflow_ == QLatin1String("tools")
                        ? QStringLiteral("tools_projects") : QStringLiteral("recent");
  emit workspaceChanged();
  setPage(kPageWorkspace);
}
void ShellController::continueOpenedProject() {
  if (!client_ || client_->openedPath().isEmpty()) return;
  if (workspace_workflow_ != client_->openedWorkflow()) {
    workspace_workflow_ = client_->openedWorkflow();
    emit workspaceChanged();
  }
  if (client_->openedWorkflow() == QLatin1String("tools")) {
    setPage(kPageTools);
  } else if (!client_->openedTrainingTaskId().isEmpty()) {
    setPage(kPageTraining);
  } else if (!client_->openedResumeSpeakerId().isEmpty()) {
    // The service has already validated the pair and bound this speaker.
    routeToProduction();
  } else {
    showProjectOverview();
  }
}

void ShellController::setPatchDeskActive(bool active) {
  active = active && client_ && client_->patchProject() && page_ == kPageWorkspace;
  if (patch_desk_active_ == active) return;
  patch_desk_active_ = active;
  if (active) infer_->setProductionPrewarmAllowed(false);
  if (page_ == kPageWorkspace) applyPageState();
  emit workspaceChanged();
}

void ShellController::openPatchWorkflow() {
  if (!patch_desk_active_ || !client_ || !client_->patchProject() || infer_->productionSpeakerPending()) return;
  // The update desk already owns train.session. Bind the workflow to that
  // speaker without reopening the project under the default one.
  training_->productionSpeakerChanged();
  workspace_workflow_ = QStringLiteral("gsv");
  workspace_view_ = QStringLiteral("overview");
  emit workspaceChanged();
}

void ShellController::returnToPatch() {
  if (!client_ || !client_->patchProject()) return;
  workspace_workflow_ = QStringLiteral("tools");
  workspace_view_ = QStringLiteral("recent");
  emit workspaceChanged();
  setPage(kPageWorkspace);
}

void ShellController::showProjectOverview() {
  if (!client_ || client_->openedPath().isEmpty()) return;
  if (client_->patchProject()) { returnToPatch(); return; }
  if (deferProductionText([this] { showProjectOverview(); })) return;
  workspace_workflow_ = client_->openedWorkflow() == QLatin1String("tools")
                            ? QStringLiteral("tools") : QStringLiteral("gsv");
  workspace_view_ = QStringLiteral("overview");
  emit workspaceChanged();
  setPage(kPageWorkspace);
}

bool ShellController::canvasVisible() const {
  return canvas_active_ && page_ == kPageWorkspace && workspace_view_ == QLatin1String("overview")
      && client_ && !client_->openedPath().isEmpty() && client_->openedWorkflow() == QLatin1String("gsv");
}

bool ShellController::canvasSpeakerReady() const {
  return canvasVisible() && !canvas_speaker_.isEmpty() && training_->speakerSessionReady()
      && canvas_speaker_ == training_->currentSpeakerId();
}

void ShellController::setCanvasActive(bool active) {
  if (canvas_active_ == active) return;
  canvas_active_ = active;
  if (!active) canvas_audition_active_ = false;
  if (page_ == kPageWorkspace) applyPageState();
}

void ShellController::setCanvasAuditionActive(bool active) {
  if (canvas_audition_active_ == active) return;
  canvas_audition_active_ = active;
  if (canvasVisible()) infer_->setActive(active && canvasSpeakerReady());
}

void ShellController::updatePackActivation() {
  pack_->setActive(page_ == kPagePackaging || page_ == kPageBuild
      || (page_ == kPageTools && (!client_ || client_->openedWorkflow() != QLatin1String("tools"))));
}

void ShellController::bindCanvasSpeaker() {
  if (!canvasVisible()) return;
  const auto speaker = training_->speakerSessionReady() ? training_->currentSpeakerId() : QString();
  if (speaker == canvas_speaker_) return;
  // Only training owns train.session on the overview. Other panels must not reopen
  // the project and reset the selected speaker to its default.
  canvas_speaker_ = speaker;
  annotate_->setActive(false);
  dataset_->setActive(false);
  annotate_->setCanvasMode(true);
  annotate_->bindCanvasSpeaker(speaker);
  dataset_->bindCanvasSpeaker(speaker);
  infer_->bindCanvasSpeaker(speaker);
  if (!speaker.isEmpty()) {
    annotate_->setActive(true);
    dataset_->setActive(true);
    infer_->setActive(canvas_audition_active_);
  }
  emit canvasSpeakerChanged();
}

void ShellController::selectCanvasSpeaker(const QString& speakerId) {
  if (!canvasSpeakerReady() || speakerId.isEmpty() || speakerId == canvas_speaker_
      || training_workflow_saving_ || production_entry_pending_ || packing_navigation_) return;
  if (annotate_->editor()->active() || infer_->referenceManager()->active()) {
    failWorkspaceSwitch(i18n_->text(QStringLiteral("project.migration.finish_editor")));
    return;
  }
  training_workflow_saving_ = true;
  workspace_error_.clear();
  emit workspaceChanged();
  saveCanvasSpeaker(speakerId, 0);
}

void ShellController::saveCanvasSpeaker(const QString& next, int stage) {
  const auto owner = [this, path = client_->openedPath(), speaker = canvas_speaker_] {
    return canvasSpeakerReady() && client_->openedPath() == path && canvas_speaker_ == speaker;
  };
  if (stage == 5) {
    training_workflow_saving_ = false;
    training_->selectSpeakerById(next);
    emit workspaceChanged();
    return;
  }
  saveStage(stage, [this, owner, next, stage](bool ok, const QString& reason) {
    if (!ok || !owner()) {
      training_workflow_saving_ = false;
      if (canvasVisible()) failWorkspaceSwitch(reason);
      return;
    }
    saveCanvasSpeaker(next, stage + 1);
  }, owner);
}

void ShellController::showSpeakerPreselection(const QString& speaker) {
  if (!client_ || client_->openedWorkflow() != QLatin1String("gsv") || client_->openedPath().isEmpty()) return;
  preselection_speaker_ = speaker;
  if (page_ != kPageLand && page_ != kPageAir && !patch_desk_active_) showProjectOverview();
  loadProjectTts();
  emit projectPreselectionRequested();
}

void ShellController::loadProjectTts() {
  if (project_tts_pending_) return;
  requestProjectTts(QStringLiteral("project.tts.get"), {});
}

void ShellController::returnToExternalModel() {
  if (project_tts_pending_ || preselection_speaker_.isEmpty()) return;
  const bool production = page_ == kPageLand || page_ == kPageAir || patch_desk_active_;
  const auto id = production ? infer_->productionSpeakerId() : training_->currentSpeakerId();
  const auto version = production ? infer_->productionModelVersion() : training_->versionLabel();
  if (id != preselection_speaker_) return;
  for (const auto& item : project_tts_.value(QStringLiteral("speakers")).toList()) {
    const auto speaker = item.toMap();
    if (speaker.value(QStringLiteral("id")).toString() != preselection_speaker_
        || speaker.value(QStringLiteral("version")).toString() != version) continue;
    preselection_speaker_.clear();
    emit projectTtsChanged();
    if (!production && !canvasVisible()) setPage(kPageTraining);
    emit externalModelRequested(true);
    break;
  }
}

void ShellController::saveProjectTts(const QString& speaker, const QString& version, const QString& expected) {
  if (project_tts_pending_ || version == expected || speaker.isEmpty()) return;
  requestProjectTts(QStringLiteral("project.tts.save"),
                    {{QStringLiteral("engine"), project_tts_.value(QStringLiteral("engine"))},
                     {QStringLiteral("speaker_id"), speaker}, {QStringLiteral("version"), version},
                     {QStringLiteral("expected_version"), expected}});
}

void ShellController::requestProjectTts(const QString& op, QVariantMap payload) {
  if (!client_ || client_->openedWorkflow() != QLatin1String("gsv") || client_->openedPath().isEmpty()) return;
  payload.insert(QStringLiteral("path"), client_->openedPath());
  payload.insert(QStringLiteral("project_id"), client_->openedProjectId());
  const QString speaker = payload.value(QStringLiteral("speaker_id")).toString();
  const auto generation = ++project_tts_generation_;
  project_tts_pending_ = true;
  project_tts_error_.clear();
  emit projectTtsChanged();
  client_->packRequest(op, payload, [this, generation, speaker](bool ok, const QVariantMap& result,
                                                const QString& code, const QVariantMap& params) {
    if (generation != project_tts_generation_) return;
    project_tts_pending_ = false;
    if (!ok) {
      project_tts_error_ = params.value(QStringLiteral("detail")).toString();
      if (project_tts_error_.isEmpty()) project_tts_error_ = i18n_->message(code, params);
    } else {
      project_tts_ = result;
      if (!speaker.isEmpty()) client_->applyCanvasPreselection(project_tts_.take("canvas_lane").toMap());
      if (!speaker.isEmpty() && training_ && training_->currentSpeakerId() == speaker) {
        training_->refreshPreselection(speaker);
        if (canvasSpeakerReady()) {
          dataset_->reload();
          infer_->bindCanvasSpeaker(speaker);
          infer_->setActive(canvas_audition_active_);
        }
      }
      if (!speaker.isEmpty() && (page_ == kPageLand || page_ == kPageAir || patch_desk_active_)
          && infer_->productionSpeakerId() == speaker) infer_->reload();
    }
    emit projectTtsChanged();
  });
}

QString ShellController::localPath(const QUrl& url) const {
  return url.isLocalFile() ? url.toLocalFile() : QString();
}

QUrl ShellController::urlForPath(const QString& path) const {
  return path.isEmpty() ? QUrl() : QUrl::fromLocalFile(path);
}

bool ShellController::openLocalPath(const QString& path) {
  const QString target = path.trimmed();
  if (target.isEmpty() || !QFileInfo::exists(target)) {
    open_path_error_ = i18n_ ? i18n_->text(QStringLiteral("shell.path_missing"))
                             : QStringLiteral("path missing");
    emit openPathErrorChanged();
    return false;
  }
  const bool opened = QDesktopServices::openUrl(QUrl::fromLocalFile(target));
  if (!opened) {
    open_path_error_ = i18n_ ? i18n_->text(QStringLiteral("shell.open_failed"))
                             : QStringLiteral("open failed");
    emit openPathErrorChanged();
    return false;
  }
  if (!open_path_error_.isEmpty()) {
    open_path_error_.clear();
    emit openPathErrorChanged();
  }
  return true;
}

bool ShellController::hasActiveWork() const {
  // busy() 只覆盖「请求在飞」；训练/格式化任务的运行态在任务模型里，必须另算。
  // 四个工具面板的作业态与迁移作业同样算「有活动任务」——service_main 的
  // `_service_busy` 注释假定这里已经禁了一层，之前并没有。
  return generationWorkActive() || migration_preparing_
         || (training_ && (training_->busy() || training_->hasActiveTask()))
         || (client_ && client_->lyricsImportBusy())
         || (dataset_ && dataset_->taskActive())
         || (pack_ && (pack_->busy() || pack_->building()))
         || (author_ && author_->busy()) || (annotate_ && annotate_->busy())
         || (annotate_ && annotate_->editor()
             && (annotate_->editor()->busy() || annotate_->editor()->dirty()))
         || (infer_ && (infer_->busy() || infer_->exporting()))
         || (land_ && (land_->selectionLocked() || land_->generating() || land_->exportBusy() || land_->exporting()))
         || (air_ && (air_->selectionLocked() || air_->generating() || air_->exportBusy() || air_->exporting()))
         || (audio_settings_ && audio_settings_->saving())
         || (clip_ && clip_->busy())
         || (video_download_ && video_download_->busy())
         || (manual_ && manual_->busy())
         || (packages_ && packages_->busy())
         || (installer_ && installer_->busy())
         || (tools_ && tools_->migrationRunning())
         // 未导出的剪辑改动同样拦关窗：dirty 的语义是「面板里有没落盘的编辑」。
         || (clip_ && clip_->dirty());
}

bool ShellController::generationWorkActive() const {
  for (const auto* controller : {air_, land_}) {
    if (controller && (controller->generating() || controller->generationRunning())) return true;
  }
  return infer_ && (infer_->busy() || infer_->exporting());
}

bool ShellController::hasDirtyWork() const {
  return (annotate_ && annotate_->textDirty())
         || (annotate_ && annotate_->editor() && annotate_->editor()->dirty())
         || (land_ && land_->textDirty()) || (air_ && air_->textDirty())
         || (annotate_ && annotate_->asrSettingsDirty())
         || (training_ && (training_->draftDirty() || training_->profileDirty()))
         || (infer_ && infer_->synthesisDirty())
         || (author_ && author_->dirty())
         || (clip_ && clip_->dirty());
}

void ShellController::confirmOpen() {
  if (!pending_open_) return;
  auto open = std::move(pending_open_);
  pending_open_ = {};
  emit openConfirmChanged();
  if (exit_phase_ == ExitPhase::Idle) open();
}

void ShellController::cancelOpen() {
  if (!pending_open_) return;
  pending_open_ = {};
  emit openConfirmChanged();
}

QString ShellController::activeWorkSummary() const {
  for (const auto* controller : {air_, land_}) {
    if (!controller || !controller->generating()) continue;
    return i18n_ ? i18n_->text(QStringLiteral("production.task.active"),
        {{QStringLiteral("item"), controller->generatingItemId()},
         {QStringLiteral("task"), controller->generateTaskId()}}) : controller->generatingItemId();
  }
  if (!hasActiveWork()) return i18n_ ? i18n_->text(QStringLiteral("home.no_tasks")) : QString();
  if (infer_ && infer_->busy()) return infer_->statusLabel();
  return i18n_ ? i18n_->text(QStringLiteral("production.task.other_active")) : QString();
}

bool ShellController::showPreviewNotice() {
#ifdef VOCALIS_LIMITED_PREVIEW
  emit previewNoticeRequested();
  return true;
#else
  return false;
#endif
}

void ShellController::openTool(const QString& key) {
  if (key == QLatin1String("asr_models")) {
    openSettings();
    if (settings_) settings_->setSection(3);
    emit settingsToolRequested(key);
    return;
  }
  // Legacy package/install links now open the one settings-hosted management surface.
  const int managementIndex = ToolsHubController::toolIndexForId(key);
  if (managementIndex == ToolsHubController::ToolPackages
      || managementIndex == ToolsHubController::ToolInstaller) {
    // Historical tool-tab commands can still select the removed indices. Do not
    // leave an empty placeholder under Settings when the user returns.
    if (tools_ && (tools_->toolIndex() == ToolsHubController::ToolPackages
                   || tools_->toolIndex() == ToolsHubController::ToolInstaller))
      tools_->selectTool(ToolsHubController::ToolClip);
    openSettings();
    if (settings_) settings_->setSection(3);
    emit settingsToolRequested(managementIndex == ToolsHubController::ToolPackages
                                   ? QStringLiteral("packages") : QStringLiteral("installer"));
    return;
  }
  // Keep legacy keys, but do not expose the retired standalone audio/manual tools.
  const int index = ToolsHubController::toolIndexForId(key);
  if (index < 0) {
    open_path_error_ = i18n_ ? i18n_->text(QStringLiteral("tools.unknown")) : QStringLiteral("unknown tool");
    emit openPathErrorChanged();
    return;
  }
  if (index == ToolsHubController::ToolAudio || index == ToolsHubController::ToolManual) {
    open_path_error_ = i18n_ ? i18n_->text(QStringLiteral("tools.standalone_closed"))
                            : QStringLiteral("Standalone audio and manual tools are unavailable.");
    emit openPathErrorChanged();
    return;
  }
  if (index == ToolsHubController::ToolMigrate) {
    if (tools_) tools_->selectToolId(key);
    emit migrationOpenRequested(tools_ ? tools_->migrationSource() : QString(), false);
  } else {
    setPage(kPageVoiceTools);
    if (page_ != kPageVoiceTools) return;
    if (tools_) tools_->selectToolId(key);
  }
  if (!open_path_error_.isEmpty()) {
    open_path_error_.clear();
    emit openPathErrorChanged();
  }
}

void ShellController::openInstaller() { openTool(QStringLiteral("installer")); }

void ShellController::showProduction() {
  if (!client_ || client_->openedPath().isEmpty()) return;
  if (client_->patchProject()) { returnToPatch(); return; }
  if (page_ == kPageLand || page_ == kPageAir) {
    if (infer_) infer_->setProductionPrewarmAllowed(true);
    return;
  }
  if (production_entry_pending_) return;
  if (!workspace_error_.isEmpty()) {
    workspace_error_.clear();
    emit workspaceChanged();
  }
  if ((page_ == kPageInfer || canvasSpeakerReady()) && infer_ && infer_->synthesisDirty()) {
    const auto owner = ++production_entry_generation_;
    const QString path = client_->openedPath(), speaker = infer_->productionSpeakerId();
    production_entry_pending_ = true;
    infer_->saveSynthesisForNavigation([this, owner](bool ok, const QString& reason) {
      if (owner != production_entry_generation_) return;
      production_entry_pending_ = false;
      if (ok) showProduction();
      else { workspace_error_ = reason; emit workspaceChanged(); }
    }, [this, owner, path, speaker] {
      return production_entry_generation_ == owner && (page_ == kPageInfer || canvasSpeakerReady())
          && client_->openedPath() == path && infer_->productionSpeakerId() == speaker;
    });
    return;
  }
  if (client_->openedWorkflow() == QLatin1String("tools") || !training_->productionReady()) {
    routeToProduction(true);
    return;
  }
  const QString path = client_->openedPath(), project = client_->openedProjectId();
  // The version selector contains the bundle IDs from the same snapshot as
  // productionReady. The profile editor may still be loading its own draft.
  const QString speaker = training_->currentSpeakerId(), version = training_->versionLabel();
  const auto generation = ++production_entry_generation_;
  production_entry_pending_ = true;
  workspace_error_.clear();
  emit workspaceChanged();
  client_->trainRequest(QStringLiteral("project.production.entered"),
      {{QStringLiteral("path"), path}, {QStringLiteral("project_id"), project},
       {QStringLiteral("speaker_id"), speaker}, {QStringLiteral("version"), version}},
      [this, guard = QPointer<ShellController>(this), generation, path, project, speaker, version](bool ok, const QVariantMap&,
                                   const QString& code, const QVariantMap& params) {
        if (!guard || generation != production_entry_generation_) return;
        production_entry_pending_ = false;
        if (client_->openedPath() != path || client_->openedProjectId() != project
            || training_->currentSpeakerId() != speaker || training_->versionLabel() != version
            || !training_->productionReady()) {
          emit workspaceChanged();
          return;
        }
        if (!ok) {
          workspace_error_ = i18n_ ? i18n_->message(code, params) : code;
        }
        emit workspaceChanged();
        if (ok) routeToProduction(true);
      });
}

void ShellController::routeToProduction(bool allow_prewarm) {
  if (client_->openedWorkflow() == QLatin1String("tools")) { setPage(kPageTools); return; }
  if (infer_) infer_->setProductionPrewarmAllowed(allow_prewarm);
  if (client_->openedCategory() == QLatin1String("air")) setPage(kPageAir);
  else if (client_->openedCategory() == QLatin1String("land")) setPage(kPageLand);
}

LandController* ShellController::productionController() const {
  return client_ && client_->openedCategory() == QLatin1String("air") ? air_ : land_;
}

bool ShellController::workspaceTabsVisible() const {
  if (!client_ || client_->openedPath().isEmpty()) return false;
  if (client_->openedWorkflow() == QLatin1String("tools"))
    return page_ == kPageTools || page_ == kPagePackaging || page_ == kPageBuild;
  return page_ == kPageLand || page_ == kPageAir || page_ == kPagePackaging
         || page_ == kPageBuild;
}

QStringList ShellController::workspaceTabLabels() const {
  const bool tools = client_ && client_->openedWorkflow() == QLatin1String("tools");
  if (!i18n_) return tools ? QStringList{QStringLiteral("Production"), QStringLiteral("Packaging")}
                          : QStringList{QStringLiteral("Model training"), QStringLiteral("Audio production"), QStringLiteral("Packaging")};
  if (tools) return {i18n_->text(QStringLiteral("workspace.tabs.project_production")),
                     i18n_->text(QStringLiteral("workspace.tabs.packaging"))};
  return {i18n_->text(QStringLiteral("workspace.tabs.training")),
          i18n_->text(QStringLiteral("workspace.tabs.audio")),
          i18n_->text(QStringLiteral("workspace.tabs.packaging"))};
}

int ShellController::workspaceTab() const {
  if (client_ && client_->openedWorkflow() == QLatin1String("tools"))
    return (page_ == kPagePackaging || page_ == kPageBuild) ? 1 : 0;
  if (page_ == kPagePackaging || page_ == kPageBuild) return 2;
  return page_ == kPageLand || page_ == kPageAir ? 1 : 0;
}

void ShellController::selectWorkspaceTab(int index) {
  if (!workspaceTabsVisible() || packing_navigation_) return;
  const bool tools = client_->openedWorkflow() == QLatin1String("tools");
  if (tools) {
    if (index == 0) setPage(kPageTools);
    else if (index == 1) setPage(kPageBuild);
    return;
  }
  if (index == 0) showProjectOverview();
  else if (index == 1) showProduction();
  else if (index == 2) setPage(kPageBuild);
}

void ShellController::saveTrainingWorkflow(const QString& action, const QVariantMap& asrSettings) {
  if (!training_ || !annotate_ || training_->busy() || training_workflow_saving_) return;
  const QString project = client_->openedPath(), speaker = training_->currentSpeakerId(), version = training_->profileVersion();
  auto owner = [this, project, speaker, version]() {
    return client_->openedPath() == project && training_->currentSpeakerId() == speaker && training_->profileVersion() == version;
  };
  training_workflow_saving_ = true; workspace_error_.clear(); emit workspaceChanged();
  auto done = [this](bool ok, const QString& reason) {
    training_workflow_saving_ = false;
    if (!ok) workspace_error_ = reason;
    emit workspaceChanged();
  };
  annotate_->saveAsrSettingsForNavigation([this, action, owner, done, asrSettings](bool ok, const QString& error) {
    if (!ok) { done(false,error); return; }
    training_->saveDraftForNavigation([this, action, owner, done, asrSettings](bool saved, const QString& error) {
      if (!saved) { done(false,error); return; }
      training_->saveProfileForNavigation([this, action, owner, done, asrSettings](bool ready, const QString& error) {
        if (!ready || !owner()) { done(false,error); return; }
        done(true,{});
        if (action == QLatin1String("asr")) annotate_->runSavedAsr(asrSettings);
        else if (!action.isEmpty()) training_->submitTraining(action);
        else annotate_->reload();
      }, owner);
    }, owner);
  }, owner);
}

void ShellController::setToolsSettingsOpen(bool value) {
  if (tools_settings_open_ == value) return;
  tools_settings_open_ = value;
  emit workspaceChanged();
}

void ShellController::openWorkspaceExports() {
  if (audio_settings_) openLocalPath(audio_settings_->exportRoot());
}

bool ShellController::deferProductionText(std::function<void()> action) {
  if (page_ == kPageTools && client_ && client_->openedWorkflow() == QLatin1String("tools")) {
    auto* controller = client_->openedCategory() == QLatin1String("land") ? land_ : air_;
    return controller && controller->deferUntilTextSaved(std::move(action));
  }
  if (page_ != kPageAir && page_ != kPageLand && !patch_desk_active_) return false;
  if (infer_ && infer_->synthesisDirty()) {
    const QString project = client_->openedPath(), speaker = training_->currentSpeakerId();
    auto owner = [this, project, speaker] {
      return client_->openedPath() == project && training_->currentSpeakerId() == speaker;
    };
    infer_->saveSynthesisForNavigation([this, action = std::move(action)](bool ok, const QString& detail) {
      if (ok) {
        if (!deferProductionText(action)) action();
      }
      else failWorkspaceSwitch(detail);
    }, owner);
    return true;
  }
  auto* controller = productionController();
  return controller && controller->deferUntilTextSaved(std::move(action));
}

bool ShellController::deferCloseForProductionText() {
  return deferProductionText([this] { emit productionTextReadyToClose(); });
}

void ShellController::returnWorkspaceHome() {
  // Flush before the cover animation starts. A delayed coverDone must not
  // revive a navigation attempt whose text write already failed.
  if (exit_phase_ != ExitPhase::Idle || deferProductionText([this] { returnWorkspaceHome(); })) return;
  if (infer_ && (infer_->sessionReusable() || infer_->sessionWarming() || infer_->canRelease())) {
    lifecycle_error_.clear();
    resident_home_confirm_open_ = true;
    emit lifecycleChanged();
    emit residentHomeConfirmChanged();
    return;
  }
  fx_->requestPage(kPageHome);
}

void ShellController::keepResidentAndReturnHome() {
  if (resident_home_releasing_) return;
  resident_home_confirm_open_ = false;
  emit residentHomeConfirmChanged();
  fx_->requestPage(kPageHome);
}

void ShellController::releaseResidentAndReturnHome() {
  if (!client_ || resident_home_releasing_) return;
  const auto attempt = ++resident_home_attempt_;
  resident_home_session_id_.clear();
  infer_->setProductionPrewarmAllowed(false);
  resident_home_releasing_ = true;
  lifecycle_error_.clear();
  emit residentHomeConfirmChanged();
  emit lifecycleChanged();
  client_->flowRequest(QStringLiteral("flow.infer.release"), {},
      [this, attempt](bool ok, const QVariantMap& result, const QString& code, const QVariantMap& params) {
        if (!resident_home_releasing_ || attempt != resident_home_attempt_) return;
        if (ok && result.value(QStringLiteral("accepted")).toBool()) {
          const auto state = result.value(QStringLiteral("state")).toMap();
          resident_home_session_id_ = state.value(QStringLiteral("session_id")).toString();
          checkHomeRelease(state);
          return;
        }
        resident_home_releasing_ = false;
        const QString reason = ok ? result.value(QStringLiteral("reason")).toString() : code;
        lifecycle_error_ = reason == QLatin1String("session_busy") ? activeWorkSummary()
            : i18n_->message(reason, params);
        emit residentHomeConfirmChanged();
        emit lifecycleChanged();
      });
  QTimer::singleShot(10000, this, [this, attempt] {
    if (!resident_home_releasing_ || attempt != resident_home_attempt_) return;
    resident_home_releasing_ = false;
    lifecycle_error_ = i18n_->text(QStringLiteral("production.home.release_timeout"));
    emit residentHomeConfirmChanged();
    emit lifecycleChanged();
  });
}

void ShellController::checkHomeRelease(const QVariantMap& state) {
  if (state.value(QStringLiteral("session_id")).toString() != resident_home_session_id_
      || state.value(QStringLiteral("state")).toString() != QLatin1String("stopped")
      || !state.contains(QStringLiteral("live")) || state.value(QStringLiteral("live")).toBool()
      || state.value(QStringLiteral("pid")).toLongLong() > 0) return;
  resident_home_releasing_ = false;
  resident_home_confirm_open_ = false;
  emit residentHomeConfirmChanged();
  fx_->requestPage(kPageHome);
}

void ShellController::cancelResidentHome() {
  if (resident_home_releasing_) return;
  resident_home_confirm_open_ = false;
  emit residentHomeConfirmChanged();
}

void ShellController::requestApplicationExit() {
  if ((exit_phase_ != ExitPhase::Idle && !exitRetryable()) || !client_) return;
  ++exit_generation_;
  const QString token = QString::number(exit_generation_);
  exit_prepared_ = false;
  lifecycle_error_.clear();
  exit_reason_.clear();
  exit_phase_ = ExitPhase::Checking;
  infer_->setShutdownPending(true);
  // 任何类型的未保存编辑都要拦退出握手，不只剪辑。
  if (hasDirtyWork()) {
    exit_phase_ = ExitPhase::Confirming;
    exit_reason_ = QStringLiteral("dirty");
    emit exitDialogRequested();
  }
  emit lifecycleChanged();
  if (client_->serviceEnded()) {
    exit_prepared_ = true;
    if (!exitConfirmable()) commitApplicationExit();
    return;
  }
  client_->trainRequest(QStringLiteral("app.shutdown"), {{QStringLiteral("prepare"), true},
      {QStringLiteral("token"), token}}, [this, token](bool ok, const QVariantMap&, const QString& code, const QVariantMap& params) {
    if (!ok && token == QString::number(exit_generation_)) shutdownError(i18n_->message(code, params));
  });
  // A slow service should explain the wait. Fast idle shutdown opens no popup.
  QTimer::singleShot(10000, this, [this, token] {
    if (token != QString::number(exit_generation_) || exit_phase_ != ExitPhase::Checking) return;
    client_->trainRequest(QStringLiteral("app.shutdown.cancel"), {{QStringLiteral("token"), token}}, {});
    shutdownError(i18n_->text(QStringLiteral("shell.exit.no_reply")));
  });
  QTimer::singleShot(1500, this, [this, token] {
    if (token == QString::number(exit_generation_) &&
        (exit_phase_ == ExitPhase::Checking || exitCommitted())) emit exitDialogRequested();
  });
}

void ShellController::confirmApplicationExit() {
  if (!exitConfirmable()) return;
  exit_phase_ = ExitPhase::Waiting;
  infer_->setShutdownPending(true);
  emit lifecycleChanged();
  if (exit_prepared_) commitApplicationExit();
}

void ShellController::cancelApplicationExit() {
  if (exitCommitted()) return;
  const QString token = QString::number(exit_generation_);
  ++exit_generation_;
  if (exit_phase_ != ExitPhase::Idle && client_)
    client_->trainRequest(QStringLiteral("app.shutdown.cancel"), {{QStringLiteral("token"), token}}, {});
  exit_phase_ = ExitPhase::Idle;
  exit_reason_.clear();
  lifecycle_error_.clear();
  infer_->setShutdownPending(false);
  emit lifecycleChanged();
}

void ShellController::commitApplicationExit() {
  const QString token = QString::number(exit_generation_);
  exit_phase_ = ExitPhase::Releasing;
  infer_->setShutdownPending(true);
  emit lifecycleChanged();
  if (client_->serviceEnded()) {
    emit applicationReadyToQuit();
    return;
  }
  QTimer::singleShot(10000, this, [this, token] {
    if (!exitCommitted() || token != QString::number(exit_generation_)) return;
    lifecycle_error_ = i18n_->text(QStringLiteral("shell.exit.no_reply"));
    emit lifecycleChanged();
    emit exitDialogRequested();
  });
  client_->trainRequest(QStringLiteral("app.shutdown"), {{QStringLiteral("token"), token}},
      [this, token](bool ok, const QVariantMap&, const QString& code, const QVariantMap& params) {
        if (!ok && token == QString::number(exit_generation_)) shutdownError(i18n_->message(code, params));
      });
}

void ShellController::checkExitStatus() {
  if (!exitCommitted()) return;
  const QString token = QString::number(exit_generation_);
  client_->trainRequest(QStringLiteral("app.shutdown.status"), {{QStringLiteral("token"), token}},
      [this, token](bool ok, const QVariantMap& data, const QString& code, const QVariantMap& params) {
        if (token != QString::number(exit_generation_) || !exitCommitted()) return;
        if (!ok) {
          shutdownError(i18n_->message(code, params));
          return;
        } else {
          const QString phase = data.value(QStringLiteral("phase")).toString();
          if (phase == QLatin1String("idle")) {
            shutdownError(i18n_->text(QStringLiteral("shell.exit.no_reply")));
            return;
          }
          if (phase == QLatin1String("waiting")) {
            // The commit never reached the service. Retry the prepared token only.
            commitApplicationExit();
            return;
          }
          const QString reason = data.value(QStringLiteral("reason")).toString();
          lifecycle_error_ = i18n_->text(QStringLiteral("shell.exit.")
              + (reason.isEmpty() ? QStringLiteral("releasing") : reason));
        }
        emit lifecycleChanged();
      });
}

void ShellController::shutdownError(const QString& detail) {
  ++exit_generation_;
  exit_phase_ = ExitPhase::Failed;
  exit_reason_.clear();
  infer_->setShutdownPending(false);
  lifecycle_error_ = detail;
  emit lifecycleChanged();
  emit exitDialogRequested();
}

QString ShellController::exitStatus() const {
  if (exit_phase_ == ExitPhase::Idle || exitRetryable()) return {};
  if (exitCommitted()) return i18n_->text(QStringLiteral("shell.exit.releasing"));
  if (exit_reason_.isEmpty()) return i18n_->text(QStringLiteral("shell.exit.checking"));
  return i18n_->text(QStringLiteral("shell.exit.") + exit_reason_);
}

void ShellController::returnFromBusinessPage() {
  if (page_ == kPageHome) return;
  if (client_ && client_->patchProject() && canvasVisible()) { returnToPatch(); return; }
  if (page_ == kPageWorkspace && workspace_view_ == QLatin1String("tools_projects")) {
    showProjectWorkspace(QStringLiteral("tools"));
    return;
  }
  if (page_ == kPageVoiceTools
      || (page_ == kPageWorkspace && workspace_view_ == QLatin1String("recent"))) {
    returnWorkspaceHome();
  } else {
    showRecentProjects();
  }
}

void ShellController::openWorkspaceFolder(const QUrl& folder) {
  if (deferProductionText([this, folder] { openWorkspaceFolder(folder); }) || !client_) return;
  client_->openLocalProjectOverview(folder, workspace_workflow_);
}

void ShellController::openWorkspaceRecent(int row, const QString& workflow) {
  if (!client_ || workflow != workspace_workflow_) return;
  const QPersistentModelIndex index(client_->workspaceRecentIndex(row, workflow));
  if (!index.isValid()) return;
  auto open = [this, index, workflow] {
    if (index.isValid() && workflow == workspace_workflow_)
      client_->openWorkspaceRecent(index.row(), workflow);
  };
  if (!deferProductionText(open)) open();
}

void ShellController::beginWorkspaceProject(const QString& workflow) {
  if (!deferProductionText([this, workflow] { beginWorkspaceProject(workflow); }) && project_wizard_)
    project_wizard_->begin(workflow);
}

void ShellController::cancelPackagingNavigation() {
  if (!packing_navigation_) return;
  packing_navigation_ = packing_waiting_text_ = packing_waiting_settings_ = false;
  packing_settings_attempted_ = packing_load_attempted_ = false;
  emit workspaceChanged();
}

void ShellController::failWorkspaceSwitch(const QString& detail) {
  cancelPackagingNavigation();
  workspace_error_ = i18n_ ? i18n_->text(QStringLiteral("workspace.navigation.save_failed"))
                          : QStringLiteral("Changes could not be saved. The current page and draft have been kept.");
  if (!detail.isEmpty()) workspace_error_ += QLatin1Char('\n') + detail;
  if (migration_preparing_) {
    migration_preparing_ = false;
    ++migration_generation_;
    tools_->migrationPreparationFailed(workspace_error_);
  }
  emit workspaceChanged();
}

void ShellController::beginPackagingNavigation() {
  if (!client_ || client_->openedPath().isEmpty() || packing_navigation_) return;
  packing_navigation_ = true;
  packing_waiting_text_ = packing_waiting_settings_ = false;
  packing_settings_attempted_ = packing_load_attempted_ = false;
  packing_project_id_ = client_->openedProjectId();
  packing_project_path_ = client_->openedPath();
  packing_language_ = productionController() ? productionController()->language() : QString();
  workspace_error_.clear();
  emit workspaceChanged();
  advancePackagingNavigation();
}

void ShellController::advancePackagingNavigation() {
  if (!packing_navigation_ || packing_advancing_) return;
  if (migration_preparing_ && migration_cancel_requested_
      && !packing_waiting_text_ && !audio_settings_->saving()) {
    finishMigrationPreparationCancel();
    return;
  }
  if (!client_ || client_->openedProjectId() != packing_project_id_
      || client_->openedPath() != packing_project_path_
      || (client_->openedCategory() == QLatin1String("air")
          && productionController()->language() != packing_language_)) {
    cancelPackagingNavigation();
    return;
  }
  packing_advancing_ = true;
  LandController* production = productionController();
  if (production && (packing_waiting_text_ || production->textWritePending() || production->hasUnsavedText())) {
    packing_waiting_text_ = true;
    if (!production->textWritePending()) production->saveText();
    const bool pending = production->textWritePending();
    packing_advancing_ = false;
    if (!pending && packing_navigation_) failWorkspaceSwitch(production->errorLabel());
    return;
  }
  if (audio_settings_ && (!migration_preparing_ || audio_settings_->loaded()
                         || audio_settings_->loading() || audio_settings_->dirty())) {
    packing_waiting_settings_ = true;
    if (audio_settings_->loading() || audio_settings_->saving()) {
      packing_settings_attempted_ = audio_settings_->saving();
      packing_advancing_ = false;
      return;
    }
    if (packing_settings_attempted_ && !audio_settings_->errorLabel().isEmpty()) {
      packing_advancing_ = false;
      failWorkspaceSwitch(audio_settings_->errorLabel());
      return;
    }
    if (!audio_settings_->loaded()) {
      if (packing_load_attempted_) {
        packing_advancing_ = false;
        failWorkspaceSwitch(audio_settings_->errorLabel());
        return;
      }
      packing_load_attempted_ = true;
      audio_settings_->reload();
      const bool loading = audio_settings_->loading();
      packing_advancing_ = false;
      if (!loading) failWorkspaceSwitch(audio_settings_->errorLabel());
      return;
    }
    if (audio_settings_->dirty()) {
      packing_settings_attempted_ = true;
      audio_settings_->saveNow();
      const bool saving = audio_settings_->saving();
      packing_advancing_ = false;
      if (!saving) failWorkspaceSwitch(audio_settings_->errorLabel());
      return;
    }
  }
  if (!migration_preparing_ && client_->openedCategory() == QLatin1String("air")
      && !pack_->setProjectLanguage(packing_language_)) {
    packing_advancing_ = false;
    failWorkspaceSwitch(pack_->errorLabel());
    return;
  }
  packing_advancing_ = false;
  cancelPackagingNavigation();
  if (production && production->hasAudio()) production->player()->stop();
  if (migration_preparing_) {
    completeMigrationPreparation();
    return;
  }
  applyPage(packaging_target_page_);
}

void ShellController::requestProjectMigration(bool recovery) {
  if (!client_ || (!recovery && client_->openedPath().isEmpty())
      || migration_preparing_ || tools_->migrationRunning()) return;
  if (!client_->openedPath().isEmpty()) tools_->migrationChooseSource(QUrl::fromLocalFile(client_->openedPath()));
  emit migrationOpenRequested(client_->openedPath(), recovery);
}

bool ShellController::migrationOwnerCurrent(quint64 generation) const {
  return migration_preparing_ && generation == migration_generation_ && client_
      && client_->openedProjectId() == migration_project_id_
      && client_->openedPath() == migration_project_path_
      && training_->currentSpeakerId() == migration_speaker_id_;
}

void ShellController::beginMigrationPreparation(const QString& source) {
  if (migration_preparing_) return;
  emit migrationOpenRequested(source, false);
  if ((annotate_->editor() && annotate_->editor()->active())
      || infer_->referenceManager()->active() || author_->windowHost()->active()
      || (productionController() && productionController()->selectionLocked())) {
    tools_->migrationPreparationFailed(i18n_->text(QStringLiteral("project.migration.finish_editor")));
    return;
  }
  if (!migration_review_active_) migration_return_page_ = page_;
  migration_project_id_ = client_->openedProjectId();
  migration_project_path_ = client_->openedPath();
  migration_speaker_id_ = training_->currentSpeakerId();
  migration_preparing_ = true;
  migration_cancel_requested_ = false;
  ++migration_generation_;
  workspace_error_.clear();
  emit workspaceChanged();
  advanceMigrationPreparation(0);
}

void ShellController::advanceMigrationPreparation(int stage) {
  const quint64 generation = migration_generation_;
  auto owner = [this, generation] { return migrationOwnerCurrent(generation); };
  if (!owner()) {
    failWorkspaceSwitch(i18n_->text(QStringLiteral("navigation.context_changed")));
    return;
  }
  auto saved = [this, generation, stage](bool ok, const QString& detail) {
    if (!migrationOwnerCurrent(generation)) {
      if (migration_preparing_) failWorkspaceSwitch(i18n_->text(QStringLiteral("navigation.context_changed")));
      return;
    }
    if (migration_cancel_requested_) { finishMigrationPreparationCancel(); return; }
    if (!ok) { failWorkspaceSwitch(detail); return; }
    advanceMigrationPreparation(stage + 1);
  };
  if (stage == 5) {
    if (client_->openedPath().isEmpty()) completeMigrationPreparation();
    else beginPackagingNavigation();
    return;
  }
  saveStage(stage, saved, owner);
}

void ShellController::saveStage(int stage, TrainingController::SaveReply saved,
                                TrainingController::NavigationOwnerCheck owner) {
  switch (stage) {
    case 0: annotate_->saveDraftTextForNavigation(saved, owner); break;
    case 1: annotate_->saveAsrSettingsForNavigation(saved, owner); break;
    case 2: training_->saveDraftForNavigation(saved, owner); break;
    case 3: training_->saveProfileForNavigation(saved, owner); break;
    case 4: infer_->saveSynthesisForNavigation(saved, owner); break;
  }
}

void ShellController::completeMigrationPreparation() {
  migration_preparing_ = false;
  migration_review_active_ = true;
  workspace_view_ = QStringLiteral("recent");
  applyPage(kPageWorkspace);
  emit workspaceChanged();
  tools_->continueMigrationAfterPreparation();
}

void ShellController::finishMigrationPreparationCancel() {
  ++migration_generation_;
  migration_preparing_ = false;
  migration_cancel_requested_ = false;
  cancelPackagingNavigation();
  tools_->migrationPreparationCancelFinished();
  emit workspaceChanged();
}

void ShellController::finishMigrationDialog() {
  if (migration_preparing_) { tools_->migrationCancel(); return; }
  if (tools_->migrationRunning()) { tools_->migrationCancel(); return; }
  ++migration_generation_;
  migration_preparing_ = false;
  const bool was_reviewing = migration_review_active_;
  migration_review_active_ = false;
  cancelPackagingNavigation();
  if (was_reviewing && tools_->migrationPhase() != QLatin1String("published_index_pending"))
    applyPage(migration_return_page_);
  emit workspaceChanged();
}

void ShellController::openClassicTool(const QString& tool) { openTool(tool); }

void ShellController::openMigrationTool(const QString& path) {
  const QString target = path.trimmed();
  // 带目录时先填进向导；路径无效不入参（迁移面板自己还会校验一次）。
  if (tools_ && !target.isEmpty() && QFileInfo(target).isDir()) {
    tools_->migrationChooseSource(QUrl::fromLocalFile(target));
  }
  openTool(QStringLiteral("migrate"));
}

void ShellController::applyUiLanguage(const QString& language) {
  if (!i18n_ || !I18nCatalog::isSupportedLanguage(language)) return;
  i18n_->applyLanguage(language);  // languageChanged → QML 绑定与 C++ 监听者刷新
  apply_ui_font_chain(language);   // ja：Yu Gothic UI/Meiryo 紧随数字族（禁字体嗅探）
  if (client_) client_->saveUiLanguage(language);
}

QString ShellController::uiLanguage() const {
  return i18n_ ? i18n_->language() : QStringLiteral("zh_CN");
}

void ShellController::setPage(int page) {
  if (page == kPageVoiceTools && showPreviewNotice()) return;
  if (migration_preparing_ || migration_review_active_) return;
  // Page 1 is retained as a legacy navigation ID, never as a second ASR page.
  if (page == kPageAnnotate) {
    if (patch_desk_active_) openPatchWorkflow();
    else if (client_ && client_->openedWorkflow() == QLatin1String("tools")
             && !client_->openedPath().isEmpty()) setPage(kPageTools);
    else if (client_ && !client_->openedPath().isEmpty()) showProjectOverview();
    else showRecentProjects();
    return;
  }
  if (client_ && client_->openedWorkflow() == QLatin1String("tools")
      && (page == kPageLand || page == kPageAir)) page = kPageTools;
  if (page < 0 || page >= kPageCount || page == page_) return;
  // A training visit keeps the update project's current row and draft alive.
  const bool visitingTraining = patch_desk_active_ && page >= kPageDataset && page <= kPageInfer;
  if (!visitingTraining && deferProductionText([this, page] { setPage(page); })) return;
  if (page != kPagePackaging && page != kPageBuild) cancelPackagingNavigation();
  // 打包族内部不需要重新走项目/设置切换：直接切页，避免异步导航
  const bool from_packaging = page_ == kPagePackaging || page_ == kPageBuild;
  const bool to_packaging = page == kPagePackaging || page == kPageBuild;
  if (from_packaging && to_packaging) {
    applyPage(page);
    return;
  }
  if (to_packaging) packaging_target_page_ = page;
  // 离开工具台时若裁剪面板还有未导出的编辑：先挂起这次跳转，同窗弹确认。
  if (page_ == kPageVoiceTools && clip_ && clip_->dirty()) {
    pending_page_ = page;
    if (!leave_confirm_open_) {
      leave_confirm_open_ = true;
      emit leaveConfirmChanged();
    }
    return;
  }
  if (page == kPagePackaging || page == kPageBuild) beginPackagingNavigation();
  else applyPage(page);
}

void ShellController::applyPage(int page) {
  if (page == kPageInfer && !workspace_error_.isEmpty()) {
    workspace_error_.clear();
    emit workspaceChanged();
  }
  if (production_entry_pending_ && page != page_) {
    ++production_entry_generation_;
    production_entry_pending_ = false;
    emit workspaceChanged();
  }
  page_ = page;
  if (page_ == kPageDataset) dataset_loaded_ = true;
  if (page_ == kPageTraining) training_loaded_ = true;
  if (page_ == kPageInfer) infer_loaded_ = true;
  if (page_ == kPageTools) tools_loaded_ = true;
  if (page_ == kPageVoiceTools) voice_tools_loaded_ = true;
  if (page_ == kPageLand) land_loaded_ = true;
  if (page_ == kPageAir) air_loaded_ = true;
  if (page_ == kPageWorkspace) workspace_loaded_ = true;
  if (page_ == kPagePackaging || page_ == kPageBuild) packaging_loaded_ = true;
  applyPageState();
  emit pageChanged();
}

void ShellController::confirmLeave() {
  if (!leave_confirm_open_) return;
  leave_confirm_open_ = false;
  const int target = pending_page_;
  pending_page_ = -1;
  emit leaveConfirmChanged();
  if (target == kPagePackaging || target == kPageBuild) beginPackagingNavigation();
  else if (target >= 0) applyPage(target);
}

void ShellController::cancelLeave() {
  if (!leave_confirm_open_) return;
  leave_confirm_open_ = false;
  pending_page_ = -1;
  emit leaveConfirmChanged();
}

void ShellController::setFailurePreview(bool value) {
  if (failure_preview_ == value) return;
  failure_preview_ = value;
  emit failurePreviewChanged();
}

void ShellController::applyPageState() {
  // 惰性接管：离开落地页才需要音频会话（01/04 的参考与播放共用）；
  // 回落地页只暂停播放，不销毁页面状态。
  if (audio_) audio_->setActive(page_ != kPageHome && page_ != kPageWorkspace
                                && page_ != kPageVoiceTools);
  updatePackActivation();
  const bool canvas = canvasVisible();
  const bool workflow = page_ == kPageDataset || page_ == kPageTraining;
  if (!canvas && !canvas_speaker_.isEmpty()) {
    canvas_speaker_.clear();
    emit canvasSpeakerChanged();
  }
  if (annotate_) {
    const bool active = workflow || (canvas && canvasSpeakerReady());
    if (!active) annotate_->setActive(false);
    annotate_->setCanvasMode(canvas);
    if (active) annotate_->setActive(true);
  }
  if (dataset_) dataset_->setActive(workflow || (canvas && canvasSpeakerReady()));
  if (training_) training_->setActive(workflow || canvas);
  const bool patch = patch_desk_active_ && page_ == kPageWorkspace && client_ && client_->patchProject();
  if (infer_) {
    const bool production = (page_ == kPageAir || page_ == kPageLand || patch)
        && client_ && client_->openedWorkflow() != QLatin1String("tools");
    infer_->setProductionMode(production);
    infer_->setActive(page_ == kPageInfer || production || (canvasSpeakerReady() && canvas_audition_active_));
  }
  if (canvas) bindCanvasSpeaker();
  const bool tools_production = client_ && client_->openedWorkflow() == QLatin1String("tools") && page_ == kPageTools;
  if (audio_desk_) audio_desk_->setProductionActive(tools_production || page_ == kPageLand || page_ == kPageAir);
  if (land_) land_->setActive(page_ == kPageLand || ((tools_production || patch) && client_->openedCategory() == QLatin1String("land")));
  if (air_) air_->setActive(page_ == kPageAir || ((tools_production || patch) && client_->openedCategory() == QLatin1String("air")));
  // 失败态预览只描述当前页；换页即撤销上一页的演示态（GUIDE §9.1）。
  if (failure_preview_) emit failurePreviewChanged();
}

}  // namespace vocalis::app
