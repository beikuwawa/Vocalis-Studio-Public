// 首页最近项目列表模型：C++ 持有数据，QML 只做绑定（零 JS 纪律）。
#pragma once

#include <QAbstractListModel>
#include <QString>
#include <QUrl>
#include <QVariantMap>
#include <QVector>

namespace vocalis::app {

class I18nCatalog;

class RecentModel : public QAbstractListModel {
  Q_OBJECT
  Q_PROPERTY(int count READ count NOTIFY countChanged)

 public:
  enum Roles {
    PathRole = Qt::UserRole + 1,
    NameRole,
    SecondaryTextRole,
    SecondaryIsErrorRole,
    AvailableRole,
    ProjectIdRole,
    ErrorCodeRole,
    CoverUrlRole,
    WorkflowRole,
    LastOpenedLabelRole,
    CompletionTextRole,
    CompletionDetailRole,
    CompletionStateRole,
    // 首页项目卡的进度条用：已生成/应有 的比值；未知（未核验/无总数）给 -1，QML 不画条
    CompletionRatioRole,
    CategoryRole,
    LanguageRole,
    // 工作区表格/详情面板的只读展示列：说话人数、创建日期、已生成/应有绝对值
    SpeakersRole,
    CreatedAtLabelRole,
    CompletionDoneRole,
    CompletionTotalRole,
  };

  explicit RecentModel(I18nCatalog* i18n, QObject* parent = nullptr);

  struct Entry {
    QString path;
    QString name;
    // 原始码/原文在条目里，可本地化的派生文案（recent.meta）由 data() 现算——
    // 切语言只需 dataChanged，不用重拉列表。
    QString category;        // 服务原始码（air/land）
    QString language;        // 服务原始值（zh/jp/en）
    QString workflow;
    QString last_opened_at;
    QString project_id;      // 删除/恢复要回传的身份（M5-A）
    QString error;           // 后端诊断原文（仅日志/兜底，不是前端字面量）
    // 不可用条目的稳定码（服务侧分类）：有码就走三语目录，display 不再直出中文 detail。
    QString error_code;
    QVariantMap error_params;
    bool secondary_is_error = false;
    bool available = true;
    QString cover_path;      // 项目内封面的绝对路径；空 = 无封面（界面出占位徽标）
    QString cover_revision;
    QVariantMap completion;  // Ephemeral read-only monitor projection, never saved.
    // 只读展示投影：说话人数与创建时间只用于工作区表格/详情面板，不参与任何写路径
    int speakers = 0;
    QString created_at;
  };

  int rowCount(const QModelIndex& parent = QModelIndex()) const override;
  QVariant data(const QModelIndex& index, int role) const override;
  QHash<int, QByteArray> roleNames() const override;

  void reset(QVector<Entry> entries);
  static QUrl coverUrl(const QString& path, const QString& revision);
  QString pathAt(int row) const;
  QString idAt(int row) const;
  bool availableAt(int row) const;
  QString errorCodeAt(int row) const;
  QVariantList completionTargets(int limit, const QString& workflow = {}) const;
  void remove(const QString& path, const QString& identity);
  QVariantMap completionForPath(const QString& path) const;
  void setCompletion(const QString& path, const QString& identity, const QVariantMap& snapshot);
  int count() const { return rows_.size(); }

 signals:
  void countChanged();

 private:
  QString completionText(const Entry& entry) const;
  QVector<Entry> rows_;
  I18nCatalog* i18n_ = nullptr;  // recent.meta 的渲染与切换刷新
};

}  // namespace vocalis::app
