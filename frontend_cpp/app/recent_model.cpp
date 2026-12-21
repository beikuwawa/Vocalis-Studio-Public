#include "app/recent_model.h"

#include <QUrl>
#include <QDateTime>

#include "app/i18n_catalog.h"

namespace vocalis::app {

RecentModel::RecentModel(I18nCatalog* i18n, QObject* parent)
    : QAbstractListModel(parent), i18n_(i18n) {
  if (i18n_) {
    // 切语言重发副标题（recent.meta 的 category/language 占位符是本地化派生）。
    connect(i18n_, &I18nCatalog::languageChanged, this, [this] {
      if (rows_.isEmpty()) return;
      const QModelIndex first = index(0, 0);
      const QModelIndex last = index(rows_.size() - 1, 0);
      emit dataChanged(first, last, {SecondaryTextRole, SecondaryIsErrorRole, CompletionTextRole, CompletionDetailRole});
    });
  }
}

int RecentModel::rowCount(const QModelIndex& parent) const {
  return parent.isValid() ? 0 : rows_.size();
}

QVariant RecentModel::data(const QModelIndex& index, int role) const {
  if (!index.isValid() || index.row() < 0 || index.row() >= rows_.size()) return {};
  const Entry& e = rows_.at(index.row());
  switch (role) {
    case PathRole: return e.path;
    case NameRole: return e.name;
    case SecondaryTextRole:
      if (e.secondary_is_error) {
        // 有稳定码就按目录渲染（三语）；无码（旧服务/未分类错误）才原样透传。
        if (!e.error_code.isEmpty() && i18n_) return i18n_->message(e.error_code, e.error_params);
        return e.error;
      }
      if (i18n_) {
        const QString category = i18n_->categoryLabel(e.category);
        if (!e.workflow.isEmpty()) {
          return i18n_->text(QStringLiteral("recent.meta_workflow"),
                            {{QStringLiteral("category"), category},
                             {QStringLiteral("language"), e.language},
                             {QStringLiteral("workflow"), i18n_->text(e.workflow == QLatin1String("tools")
                                  ? QStringLiteral("home.card.tools_title") : QStringLiteral("home.card.project_title"))}});
        }
        return i18n_->text(QStringLiteral("recent.meta"),
                           {{QStringLiteral("category"), category},
                            {QStringLiteral("language"), e.language}});
      }
      return e.category;
    case SecondaryIsErrorRole: return e.secondary_is_error;
    case AvailableRole: return e.available;
    case ProjectIdRole: return e.project_id;
    case ErrorCodeRole: return e.error_code;
    case WorkflowRole: return e.workflow;
    case CategoryRole: return e.category;
    case LanguageRole: return e.language;
    case CompletionTextRole: return completionText(e);
    case CompletionStateRole: return e.completion.value(QStringLiteral("state"),QStringLiteral("pending"));
    case CompletionRatioRole: {
      // 只做投影：服务给了 total 与 completed_count 才算得出来；否则 -1（界面不画条）
      const QVariant total = e.completion.value(QStringLiteral("total"));
      const int total_count = total.toInt();
      if (total.isNull() || total_count <= 0) return -1.0;
      const int done = e.completion.value(QStringLiteral("completed_count")).toInt();
      return static_cast<double>(done) / static_cast<double>(total_count);
    }
    case CompletionDetailRole: {
      QStringList lines;
      if(i18n_)lines.append(i18n_->text(QStringLiteral("recent.completion.hint")));
      const auto errors=e.completion.value(QStringLiteral("errors")).toMap();
      for(auto it=errors.constBegin();it!=errors.constEnd();++it)if(!it.value().toString().isEmpty())lines.append(it.value().toString());
      return lines.join(QLatin1Char('\n'));
    }
    case LastOpenedLabelRole: {
      const QDateTime stamp = QDateTime::fromString(e.last_opened_at, Qt::ISODate);
      return stamp.isValid() ? stamp.toLocalTime().toString(QStringLiteral("yyyy-MM-dd HH:mm")) : e.last_opened_at;
    }
    case CompletionDoneRole: {
      // 只读投影：服务端未给总数/已完成时给 -1（界面显示「—」），不补 0
      const QVariant done = e.completion.value(QStringLiteral("completed_count"));
      return done.isNull() ? -1 : done.toInt();
    }
    case CompletionTotalRole: {
      const QVariant total = e.completion.value(QStringLiteral("total"));
      return total.isNull() ? -1 : total.toInt();
    }
    case SpeakersRole: return e.speakers;
    case CreatedAtLabelRole: {
      const QDateTime stamp = QDateTime::fromString(e.created_at, Qt::ISODate);
      return stamp.isValid() ? stamp.toLocalTime().toString(QStringLiteral("yyyy-MM-dd")) : e.created_at;
    }
    case CoverUrlRole:
      // 空路径必须回空 QUrl：Image.source 拿到 file:// 空串会去解码并报错。
      return coverUrl(e.cover_path, e.cover_revision);
    default: return {};
  }
}

QHash<int, QByteArray> RecentModel::roleNames() const {
  return {{PathRole, "path"}, {NameRole, "name"},
          {SecondaryTextRole, "secondaryText"},
          {SecondaryIsErrorRole, "secondaryIsError"},
          {AvailableRole, "available"},
          {ProjectIdRole, "projectId"},
          {ErrorCodeRole, "errorCode"}, {CoverUrlRole, "coverUrl"},
          {WorkflowRole, "workflow"}, {LastOpenedLabelRole, "lastOpenedLabel"},
          {CompletionTextRole,"completionText"},{CompletionDetailRole,"completionDetail"},
          {CompletionStateRole,"completionState"}, {CompletionRatioRole,"completionRatio"},
          {CategoryRole,"category"}, {LanguageRole,"language"},
          {SpeakersRole,"speakers"}, {CreatedAtLabelRole,"createdAtLabel"},
          {CompletionDoneRole,"completionDone"}, {CompletionTotalRole,"completionTotal"}};
}

void RecentModel::reset(QVector<Entry> entries) {
  for (auto& incoming : entries) {
    if (!incoming.available) continue;
    for (const auto& old : rows_) {
      if (old.path == incoming.path && old.project_id == incoming.project_id) {
        incoming.completion = old.completion;
        break;
      }
    }
  }
  beginResetModel();
  rows_ = std::move(entries);
  endResetModel();
  emit countChanged();
}

QUrl RecentModel::coverUrl(const QString& path, const QString& revision) {
  if (path.isEmpty()) return {};
  auto url = QUrl::fromLocalFile(path);
  if (!revision.isEmpty()) url.setQuery(revision);
  return url;
}

QString RecentModel::pathAt(int row) const {
  if (row < 0 || row >= rows_.size()) return {};
  return rows_.at(row).path;
}

QString RecentModel::idAt(int row) const {
  if (row < 0 || row >= rows_.size()) return {};
  return rows_.at(row).project_id;
}

bool RecentModel::availableAt(int row) const {
  return row >= 0 && row < rows_.size() && rows_.at(row).available;
}
QString RecentModel::errorCodeAt(int row) const {
  return row >= 0 && row < rows_.size() ? rows_.at(row).error_code : QString();
}

QVariantMap RecentModel::completionForPath(const QString& path) const {
  if (path.isEmpty()) return {};
  for (const auto& entry : rows_) {
    if (entry.path != path) continue;
    auto completion = entry.completion;
    completion.insert(QStringLiteral("label"), completionText(entry));
    return completion;
  }
  return {};
}

QString RecentModel::completionText(const Entry& entry) const {
  const auto state=entry.completion.value(QStringLiteral("state")).toString();
  const auto total=entry.completion.value(QStringLiteral("total"));
  QString key=QStringLiteral("recent.completion.pending");
  const bool checking=entry.completion.value(QStringLiteral("checking")).toBool();
  const int unknown=entry.completion.value(QStringLiteral("unknown_count")).toInt();
  if(checking)key=total.isNull()?QStringLiteral("recent.completion.checking"):QStringLiteral("recent.completion.checking_count");
  else if(state==QLatin1String("tool_uninitialized"))key=QStringLiteral("recent.completion.tool_uninitialized");
  else if(state==QLatin1String("unknown"))key=!total.isNull() && unknown>0?QStringLiteral("recent.completion.unknown_count"):QStringLiteral("recent.completion.unknown");
  else if(state==QLatin1String("ready") && !total.isNull())key=QStringLiteral("recent.completion.ready");
  return i18n_ ? i18n_->text(key,{{QStringLiteral("completed"),entry.completion.value(QStringLiteral("completed_count"))},
      {QStringLiteral("total"),total},{QStringLiteral("unknown"),unknown}}) : key;
}
QVariantList RecentModel::completionTargets(int limit,const QString& workflow) const {
  QVariantList result;
  int visible = 0;
  for (const auto& entry : rows_) {
    if (!workflow.isEmpty() && entry.workflow != workflow) continue;
    if (++visible > limit) break;
    if (entry.available && !entry.project_id.isEmpty())
      result.append(QVariantMap{{QStringLiteral("path"),entry.path},{QStringLiteral("project_id"),entry.project_id}});
  }
  return result;
}
void RecentModel::remove(const QString& path, const QString& identity) {
  for (int i = 0; i < rows_.size(); ++i) {
    if (rows_[i].path != path || rows_[i].project_id != identity) continue;
    beginRemoveRows({}, i, i);
    rows_.removeAt(i);
    endRemoveRows();
    emit countChanged();
    return;
  }
}
void RecentModel::setCompletion(const QString& path,const QString& identity,const QVariantMap& snapshot){
  for(int row=0;row<rows_.size();++row){auto& entry=rows_[row];
    if(entry.path==path && entry.project_id==identity){
      if (snapshot.value(QStringLiteral("checking")).toBool()
          && entry.completion.value(QStringLiteral("state")).toString() == QLatin1String("ready")) return;
      if (entry.completion == snapshot) return;
      entry.completion=snapshot;
      emit dataChanged(index(row),index(row),{CompletionTextRole,CompletionDetailRole,CompletionStateRole,CompletionRatioRole});return;}
  }
}

}  // namespace vocalis::app
