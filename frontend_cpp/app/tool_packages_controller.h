// 工具包管理控制器（2026-11-04）：原 `voicepack_ui/tool_packages_dialog.py` 的数据面。
//
// 注册表四态 + 版本 + 原因；ZIP 静态检查（服务侧持凭据，不执行包内代码）→ 确认安装；
// 激活版本 / 启用禁用 / 卸载 / 恢复中断。写操作在服务侧是作业（`tools.packages.state`），
// 读操作同步返回。忙门有两层：前端 `Shell.hasActiveWork`，服务侧打包作业在跑时也拒。
#pragma once

#include <QAbstractListModel>
#include <QObject>
#include <QString>
#include <QStringList>
#include <QUrl>
#include <QVector>

#include "app/service_client.h"

namespace vocalis::app {

class I18nCatalog;

class ToolPackageModel : public QAbstractListModel {
  Q_OBJECT
  Q_PROPERTY(int count READ count NOTIFY countChanged)

 public:
  enum Role {
    ToolIdRole = Qt::UserRole + 1,
    EnabledRole,
    ActiveRole,
    AvailableRole,
    VersionsRole,
    ReasonRole,
    VersionNotesRole,
  };
  struct Item {
    QString tool_id;
    bool enabled = false;
    QString active_version;
    bool available = false;
    QStringList versions;
    QString reason;
    QStringList version_notes;  // 每条版本一行：版本号 · 四取一的状态
  };

  explicit ToolPackageModel(QObject* parent = nullptr);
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

class PackageJournalModel : public QAbstractListModel {
  Q_OBJECT
  Q_PROPERTY(int count READ count NOTIFY countChanged)

 public:
  enum Role { TransactionRole = Qt::UserRole + 1, StateRole, ErrorRole };
  struct Item {
    QString transaction_id;
    QString state;
    QString error;
  };

  explicit PackageJournalModel(QObject* parent = nullptr);
  int rowCount(const QModelIndex& parent = QModelIndex()) const override;
  QVariant data(const QModelIndex& index, int role) const override;
  QHash<int, QByteArray> roleNames() const override;
  int count() const { return items_.size(); }
  QString transactionAt(int row) const;
  void setItems(QVector<Item> items);

 signals:
  void countChanged();

 private:
  QVector<Item> items_;
};

class ToolPackagesController : public QObject {
  Q_OBJECT
  Q_PROPERTY(ToolPackageModel* tools READ tools CONSTANT)
  Q_PROPERTY(PackageJournalModel* journals READ journals CONSTANT)
  Q_PROPERTY(bool loaded READ loaded NOTIFY stateChanged)
  Q_PROPERTY(bool busy READ busy NOTIFY stateChanged)
  Q_PROPERTY(bool inUse READ inUse NOTIFY stateChanged)
  Q_PROPERTY(QString summary READ summary NOTIFY stateChanged)
  Q_PROPERTY(QString errorLabel READ errorLabel NOTIFY stateChanged)

  Q_PROPERTY(int selected READ selected NOTIFY stateChanged)
  Q_PROPERTY(QString selectedTool READ selectedTool NOTIFY stateChanged)
  Q_PROPERTY(QStringList versions READ versions NOTIFY stateChanged)
  Q_PROPERTY(int versionIndex READ versionIndex WRITE setVersionIndex NOTIFY stateChanged)
  Q_PROPERTY(QString selectedVersion READ selectedVersion NOTIFY stateChanged)
  Q_PROPERTY(bool selectedEnabled READ selectedEnabled NOTIFY stateChanged)

  // 检查结果（服务侧持凭据，这里只有投影）
  Q_PROPERTY(bool inspected READ inspected NOTIFY stateChanged)
  Q_PROPERTY(QString inspectionTool READ inspectionTool NOTIFY stateChanged)
  Q_PROPERTY(QString inspectionVersion READ inspectionVersion NOTIFY stateChanged)
  Q_PROPERTY(QString inspectionPlatform READ inspectionPlatform NOTIFY stateChanged)
  Q_PROPERTY(QString inspectionSize READ inspectionSize NOTIFY stateChanged)
  Q_PROPERTY(bool installable READ installable NOTIFY stateChanged)
  Q_PROPERTY(QString inspectionReason READ inspectionReason NOTIFY stateChanged)
  // 发布者只来自外部可信来源白名单；未受信任时为空，界面显示「未登记来源」。
  Q_PROPERTY(QString inspectionPublisher READ inspectionPublisher NOTIFY stateChanged)
  // 组装放在 C++：QML 侧不做字符串拼接（ToolsHub.qml 文件头纪律）。
  Q_PROPERTY(QString inspectionPublisherLine READ inspectionPublisherLine NOTIFY stateChanged)
  Q_PROPERTY(QString inspectionContents READ inspectionContents NOTIFY stateChanged)
  Q_PROPERTY(QString inspectionAsr READ inspectionAsr NOTIFY stateChanged)

  // 同版本不同内容的冲突：服务端回 tools_packages_conflict，界面给「强制覆盖」重试。
  Q_PROPERTY(bool conflictDetected READ conflictDetected NOTIFY stateChanged)
  Q_PROPERTY(QStringList conflictVersions READ conflictVersions NOTIFY stateChanged)

  Q_PROPERTY(QString jobPhase READ jobPhase NOTIFY stateChanged)
  Q_PROPERTY(double progress READ progress NOTIFY stateChanged)
  Q_PROPERTY(QString jobStage READ jobStage NOTIFY stateChanged)
  Q_PROPERTY(QString jobProgressText READ jobProgressText NOTIFY stateChanged)
  Q_PROPERTY(bool progressDeterminate READ progressDeterminate NOTIFY stateChanged)

 public:
  ToolPackagesController(ServiceClient* client, I18nCatalog* i18n,
                         QObject* parent = nullptr);

  ToolPackageModel* tools() { return &tools_; }
  PackageJournalModel* journals() { return &journals_; }
  bool loaded() const { return loaded_; }
  bool busy() const { return busy_; }
  bool inUse() const { return in_use_; }
  QString summary() const;
  QString errorLabel() const;

  int selected() const { return selected_; }
  QString selectedTool() const;
  QStringList versions() const;
  int versionIndex() const { return version_index_; }
  QString selectedVersion() const;
  bool selectedEnabled() const;
  void setVersionIndex(int index);

  bool inspected() const { return inspected_; }
  QString inspectionTool() const { return inspection_tool_; }
  QString inspectionVersion() const { return inspection_version_; }
  QString inspectionPlatform() const { return inspection_platform_; }
  QString inspectionSize() const { return inspection_size_; }
  bool installable() const { return installable_; }
  QString inspectionReason() const { return inspection_reason_; }
  QString inspectionPublisher() const { return inspection_publisher_; }
  QString inspectionPublisherLine() const;
  QString inspectionContents() const;
  QString inspectionAsr() const;

  bool conflictDetected() const { return conflict_detected_; }
  QStringList conflictVersions() const { return conflict_versions_; }

  QString jobPhase() const { return job_phase_; }
  double progress() const { return progress_; }
  QString jobStage() const;
  QString jobProgressText() const;
  bool progressDeterminate() const { return progress_determinate_; }

  Q_INVOKABLE void reload();
  Q_INVOKABLE void select(int row);
  Q_INVOKABLE void inspect(const QUrl& archive);
  // 拖放判据：只有 .zip 才允许进检查（QML 不做后缀判断与字符串拼接）。
  Q_INVOKABLE bool isZipFile(const QUrl& url) const;
  // 检查凭据是服务侧进程内对象：换包或关面板必须主动释放，否则一直占着。
  // 原版在 closeEvent 与重检前都会释放（tool_packages_dialog.py:171,342）。
  Q_INVOKABLE void closeInspection();
  // force=true 是用户在「同版本冲突」提示里确认覆盖后的重试。
  Q_INVOKABLE void install(bool force);
  Q_INVOKABLE void activate();
  Q_INVOKABLE void uninstall();
  Q_INVOKABLE void setSelectedEnabled(bool enabled);
  Q_INVOKABLE void recover(const QString& transactionId);
  Q_INVOKABLE void cancel();

  // 测试钩子：直接应用投影/事件。
  void applyOverview(const QVariantMap& payload);
  void applyEvent(const QVariantMap& payload);

 signals:
  void stateChanged();

 private:
  void request(const QString& op, const QVariantMap& payload);
  void setError(const QString& code, const QVariantMap& params);
  QString sizeLabel(qint64 bytes) const;

  ServiceClient* client_ = nullptr;
  I18nCatalog* i18n_ = nullptr;
  ToolPackageModel tools_;
  PackageJournalModel journals_;
  int total_ = 0;
  bool loaded_ = false;
  bool busy_ = false;
  bool in_use_ = false;
  QString error_code_;
  QString error_detail_;
  QVariantMap error_params_;
  QString root_;

  int selected_ = -1;
  int version_index_ = 0;

  QString inspection_id_;
  bool inspected_ = false;
  QString inspection_tool_;
  QString inspection_version_;
  QString inspection_platform_;
  QString inspection_size_;
  bool installable_ = false;
  QString inspection_reason_;
  QString inspection_publisher_;
  QStringList inspection_models_;
  QString inspection_python_;
  QStringList inspection_asr_;

  QString job_phase_;
  double progress_ = 0.0;
  QString job_stage_;
  QVariantMap progress_details_;
  bool progress_determinate_ = false;
  bool conflict_detected_ = false;
  QStringList conflict_versions_;
};

}  // namespace vocalis::app
