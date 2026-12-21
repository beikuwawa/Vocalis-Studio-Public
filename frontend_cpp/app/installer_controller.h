// 组件安装器控制器（2026-11-04）：原 `installer_gui.py` 的数据面。
//
// 流程对齐旧安装器：环境检查（`Installer.plan()`）→ 组件选择与依赖闭包 →
// 源探测与排序 → 下载/修复（逐行 JSON 事件）→ 按清单全量校验。
// 子进程全是服务侧无窗口 CLI；这里只收进度与「日志路径 + 行数」，正文由
// `refreshLog()` 尾读文件，绝不过 IPC（协议 §2）。
#pragma once

#include <QAbstractListModel>
#include <QObject>
#include <QString>
#include <QStringList>
#include <QVariantList>
#include <QVector>

#include "app/service_client.h"

namespace vocalis::app {

class I18nCatalog;

class InstallerComponentModel : public QAbstractListModel {
  Q_OBJECT
  Q_PROPERTY(int count READ count NOTIFY countChanged)

 public:
  enum Role {
    NameRole = Qt::UserRole + 1,
    BytesRole,
    RequestedRole,
    ReceiptRole,
  };
  struct Item {
    QString name;
    QString bytes;
    qint64 bytes_value = 0;
    bool requested = true;
    bool receipt = true;
  };

  explicit InstallerComponentModel(QObject* parent = nullptr);
  int rowCount(const QModelIndex& parent = QModelIndex()) const override;
  QVariant data(const QModelIndex& index, int role) const override;
  QHash<int, QByteArray> roleNames() const override;
  int count() const { return items_.size(); }
  const Item* at(int row) const;
  int indexOf(const QString& name) const;
  void setItems(QVector<Item> items);
  void setRequested(int row, bool requested);

 signals:
  void countChanged();
  void requestedChanged();

 private:
  QVector<Item> items_;
};

class InstallerController : public QObject {
  Q_OBJECT
  Q_PROPERTY(InstallerComponentModel* components READ components CONSTANT)
  Q_PROPERTY(bool loaded READ loaded NOTIFY stateChanged)
  Q_PROPERTY(bool busy READ busy NOTIFY stateChanged)
  Q_PROPERTY(QString errorLabel READ errorLabel NOTIFY stateChanged)

  Q_PROPERTY(QString operation READ operation NOTIFY stateChanged)
  Q_PROPERTY(QString phase READ phase NOTIFY stateChanged)
  Q_PROPERTY(int logLines READ logLines NOTIFY stateChanged)
  Q_PROPERTY(QString logText READ logText NOTIFY stateChanged)
  Q_PROPERTY(QString logPath READ logPath NOTIFY stateChanged)

  Q_PROPERTY(QStringList envLines READ envLines NOTIFY stateChanged)
  Q_PROPERTY(QStringList probeLines READ probeLines NOTIFY stateChanged)
  Q_PROPERTY(QStringList verifyLines READ verifyLines NOTIFY stateChanged)
  Q_PROPERTY(bool pacConfigured READ pacConfigured NOTIFY stateChanged)
  Q_PROPERTY(QStringList channels READ channels NOTIFY stateChanged)
  Q_PROPERTY(QString totalBytes READ totalBytes NOTIFY stateChanged)
  Q_PROPERTY(QStringList addedNotes READ addedNotes NOTIFY stateChanged)
  Q_PROPERTY(QStringList presetNames READ presetNames NOTIFY stateChanged)
  Q_PROPERTY(QVariantMap speakerSimilarity READ speakerSimilarity NOTIFY stateChanged)
  Q_PROPERTY(QString speakerSimilarityStage READ speakerSimilarityStage NOTIFY stateChanged)
  Q_PROPERTY(QVariantMap asrRuntime READ asrRuntime NOTIFY stateChanged)
  Q_PROPERTY(QVariantMap asrInstalls READ asrInstalls NOTIFY stateChanged)
  Q_PROPERTY(QVariantMap localGsv READ localGsv NOTIFY localGsvChanged)
  Q_PROPERTY(bool localGsvBusy READ localGsvBusy NOTIFY localGsvChanged)
  Q_PROPERTY(QString localGsvError READ localGsvError NOTIFY localGsvChanged)
  Q_PROPERTY(QVariantMap asrModels READ asrModels NOTIFY asrModelsChanged)
  Q_PROPERTY(QVariantMap asrDownloadPlan READ asrDownloadPlan NOTIFY asrModelsChanged)
  Q_PROPERTY(bool asrModelsBusy READ asrModelsBusy NOTIFY asrModelsChanged)
  Q_PROPERTY(QString asrModelsError READ asrModelsError NOTIFY asrModelsChanged)
  Q_PROPERTY(bool useProbe READ useProbe WRITE setUseProbe NOTIFY stateChanged)
  // 任务 D · M3：环境声明 radio 后端化。可选值、文案、声明→通道映射都来自
  // tools.installer.components（installer_contracts），C++ 不再硬编码 "both"。
  Q_PROPERTY(QStringList declarationLabels READ declarationLabels NOTIFY stateChanged)
  Q_PROPERTY(int declaredIndex READ declaredIndex NOTIFY stateChanged)
  Q_PROPERTY(QString declared READ declared NOTIFY stateChanged)
  // 源集合表（tools.installer.report.*）：报告原文留服务侧，这里只投影排序结果。
  Q_PROPERTY(QString sourceReportPath READ sourceReportPath NOTIFY stateChanged)
  Q_PROPERTY(QString sourceStatus READ sourceStatus NOTIFY stateChanged)
  Q_PROPERTY(int sourceSetCount READ sourceSetCount NOTIFY stateChanged)
  Q_PROPERTY(bool sourceNeedsConfirm READ sourceNeedsConfirm NOTIFY stateChanged)
  Q_PROPERTY(QVariantList sourceSets READ sourceSets NOTIFY stateChanged)

 public:
  InstallerController(ServiceClient* client, I18nCatalog* i18n, QObject* parent = nullptr);

  InstallerComponentModel* components() { return &components_; }
  bool loaded() const { return loaded_; }
  bool busy() const { return busy_; }
  QString errorLabel() const;

  QString operation() const { return operation_; }
  QString phase() const { return phase_; }
  int logLines() const { return log_lines_; }
  QString logText() const { return log_text_; }
  QString logPath() const { return log_path_; }
  QStringList envLines() const { return env_lines_; }
  QStringList probeLines() const { return probe_lines_; }
  QStringList verifyLines() const { return verify_lines_; }
  bool pacConfigured() const { return pac_; }
  QStringList channels() const { return channels_; }
  QString totalBytes() const { return total_bytes_; }
  QStringList addedNotes() const { return added_notes_; }
  QStringList presetNames() const { return presets_.keys(); }
  QVariantMap speakerSimilarity() const { return speaker_similarity_; }
  QString speakerSimilarityStage() const { return optional_component_stage_; }
  QVariantMap asrRuntime() const { return asr_runtime_; }
  QVariantMap asrInstalls() const { return asr_installs_; }
  QVariantMap localGsv() const { return local_gsv_; }
  bool localGsvBusy() const;
  QString localGsvError() const { return local_gsv_error_; }
  QVariantMap asrModels() const { return asr_models_; }
  QVariantMap asrDownloadPlan() const { return asr_download_plan_; }
  bool asrModelsBusy() const;
  QString asrModelsError() const { return asr_models_error_; }
  bool useProbe() const { return use_probe_; }
  void setUseProbe(bool value);
  QStringList declarationLabels() const { return declaration_labels_; }
  int declaredIndex() const { return declarations_.indexOf(declared_); }
  QString declared() const { return declared_; }
  Q_INVOKABLE void setDeclaredIndex(int index);
  QString sourceReportPath() const { return source_report_path_; }
  QString sourceStatus() const { return source_status_; }
  int sourceSetCount() const { return source_sets_.size(); }
  bool sourceNeedsConfirm() const { return source_needs_confirm_; }
  QVariantList sourceSets() const { return source_sets_; }
  Q_INVOKABLE void loadSourceReport();
  Q_INVOKABLE void writeSourceSelection(bool confirmed);

  Q_INVOKABLE void reload();
  Q_INVOKABLE void toggleComponent(int row, bool requested);
  Q_INVOKABLE void setAll(bool requested);
  Q_INVOKABLE void applyPreset(const QString& name);
  Q_INVOKABLE void checkEnv();
  Q_INVOKABLE void startProbe();
  Q_INVOKABLE void startInstall(bool useProbe);
  Q_INVOKABLE void refreshSpeakerSimilarity();
  Q_INVOKABLE void installSpeakerSimilarity();
  Q_INVOKABLE void importSpeakerSimilarity(const QString& archive_path);
  Q_INVOKABLE void refreshAsrRuntime();
  Q_INVOKABLE void importAsrRuntime(const QString& archive_path);
  Q_INVOKABLE void importAsrModelPackage(const QString& engine, const QString& archive_path,
                                         const QString& variant = {});
  Q_INVOKABLE void refreshLocalGsv();
  Q_INVOKABLE void saveLocalGsvCandidate(const QString& family, const QString& root,
                                         const QString& python, const QString& resources);
  Q_INVOKABLE void detectLocalGsv(const QString& family);
  Q_INVOKABLE void cancelLocalGsv();
  Q_INVOKABLE void requestAsrModels(const QString& action, const QVariantMap& payload);
  Q_INVOKABLE int requestAsrCapabilities(const QString& modelId, int gpuIndex);
  Q_INVOKABLE void clearAsrDownloadPlan();
  Q_INVOKABLE void runVerify();
  Q_INVOKABLE void cancel();
  Q_INVOKABLE void refreshLog();

  void applyComponents(const QVariantMap& payload);
  void applyEvent(const QVariantMap& payload);

 signals:
  void stateChanged();
  void localGsvChanged();
  void asrModelsChanged();
  void asrCapabilitiesReady(int requestId, const QVariantMap& capabilities, const QString& error);

 private:
  void request(const QString& op, const QVariantMap& payload);
  void startOptionalComponentInstall(const QString& operation, const QVariantMap& payload);
  void requestLocalGsv(const QString& op, const QVariantMap& payload);
  void resyncSelection();
  void applySelection(const QStringList& selected);
  int selectedCount();
  void setError(const QString& code, const QVariantMap& params);
  QString sizeLabel(qint64 bytes) const;
  QStringList probeChannels() const;

  ServiceClient* client_ = nullptr;
  I18nCatalog* i18n_ = nullptr;
  InstallerComponentModel components_;
  bool loaded_ = false;
  bool busy_ = false;
  QString error_code_;
  QString error_detail_;
  QVariantMap error_params_;

  QString operation_;
  QString phase_;
  int log_lines_ = 0;
  QString log_path_;
  QString log_text_;
  QStringList env_lines_;
  QStringList probe_lines_;
  QStringList verify_lines_;
  bool pac_ = false;
  QStringList channels_;
  QString total_bytes_;
  QStringList added_notes_;
  QVariantMap presets_;   // 组件安装器预设（名称 -> 组件列表），来自 tools.installer.components
  QVariantMap speaker_similarity_;
  QVariantMap asr_runtime_;
  QString optional_component_stage_;
  QVariantMap asr_installs_;
  QVariantMap local_gsv_;
  QString local_gsv_error_;
  QVariantMap asr_models_;
  QVariantMap asr_download_plan_;
  QString asr_models_error_;
  int asr_capability_sequence_ = 0;
  quint64 asr_models_revision_ = 0;
  bool asr_models_request_pending_ = false;
  bool local_gsv_request_pending_ = false;
  bool use_probe_ = false;
  QStringList declarations_;
  QStringList declaration_labels_;
  QVariantMap declaration_channels_;
  QString declared_ = QStringLiteral("both");
  QString source_report_path_;
  QString source_status_;
  QVariantList source_sets_;
  bool source_needs_confirm_ = false;
};

}  // namespace vocalis::app
