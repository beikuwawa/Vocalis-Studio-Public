#include "app/settings_controller.h"

#include <QCoreApplication>
#include <QFile>
#include <QFutureWatcher>
#include <QJsonDocument>
#include <QJsonObject>
#include <QDir>
#include <QFileInfo>
#include <QImageReader>
#include <QPainter>
#include <QPointer>
#include <QPromise>
#include <QThreadPool>
#include <QRunnable>
#include <algorithm>
#include <cmath>
#include <cstdio>

#include "app/i18n_catalog.h"
#include "app/theme.h"
#include "app/theme_persistence.h"
#include "app/fonts.h"

namespace vocalis::app {
namespace {

// 头像裁剪两步后台任务的回传载荷：工作线程只填值，不点名任何 QObject。
struct AvatarPreview {
  QImage image;
  QString path;
  QString error;
};

// 与 voicepack_backend.app_settings.LINK_KEYS 同序（协议 §6 settings.get.links）。
constexpr const char* kLinkKeys[SettingsController::kLinkCount] = {
    "bilibili", "wtlive", "wtliker", "fans", "contact"};

// 服务的 ui_language 值域（协议 §6）：顺序即设置页语言下拉的固定顺序。
constexpr const char* kLanguages[3] = {"zh_CN", "en", "ja"};

}  // namespace

SettingsController::SettingsController(ServiceClient* client, Theme* theme,
                                       I18nCatalog* i18n, QObject* parent)
    : QObject(parent), client_(client), theme_(theme), i18n_(i18n) {
  pending_ui_language_ = i18n_ ? i18n_->language() : QStringLiteral("zh_CN");
  if (i18n_) {
    // 即时切换语言：页内文案与语言下拉整体重算（选项文本随目录现算）。
    connect(i18n_, &I18nCatalog::languageChanged, this, [this] {
      emit labelsChanged();
      emit dataChanged();
      emit errorsChanged();
      emit statusTextChanged();
    });
  }
  if (theme_) {
    // 换肤成功（含外部 reload）：主题名/下拉选中随之刷新。
    connect(theme_, &Theme::changed, this, &SettingsController::themeNameChanged);
  }
  if (client_) {
    connect(client_, &ServiceClient::packEvent, this, [this](const QString& op, const QVariantMap& data) {
      if (op != QLatin1String("pack.fmod.default")) return;
      const QString path = data.value(QStringLiteral("project")).toString();
      if ((!loaded_ || path == baseline_.fmodProject) && path != default_fmod_project_) {
        default_fmod_project_ = path;
        emit dataChanged();
      }
    });
    // 服务就绪后补做上一次因未就绪而失败的那一次加载。上限：每次「变为就绪」
    // 最多补一次（pending 一次性消费），不装定时器、不做无界重试。
    connect(client_, &ServiceClient::stateChanged, this, [this] {
      if (!reload_pending_ || client_->state() != QLatin1String("ready")) return;
      reload_pending_ = false;
      // 日志时间线用：这一行就是「补做」时刻（与 failLoad 的 service_not_ready 配对）。
      std::fprintf(stderr, "frontend: settings reload after service ready\n");
      reload();
    });
  }
}

QString SettingsController::label(const QString& key) const {
  // 无目录（退化路径）回键本身：设置窗不构建于无目录路径，仅为防御。
  return i18n_ ? i18n_->text(key) : key;
}

QVariantMap SettingsController::linksMap() const {
  QVariantMap links;
  for (int i = 0; i < kLinkCount; ++i) {
    links.insert(QLatin1String(kLinkKeys[i]), links_[i]);
  }
  return links;
}

QString SettingsController::uiLanguage() const {
  return pending_ui_language_;
}

QStringList SettingsController::languageOptions() const {
  return {QStringLiteral("简体中文"), QStringLiteral("English"), QStringLiteral("日本語")};
}

int SettingsController::languageIndex() const {
  const QString current = uiLanguage();
  for (int i = 0; i < 3; ++i) {
    if (current == QLatin1String(kLanguages[i])) return i;
  }
  return 0;
}

QStringList SettingsController::themeOptions() const {
  return theme_persistence::availableThemes(
      client_ ? client_->workDir() : QCoreApplication::applicationDirPath());
}

QStringList SettingsController::themeLabels() const {
  // 下拉只给人看：优先主题 JSON 的 label（"Vocalis Light"），取不到回退 id。
  // 与 themeOptions 同序同长，QML 用同一 index 取两者，不另存映射。
  const QString root =
      client_ ? client_->workDir() : QCoreApplication::applicationDirPath();
  const QStringList names = themeOptions();
  QStringList labels;
  labels.reserve(names.size());
  for (const QString& name : names) {
    QString label = name;
    const QString path = theme_persistence::themeFileFor(name, root);
    if (!path.isEmpty()) {
      QFile file(path);
      if (file.open(QIODevice::ReadOnly)) {
        const QJsonDocument document = QJsonDocument::fromJson(file.readAll());
        const QString embedded =
            document.object().value(QStringLiteral("label")).toString().trimmed();
        if (!embedded.isEmpty()) label = embedded;
      }
    }
    labels.append(label);
  }
  return labels;
}

int SettingsController::themeIndex() const {
  const QStringList options = themeOptions();
  const int index = options.indexOf(themeName());
  return index >= 0 ? index : 0;
}

void SettingsController::setBusy(bool busy) {
  if (!busy) saving_ = false;
  if (busy_ == busy) return;
  busy_ = busy;
  emit busyChanged();
}

void SettingsController::setDirty(bool dirty) {
  if (dirty_ == dirty) return;
  dirty_ = dirty;
  emit dirtyChanged();
}

QString SettingsController::licenseText(bool thirdParty) const {
  const QDir root(client_ ? client_->workDir() : QCoreApplication::applicationDirPath());
  QFile file(root.filePath(thirdParty ? QStringLiteral("THIRD_PARTY_NOTICES.md")
                                      : QStringLiteral("LICENSE")));
  if (!file.open(QIODevice::ReadOnly)) return {};
  return QString::fromUtf8(file.readAll());
}

QVariantMap SettingsController::credits() const {
  QFile file(QStringLiteral(":/assets/credits/credits.json"));
  if (!file.open(QIODevice::ReadOnly)) return {};
  auto roster = QJsonDocument::fromJson(file.readAll()).object().toVariantMap();
  // Canvas loads the pixels asynchronously. Only the source aspect is needed for cropping.
  for (const auto& group : {QStringLiteral("developers"), QStringLiteral("thanks")}) {
    auto entries = roster.value(group).toList();
    for (auto& entry : entries) {
      auto person = entry.toMap();
      const auto filepath = QStringLiteral(":/assets/credits/") + person.value(QStringLiteral("avatar")).toString();
      const auto size = QImageReader(filepath).size();
      if (!size.isEmpty()) person.insert(QStringLiteral("aspect"), double(size.width()) / size.height());
      entry = person;
    }
    roster[group] = entries;
  }
  return roster;
}

void SettingsController::setSection(int section) {
  if (section_ == section || section < 0 || section > 4) return;
  section_ = section;
  emit sectionChanged();
}

void SettingsController::setError(const QString& code, const QString& text) {
  error_code_ = code;
  error_text_ = text;
  emit errorChanged();
}

void SettingsController::setStatusText(const QString& text) {
  status_text_ = text;
  emit statusTextChanged();
}

void SettingsController::clearFieldErrors() {
  const bool had = !(name_error_.isEmpty() && bio_error_.isEmpty() &&
                     links_error_.isEmpty() && avatar_error_.isEmpty() &&
                     project_parent_error_.isEmpty() &&
                     fmod_executable_error_.isEmpty() &&
                     fmod_project_error_.isEmpty() && general_error_.isEmpty());
  name_error_.clear();
  bio_error_.clear();
  links_error_.clear();
  avatar_error_.clear();
  project_parent_error_.clear();
  fmod_executable_error_.clear();
  fmod_project_error_.clear();
  general_error_.clear();
  if (had) emit errorsChanged();
}

void SettingsController::markEdited() {
  const bool changed = profileDirty() || generalDirty() || presetsDirty();
  if (dirty_ == changed) emit dirtyChanged();
  else setDirty(changed);
  setStatusText(QString());
}

bool SettingsController::profileDirty() const {
  if (!loaded_) return false;
  if (name_ != baseline_.name || bio_ != baseline_.bio || avatar_pending_ != AvatarPending::Keep) return true;
  for (int i = 0; i < kLinkCount; ++i) if (links_[i] != baseline_.links[i]) return true;
  return false;
}

bool SettingsController::generalDirty() const {
  return loaded_ && (project_parent_ != baseline_.projectParent || fmod_executable_ != baseline_.fmodExecutable
      || fmod_project_ != baseline_.fmodProject || pending_ui_language_ != baseline_.uiLanguage);
}

QString SettingsController::previewName() const {
  return name_.trimmed().isEmpty() ? label(QStringLiteral("home.creator")) : name_;
}

QString SettingsController::previewBio() const {
  return bio_.trimmed().isEmpty() ? label(QStringLiteral("settings.profile_bio_default")) : bio_;
}

void SettingsController::applySnapshot(const QVariantMap& payload, bool include_general, bool include_profile, bool include_presets) {
  settings_directory_ = payload.value(QStringLiteral("settings_directory"), settings_directory_).toString();
  if (include_profile) {
  const QVariantMap profile = payload.value(QStringLiteral("profile")).toMap();
  const QVariantMap links = profile.value(QStringLiteral("links")).toMap();
  name_ = profile.value(QStringLiteral("name")).toString();
  bio_ = profile.value(QStringLiteral("bio")).toString();
  for (int i = 0; i < kLinkCount; ++i) {
    links_[i] = links.value(QLatin1String(kLinkKeys[i])).toString();
  }
  const QVariantMap avatar = profile.value(QStringLiteral("avatar")).toMap();
  const QString avatar_path = avatar.value(QStringLiteral("path")).toString();
  avatar_url_ = avatar_path.isEmpty() ? QUrl() : QUrl::fromLocalFile(avatar_path);
  avatar_sha_ = avatar.value(QStringLiteral("sha256")).toString();
  baseline_.name = name_;
  baseline_.bio = bio_;
  for (int i = 0; i < kLinkCount; ++i) baseline_.links[i] = links_[i];
  baseline_.avatarUrl = avatar_url_;
  baseline_.avatarSha = avatar_sha_;
  avatar_pending_ = AvatarPending::Keep;
  avatar_pending_source_.clear();
  clearAvatarDraft();
  }

  // general 段只在「这次快照确实包含它」时落地。saveAll 的 profile 半步
  // 传 false——那时服务端还是旧的 general，覆盖了就等于把用户刚改的 FMOD
  // 路径丢回空串（2026-11-04 实测：保存后重开变空）。
  if (include_general) {
    const QVariantMap general = payload.value(QStringLiteral("general")).toMap();
    project_parent_ = general.value(QStringLiteral("project_parent")).toString();
    project_parent_effective_ =
        general.value(QStringLiteral("project_parent_effective")).toString();
    fmod_executable_ = general.value(QStringLiteral("fmod_executable")).toString();
    fmod_project_ = general.value(QStringLiteral("fmod_project")).toString();
    pending_ui_language_ = payload.value(QStringLiteral("ui_language"), pending_ui_language_).toString();
  }

  // general 基线同理：profile 半步不能把未保存的 general 冻成「干净」值，
  // 否则用户点放弃（discardAndClose）就恢复不回去了。
  if (include_general) {
    baseline_.projectParent = project_parent_;
    baseline_.fmodExecutable = fmod_executable_;
    if (default_fmod_project_ != fmod_project_) default_fmod_project_.clear();
    baseline_.fmodProject = fmod_project_;
    baseline_.uiLanguage = pending_ui_language_;
  }
  if (include_presets) {
    const QVariantMap definitions = payload.value(QStringLiteral("preset_definitions")).toMap();
    QStringList versions;
    for (const QVariant& version : payload.value(QStringLiteral("preset_versions")).toList()) versions << version.toString();
    const bool changed = definitions != preset_definitions_ || versions != preset_versions_;
    preset_definitions_ = definitions;
    preset_versions_ = versions;
    training_presets_ = payload.value(QStringLiteral("training_presets")).toMap();
    baseline_training_presets_ = training_presets_;
    weight_policy_ = payload.value(QStringLiteral("training_weight_policy")).toMap();
    baseline_weight_policy_ = weight_policy_;
    ++presets_revision_;
    if (changed) emit presetDefinitionsChanged();
    emit presetsChanged();
  }

  clearFieldErrors();
  if (!loaded_) {
    loaded_ = true;
    emit loadedChanged();
  }
  markEdited();
  emit dataChanged();
  if (include_profile) emit savedProfileChanged();
}

void SettingsController::failLoad(const QString& code, const QVariantMap& params) {
  if (code == QLatin1String("settings_busy")) {
    setError(code, label(QStringLiteral("settings.busy")));
    return;
  }
  if (code == QLatin1String("settings_invalid")) {
    // 损坏文件：目录渲染的 settings_invalid（含后端原文 detail）最有诊断价值。
    setError(code, i18n_ ? i18n_->message(code, params) : code);
    return;
  }
  setError(code, label(QStringLiteral("settings.load_failed")));
}

void SettingsController::failSave(const QString& code, const QVariantMap& params,
                                  bool general_op) {
  clearFieldErrors();
  if (code == QLatin1String("settings_conflict")) {
    setError(code, label(QStringLiteral("settings.conflict")));
    return;
  }
  if (code == QLatin1String("settings_busy")) {
    setError(code, label(QStringLiteral("settings.busy")));
    return;
  }
  if (code == QLatin1String("settings_invalid")) {
    // fields（协议 §6）→ 对应字段 error，内容为后端诊断原文（应用自有句式）。
    const QStringList fields = params.value(QStringLiteral("fields")).toStringList();
    const QString detail = params.value(QStringLiteral("detail")).toString();
    bool mapped = false;
    for (const QString& field : fields) {
      if (!general_op && field == QLatin1String("name")) { name_error_ = detail; mapped = true; }
      else if (!general_op && field == QLatin1String("bio")) { bio_error_ = detail; mapped = true; }
      else if (!general_op && field.startsWith(QLatin1String("links"))) {
        links_error_ = detail;
        mapped = true;
      } else if (!general_op && field == QLatin1String("avatar")) {
        avatar_error_ = detail;
        mapped = true;
      } else if (general_op && field == QLatin1String("project_parent")) {
        project_parent_error_ = detail;
        mapped = true;
      } else if (general_op && field == QLatin1String("fmod_executable")) {
        fmod_executable_error_ = detail;
        mapped = true;
      } else if (general_op && field == QLatin1String("fmod_project")) {
        fmod_project_error_ = detail;
        mapped = true;
      }
    }
    if (general_op && !mapped) general_error_ = label(QStringLiteral("settings.save_failed"));
    if (!general_op && fields.contains(QLatin1String("avatar")) && detail.isEmpty()) {
      avatar_error_ = label(QStringLiteral("settings.avatar_error"));
    }
    emit errorsChanged();
    setError(code, i18n_ ? i18n_->message(code, params) : code);
    return;
  }
  if (code == QLatin1String("bad_params") &&
      params.value(QStringLiteral("field")).toString()
          .startsWith(QLatin1String("avatar"))) {
    avatar_error_ = label(QStringLiteral("settings.avatar_error"));
    emit errorsChanged();
    setError(code, i18n_ ? i18n_->message(code, params) : code);
    return;
  }
  setError(code, i18n_ ? i18n_->message(code, params)
                       : label(QStringLiteral("settings.save_failed")));
}

void SettingsController::reload() {
  if (!client_ || busy_ || dirty_ || crop_busy_) return;
  setBusy(true);
  setError(QString(), QString());
  setStatusText(QString());
  clearFieldErrors();
  const auto generation = ++load_generation_;
  client_->settingsGet([this](bool ok, const QVariantMap& payload, const QString& code,
                              const QVariantMap& params) {
    setBusy(false);
    if (!ok) {
      // 只对「未就绪」欠账：其它失败（损坏文件/无权限）重试也只会再失败一次。
      if (code == QLatin1String("service_not_ready")) reload_pending_ = true;
      failLoad(code, params);
      return;
    }
    applySnapshot(payload);
  }, [owner = QPointer<SettingsController>(this), generation] {
    return owner && owner->load_generation_ == generation;
  });
}

void SettingsController::setField(const QString& key, const QString& value) {
  bool changed = false;
  if (key == QLatin1String("name")) {
    if (name_ != value) { name_ = value; name_error_.clear(); changed = true; }
  } else if (key == QLatin1String("bio")) {
    if (bio_ != value) { bio_ = value; bio_error_.clear(); changed = true; }
  } else {
    for (int i = 0; i < kLinkCount; ++i) {
      if (key == QLatin1String(kLinkKeys[i])) {
        if (links_[i] != value) { links_[i] = value; links_error_.clear(); changed = true; }
        break;
      }
    }
  }
  if (!changed) return;
  emit dataChanged();
  emit errorsChanged();
  markEdited();
}

void SettingsController::setGeneralField(const QString& key, const QString& value) {
  bool changed = false;
  if (key == QLatin1String("project_parent")) {
    if (project_parent_ != value) {
      project_parent_ = value;
      project_parent_error_.clear();
      changed = true;
    }
  } else if (key == QLatin1String("fmod_executable")) {
    if (fmod_executable_ != value) {
      fmod_executable_ = value;
      fmod_executable_error_.clear();
      changed = true;
    }
  } else if (key == QLatin1String("fmod_project")) {
    if (fmod_project_ != value) {
      fmod_project_ = value;
      fmod_project_error_.clear();
      changed = true;
    }
  }
  if (!changed) return;
  emit dataChanged();
  emit errorsChanged();
  markEdited();
}

void SettingsController::setGeneralFieldUrl(const QString& key, const QUrl& value) {
  if (!value.isLocalFile()) return;
  setGeneralField(key, value.toLocalFile());
}

void SettingsController::setAvatarSource(const QUrl& source) {
  if (!source.isLocalFile() || source.isEmpty()) return;
  clearAvatarDraft();
  avatar_url_ = source;
  avatar_pending_source_ = source;
  avatar_pending_ = AvatarPending::Replace;
  avatar_sha_.clear();
  avatar_error_.clear();
  emit dataChanged();
  emit errorsChanged();
  markEdited();
}

void SettingsController::beginAvatarCrop(const QUrl& source) {
  if (!loaded_ || busy_ || crop_busy_ || !source.isLocalFile() || source.isEmpty()) return;
  if (settings_directory_.isEmpty() || !QFileInfo(settings_directory_).isAbsolute()) {
    avatar_error_ = label(QStringLiteral("settings.avatar_error"));
    emit errorsChanged();
    return;
  }
  const QString cache = QDir(settings_directory_).filePath(QStringLiteral("cache"));
  if (!QDir().mkpath(cache)) {
    avatar_error_ = label(QStringLiteral("settings.avatar_error"));
    emit errorsChanged();
    return;
  }
  auto directory = std::make_shared<QTemporaryDir>(QDir(cache).filePath(QStringLiteral("avatar-editor-XXXXXX")));
  if (!directory->isValid()) {
    avatar_error_ = label(QStringLiteral("settings.avatar_error"));
    emit errorsChanged();
    return;
  }
  const quint64 generation = ++crop_generation_;
  crop_busy_ = true;
  crop_error_.clear();
  crop_visible_ = true;
  emit cropChanged();
  const QString source_path = source.toLocalFile();
  // 回投走 watcher 子对象，不走「工作线程判空后解引用 owner」：后者与主线程
  // 析构并发，判空到投递之间对象可能已销毁，且全局池在 main 返回后才排空。
  auto* watcher = new QFutureWatcher<AvatarPreview>(this);
  connect(watcher, &QFutureWatcher<AvatarPreview>::finished, this,
          [this, watcher, directory, generation] {
    const AvatarPreview out = watcher->result();
    watcher->deleteLater();
    if (crop_generation_ != generation) return;
    crop_busy_ = false;
    crop_error_ = out.error;
    if (out.error.isEmpty()) {
      crop_directory_ = directory;
      crop_image_ = out.image;
      crop_source_url_ = QUrl::fromLocalFile(out.path);
      crop_zoom_ = 1;
      crop_center_x_ = out.image.width() / 2.0;
      crop_center_y_ = out.image.height() / 2.0;
    }
    emit cropChanged();
  });
  QPromise<AvatarPreview> future;
  future.start();
  watcher->setFuture(future.future());
  // 目录文案在 GUI 线程取好再带进线程池（I18nCatalog 不保证跨线程安全）；
  // 三种失败原因的源文已在 i18n_keys.json 登记。
  const QString error_file_text = label(QStringLiteral("settings.avatar.error_file"));
  const QString error_pixels_text = label(QStringLiteral("settings.avatar.error_pixels"));
  const QString error_write_text = label(QStringLiteral("settings.avatar.error_write"));
  QThreadPool::globalInstance()->start(
      [source_path, directory, error_file_text, error_pixels_text, error_write_text,
       promise = std::move(future)]() mutable {
    QImage image;
    QString error;
    const QFileInfo info(source_path);
    if (!info.isFile() || info.isSymLink() || info.size() > 50LL * 1024 * 1024) {
      error = error_file_text;
    } else {
      QImageReader reader(source_path);
      reader.setAutoTransform(true);
      const QSize size = reader.size();
      if (size.isValid() && qint64(size.width()) * size.height() > 80000000) {
        error = error_pixels_text;
      } else {
        if (size.isValid() && std::max(size.width(), size.height()) > 1600)
          reader.setScaledSize(size.scaled(1600, 1600, Qt::KeepAspectRatio));
        image = reader.read();
        if (image.isNull()) error = reader.errorString();
        else if (std::max(image.width(), image.height()) > 1600)
          image = image.scaled(1600, 1600, Qt::KeepAspectRatio, Qt::SmoothTransformation);
      }
    }
    const QString preview = QDir(directory->path()).filePath(QStringLiteral("source.png"));
    if (error.isEmpty() && !image.save(preview, "PNG")) error = error_write_text;
    AvatarPreview out;
    out.image = std::move(image);
    out.path = preview;
    out.error = std::move(error);
    promise.addResult(std::move(out));
    promise.finish();
  });
}

void SettingsController::editAvatarCrop() {
  if (busy_ || crop_busy_) return;
  if (crop_image_.isNull()) { beginAvatarCrop(avatar_url_); return; }
  crop_zoom_ = 1;
  crop_center_x_ = crop_image_.width() / 2.0;
  crop_center_y_ = crop_image_.height() / 2.0;
  crop_error_.clear();
  crop_visible_ = true;
  emit cropChanged();
}

void SettingsController::clampCropCenter() {
  if (crop_image_.isNull()) return;
  const double half = std::min(crop_image_.width(), crop_image_.height()) / (2.0 * crop_zoom_);
  crop_center_x_ = std::clamp(crop_center_x_, half, crop_image_.width() - half);
  crop_center_y_ = std::clamp(crop_center_y_, half, crop_image_.height() - half);
}

void SettingsController::setCropZoom(double zoom) {
  if (crop_busy_ || crop_image_.isNull() || !std::isfinite(zoom)) return;
  crop_zoom_ = std::clamp(zoom, 1.0, 4.0);
  clampCropCenter();
  emit cropChanged();
}

void SettingsController::moveAvatarCrop(double dx, double dy) {
  if (crop_busy_ || crop_image_.isNull() || !std::isfinite(dx) || !std::isfinite(dy)) return;
  crop_center_x_ += dx;
  crop_center_y_ += dy;
  clampCropCenter();
  emit cropChanged();
}

void SettingsController::acceptAvatarCrop() {
  if (crop_busy_ || crop_image_.isNull() || !crop_directory_) return;
  clampCropCenter();
  const double side = std::min(crop_image_.width(), crop_image_.height()) / crop_zoom_;
  const QRectF rect(crop_center_x_ - side / 2, crop_center_y_ - side / 2, side, side);
  const QImage source = crop_image_;
  auto directory = crop_directory_;
  const quint64 generation = ++crop_generation_;
  const QString path = QDir(directory->path()).filePath(QStringLiteral("avatar-draft-%1.png").arg(generation));
  crop_busy_ = true;
  emit cropChanged();
  // 同 beginAvatarCrop：工作线程不再判空后解引用 owner，回投交给 watcher 子对象。
  auto* watcher = new QFutureWatcher<AvatarPreview>(this);
  connect(watcher, &QFutureWatcher<AvatarPreview>::finished, this,
          [this, watcher, directory, generation, path] {
    const AvatarPreview out = watcher->result();
    watcher->deleteLater();
    if (crop_generation_ != generation) { QFile::remove(path); return; }
    crop_busy_ = false;
    if (!out.error.isEmpty()) {
      crop_error_ = label(QStringLiteral("settings.avatar_error"));
      emit cropChanged();
      return;
    }
    if (avatar_draft_directory_ && avatar_pending_source_.isLocalFile()) {
      const QString previous = avatar_pending_source_.toLocalFile();
      if (QFileInfo(previous).absolutePath() == avatar_draft_directory_->path()) QFile::remove(previous);
    }
    avatar_draft_directory_ = directory;
    avatar_url_ = QUrl::fromLocalFile(out.path);
    avatar_pending_source_ = avatar_url_;
    avatar_pending_ = AvatarPending::Replace;
    avatar_sha_.clear();
    avatar_error_.clear();
    crop_visible_ = false;
    emit dataChanged();
    emit errorsChanged();
    emit cropChanged();
    markEdited();
  });
  QPromise<AvatarPreview> future;
  future.start();
  watcher->setFuture(future.future());
  QThreadPool::globalInstance()->start(
      [source, rect, directory, path, promise = std::move(future)]() mutable {
    QImage output(256, 256, QImage::Format_ARGB32);
    output.fill(Qt::transparent);
    QPainter painter(&output);
    painter.setRenderHint(QPainter::SmoothPixmapTransform);
    painter.drawImage(QRectF(0, 0, 256, 256), source, rect);
    painter.end();
    const bool ok = output.save(path, "PNG");
    AvatarPreview out;
    out.path = path;
    if (!ok) out.error = QStringLiteral("draft_write_failed");
    promise.addResult(std::move(out));
    promise.finish();
  });
}

void SettingsController::cancelAvatarCrop() {
  ++crop_generation_;
  crop_busy_ = false;
  crop_visible_ = false;
  crop_error_.clear();
  if (crop_directory_ != avatar_draft_directory_) {
    crop_directory_.reset();
    crop_image_ = QImage();
    crop_source_url_.clear();
  }
  emit cropChanged();
}

void SettingsController::clearAvatarDraft() {
  cancelAvatarCrop();
  crop_image_ = QImage();
  crop_source_url_.clear();
  crop_directory_.reset();
  avatar_draft_directory_.reset();
}

void SettingsController::clearAvatar() {
  if (avatar_pending_ == AvatarPending::Clear && avatar_url_.isEmpty()) return;
  avatar_url_.clear();
  avatar_sha_.clear();
  avatar_pending_ = AvatarPending::Clear;
  avatar_pending_source_.clear();
  clearAvatarDraft();
  avatar_error_.clear();
  emit dataChanged();
  emit errorsChanged();
  markEdited();
}

void SettingsController::saveProfile() {
  if (!client_ || busy_ || crop_busy_ || !loaded_) return;
  saving_ = true;
  setBusy(true);
  setError(QString(), QString());
  QVariantMap profile;
  profile.insert(QStringLiteral("name"), name_);
  profile.insert(QStringLiteral("bio"), bio_);
  profile.insert(QStringLiteral("links"), linksMap());
  client_->settingsSaveProfile(profile, avatarPayload(),
                               [this](bool ok, const QVariantMap& payload,
                                      const QString& code, const QVariantMap& params) {
                                 setBusy(false);
                                 if (!ok) {
                                   failSave(code, params, false);
                                   completeSaveAll(false);
                                   return;
                                 }
                                 applySnapshot(payload, false, true, false);
                                 setStatusText(label(QStringLiteral("settings.saved")));
                                 completeSaveAll(true);
                               });
}

QVariantMap SettingsController::avatarPayload() const {
  QVariantMap avatar;
  if (avatar_pending_ == AvatarPending::Clear) {
    avatar.insert(QStringLiteral("mode"), QStringLiteral("clear"));
  } else if (avatar_pending_ == AvatarPending::Replace) {
    avatar.insert(QStringLiteral("mode"), QStringLiteral("replace"));
    avatar.insert(QStringLiteral("source_path"), avatar_pending_source_.toLocalFile());
  } else {
    avatar.insert(QStringLiteral("mode"), QStringLiteral("keep"));
  }
  return avatar;
}

void SettingsController::saveGeneralThen(const std::function<void(bool)>& on_done) {
  // 只发 general 三键（协议 §6）；ui_language 永不经此通道（即时切换走
  // saveUiLanguage，避免把刚切的新语言覆盖回旧值）。
  QVariantMap general;
  general.insert(QStringLiteral("project_parent"), project_parent_);
  general.insert(QStringLiteral("fmod_executable"), fmod_executable_);
  general.insert(QStringLiteral("fmod_project"), fmod_project_);
  const bool language_changed = pending_ui_language_ != baseline_.uiLanguage;
  client_->settingsSaveGeneral(general, pending_ui_language_,
                               [this, on_done, language_changed](bool ok, const QVariantMap& payload,
                                               const QString& code,
                                               const QVariantMap& params) {
                                 setBusy(false);
                                 if (!ok) {
                                   failSave(code, params, true);
                                   on_done(false);
                                   return;
                                 }
                                 applySnapshot(payload, true, false, false);
                                 setStatusText(label(language_changed ? QStringLiteral("settings.language_saved_restart")
                                                                     : QStringLiteral("settings.saved")));
                                 on_done(true);
                               });
}

void SettingsController::saveGeneral() {
  if (!client_ || busy_ || !loaded_) return;
  saving_ = true;
  setBusy(true);
  setError(QString(), QString());
  saveGeneralThen([this](bool ok) { completeSaveAll(ok); });
}

int SettingsController::presetValue(const QString& version, const QString& field) const {
  return training_presets_.value(version).toMap().value(field).toInt();
}

int SettingsController::presetMinimum(const QString& version, const QString& field) const {
  const QVariantMap definition = preset_definitions_.value(version).toMap().value(field).toMap();
  return definition.value(QStringLiteral("automatic")).toBool() ? 0 : definition.value(QStringLiteral("minimum")).toInt();
}

int SettingsController::presetMaximum(const QString& version, const QString& field) const {
  return preset_definitions_.value(version).toMap().value(field).toMap().value(QStringLiteral("maximum")).toInt();
}

bool SettingsController::presetAutomatic(const QString& version, const QString& field) const {
  return preset_definitions_.value(version).toMap().value(field).toMap().value(QStringLiteral("automatic")).toBool();
}

void SettingsController::setPresetValue(const QString& version, const QString& field, int value) {
  if (!loaded_ || busy_ || !preset_definitions_.value(version).toMap().contains(field)
      || value < presetMinimum(version, field) || value > presetMaximum(version, field)) return;
  QVariantMap values = training_presets_.value(version).toMap();
  const QVariant next = value == 0 && presetAutomatic(version, field) ? QVariant() : QVariant(value);
  if (values.value(field) == next) return;
  values.insert(field, next);
  training_presets_.insert(version, values);
  ++presets_revision_; emit presetsChanged(); markEdited();
}

void SettingsController::resetTrainingPreset(const QString& version) {
  if (!loaded_ || busy_ || !preset_definitions_.contains(version)) return;
  QVariantMap values;
  const QVariantMap definitions = preset_definitions_.value(version).toMap();
  for (auto it = definitions.cbegin(); it != definitions.cend(); ++it) values.insert(it.key(), it.value().toMap().value(QStringLiteral("default")));
  training_presets_.insert(version, values);
  ++presets_revision_; emit presetsChanged(); markEdited();
}

void SettingsController::setWeightSaveMode(const QString& mode) {
  if (!loaded_ || busy_ || (mode != QLatin1String("auto") && mode != QLatin1String("manual"))) return;
  weight_policy_ = {{QStringLiteral("mode"), mode}};
  ++presets_revision_; emit presetsChanged(); markEdited();
}

void SettingsController::savePresetsThen(const std::function<void(bool)>& done) {
  client_->settingsSaveTrainingPresets(training_presets_,
      [this, done](bool ok, const QVariantMap& payload, const QString& code, const QVariantMap& params) {
    setBusy(false);
    if (!ok) { failSave(code, params, false); done(false); return; }
    applySnapshot(payload, false, false, true);
    setStatusText(label(QStringLiteral("settings.components.presets_saved")));
    emit trainingPresetsSaved();
    done(true);
  }, weight_policy_);
}

void SettingsController::saveTrainingPresets() {
  if (!client_ || busy_ || !loaded_) return;
  saving_ = true; setBusy(true); setError(QString(), QString());
  savePresetsThen([this](bool ok) { completeSaveAll(ok); });
}

void SettingsController::saveNextGroup() {
  if (profileDirty()) { saveProfile(); return; }
  if (generalDirty()) { saveGeneral(); return; }
  if (presetsDirty()) { saveTrainingPresets(); return; }
  save_all_ = false;
  if (close_after_save_) {
    close_after_save_ = false;
    if (show_close_confirm_) { show_close_confirm_ = false; emit closeConfirmChanged(); }
    emit closeRequested();
  }
}

void SettingsController::completeSaveAll(bool ok) {
  if (!ok) { save_all_ = false; close_after_save_ = false; markEdited(); return; }
  if (save_all_ || close_after_save_) { save_all_ = true; saveNextGroup(); }
}

void SettingsController::saveAll() {
  if (!client_ || busy_ || crop_busy_ || !loaded_) return;
  save_all_ = true;
  saveNextGroup();
}

void SettingsController::saveAllAndClose() {
  if (!client_ || busy_ || !loaded_) return;
  if (show_close_confirm_) {
    show_close_confirm_ = false;
    emit closeConfirmChanged();
  }
  close_after_save_ = true;
  saveAll();
}

void SettingsController::applyThemeAt(int index) {
  const QStringList options = themeOptions();
  if (index < 0 || index >= options.size() || !theme_ || !client_) return;
  const QString name = options.at(index);
  const QString file = theme_persistence::themeFileFor(name, client_->workDir());
  QString error;
  if (file.isEmpty() || !theme_->reload(file, &error)) {
    // 失败不改主题（reload 失败时当前主题不动）；诊断进 stderr。
    std::fprintf(stderr, "frontend: theme apply failed: %s\n",
                 (file.isEmpty() ? QStringLiteral("skin file missing: %1").arg(name)
                                 : error)
                     .toUtf8()
                     .constData());
    setError(QStringLiteral("theme_error"), label(QStringLiteral("settings.theme_error")));
    return;
  }
  theme_persistence::saveThemeName(name);
  setError(QString(), QString());
  setStatusText(QString());
}

void SettingsController::applyLanguageAt(int index) {
  if (index < 0 || index >= 3 || !i18n_) return;
  const QString code = QLatin1String(kLanguages[index]);
  if (code == uiLanguage()) return;
  pending_ui_language_ = code;
  emit dataChanged();
  markEdited();
}

void SettingsController::requestClose() {
  if (busy_ && saving_) { close_after_save_ = true; return; }
  if (busy_) {
    ++load_generation_;
    setBusy(false);
  }
  if (crop_visible_ || crop_busy_) { cancelAvatarCrop(); return; }
  if (dirty_) {
    if (!show_close_confirm_) {
      show_close_confirm_ = true;
      emit closeConfirmChanged();
    }
    return;
  }
  emit closeRequested();
}

void SettingsController::discardAndClose() {
  resetProfileDraft();
  resetGeneralDraft();
  training_presets_ = baseline_training_presets_;
  weight_policy_ = baseline_weight_policy_;
  ++presets_revision_; emit presetsChanged();
  emit errorsChanged();
  setDirty(false);
  if (show_close_confirm_) {
    show_close_confirm_ = false;
    emit closeConfirmChanged();
  }
  emit dataChanged();
  emit closeRequested();
}

void SettingsController::cancelClose() {
  if (!show_close_confirm_) return;
  show_close_confirm_ = false;
  close_after_save_ = false;
  emit closeConfirmChanged();
}

void SettingsController::discardPage() {
  if (!loaded_ || busy_ || crop_busy_) return;
  if (section_ == 0) resetProfileDraft();
  else if (section_ == 1) resetGeneralDraft();
  else return;
  setError({}, {});
  markEdited();
  emit errorsChanged();
  emit dataChanged();
}

void SettingsController::resetProfileDraft() {
  name_ = baseline_.name;
  bio_ = baseline_.bio;
  for (int i = 0; i < kLinkCount; ++i) links_[i] = baseline_.links[i];
  avatar_url_ = baseline_.avatarUrl;
  avatar_sha_ = baseline_.avatarSha;
  avatar_pending_ = AvatarPending::Keep;
  avatar_pending_source_.clear();
  clearAvatarDraft();
  name_error_.clear();
  bio_error_.clear();
  links_error_.clear();
  avatar_error_.clear();
}

void SettingsController::resetGeneralDraft() {
  project_parent_ = baseline_.projectParent;
  fmod_executable_ = baseline_.fmodExecutable;
  fmod_project_ = baseline_.fmodProject;
  pending_ui_language_ = baseline_.uiLanguage;
  project_parent_error_.clear();
  fmod_executable_error_.clear();
  fmod_project_error_.clear();
  general_error_.clear();
}

}  // namespace vocalis::app
