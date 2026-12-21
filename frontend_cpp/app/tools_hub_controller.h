// 工具枢纽控制器（2026-11-04）：工具台页六个工具的选中签与数据面。
//
// 六个工具（视频裁剪 / 音频工具台 / 手动调整 / 工具包管理 / 组件安装器 / 迁移项目）
// 从 Widgets 独立窗口收敛进主窗口后，QML 只做绑定：
// - 选中签是唯一真值，首页弹窗、经典工具卡、Shell 的三个旧入口都调 selectToolAt/Id；
// - 三个列表模型（工具包 / 手动失败 / 裁剪素材）由 tools.* 只读投影填充；
// - 迁移向导的预检与执行都在服务侧作业线程里跑，进度经 `tools.migration.state`
//   事件回来，这里只保存投影——QML 不订阅事件、不算进度。
// 组件安装器面板复用 ComponentsController（`components.overview`），本控制器不重复。
#pragma once

#include <QAbstractListModel>
#include <QObject>
#include <QString>
#include <QStringList>
#include <QUrl>
#include <QVector>
#include <QHash>
#include <QVariantList>

#include "app/service_client.h"
#include "app/playback_controller.h"

namespace vocalis::app {

class I18nCatalog;

class ToolsHubController : public QObject {
  Q_OBJECT
  Q_PROPERTY(int toolIndex READ toolIndex WRITE setToolIndex NOTIFY stateChanged)
  Q_PROPERTY(int toolCount READ toolCount CONSTANT)
  Q_PROPERTY(PlaybackController* patchPlayer READ patchPlayer CONSTANT)




  // 迁移向导：phase ∈ idle/planning/planned/executing/done/failed/cancelled。
  Q_PROPERTY(QString migrationPhase READ migrationPhase NOTIFY stateChanged)
  Q_PROPERTY(QString migrationSource READ migrationSource NOTIFY stateChanged)
  Q_PROPERTY(QString migrationDestination READ migrationDestination NOTIFY stateChanged)
  Q_PROPERTY(QString migrationMode READ migrationMode NOTIFY stateChanged)
  Q_PROPERTY(QString migrationSummaryText READ migrationSummaryText NOTIFY stateChanged)
  Q_PROPERTY(QString migrationStage READ migrationStage NOTIFY stateChanged)
  Q_PROPERTY(double migrationProgress READ migrationProgress NOTIFY stateChanged)
  Q_PROPERTY(QString migrationError READ migrationError NOTIFY stateChanged)
  Q_PROPERTY(QStringList migrationDiagnostics READ migrationDiagnostics NOTIFY stateChanged)
  Q_PROPERTY(bool migrationRunning READ migrationRunning NOTIFY stateChanged)
  Q_PROPERTY(bool migrationCanExecute READ migrationCanExecute NOTIFY stateChanged)
  Q_PROPERTY(QString migrationRequestedDestination READ migrationRequestedDestination WRITE setMigrationRequestedDestination NOTIFY stateChanged)
  Q_PROPERTY(QString migrationRecordPath READ migrationRecordPath NOTIFY stateChanged)
  Q_PROPERTY(QString migrationBackup READ migrationBackup NOTIFY stateChanged)
  Q_PROPERTY(bool migrationConfirmationVisible READ migrationConfirmationVisible NOTIFY stateChanged)
  Q_PROPERTY(QString migrationConfirmationText READ migrationConfirmationText NOTIFY stateChanged)
  Q_PROPERTY(QStringList migrationDetailKinds READ migrationDetailKinds NOTIFY stateChanged)
  Q_PROPERTY(QStringList migrationDetailLabels READ migrationDetailLabels NOTIFY stateChanged)
  Q_PROPERTY(int migrationDetailIndex READ migrationDetailIndex NOTIFY stateChanged)
  Q_PROPERTY(QStringList migrationDetailLines READ migrationDetailLines NOTIFY stateChanged)
  Q_PROPERTY(QString migrationDetailSummary READ migrationDetailSummary NOTIFY stateChanged)
  Q_PROPERTY(bool migrationDetailsLoading READ migrationDetailsLoading NOTIFY stateChanged)
  Q_PROPERTY(bool migrationDetailsPrevious READ migrationDetailsPrevious NOTIFY stateChanged)
  Q_PROPERTY(bool migrationDetailsNext READ migrationDetailsNext NOTIFY stateChanged)

 public:
  ToolsHubController(ServiceClient* client, I18nCatalog* i18n, QObject* parent = nullptr);

  //: 与 QML 的页签顺序一致，也用于 Shell 的三个旧入口。
  enum Tool { ToolClip = 0, ToolAudio, ToolManual, ToolPackages, ToolInstaller, ToolMigrate,
              ToolCount };

  int toolIndex() const { return tool_index_; }
  int toolCount() const { return ToolCount; }




  QString migrationPhase() const { return migration_phase_; }
  QString migrationSource() const { return migration_source_; }
  QString migrationDestination() const { return migration_destination_; }
  QString migrationMode() const { return migration_mode_; }
  QString migrationSummaryText() const;
  QString migrationStage() const;
  double migrationProgress() const { return migration_progress_; }
  QString migrationError() const;
  QStringList migrationDiagnostics() const { return migration_diagnostics_; }
  bool migrationRunning() const;
  bool migrationCanExecute() const;
  QString migrationRequestedDestination() const { return migration_requested_destination_; }
  QString migrationRecordPath() const { return migration_record_path_; }
  QString migrationBackup() const { return migration_backup_; }
  bool migrationConfirmationVisible() const { return !migration_confirmation_.isEmpty(); }
  QString migrationConfirmationText() const;
  QStringList migrationDetailKinds() const;
  QStringList migrationDetailLabels() const;
  int migrationDetailIndex() const;
  QStringList migrationDetailLines() const;
  QString migrationDetailSummary() const;
  bool migrationDetailsLoading() const { return migration_details_loading_; }
  bool migrationDetailsPrevious() const { return !migration_details_loading_ && migration_detail_offset_ > 0; }
  bool migrationDetailsNext() const { return !migration_details_loading_ && migration_detail_offset_ + migration_detail_rows_.size() < migration_detail_total_; }

  void setToolIndex(int index);
  // 旧入口（clip/audio/export/packages/installer/migrate）→ 签；未知键回 -1。
  static int toolIndexForId(const QString& id);
  Q_INVOKABLE void selectTool(int index);
  Q_INVOKABLE void selectToolId(const QString& id);
  // 切到某个签时按需拉一次数据（已加载过就不重复请求）。
  Q_INVOKABLE void loadTool(int index);

  Q_INVOKABLE void migrationChooseSource(const QUrl& url);
  Q_INVOKABLE void migrationOpenProject(const QString& source, const QString& recoveryRecord = {});
  Q_INVOKABLE void migrationChooseDestination(const QUrl& url);
  Q_INVOKABLE void migrationChooseRecord(const QUrl& url);
  void setMigrationRequestedDestination(const QString& path);
  Q_INVOKABLE void migrationPlan(const QString& mode);
  Q_INVOKABLE void migrationExecute();
  Q_INVOKABLE void migrationConfirm(bool confirmed);
  Q_INVOKABLE void migrationResume();
  Q_INVOKABLE void migrationRecover();
  Q_INVOKABLE void migrationRollbackReview();
  Q_INVOKABLE void migrationSelectDetails(int index);
  Q_INVOKABLE void migrationDetailsPage(int direction);
  Q_INVOKABLE void migrationCancel();
  Q_INVOKABLE void migrationReset();
  void continueMigrationAfterPreparation();
  void migrationPreparationFailed(const QString& detail);
  void migrationPreparationCancelFinished();

  // 测试钩子：直接应用一份投影/事件（不起 IPC）。
  void applyMigrationState(const QVariantMap& payload);
  PlaybackController* patchPlayer() { return &patch_player_; }
  Q_INVOKABLE void patchRequest(const QString& operation, const QVariantMap& payload);
  Q_INVOKABLE QString patchLocalPath(const QUrl& url) const { return url.toLocalFile(); }

 signals:
  void stateChanged();
  //: 选中签变化（工具台页据此把枢纽滚回视口顶部；不掺数据刷新）。
  void toolIndexChanged();
  void migrationPreparationRequested(QString source);
  void migrationPreparationCancelled();
  void migrationConfirmationRequested();
  void patchState(const QVariantMap& state);

 private:
  void requestMigrationState();
  void setMigrationFailure(const QString& code, const QVariantMap& params);
  QString errorLabel(const QString& code, const QString& detail) const;
  QString sizeLabel(qint64 bytes) const;
  void prepareMigration(const QString& operation, const QVariantMap& payload);
  void sendMigration(const QString& operation, const QVariantMap& payload);
  void loadMigrationDetails(const QString& kind, int offset);
  void clearMigrationDetails();

  ServiceClient* client_ = nullptr;
  PlaybackController patch_player_;
  I18nCatalog* i18n_ = nullptr;
  int tool_index_ = ToolClip;




  QString migration_phase_ = QStringLiteral("idle");
  QString migration_source_;
  QString migration_destination_;
  QString migration_mode_;
  int migration_file_count_ = 0;
  qint64 migration_total_bytes_ = 0;
  int migration_blocking_ = 0;
  QString migration_stage_;
  double migration_progress_ = 0.0;
  QString migration_error_code_;
  QString migration_error_detail_;
  QStringList migration_diagnostics_;
  QString migration_requested_destination_, migration_record_path_, migration_backup_;
  QString migration_plan_sha_, migration_id_, migration_confirmation_;
  QString migration_pending_op_, migration_detail_kind_ = QStringLiteral("files");
  QVariantMap migration_pending_payload_, migration_difference_counts_;
  QHash<QString, QVariantMap> migration_detail_pages_;
  QVariantList migration_detail_rows_;
  int migration_detail_offset_ = 0, migration_detail_total_ = 0;
  quint64 migration_generation_ = 0;
  bool migration_details_loading_ = false, migration_follow_result_ = false;
};

}  // namespace vocalis::app
