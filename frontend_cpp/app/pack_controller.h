// 校对打包控制器（M4 B5）：`pack.*` 快照投影 + 面板动作 + 确认弹窗状态。
//
// 分工（docs/frontend_qml.md §3 零逻辑纪律）：
// - QML 只绑定**已渲染好的字符串**与布尔门；一切拼接/换算/状态映射在这里做；
// - 服务是唯一状态来源：快照（`pack.state` 事件 + 各 op 的 rep）整体覆盖本地投影，
//   不做增量合并（少一处分叉）；
// - 确认弹窗（素材同步 / 空战分配）也由这里驱动：预览收尾后置 confirm 状态，
//   QML 渲染当前确认选项，选择回传给控制器。
//
// 惰性接管与音频页同口径：Shell 只在页面首次可见时 `setActive(true)`；已应用键 =
// 打开项目路径 + projectOpened 代际；不可见时收到 projectOpened 只登记失效。
#pragma once

#include <QObject>
#include <QString>
#include <QStringList>
#include <QTimer>
#include <QVariantMap>

#include <functional>

#include "app/pack_issue_model.h"

namespace vocalis::app {

class I18nCatalog;
class ServiceClient;

class PackController : public QObject {
  Q_OBJECT
  Q_PROPERTY(PackIssueModel* issues READ issues CONSTANT)
  Q_PROPERTY(bool hasProject READ hasProject NOTIFY sessionChanged)
  Q_PROPERTY(QString projectName READ projectName NOTIFY sessionChanged)
  Q_PROPERTY(bool distributionApplicable READ distributionApplicable NOTIFY sessionChanged)
  Q_PROPERTY(bool airProject READ airProject NOTIFY sessionChanged)
  Q_PROPERTY(bool canPreviewDistribution READ canPreviewDistribution NOTIFY stateChanged)
  Q_PROPERTY(bool externalAvailable READ externalAvailable NOTIFY stateChanged)
  Q_PROPERTY(bool canPreviewExternal READ canPreviewExternal NOTIFY stateChanged)
  Q_PROPERTY(QString fmodProjectPath READ fmodProjectPath NOTIFY stateChanged)
  Q_PROPERTY(QString allOutputPath READ allOutputPath NOTIFY stateChanged)
  Q_PROPERTY(QString publishedOutputPath READ publishedOutputPath NOTIFY stateChanged)
  Q_PROPERTY(QString bankDirectory READ bankDirectory NOTIFY stateChanged)
  Q_PROPERTY(bool rwrNoLoopAvailable READ rwrNoLoopAvailable NOTIFY stateChanged)
  Q_PROPERTY(QString rwrNoLoopReason READ rwrNoLoopReason NOTIFY stateChanged)
  Q_PROPERTY(bool buildSucceeded READ buildSucceeded NOTIFY stateChanged)
  Q_PROPERTY(QVariantMap lastBuild READ lastBuild NOTIFY stateChanged)
  Q_PROPERTY(QString fmodOutputsText READ fmodOutputsText NOTIFY stateChanged)
  Q_PROPERTY(QVariantList completedBankCandidates READ completedBankCandidates NOTIFY stateChanged)

  Q_PROPERTY(bool issueRowsBusy READ issueRowsBusy NOTIFY rowsChanged)
  Q_PROPERTY(QString issueRowsError READ issueRowsError NOTIFY rowsChanged)
  Q_PROPERTY(int auditModeIndex READ auditModeIndex NOTIFY rowsChanged)
  Q_PROPERTY(QStringList auditSectionOptions READ auditSectionOptions NOTIFY rowsChanged)
  Q_PROPERTY(QStringList auditCategoryOptions READ auditCategoryOptions NOTIFY rowsChanged)
  Q_PROPERTY(int auditSectionIndex READ auditSectionIndex NOTIFY rowsChanged)
  Q_PROPERTY(int auditCategoryIndex READ auditCategoryIndex NOTIFY rowsChanged)
  Q_PROPERTY(QString issuePageText READ issuePageText NOTIFY rowsChanged)
  Q_PROPERTY(bool issueCanPrev READ issueCanPrev NOTIFY rowsChanged)
  Q_PROPERTY(bool issueCanNext READ issueCanNext NOTIFY rowsChanged)
  Q_PROPERTY(int selectedIssue READ selectedIssue NOTIFY rowsChanged)
  Q_PROPERTY(QString selectedIssueDetails READ selectedIssueDetails NOTIFY rowsChanged)
  Q_PROPERTY(bool canOpenSelectedIssue READ canOpenSelectedIssue NOTIFY rowsChanged)

  Q_PROPERTY(QString stepsText READ stepsText NOTIFY stateChanged)
  Q_PROPERTY(QString auditTitleText READ auditTitleText NOTIFY stateChanged)
  Q_PROPERTY(QString distributionTitleText READ distributionTitleText NOTIFY stateChanged)
  Q_PROPERTY(QString fmodTitleText READ fmodTitleText NOTIFY stateChanged)
  Q_PROPERTY(QString platformLabelText READ platformLabelText NOTIFY stateChanged)
  Q_PROPERTY(QString syncButtonText READ syncButtonText NOTIFY stateChanged)
  Q_PROPERTY(QString logEmptyText READ logEmptyText NOTIFY stateChanged)
  Q_PROPERTY(QString auditStateText READ auditStateText NOTIFY stateChanged)
  Q_PROPERTY(QString auditStatus READ auditStatus NOTIFY stateChanged)
  Q_PROPERTY(QString auditSummaryText READ auditSummaryText NOTIFY stateChanged)
  Q_PROPERTY(QString auditNoteText READ auditNoteText NOTIFY stateChanged)
  Q_PROPERTY(QString auditButtonText READ auditButtonText NOTIFY stateChanged)
  Q_PROPERTY(QString auditIssueText READ auditIssueText NOTIFY stateChanged)
  Q_PROPERTY(int issueListHeight READ issueListHeight NOTIFY stateChanged)

  Q_PROPERTY(QString distributionStateText READ distributionStateText NOTIFY stateChanged)
  Q_PROPERTY(QString distributionButtonText READ distributionButtonText NOTIFY stateChanged)

  Q_PROPERTY(QString executableText READ executableText NOTIFY stateChanged)
  Q_PROPERTY(QString versionText READ versionText NOTIFY stateChanged)
  Q_PROPERTY(QString projectText READ projectText NOTIFY stateChanged)
  Q_PROPERTY(QString assetsText READ assetsText NOTIFY stateChanged)
  Q_PROPERTY(QVariantList landAssetWarningPaths READ landAssetWarningPaths NOTIFY stateChanged)
  Q_PROPERTY(QString landAssetWarningText READ landAssetWarningText NOTIFY stateChanged)
  Q_PROPERTY(QString landAssetBuildText READ landAssetBuildText NOTIFY stateChanged)
  Q_PROPERTY(QString landAssetReportPath READ landAssetReportPath NOTIFY stateChanged)
  Q_PROPERTY(QString fmodMessageText READ fmodMessageText NOTIFY stateChanged)
  Q_PROPERTY(QString debugHintText READ debugHintText NOTIFY stateChanged)
  Q_PROPERTY(QString buildHintText READ buildHintText NOTIFY stateChanged)
  Q_PROPERTY(QStringList platformOptions READ platformOptions NOTIFY stateChanged)
  Q_PROPERTY(int platformIndex READ platformIndex NOTIFY stateChanged)
  Q_PROPERTY(QString buildButtonText READ buildButtonText NOTIFY stateChanged)
  Q_PROPERTY(QString chooseButtonText READ chooseButtonText NOTIFY stateChanged)
  Q_PROPERTY(QString fsproFilter READ fsproFilter NOTIFY stateChanged)
  Q_PROPERTY(QString debugButtonText READ debugButtonText NOTIFY stateChanged)
  Q_PROPERTY(QString logTitleText READ logTitleText NOTIFY stateChanged)
  Q_PROPERTY(QString emptyHintText READ emptyHintText NOTIFY stateChanged)

  // 校对打包页视觉层：页内的「读数条」与「字段行」
  Q_PROPERTY(QVariantList auditStats READ auditStats NOTIFY stateChanged)
  Q_PROPERTY(QVariantList distributionStats READ distributionStats NOTIFY stateChanged)
  Q_PROPERTY(QString distributionNoteText READ distributionNoteText NOTIFY stateChanged)
  Q_PROPERTY(QVariantList assetsStats READ assetsStats NOTIFY stateChanged)
  Q_PROPERTY(double auditProgress READ auditProgress NOTIFY stateChanged)
  Q_PROPERTY(QString auditBadgeText READ auditBadgeText NOTIFY stateChanged)
  Q_PROPERTY(QString auditLeadText READ auditLeadText NOTIFY stateChanged)
  Q_PROPERTY(QString auditBoundaryText READ auditBoundaryText NOTIFY stateChanged)
  Q_PROPERTY(QString fmodExecutableValue READ fmodExecutableValue NOTIFY stateChanged)
  Q_PROPERTY(QString fmodVersionValue READ fmodVersionValue NOTIFY stateChanged)
  Q_PROPERTY(QString fmodProjectValue READ fmodProjectValue NOTIFY stateChanged)
  Q_PROPERTY(QString buildTargetValue READ buildTargetValue NOTIFY stateChanged)

  Q_PROPERTY(bool busy READ busy NOTIFY jobChanged)
  Q_PROPERTY(bool building READ building NOTIFY jobChanged)
  Q_PROPERTY(QString jobText READ jobText NOTIFY jobChanged)
  Q_PROPERTY(int jobDone READ jobDone NOTIFY jobChanged)
  Q_PROPERTY(int jobTotal READ jobTotal NOTIFY jobChanged)
  Q_PROPERTY(bool canAudit READ canAudit NOTIFY stateChanged)
  Q_PROPERTY(bool canBuild READ canBuild NOTIFY stateChanged)
  Q_PROPERTY(QVariantMap groupGains READ groupGains NOTIFY stateChanged)
  Q_PROPERTY(int killCount READ killCount NOTIFY stateChanged)
  Q_PROPERTY(bool savingGain READ savingGain NOTIFY stateChanged)
  Q_PROPERTY(bool canSync READ canSync NOTIFY stateChanged)
  Q_PROPERTY(bool canDebug READ canDebug NOTIFY stateChanged)
  Q_PROPERTY(bool canChooseProject READ canChooseProject NOTIFY stateChanged)
  Q_PROPERTY(QString blockerText READ blockerText NOTIFY stateChanged)
  Q_PROPERTY(QString logText READ logText NOTIFY logChanged)

  Q_PROPERTY(QString errorLabel READ errorLabel NOTIFY stateChanged)
  Q_PROPERTY(QString errorDetail READ errorDetail NOTIFY stateChanged)

  Q_PROPERTY(bool confirmVisible READ confirmVisible NOTIFY confirmChanged)
  Q_PROPERTY(bool confirmIsLandMissing READ confirmIsLandMissing NOTIFY confirmChanged)
  Q_PROPERTY(QString confirmTitle READ confirmTitle NOTIFY confirmChanged)
  Q_PROPERTY(QString confirmText READ confirmText NOTIFY confirmChanged)
  Q_PROPERTY(QString confirmSummary READ confirmSummary NOTIFY confirmChanged)
  Q_PROPERTY(QString confirmAcceptText READ confirmAcceptText NOTIFY confirmChanged)
  Q_PROPERTY(QString confirmCancelText READ confirmCancelText NOTIFY confirmChanged)
  Q_PROPERTY(QString confirmEmptyText READ confirmEmptyText NOTIFY confirmChanged)
  Q_PROPERTY(QString confirmDetailsText READ confirmDetailsText NOTIFY confirmChanged)
  Q_PROPERTY(QString confirmPageText READ confirmPageText NOTIFY confirmChanged)
  Q_PROPERTY(bool confirmDetailsBusy READ confirmDetailsBusy NOTIFY confirmChanged)
  Q_PROPERTY(bool confirmCanPrev READ confirmCanPrev NOTIFY confirmChanged)
  Q_PROPERTY(bool confirmCanNext READ confirmCanNext NOTIFY confirmChanged)
  Q_PROPERTY(bool confirmCanAccept READ confirmCanAccept NOTIFY confirmChanged)

 public:
  PackController(ServiceClient* client, I18nCatalog* i18n, QObject* parent = nullptr);
  ~PackController() override;

  PackIssueModel* issues() const;
  bool hasProject() const { return has_project_; }
  QString projectName() const { return project_name_; }
  bool distributionApplicable() const { return distribution_applicable_; }
  bool airProject() const { return category_ == QStringLiteral("air"); }
  bool canPreviewDistribution() const { return has_project_ && distribution_applicable_ && audit_aligned_ && !busy_; }
  QString auditStatus() const;
  bool externalAvailable() const { return external_.value(QStringLiteral("available")).toBool(); }
  bool canPreviewExternal() const { return has_project_ && distribution_applicable_ && externalAvailable() && !busy_; }
  QString fmodProjectPath() const { return fmod_.value(QStringLiteral("project_path")).toString(); }
  QString allOutputPath() const { return all_output_path_; }
  QString publishedOutputPath() const;
  QString bankDirectory() const { return bank_directory_; }
  bool rwrNoLoopAvailable() const;
  QString rwrNoLoopReason() const;
  bool buildSucceeded() const { return last_build_.value(QStringLiteral("status")).toString() == QLatin1String("succeeded"); }
  QVariantMap lastBuild() const { return last_build_; }
  QString fmodOutputsText() const;
  QVariantList completedBankCandidates() const { return completed_bank_candidates_; }

  bool issueRowsBusy() const { return issue_rows_busy_; }
  QString issueRowsError() const { return issue_rows_error_; }
  int auditModeIndex() const { return audit_mode_index_; }
  QStringList auditSectionOptions() const;
  QStringList auditCategoryOptions() const;
  int auditSectionIndex() const;
  int auditCategoryIndex() const;
  QString issuePageText() const;
  bool issueCanPrev() const { return issue_offset_ > 0 && !issue_rows_busy_; }
  bool issueCanNext() const { return issue_offset_ + issues_.count() < issue_matched_ && !issue_rows_busy_; }
  int selectedIssue() const { return selected_issue_; }
  QString selectedIssueDetails() const;
  bool canOpenSelectedIssue() const;

  QString stepsText() const;
  QString auditTitleText() const;
  QString distributionTitleText() const;
  QString fmodTitleText() const;
  QString platformLabelText() const;
  QString syncButtonText() const;
  QString logEmptyText() const;
  QString auditStateText() const;
  QString auditSummaryText() const;
  QString auditNoteText() const;
  QString auditButtonText() const;
  QString auditIssueText() const;
  // 问题列表高度（最多 4 行 × 22）：QML 不做 Math.min（零 JS 纪律）。
  int issueListHeight() const;
  QString distributionStateText() const;
  QString distributionButtonText() const;
  QString executableText() const;
  QString versionText() const;
  QString projectText() const;
  QString assetsText() const;
  QVariantList landAssetWarningPaths() const;
  QString landAssetWarningText() const;
  QString landAssetBuildText() const;
  QString landAssetReportPath() const { return land_asset_report_; }
  QString fmodMessageText() const;
  QString debugHintText() const;
  QString buildHintText() const;
  QStringList platformOptions() const;
  int platformIndex() const;
  QString buildButtonText() const;
  QString chooseButtonText() const;
  QString fsproFilter() const;
  QString debugButtonText() const;
  QString logTitleText() const;
  QString emptyHintText() const;
  QVariantList auditStats() const;
  QVariantList distributionStats() const;
  // 读数条之外的说明句（已满足 / 先核对 / 无规则），不重复条里的数字
  QString distributionNoteText() const;
  QVariantList assetsStats() const;
  double auditProgress() const;
  QString auditBadgeText() const;
  QString auditLeadText() const;
  QString auditBoundaryText() const;
  QString fmodExecutableValue() const;
  QString fmodVersionValue() const;
  QString fmodProjectValue() const;
  QString buildTargetValue() const;

  bool busy() const { return busy_; }
  bool building() const { return building_; }
  QString jobText() const;
  int jobDone() const { return job_done_; }
  int jobTotal() const { return job_total_; }
  bool canAudit() const;
  bool canBuild() const { return can_build_ && !saving_gain_; }
  QVariantMap groupGains() const { return group_gains_; }
  int killCount() const { return kill_count_; }
  bool savingGain() const { return saving_gain_; }
  bool canSync() const;
  bool canDebug() const;
  bool canChooseProject() const { return has_project_ && !busy_; }
  QString blockerText() const;
  QString logText() const;

  QString errorLabel() const;
  QString errorDetail() const { return error_detail_; }

  bool confirmVisible() const { return confirm_kind_ != ConfirmNone; }
  bool confirmIsLandMissing() const { return confirm_kind_ == ConfirmLandMissing; }
  QString confirmTitle() const;
  QString confirmText() const;
  QString confirmSummary() const;
  QString confirmAcceptText() const;
  QString confirmCancelText() const;
  QString confirmEmptyText() const;
  QString confirmDetailsText() const;
  QString confirmPageText() const;
  bool confirmDetailsBusy() const { return confirm_details_busy_; }
  bool confirmCanPrev() const { return confirm_kind_ == ConfirmDistribution && confirm_offset_ > 0 && !confirm_details_busy_; }
  bool confirmCanNext() const { return confirm_kind_ == ConfirmDistribution && confirm_offset_ + confirm_returned_ < confirm_matched_ && !confirm_details_busy_; }
  bool confirmCanAccept() const {
    return confirmIsLandMissing()
        || (confirmVisible() && !busy_ && !confirm_details_busy_
            && (confirm_kind_ == ConfirmSync || confirm_details_loaded_));
  }

  // Shell 调用（纯 C++）：页面可见性驱动的惰性接管。
  void setActive(bool active);
  bool active() const { return active_; }
  // The production page supplies its active air text language before activation.
  // This affects only the packing session, never the project descriptor.
  bool setProjectLanguage(const QString& language);

  Q_INVOKABLE void refresh();            // 重发 pack.state（不核对）
  Q_INVOKABLE void runAudit();           // 完整核对链
  Q_INVOKABLE void syncPreview();        // 素材同步预览 → 确认弹窗
  Q_INVOKABLE void saveGroupGain(const QString& group, double gain);
  Q_INVOKABLE void buildOrCancel(const QString& rwrBeepMode = QString());      // 构建 ⇄ 取消
  Q_INVOKABLE void debugOpen();
  Q_INVOKABLE void distributionPreview();
  Q_INVOKABLE void chooseProject(const QUrl& file);
  Q_INVOKABLE void selectPlatformAt(int index);
  Q_INVOKABLE void acceptConfirm();
  Q_INVOKABLE void acceptLandMissingEmpty();
  Q_INVOKABLE void cancelConfirm();
  Q_INVOKABLE void clearError();
  Q_INVOKABLE void setAuditMode(int index);
  Q_INVOKABLE void setAuditSection(int index);
  Q_INVOKABLE void setAuditCategory(int index);
  Q_INVOKABLE void previousIssues();
  Q_INVOKABLE void nextIssues();
  Q_INVOKABLE void reloadIssueRows();
  Q_INVOKABLE void selectIssue(int row);
  Q_INVOKABLE QString selectedIssueDirectory() const;
  Q_INVOKABLE void externalPreview();
  Q_INVOKABLE void previousConfirmDetails();
  Q_INVOKABLE void nextConfirmDetails();

  // 协议事件入口（pack.state / pack.job / pack.log）：ServiceClient 转发到此；
  // 也作为 ctest 的注入点（无 IPC 时直接喂快照，钉投影/门/确认状态）。
  void applyEvent(const QString& op, const QVariantMap& payload);

  // 自检（钉用）
  int appliedGeneration() const { return applied_generation_; }
  QString sessionPath() const { return session_path_; }
  // 自检（钉用）：无 IPC 时进入「用户已点预览、等快照」的等待态；
  // 生产路径只由 syncPreview()/distributionPreview() 在请求被接受后置位。
  void armPreviewForTest(bool distribution);

 signals:
  void sessionChanged();
  void stateChanged();
  void jobChanged();
  void logChanged();
  void confirmChanged();
  void rowsChanged();
  void openDirectoryRequested(const QString& path);

 private:
  enum ConfirmKind { ConfirmNone = 0, ConfirmSync, ConfirmDistribution, ConfirmExternal, ConfirmLandMissing };
  enum Pending { PendingNone = 0, PendingSyncPreview, PendingDistributionPreview, PendingExternalPreview, PendingAssociation };
  using Reply = std::function<void(bool ok, const QVariantMap& payload, const QString& code,
                                   const QVariantMap& params)>;

  void ensureSession();
  void inspectNewSession();
  void clearSession();
  void applySnapshot(const QVariantMap& snapshot);
  void applyJob(const QVariantMap& job);
  void request(const QString& op, const QVariantMap& payload, const Reply& on_reply);
  void setError(const QString& code, const QVariantMap& params, const QString& detail);
  void appendLog(const QString& line);
  QString rendered(const QString& code) const;
  // 成品核对是否已经跑过一次（签名 / 对齐结论 / 问题数任一为真）
  bool auditKnown() const;
  bool matchesContext(const QVariantMap& payload) const;
  void readIssueRows(bool force = false);
  QVariantMap issueQuery() const;
  QStringList sectionIds() const;
  QStringList categoryIds() const;
  QString categoryName(const QString& category) const;
  void readConfirmDetails();
  void chooseLandMissing(const QString& choice);

  ServiceClient* client_ = nullptr;
  I18nCatalog* i18n_ = nullptr;
  PackIssueModel issues_;

  QString session_path_;
  int applied_generation_ = 0;
  int project_generation_ = 0;
  bool active_ = false;
  bool initial_inspection_ = false;
  bool has_project_ = false;
  QString project_name_;
  QString category_;
  QString language_;
  QString requested_language_;
  QString audit_signature_;
  QVariantList audit_groups_;
  QVariantMap issue_query_;
  quint64 issue_request_generation_ = 0;
  bool issue_rows_busy_ = false;
  QString issue_rows_error_;
  int audit_mode_index_ = 0;
  QString audit_section_;
  QString audit_category_;
  int issue_offset_ = 0;
  int issue_matched_ = 0;
  int selected_issue_ = -1;
  QString selected_issue_key_;

  QString audit_state_;
  int audit_ready_ = 0;
  int audit_total_ = 0;
  int audit_issue_count_ = 0;
  bool audit_aligned_ = false;

  bool distribution_applicable_ = false;
  bool distribution_ready_ = false;
  bool distribution_satisfied_ = false;
  int distribution_ready_count_ = 0;
  int distribution_missing_count_ = 0;
  int distribution_invalid_count_ = 0;
  QString distribution_signature_;
  QVariantMap external_;
  QVariantList completed_bank_candidates_;

  QVariantMap fmod_;
  QVariantMap mapping_;
  QVariantMap group_gains_;
  int kill_count_ = 0;
  bool saving_gain_ = false;
  QVariantMap land_asset_build_;
  QString land_asset_report_;
  QString all_output_path_;
  QString published_root_;
  QString update_output_;
  int update_silence_count_ = 0;
  QString bank_directory_;
  QVariantMap last_build_;

  QVariantMap job_;
  bool busy_ = false;
  bool building_ = false;
  QString job_operation_;
  QString job_status_;
  int job_done_ = 0;
  int job_total_ = 0;

  QStringList blockers_;
  bool can_build_ = false;

  QStringList log_lines_;
  QTimer log_timer_;  // 日志行合并：一轮事件循环只发一次 logChanged
  Pending pending_ = PendingNone;
  ConfirmKind confirm_kind_ = ConfirmNone;
  QString land_missing_job_id_;
  int land_missing_count_ = 0;
  QString confirm_summary_;
  QString confirm_signature_;
  QString confirm_source_;
  QVariantList confirm_targets_;
  QVariantList confirm_items_;
  QString confirm_details_error_;
  quint64 confirm_request_generation_ = 0;
  bool confirm_details_busy_ = false;
  bool confirm_details_loaded_ = false;
  int confirm_offset_ = 0;
  int confirm_returned_ = 0;
  int confirm_matched_ = 0;
  QString audit_error_;

  QString error_code_;
  QVariantMap error_params_;
  QString error_detail_;
};

}  // namespace vocalis::app
