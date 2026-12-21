// 关联作品行（M4 B6）：最多 2 项，每项 = 三个文本字段 + 头像 + ≤3 条样音。
//
// 行对象直接暴露给 QML（QQmlListProperty<AuthorRelated>，frontend_qml.md §3 认可的
// 列表替身——行数极少且无滚动复用需求）；文本回写走 Q_INVOKABLE setter（dirty/草稿/
// 卡片刷新由控制器连接 changed() 统一处理），头像/样音选择同样落在本对象。
#pragma once

#include <QObject>
#include <QString>
#include <QUrl>
#include <QVariantMap>
#include <QtQml/qqmlregistration.h>

#include "app/author_models.h"

namespace vocalis::app {

class I18nCatalog;

class AuthorRelated : public QObject {
  Q_OBJECT
  // 匿名 QML 类型：让 qmllint/qmltypes 能解析 `property AuthorRelated related`，
  // 但 QML 侧不可自行实例化（只有控制器建行对象）。
  QML_ANONYMOUS
  Q_PROPERTY(QString workId READ workId CONSTANT)
  Q_PROPERTY(QString name READ name NOTIFY changed)
  Q_PROPERTY(QString description READ description NOTIFY changed)
  Q_PROPERTY(QString link READ link NOTIFY changed)
  Q_PROPERTY(QString linkError READ linkError NOTIFY changed)
  Q_PROPERTY(bool hasAvatar READ hasAvatar NOTIFY changed)
  // 封面/头像预览源：C++ 拼好 file:/// URL（未保存选择 → 本地文件；已保存 → 缓存）。
  Q_PROPERTY(QString avatarSource READ avatarSource NOTIFY changed)
  Q_PROPERTY(AuthorMediaModel* samples READ samples CONSTANT)

 public:
  explicit AuthorRelated(I18nCatalog* i18n, QObject* parent = nullptr);

  QString workId() const { return id_; }
  QString name() const { return name_; }
  QString description() const { return description_; }
  QString link() const { return link_; }
  QString linkError() const { return link_error_; }
  bool hasAvatar() const { return has_avatar_; }
  QString avatarSource() const { return avatar_source_; }
  AuthorMediaModel* samples() { return &samples_; }

  Q_INVOKABLE void setName(const QString& value);
  Q_INVOKABLE void setDescription(const QString& value);
  Q_INVOKABLE void setLink(const QString& value);
  Q_INVOKABLE void chooseAvatar(const QUrl& file);
  Q_INVOKABLE void clearAvatar();
  Q_INVOKABLE void chooseSample(int row, const QUrl& file);
  Q_INVOKABLE void removeSample(int row);
  // 追加一条空样音槽（最多 3 条；id 由后端在保存时校验唯一性）。
  Q_INVOKABLE void addSampleRow();

  // 服务文档行 → 行状态（info 行 + 预览素材路径）。
  void fillFrom(const QVariantMap& row, const QVariantMap& preview);
  // 行 → info 行（媒体输入登记到 media_inputs，见 collectInputs）。
  QVariantMap toInfo() const;
  // 行的未保存选择 → media_inputs.related_voicepacks[id]。
  void collectInputs(QVariantMap& media_inputs) const;

  void setPendingAvatar(const QString& path);

 signals:
  void changed();

 private:
  void refreshAvatarSource();
  void emitChanged();

 public:
  QString id_;
  QString name_;
  QString description_;
  QString link_;
  QString link_error_;
  bool has_avatar_ = false;
  bool clear_avatar_ = false;   // 用户显式移除已保存头像
  QString avatar_file_;         // 已保存头像的相对路径（info 行原样回传）
  QString avatar_source_;       // 已保存缓存路径（sha 命中）或本地选择路径
  QString avatar_local_;        // 未保存的本地选择
  AuthorMediaModel samples_;

 private:
  I18nCatalog* i18n_ = nullptr;  // 新样音槽的显示名
};

}  // namespace vocalis::app
