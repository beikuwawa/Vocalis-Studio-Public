// 设置覆盖层控制器（M4 B3）：settings.get/save.profile/save.general 走 ServiceClient
// 的 CAS 收口；页面数据/文案落成精确类型属性给 QML 绑定（QVariantMap 不出 C++）。
//
// 归属（docs/frontend_m4_settings_ui.md）：由 ShellController 持有并以
// `Shell.settings` 暴露；文案走页内 label* 属性（NOTIFY labelsChanged），
// 不加成 I18n 的 QML 属性（B2a 已登记避免属性膨胀）。
//
// dirty 与 baseline：reload 保存基线；setField/setGeneralField/头像操作置 dirty；
// 保存成功用服务投影刷新分组基线与 revision。常规语言随保存，下次启动生效；
// 主题/既有外观仍即时生效，不参与JSON表单dirty。
#pragma once

#include <QUrl>
#include <functional>
#include <memory>
#include <QImage>
#include <QTemporaryDir>

#include <QObject>
#include <QString>
#include <QStringList>

#include "app/service_client.h"
#include "app/theme.h"
#include "app/update_notice.h"

namespace vocalis::app {

class I18nCatalog;
class ServiceClient;
class Theme;

class SettingsController : public QObject {
  Q_OBJECT
  // ---- 状态 ----
  Q_PROPERTY(bool busy READ busy NOTIFY busyChanged)
  Q_PROPERTY(bool loaded READ loaded NOTIFY loadedChanged)
  Q_PROPERTY(bool dirty READ dirty NOTIFY dirtyChanged)
  Q_PROPERTY(bool profileDirty READ profileDirty NOTIFY dirtyChanged)
  Q_PROPERTY(bool generalDirty READ generalDirty NOTIFY dirtyChanged)
  Q_PROPERTY(bool presetsDirty READ presetsDirty NOTIFY dirtyChanged)
  Q_PROPERTY(QStringList presetVersions READ presetVersions NOTIFY presetDefinitionsChanged)
  Q_PROPERTY(int presetsRevision READ presetsRevision NOTIFY presetsChanged)
  Q_PROPERTY(QString weightSaveMode READ weightSaveMode NOTIFY presetsChanged)
  Q_PROPERTY(QString previewName READ previewName NOTIFY dataChanged)
  Q_PROPERTY(QString previewBio READ previewBio NOTIFY dataChanged)
  Q_PROPERTY(bool cropVisible READ cropVisible NOTIFY cropChanged)
  Q_PROPERTY(bool cropBusy READ cropBusy NOTIFY cropChanged)
  Q_PROPERTY(QUrl cropSourceUrl READ cropSourceUrl NOTIFY cropChanged)
  Q_PROPERTY(double cropSourceWidth READ cropSourceWidth NOTIFY cropChanged)
  Q_PROPERTY(double cropSourceHeight READ cropSourceHeight NOTIFY cropChanged)
  Q_PROPERTY(double cropCenterX READ cropCenterX NOTIFY cropChanged)
  Q_PROPERTY(double cropCenterY READ cropCenterY NOTIFY cropChanged)
  Q_PROPERTY(double cropZoom READ cropZoom WRITE setCropZoom NOTIFY cropChanged)
  Q_PROPERTY(QString cropError READ cropError NOTIFY cropChanged)
  Q_PROPERTY(int section READ section WRITE setSection NOTIFY sectionChanged)
  // 任务三 3c：从裁剪页「更换」跳进设置时，用这个计数器请求把焦点放到分离模型下拉。
  // 计数器（而不是 bool）是为了「连点两次也能再次聚焦」；设置页收到变化后 callLater 聚焦。
  Q_PROPERTY(int separationFocusToken READ separationFocusToken NOTIFY separationFocusTokenChanged)
  Q_PROPERTY(QVariantMap credits READ credits CONSTANT)
  Q_PROPERTY(UpdateNotice* updates READ updates CONSTANT)
  Q_PROPERTY(QString errorCode READ errorCode NOTIFY errorChanged)
  Q_PROPERTY(QString errorText READ errorText NOTIFY errorChanged)
  Q_PROPERTY(QString statusText READ statusText NOTIFY statusTextChanged)
  Q_PROPERTY(bool showCloseConfirm READ showCloseConfirm NOTIFY closeConfirmChanged)
  // ---- 资料（个人主页页）----
  Q_PROPERTY(QString name READ name NOTIFY dataChanged)
  Q_PROPERTY(QString bio READ bio NOTIFY dataChanged)
  Q_PROPERTY(QString linkBilibili READ linkBilibili NOTIFY dataChanged)
  Q_PROPERTY(QString linkWtlive READ linkWtlive NOTIFY dataChanged)
  Q_PROPERTY(QString linkWtliker READ linkWtliker NOTIFY dataChanged)
  Q_PROPERTY(QString linkFans READ linkFans NOTIFY dataChanged)
  Q_PROPERTY(QString linkContact READ linkContact NOTIFY dataChanged)
  Q_PROPERTY(QUrl avatarUrl READ avatarUrl NOTIFY dataChanged)
  Q_PROPERTY(QString avatarSha256 READ avatarSha256 NOTIFY dataChanged)
  // Home displays only the last successfully read/saved profile, never the
  // settings form's unsaved draft. Both are views of the same JSON authority.
  Q_PROPERTY(QString savedName READ savedName NOTIFY savedProfileChanged)
  Q_PROPERTY(QString savedBio READ savedBio NOTIFY savedProfileChanged)
  Q_PROPERTY(QUrl savedAvatarUrl READ savedAvatarUrl NOTIFY savedProfileChanged)
  // ---- 常规页 ----
  Q_PROPERTY(QString projectParent READ projectParent NOTIFY dataChanged)
  Q_PROPERTY(QString projectParentEffective READ projectParentEffective NOTIFY dataChanged)
  Q_PROPERTY(QString fmodExecutable READ fmodExecutable NOTIFY dataChanged)
  Q_PROPERTY(QString fmodProject READ fmodProject NOTIFY dataChanged)
  Q_PROPERTY(QString defaultFmodProject READ defaultFmodProject NOTIFY dataChanged)
  Q_PROPERTY(QString uiLanguage READ uiLanguage NOTIFY dataChanged)
  Q_PROPERTY(QStringList languageOptions READ languageOptions NOTIFY labelsChanged)
  Q_PROPERTY(int languageIndex READ languageIndex NOTIFY dataChanged)
  Q_PROPERTY(QString themeName READ themeName NOTIFY themeNameChanged)
  Q_PROPERTY(QStringList themeOptions READ themeOptions NOTIFY labelsChanged)
  // 皮肤显示名（主题 JSON 的 label，缺省回退 id）：下拉展示用，不参与持久化。
  Q_PROPERTY(QStringList themeLabels READ themeLabels NOTIFY labelsChanged)
  Q_PROPERTY(int themeIndex READ themeIndex NOTIFY themeNameChanged)
  // ---- 字段级错误 ----
  Q_PROPERTY(QString nameError READ nameError NOTIFY errorsChanged)
  Q_PROPERTY(QString bioError READ bioError NOTIFY errorsChanged)
  Q_PROPERTY(QString linksError READ linksError NOTIFY errorsChanged)
  Q_PROPERTY(QString avatarError READ avatarError NOTIFY errorsChanged)
  Q_PROPERTY(QString projectParentError READ projectParentError NOTIFY errorsChanged)
  Q_PROPERTY(QString fmodExecutableError READ fmodExecutableError NOTIFY errorsChanged)
  Q_PROPERTY(QString fmodProjectError READ fmodProjectError NOTIFY errorsChanged)
  Q_PROPERTY(QString generalError READ generalError NOTIFY errorsChanged)

  // ---- 页内文案（i18n_keys.json 的 settings.*；统一 NOTIFY labelsChanged）----
  Q_PROPERTY(QString labelTitle READ labelTitle NOTIFY labelsChanged)
  Q_PROPERTY(QString labelProfile READ labelProfile NOTIFY labelsChanged)
  Q_PROPERTY(QString labelGeneral READ labelGeneral NOTIFY labelsChanged)
  Q_PROPERTY(QString labelAppearance READ labelAppearance NOTIFY labelsChanged)
  Q_PROPERTY(QString labelName READ labelName NOTIFY labelsChanged)
  Q_PROPERTY(QString labelBio READ labelBio NOTIFY labelsChanged)
  Q_PROPERTY(QString labelAvatar READ labelAvatar NOTIFY labelsChanged)
  Q_PROPERTY(QString labelAvatarChange READ labelAvatarChange NOTIFY labelsChanged)
  Q_PROPERTY(QString labelAvatarClear READ labelAvatarClear NOTIFY labelsChanged)
  Q_PROPERTY(QString labelLinks READ labelLinks NOTIFY labelsChanged)
  Q_PROPERTY(QString labelLinkBilibili READ labelLinkBilibili NOTIFY labelsChanged)
  Q_PROPERTY(QString labelLinkWtlive READ labelLinkWtlive NOTIFY labelsChanged)
  Q_PROPERTY(QString labelLinkWtliker READ labelLinkWtliker NOTIFY labelsChanged)
  Q_PROPERTY(QString labelLinkFans READ labelLinkFans NOTIFY labelsChanged)
  Q_PROPERTY(QString labelLinkContact READ labelLinkContact NOTIFY labelsChanged)
  Q_PROPERTY(QString labelProjectParent READ labelProjectParent NOTIFY labelsChanged)
  Q_PROPERTY(QString labelProjectParentHint READ labelProjectParentHint NOTIFY labelsChanged)
  Q_PROPERTY(QString labelProjectParentEffective READ labelProjectParentEffective NOTIFY labelsChanged)
  Q_PROPERTY(QString labelFmodExecutable READ labelFmodExecutable NOTIFY labelsChanged)
  Q_PROPERTY(QString labelFmodProject READ labelFmodProject NOTIFY labelsChanged)
  Q_PROPERTY(QString labelChoose READ labelChoose NOTIFY labelsChanged)
  Q_PROPERTY(QString labelChooseAvatar READ labelChooseAvatar NOTIFY labelsChanged)
  Q_PROPERTY(QString labelChooseExe READ labelChooseExe NOTIFY labelsChanged)
  Q_PROPERTY(QString labelChooseFspro READ labelChooseFspro NOTIFY labelsChanged)
  Q_PROPERTY(QString labelUiLanguage READ labelUiLanguage NOTIFY labelsChanged)
  Q_PROPERTY(QString labelTheme READ labelTheme NOTIFY labelsChanged)
  Q_PROPERTY(QString labelSave READ labelSave NOTIFY labelsChanged)
  Q_PROPERTY(QString labelCancel READ labelCancel NOTIFY labelsChanged)
  Q_PROPERTY(QString labelClose READ labelClose NOTIFY labelsChanged)
  Q_PROPERTY(QString labelRetry READ labelRetry NOTIFY labelsChanged)
  Q_PROPERTY(QString labelSaved READ labelSaved NOTIFY labelsChanged)
  Q_PROPERTY(QString labelUnsaved READ labelUnsaved NOTIFY labelsChanged)
  Q_PROPERTY(QString labelDiscard READ labelDiscard NOTIFY labelsChanged)
  Q_PROPERTY(QString labelSaveAndClose READ labelSaveAndClose NOTIFY labelsChanged)
  Q_PROPERTY(QString labelConfirmClose READ labelConfirmClose NOTIFY labelsChanged)
  Q_PROPERTY(QString labelLoadFailed READ labelLoadFailed NOTIFY labelsChanged)
  Q_PROPERTY(QString labelSaveFailed READ labelSaveFailed NOTIFY labelsChanged)
  Q_PROPERTY(QString labelAvatarError READ labelAvatarError NOTIFY labelsChanged)
  Q_PROPERTY(QString labelThemeError READ labelThemeError NOTIFY labelsChanged)
  Q_PROPERTY(QString labelConflict READ labelConflict NOTIFY labelsChanged)
  Q_PROPERTY(QString labelBusy READ labelBusy NOTIFY labelsChanged)
  Q_PROPERTY(QString labelFilterImages READ labelFilterImages NOTIFY labelsChanged)
  Q_PROPERTY(QString labelFilterExe READ labelFilterExe NOTIFY labelsChanged)
  Q_PROPERTY(QString labelFilterFspro READ labelFilterFspro NOTIFY labelsChanged)

 public:
  static constexpr int kLinkCount = 5;

  SettingsController(ServiceClient* client, Theme* theme, I18nCatalog* i18n,
                     QObject* parent = nullptr);

  bool busy() const { return busy_; }
  bool loaded() const { return loaded_; }
  bool dirty() const { return dirty_; }
  bool profileDirty() const;
  bool generalDirty() const;
  bool presetsDirty() const { return loaded_ && (training_presets_ != baseline_training_presets_ || weight_policy_ != baseline_weight_policy_); }
  QString weightSaveMode() const { return weight_policy_.value(QStringLiteral("mode")).toString(); }
  QStringList presetVersions() const { return preset_versions_; }
  int presetsRevision() const { return presets_revision_; }
  QString previewName() const;
  QString previewBio() const;
  bool cropVisible() const { return crop_visible_; }
  bool cropBusy() const { return crop_busy_; }
  QUrl cropSourceUrl() const { return crop_source_url_; }
  double cropSourceWidth() const { return crop_image_.width(); }
  double cropSourceHeight() const { return crop_image_.height(); }
  double cropCenterX() const { return crop_center_x_; }
  double cropCenterY() const { return crop_center_y_; }
  double cropZoom() const { return crop_zoom_; }
  QString cropError() const { return crop_error_; }
  int section() const { return section_; }
  int separationFocusToken() const { return separation_focus_token_; }
  QVariantMap credits() const;
  Q_INVOKABLE QString licenseText(bool thirdParty) const;
  UpdateNotice* updates() const { return updates_; }
  QString errorCode() const { return error_code_; }
  QString errorText() const { return error_text_; }
  QString statusText() const { return status_text_; }
  bool showCloseConfirm() const { return show_close_confirm_; }

  QString name() const { return name_; }
  QString bio() const { return bio_; }
  QString linkBilibili() const { return links_[0]; }
  QString linkWtlive() const { return links_[1]; }
  QString linkWtliker() const { return links_[2]; }
  QString linkFans() const { return links_[3]; }
  QString linkContact() const { return links_[4]; }
  QUrl avatarUrl() const { return avatar_url_; }
  QString avatarSha256() const { return avatar_sha_; }
  QString savedName() const { return baseline_.name; }
  QString savedBio() const { return baseline_.bio; }
  QUrl savedAvatarUrl() const { return baseline_.avatarUrl; }

  QString projectParent() const { return project_parent_; }
  QString projectParentEffective() const { return project_parent_effective_; }
  QString fmodExecutable() const { return fmod_executable_; }
  QString fmodProject() const { return fmod_project_; }
  QString defaultFmodProject() const { return loaded_ ? default_fmod_project_ : QString(); }
  QString uiLanguage() const;
  QStringList languageOptions() const;
  int languageIndex() const;
  QString themeName() const { return theme_ ? theme_->name() : QString(); }
  QStringList themeOptions() const;
  QStringList themeLabels() const;
  int themeIndex() const;

  QString nameError() const { return name_error_; }
  QString bioError() const { return bio_error_; }
  QString linksError() const { return links_error_; }
  QString avatarError() const { return avatar_error_; }
  QString projectParentError() const { return project_parent_error_; }
  QString fmodExecutableError() const { return fmod_executable_error_; }
  QString fmodProjectError() const { return fmod_project_error_; }
  QString generalError() const { return general_error_; }

  // ---- 页内文案（text(key) 的零参投影）----
  QString labelTitle() const { return label(QStringLiteral("settings.title")); }
  QString labelProfile() const { return label(QStringLiteral("settings.profile")); }
  QString labelGeneral() const { return label(QStringLiteral("settings.general")); }
  QString labelAppearance() const { return label(QStringLiteral("settings.appearance")); }
  QString labelName() const { return label(QStringLiteral("settings.name")); }
  QString labelBio() const { return label(QStringLiteral("settings.bio")); }
  QString labelAvatar() const { return label(QStringLiteral("settings.avatar")); }
  QString labelAvatarChange() const { return label(QStringLiteral("settings.avatar_change")); }
  QString labelAvatarClear() const { return label(QStringLiteral("settings.avatar_clear")); }
  QString labelLinks() const { return label(QStringLiteral("settings.links")); }
  QString labelLinkBilibili() const { return label(QStringLiteral("settings.link_bilibili")); }
  QString labelLinkWtlive() const { return label(QStringLiteral("settings.link_wtlive")); }
  QString labelLinkWtliker() const { return label(QStringLiteral("settings.link_wtliker")); }
  QString labelLinkFans() const { return label(QStringLiteral("settings.link_fans")); }
  QString labelLinkContact() const { return label(QStringLiteral("settings.link_contact")); }
  QString labelProjectParent() const { return label(QStringLiteral("settings.project_parent")); }
  QString labelProjectParentHint() const {
    return label(QStringLiteral("settings.project_parent_hint"));
  }
  QString labelProjectParentEffective() const {
    return label(QStringLiteral("settings.project_parent_effective"));
  }
  QString labelFmodExecutable() const { return label(QStringLiteral("settings.fmod_executable")); }
  QString labelFmodProject() const { return label(QStringLiteral("settings.fmod_project")); }
  QString labelChoose() const { return label(QStringLiteral("settings.choose")); }
  QString labelChooseAvatar() const { return label(QStringLiteral("settings.choose_avatar")); }
  QString labelChooseExe() const { return label(QStringLiteral("settings.choose_exe")); }
  QString labelChooseFspro() const { return label(QStringLiteral("settings.choose_fspro")); }
  QString labelUiLanguage() const { return label(QStringLiteral("settings.ui_language")); }
  QString labelTheme() const { return label(QStringLiteral("settings.theme")); }
  QString labelSave() const { return label(QStringLiteral("settings.save")); }
  QString labelCancel() const { return label(QStringLiteral("settings.cancel")); }
  QString labelClose() const { return label(QStringLiteral("settings.close")); }
  QString labelRetry() const { return label(QStringLiteral("settings.retry")); }
  QString labelSaved() const { return label(QStringLiteral("settings.saved")); }
  QString labelUnsaved() const { return label(QStringLiteral("settings.unsaved")); }
  QString labelDiscard() const { return label(QStringLiteral("settings.discard")); }
  QString labelSaveAndClose() const { return label(QStringLiteral("settings.save_and_close")); }
  QString labelConfirmClose() const { return label(QStringLiteral("settings.confirm_close")); }
  QString labelLoadFailed() const { return label(QStringLiteral("settings.load_failed")); }
  QString labelSaveFailed() const { return label(QStringLiteral("settings.save_failed")); }
  QString labelAvatarError() const { return label(QStringLiteral("settings.avatar_error")); }
  QString labelThemeError() const { return label(QStringLiteral("settings.theme_error")); }
  QString labelConflict() const { return label(QStringLiteral("settings.conflict")); }
  QString labelBusy() const { return label(QStringLiteral("settings.busy")); }
  QString labelFilterImages() const { return label(QStringLiteral("settings.filter_images")); }
  QString labelFilterExe() const { return label(QStringLiteral("settings.filter_exe")); }
  QString labelFilterFspro() const { return label(QStringLiteral("settings.filter_fspro")); }

  // ---- Q_INVOKABLE（QML 侧唯一入口，零 JS）----
  Q_INVOKABLE void reload();
  Q_INVOKABLE void setField(const QString& key, const QString& value);
  Q_INVOKABLE void setGeneralField(const QString& key, const QString& value);
  // 目录/文件选择器回调：QUrl → 本地路径转换留在 C++（QML 零 JS 纪律，同
  // ServiceClient::openLocalFolder）。
  Q_INVOKABLE void setGeneralFieldUrl(const QString& key, const QUrl& value);
  Q_INVOKABLE void setAvatarSource(const QUrl& source);
  Q_INVOKABLE void beginAvatarCrop(const QUrl& source);
  Q_INVOKABLE void editAvatarCrop();
  Q_INVOKABLE void moveAvatarCrop(double dx, double dy);
  Q_INVOKABLE void setCropZoom(double zoom);
  Q_INVOKABLE void acceptAvatarCrop();
  Q_INVOKABLE void cancelAvatarCrop();
  Q_INVOKABLE void clearAvatar();
  Q_INVOKABLE void saveProfile();
  Q_INVOKABLE void saveGeneral();
  Q_INVOKABLE int presetValue(const QString& version, const QString& field) const;
  Q_INVOKABLE int presetMinimum(const QString& version, const QString& field) const;
  Q_INVOKABLE int presetMaximum(const QString& version, const QString& field) const;
  Q_INVOKABLE bool presetAutomatic(const QString& version, const QString& field) const;
  Q_INVOKABLE void setPresetValue(const QString& version, const QString& field, int value);
  Q_INVOKABLE void resetTrainingPreset(const QString& version);
  Q_INVOKABLE void saveTrainingPresets();
  Q_INVOKABLE void setWeightSaveMode(const QString& mode);
  Q_INVOKABLE void saveAll();
  // 确认条的「保存并关闭」：两个保存都成功才关，失败留在页上（close_after_save_ 复位）。
  Q_INVOKABLE void saveAllAndClose();
  Q_INVOKABLE void applyThemeAt(int index);
  Q_INVOKABLE void applyLanguageAt(int index);
  Q_INVOKABLE void requestClose();
  Q_INVOKABLE void discardAndClose();
  Q_INVOKABLE void discardPage();
  Q_INVOKABLE void cancelClose();

 signals:
  void busyChanged();
  void loadedChanged();
  void dirtyChanged();
  void sectionChanged();
  void separationFocusTokenChanged();
  void errorChanged();
  void statusTextChanged();
  void closeConfirmChanged();
  void dataChanged();
  void savedProfileChanged();
  void errorsChanged();
  void labelsChanged();
  void themeNameChanged();
  void cropChanged();
  void presetsChanged();
  void trainingPresetsSaved();
  void presetDefinitionsChanged();
  // 关闭请求（requestClose 干净时 / discardAndClose / 保存并关闭成功）：
  // QML 侧 popup.close()。
  void closeRequested();

 public slots:
  void setSection(int section);
  // 3c：把「请求聚焦分离模型下拉」记成一次事件（计数器 +1），供设置页消费。
  Q_INVOKABLE void requestSeparationFocus() {
    ++separation_focus_token_;
    emit separationFocusTokenChanged();
  }

 private:
  UpdateNotice* const updates_ = new UpdateNotice(this);

  struct Baseline {
    QString name;
    QString bio;
    QString links[kLinkCount];
    QUrl avatarUrl;
    QString avatarSha;
    QString projectParent;
    QString fmodExecutable;
    QString fmodProject;
    QString uiLanguage;
  };

  enum class AvatarPending { Keep, Clear, Replace };

  QString label(const QString& key) const;
  QVariantMap linksMap() const;
  QVariantMap avatarPayload() const;
  void setBusy(bool busy);
  void setDirty(bool dirty);
  void setSectionValue(int section);
  void setError(const QString& code, const QString& text);
  void setStatusText(const QString& text);
  void clearFieldErrors();
  void markEdited();
  // include_general=false 只落 profile 部分（name/bio/links/avatar）。
  // saveAll 分两步提交：profile 成功后的快照里 general 还是服务端旧值，
  // 全量应用会把本地未保存的 general 冲掉，随后那一步就会把空值存进去。
  void applySnapshot(const QVariantMap& payload, bool include_general = true, bool include_profile = true, bool include_presets = true);
  void clampCropCenter();
  void clearAvatarDraft();
  void resetProfileDraft();
  void resetGeneralDraft();
  void failLoad(const QString& code, const QVariantMap& params);
  void failSave(const QString& code, const QVariantMap& params, bool general_op);
  void saveGeneralThen(const std::function<void(bool ok)>& on_done);
  void savePresetsThen(const std::function<void(bool ok)>& on_done);
  void completeSaveAll(bool ok);
  void saveNextGroup();

  ServiceClient* client_ = nullptr;
  Theme* theme_ = nullptr;
  I18nCatalog* i18n_ = nullptr;

  quint64 load_generation_ = 0;
  bool busy_ = false;
  bool saving_ = false;
  bool save_all_ = false;
  bool loaded_ = false;
  // 冷启动抢跑：服务未就绪时 settings.get 立即回 service_not_ready，页面装载
  // 时那一次读取就丢了。这里只记「欠一次」，等状态变为 ready 时补做一次。
  bool reload_pending_ = false;
  bool dirty_ = false;
  int section_ = 0;
  int separation_focus_token_ = 0;
  bool show_close_confirm_ = false;
  bool close_after_save_ = false;
  QString error_code_;
  QString error_text_;
  QString status_text_;

  QString name_;
  QString bio_;
  QString links_[kLinkCount];
  QUrl avatar_url_;
  QString avatar_sha_;
  QString project_parent_;
  QString project_parent_effective_;
  QString fmod_executable_;
  QString fmod_project_;
  QString default_fmod_project_;
  QString pending_ui_language_;
  QString settings_directory_;
  QVariantMap training_presets_;
  QVariantMap baseline_training_presets_;
  QVariantMap weight_policy_;
  QVariantMap baseline_weight_policy_;
  QVariantMap preset_definitions_;
  QStringList preset_versions_;
  int presets_revision_ = 0;
  bool crop_visible_ = false;
  bool crop_busy_ = false;
  quint64 crop_generation_ = 0;
  QImage crop_image_;
  QUrl crop_source_url_;
  double crop_center_x_ = 0;
  double crop_center_y_ = 0;
  double crop_zoom_ = 1;
  QString crop_error_;
  std::shared_ptr<QTemporaryDir> crop_directory_;
  std::shared_ptr<QTemporaryDir> avatar_draft_directory_;

  QString name_error_;
  QString bio_error_;
  QString links_error_;
  QString avatar_error_;
  QString project_parent_error_;
  QString fmod_executable_error_;
  QString fmod_project_error_;
  QString general_error_;

  Baseline baseline_;
  AvatarPending avatar_pending_ = AvatarPending::Keep;
  QUrl avatar_pending_source_;
};

}  // namespace vocalis::app
