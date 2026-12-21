#include "app/author_controller.h"

#include <QTimer>
#include <QRegularExpression>
#include <QUuid>
#include <QUrl>

#include "app/i18n_catalog.h"
#include "app/service_client.h"

namespace vocalis::app {
namespace {

QString text_of(const QVariantMap& map, const char* key) {
  return map.value(QLatin1String(key)).toString();
}

constexpr int kLanguageLimit = 3;

}  // namespace

AuthorController::AuthorController(ServiceClient* client, I18nCatalog* i18n, QObject* parent)
    : QObject(parent), client_(client), i18n_(i18n), player_(std::make_unique<PlaybackController>()) {
  preview_timer_.setSingleShot(true);
  connect(&preview_timer_, &QTimer::timeout, this, &AuthorController::startPreviewIfIdle);
  draft_timer_.setSingleShot(true);
  connect(&draft_timer_, &QTimer::timeout, this, [this] {
    if (!has_work_ || busy_ || !dirty_) return;
    request(QStringLiteral("author.draft.save"),
            {{QStringLiteral("info"), buildInfo()},
             {QStringLiteral("media_inputs"), buildMediaInputs()},
             {QStringLiteral("expected_revision"), revision_}});
  });
  if (client_) {
    connect(client_, &ServiceClient::projectOpened, this, [this] {
      ++project_generation_;
      session_path_.clear();
      applied_generation_ = -1;
      if (active_) ensureSession();
    });
    connect(client_, &ServiceClient::authorEvent, this, &AuthorController::applyEvent);
  }
  if (i18n_) {
    // 即时切语言：所有渲染字符串按目录现算（面板不重建、不 retranslate）。
    connect(i18n_, &I18nCatalog::languageChanged, this, [this] {
      refreshOptions();
      renderPlan();
      emit stepChanged();
      emit formChanged();
      emit relatedChanged();
      emit stateChanged();
    });
    refreshOptions();
  }
}

AuthorController::~AuthorController() = default;

void AuthorController::setActive(bool active) {
  if (active_ == active) return;
  active_ = active;
  if (active_) ensureSession();
}

void AuthorController::refreshOptions() {
  if (!i18n_) return;
  const QStringList language_keys = languages_.checkedKeys();
  const QStringList tag_keys = tags_.checkedKeys();
  // 语言：值（后端稳定码）与显示名各有目录键——源码里不放 CJK 字面量。
  static const char* kLanguageCodes[] = {
      "author.langcode.zh", "author.langcode.en", "author.langcode.ru",
      "author.langcode.de", "author.langcode.ja", "author.langcode.fr",
      "author.langcode.it", "author.langcode.sv", "author.langcode.es"};
  static const char* kLanguageLabels[] = {
      "author.lang.zh", "author.lang.en", "author.lang.ru", "author.lang.de",
      "author.lang.ja", "author.lang.fr", "author.lang.it", "author.lang.sv",
      "author.lang.es"};
  QVector<AuthorOptionModel::Item> languages;
  for (int index = 0; index < 9; ++index) {
    AuthorOptionModel::Item item;
    item.key = i18n_->text(QLatin1String(kLanguageCodes[index]));
    item.label = i18n_->text(QLatin1String(kLanguageLabels[index]));
    languages.push_back(item);
  }
  languages_.setItems(std::move(languages));
  languages_.setCheckedKeys(language_keys);

  // 标签：值即显示名（同一目录键两用）。
  static const char* kTagKeys[] = {"author.tag.land",    "author.tag.air",
                                   "author.tag.naval",   "author.tag.radio",
                                   "author.tag.missile", "author.tag.music",
                                   "author.tag.noise",   "author.tag.crew"};
  QVector<AuthorOptionModel::Item> tags;
  for (const char* key : kTagKeys) {
    AuthorOptionModel::Item item;
    item.key = i18n_->text(QLatin1String(key));
    item.label = item.key;
    tags.push_back(item);
  }
  tags_.setItems(std::move(tags));
  tags_.setCheckedKeys(tag_keys);
}

void AuthorController::ensureSession() {
  if (!client_) return;
  const QString path = client_->openedPath();
  if (path.isEmpty()) {
    clearSession();
    return;
  }
  if (!session_path_.isEmpty() && session_path_ == path
      && applied_generation_ == project_generation_) {
    return;
  }
  // 会话/项目真的变了：输出位置必须按新文档重算建议路径，不能沿用上一个项目
  // 的（否则 B 的发布写进 A 的建议目录）。同一路径的代际刷新不清（保留用户输入）。
  if (session_path_ != path) {
    output_path_.clear();
    // 旧会话在飞的预览结果按代次作废（A 的封面不能画到 B 上）。
    preview_timer_.stop();
    preview_dirty_ = false;
    ++preview_generation_;
  }
  session_path_ = path;
  applied_generation_ = project_generation_;
  client_->authorRequest(QStringLiteral("author.session.open"),
                         {{QStringLiteral("path"), path}},
                         [this](bool ok, const QVariantMap& payload, const QString& code,
                                const QVariantMap& params) {
                           if (!ok) {
                             setError(code, params.value(QStringLiteral("detail")).toString());
                             clearSession();
                             return;
                           }
                           error_code_.clear();
                           error_detail_.clear();
                           fillDocument(payload);
                           // 「应用个人资料」的数据源（只读，毫秒级）。
                           client_->authorRequest(QStringLiteral("author.profile"), {},
                                                  [this](bool ok2, const QVariantMap& profile,
                                                         const QString&, const QVariantMap&) {
                                                    if (ok2) {
                                                      profile_ = profile.value(QStringLiteral("profile")).toMap();
                                                      emit stateChanged();
                                                    }
                                                  });
                         });
}

void AuthorController::clearSession() {
  has_work_ = false;
  revision_ = 0;
  dirty_ = false;
  busy_ = false;
  plan_.clear();
  plan_report_.clear();
  distributions_count_ = 0;
  // 输出位置是项目私有状态：不清会让下一个项目的发布沿用上一个项目的建议目录。
  output_path_.clear();
  // 旧会话的预览按代次作废：清空后迟到的结果不得再落封面。
  preview_timer_.stop();
  preview_dirty_ = false;
  ++preview_generation_;
  // 会话身份一并失效：下次 setActive/就绪会真正重开，而不是被「已应用」短路。
  session_path_.clear();
  applied_generation_ = -1;
  for (AuthorRelated* row : related_) row->deleteLater();
  related_.clear();
  samples_.setItems({});
  banks_.setItems({});
  languages_.setCheckedKeys({});
  tags_.setCheckedKeys({});
  for (int field = 0; field < FieldCount; ++field) fields_[field].clear();
  cover_saved_ = false;
  cover_local_.clear();
  cover_cached_.clear();
  cover_source_name_.clear();
  clear_cover_ = false;
  audio_paths_.clear();
  card_size_text_.clear();
  version_note_rows_.clear();
  version_note_baseline_.clear();
  ++cover_display_generation_;
  emit sessionChanged();
  emit formChanged();
  emit relatedChanged();
  emit planChanged();
  emit stateChanged();
}

void AuthorController::requestLoad() {
  client_->authorRequest(QStringLiteral("author.load"), {},
                         [this](bool ok, const QVariantMap& payload, const QString& code,
                                const QVariantMap& params) {
                           if (!ok) {
                             setError(code, params.value(QStringLiteral("detail")).toString());
                             return;
                           }
                           fillDocument(payload);
                           emit stateChanged();
                         });
}

// ---------------------------------------------------------------- 文档回填

void AuthorController::fillDocument(const QVariantMap& doc) {
  has_work_ = true;
  revision_ = doc.value(QStringLiteral("revision")).toInt();
  distributions_count_ = doc.value(QStringLiteral("distributions_count")).toInt();
  QVariantMap info = doc.value(QStringLiteral("info")).toMap();
  QVariantMap media_inputs;
  const QVariantMap draft = doc.value(QStringLiteral("draft")).toMap();
  const bool restored = !draft.isEmpty();
  if (restored) {
    info = draft.value(QStringLiteral("info")).toMap();
    media_inputs = draft.value(QStringLiteral("media_inputs")).toMap();
  }
  static const char* kFieldKeys[FieldCount] = {
      "title", "author", "version", "date", "note", "full_desc", "version_note",
      "link_video", "link_wtlive", "link_bilibili", "link_liker", "link_qq_group",
      "link_feedback"};
  static const Field kFieldIds[FieldCount] = {
      FieldTitle, FieldAuthor, FieldVersion, FieldDate, FieldNote, FieldFullDesc,
      FieldVersionNote, FieldLinkVideo, FieldLinkWtlive, FieldLinkBilibili, FieldLinkLiker,
      FieldLinkQqGroup, FieldLinkFeedback};
  for (int index = 0; index < FieldCount; ++index) {
    fields_[kFieldIds[index]] = info.value(QLatin1String(kFieldKeys[index])).toString();
  }
  // version_note 是 [{version, note}] 行列表：表单只展示当前版本的说明。
  const QVariantList note_rows = info.value(QStringLiteral("version_note")).toList();
  version_note_rows_ = note_rows;
  QString current_note;
  for (const QVariant& raw : note_rows) {
    const QVariantMap row = raw.toMap();
    if (row.value(QStringLiteral("version")).toString() == fields_[FieldVersion]) {
      current_note = row.value(QStringLiteral("note")).toString();
    }
  }
  fields_[FieldVersionNote] = current_note;
  version_note_baseline_ = current_note;

  languages_.setCheckedKeys(info.value(QStringLiteral("language")).toStringList());
  tags_.setCheckedKeys(info.value(QStringLiteral("tags")).toStringList());
  random_preview_ = info.contains(QStringLiteral("preview_use_random_bank"))
                        ? info.value(QStringLiteral("preview_use_random_bank")).toBool()
                        : true;

  const QVariantMap preview = doc.value(QStringLiteral("preview")).toMap();
  card_size_text_ = preview.value(QStringLiteral("size_str")).toString();
  audio_paths_ = preview.value(QStringLiteral("audio_paths")).toMap();
  cover_saved_ = doc.value(QStringLiteral("cover_saved")).toBool();
  cover_source_name_ = doc.value(QStringLiteral("cover_source_name")).toString();
  cover_cached_ = preview.value(QStringLiteral("cover")).toMap()
                      .value(QStringLiteral("path")).toString();
  clear_cover_ = false;
  cover_local_.clear();

  // 草稿里保存的本地选择原样恢复（未保存素材路径仍指向用户文件）。
  clear_cover_ = media_inputs.value(QStringLiteral("clear_cover")).toBool();
  cover_local_ = media_inputs.value(QStringLiteral("cover")).toString();
  ++cover_display_generation_;

  QVector<AuthorMediaModel::Item> sample_items;
  const QVariantList sample_rows = info.value(QStringLiteral("preview_audio_files")).toList();
  const QVariantMap draft_samples = media_inputs.value(QStringLiteral("preview_audio_files")).toMap();
  for (const QVariant& raw : sample_rows) {
    const QVariantMap row = raw.toMap();
    AuthorMediaModel::Item item;
    item.id = row.value(QStringLiteral("id")).toString();
    item.display_name = row.value(QStringLiteral("display_name")).toString();
    item.source_name = row.value(QStringLiteral("source_name")).toString();
    item.source_file = row.value(QStringLiteral("source_file")).toString();
    item.ext = row.value(QStringLiteral("ext")).toString();
    item.saved = audio_paths_.contains(item.id);
    item.selected_path = draft_samples.value(item.id).toString();
    sample_items.push_back(item);
  }
  samples_.setItems(std::move(sample_items));

  for (AuthorRelated* row : related_) row->deleteLater();
  related_.clear();
  const QVariantMap draft_related = media_inputs.value(QStringLiteral("related_voicepacks")).toMap();
  const QVariantList related_rows = info.value(QStringLiteral("related_voicepacks")).toList();
  for (const QVariant& raw : related_rows) {
    const QVariantMap row = raw.toMap();
    auto* entry = new AuthorRelated(i18n_, this);
    QVariantMap row_preview = preview;
    // 关联头像/样音的已保存素材路径在 preview 投影里；草稿本地选择恢复到对象。
    entry->fillFrom(row, row_preview);
    const QVariantMap draft_row = draft_related.value(row.value(QStringLiteral("id")).toString()).toMap();
    if (draft_row.value(QStringLiteral("clear_avatar")).toBool()) entry->clearAvatar();
    const QString draft_avatar = draft_row.value(QStringLiteral("avatar")).toString();
    if (!draft_avatar.isEmpty()) entry->setPendingAvatar(draft_avatar);
    const QVariantMap draft_audio = draft_row.value(QStringLiteral("preview_audio_files")).toMap();
    const AuthorMediaModel* row_samples = entry->samples();
    for (int sample = 0; sample < row_samples->count(); ++sample) {
      const QString sample_id = row_samples->index(sample, 0)
                                    .data(static_cast<int>(AuthorMediaModel::ItemIdRole)).toString();
      const QString path = draft_audio.value(sample_id).toString();
      if (!path.isEmpty()) entry->samples()->setSelected(sample, path);
    }
    connect(entry, &AuthorRelated::changed, this, [this] { markChanged(); });
    related_.push_back(entry);
  }

  // 输出位置缺省 = 建议目录 + 项目名(AimerWT).bank（完整模式）。
  if (output_path_.isEmpty()) {
    const QString suggested = doc.value(QStringLiteral("suggested_output_directory")).toString();
    if (!suggested.isEmpty()) {
      const QString name = client_ ? client_->openedName() : QString();
      output_path_ = suggested + QStringLiteral("/")
                     + (name.isEmpty() ? QStringLiteral("Voicepack") : name)
                     + QStringLiteral("(AimerWT).bank");
    }
  }
  dirty_ = restored;  // 恢复草稿 = 有未保存修改（离开要问）
  emit sessionChanged();
  emit formChanged();
  emit formLoaded();
  emit relatedChanged();
  emit stateChanged();
  if (restored && i18n_) status_ = i18n_->text(QStringLiteral("author.status.draft_restored"));
}

// ---------------------------------------------------------------- 表单回写

void AuthorController::setField(int field, const QString& value) {
  if (field < 0 || field >= FieldCount || fields_[field] == value) return;
  fields_[field] = value;
  if (field >= FieldLinkVideo && field <= FieldLinkFeedback && i18n_
      && status_ == i18n_->text(QStringLiteral("author.status.fix_links"))
      && validateLinks()) status_.clear();
  markChanged();
}

void AuthorController::toggleLanguage(int row) {
  const QModelIndex index = languages_.index(row, 0);
  const bool checked = index.data(static_cast<int>(AuthorOptionModel::CheckedRole)).toBool();
  if (!checked && languages_.checkedCount() >= kLanguageLimit) {
    if (i18n_) status_ = i18n_->text(QStringLiteral("author.status.language_limit"));
    emit stateChanged();
    return;
  }
  languages_.setChecked(row, !checked);
  markChanged();
}

void AuthorController::toggleTag(int row) {
  const QModelIndex index = tags_.index(row, 0);
  tags_.setChecked(row, !index.data(static_cast<int>(AuthorOptionModel::CheckedRole)).toBool());
  markChanged();
}

void AuthorController::setRandomPreview(bool value) {
  if (random_preview_ == value) return;
  random_preview_ = value;
  markChanged();
}

void AuthorController::applyProfile() {
  if (profile_.isEmpty()) return;
  fields_[FieldAuthor] = profile_.value(QStringLiteral("name")).toString();
  const QVariantMap links = profile_.value(QStringLiteral("links")).toMap();
  fields_[FieldLinkBilibili] = links.value(QStringLiteral("bilibili")).toString();
  fields_[FieldLinkWtlive] = links.value(QStringLiteral("wtlive")).toString();
  fields_[FieldLinkLiker] = links.value(QStringLiteral("wtliker")).toString();
  fields_[FieldLinkQqGroup] = links.value(QStringLiteral("fans")).toString();
  fields_[FieldLinkFeedback] = links.value(QStringLiteral("contact")).toString();
  if (i18n_) status_ = i18n_->text(QStringLiteral("author.status.profile_applied"));
  emit formLoaded();
  markChanged();
}

// ---------------------------------------------------------------- 封面/样音/关联

QString AuthorController::coverResolvedPath() const {
  return clear_cover_ ? QString() : (cover_local_.isEmpty() ? cover_cached_ : cover_local_);
}

QString AuthorController::coverSource() const {
  const QString path = coverResolvedPath();
  return path.isEmpty() ? QString() : QStringLiteral("file:///") + path;
}

bool AuthorController::hasCover() const { return !coverResolvedPath().isEmpty(); }

QString AuthorController::coverLabel() const {
  if (!i18n_) return {};
  if (!cover_local_.isEmpty()) return cover_local_;
  if (clear_cover_) return i18n_->text(QStringLiteral("author.cover.none"));
  if (cover_saved_) {
    return cover_source_name_.isEmpty() ? i18n_->text(QStringLiteral("author.cover.saved"))
                                        : cover_source_name_;
  }
  return i18n_->text(QStringLiteral("author.cover.none"));
}

void AuthorController::chooseCover(const QUrl& file) {
  const QString path = file.isLocalFile() ? file.toLocalFile() : file.toString();
  if (path.isEmpty()) return;
  cover_local_ = path;
  ++cover_display_generation_;
  clear_cover_ = false;
  markChanged();
  schedulePreview();
}

void AuthorController::clearCover() {
  ++cover_display_generation_;
  cover_local_.clear();
  clear_cover_ = true;
  markChanged();
  schedulePreview();
}

void AuthorController::addSample() {
  if (!canAddSample()) return;
  AuthorMediaModel::Item item;
  item.id = QUuid::createUuid().toString(QUuid::WithoutBraces);
  item.display_name = i18n_
                          ? i18n_->text(QStringLiteral("author.sample.row"),
                                        {{QStringLiteral("index"), samples_.count() + 1}})
                          : QString();
  samples_.appendItem(item);
  markChanged();
}

void AuthorController::removeSample(int row) {
  if (row < 0 || row >= samples_.count()) return;
  samples_.removeAt(row);
  markChanged();
}

void AuthorController::chooseSample(int row, const QUrl& file) {
  const QString path = file.isLocalFile() ? file.toLocalFile() : file.toString();
  if (path.isEmpty()) return;
  samples_.setSelected(row, path);
  markChanged();
  schedulePreview();
}

QString AuthorController::sampleAuditionPath(int row) const {
  const AuthorMediaModel::Item* item = samples_.itemAt(row);
  if (!item) return {};
  if (!item->selected_path.isEmpty()) return item->selected_path;
  return audio_paths_.value(item->id).toString();
}

void AuthorController::auditionSample(int row) {
  const QString path = sampleAuditionPath(row);
  if (path.isEmpty() || !player_) return;
  player_->load(QStringLiteral("author-audition"), path, 0);
  player_->play();
}

void AuthorController::addRelated() {
  if (!canAddRelated()) return;
  auto* entry = new AuthorRelated(i18n_, this);
  entry->id_ = QUuid::createUuid().toString(QUuid::WithoutBraces);
  connect(entry, &AuthorRelated::changed, this, [this] { markChanged(); });
  related_.push_back(entry);
  emit relatedChanged();
  markChanged();
}

void AuthorController::removeRelatedAt(int row) {
  if (row < 0 || row >= related_.size()) return;
  related_.at(row)->deleteLater();
  related_.removeAt(row);
  emit relatedChanged();
  markChanged();
}

QQmlListProperty<AuthorRelated> AuthorController::relatedList() {
  return QQmlListProperty<AuthorRelated>(this, &related_);
}

// ---------------------------------------------------------------- 兼容检查/发布

QStringList AuthorController::modeOptions() const {
  if (!i18n_) return {};
  return {i18n_->text(QStringLiteral("author.mode.full")),
          i18n_->text(QStringLiteral("author.mode.split"))};
}

void AuthorController::setModeIndex(int index) {
  if (index < 0 || index > 1 || mode_index_ == index) return;
  mode_index_ = index;
  plan_.clear();
  plan_report_.clear();
  emit planChanged();
  markChanged(false);
}

void AuthorController::setInfoBank(bool value) {
  if (info_bank_ == value) return;
  info_bank_ = value;
  plan_.clear();
  plan_report_.clear();
  emit planChanged();
  markChanged(false);
}

void AuthorController::setCoverBank(bool value) {
  if (cover_bank_ == value) return;
  cover_bank_ = value;
  plan_.clear();
  plan_report_.clear();
  emit planChanged();
  markChanged(false);
}

void AuthorController::chooseOutputFile(const QUrl& file) {
  const QString path = file.isLocalFile() ? file.toLocalFile() : file.toString();
  if (path.isEmpty()) return;
  output_path_ = path;
  plan_.clear();
  plan_report_.clear();
  emit planChanged();
  markChanged(false);
}

void AuthorController::chooseOutputFolder(const QUrl& folder) {
  const QString path = folder.isLocalFile() ? folder.toLocalFile() : folder.toString();
  if (path.isEmpty()) return;
  output_path_ = path;
  plan_.clear();
  plan_report_.clear();
  emit planChanged();
  markChanged(false);
}

void AuthorController::addBankFile(const QUrl& file) {
  addBankFiles(QVariantList{file.toString()});
}

void AuthorController::addBankFiles(const QVariantList& files) {
  for (const QVariant& raw : files) {
    const QString path = raw.toString();
    if (path.isEmpty()) continue;
    const QString name = path.mid(path.lastIndexOf(QLatin1Char('/')) + 1);
    bool duplicate = false;
    for (int row = 0; row < banks_.count(); ++row) {
      if (banks_.itemCopy(row).source_name.compare(name, Qt::CaseInsensitive) == 0) {
        duplicate = true;
        break;
      }
    }
    if (duplicate) {
      if (i18n_) status_ = i18n_->text(QStringLiteral("author.status.bank_duplicate"));
      continue;
    }
    AuthorMediaModel::Item item;
    item.id = name;
    item.display_name = name;
    item.source_name = name;
    item.selected_path = path;
    banks_.appendItem(item);
  }
  emit stateChanged();
  markChanged(false);
}

QString AuthorController::label(const QString& key) const {
  return i18n_ ? i18n_->text(key) : key;
}

void AuthorController::auditionRelated(QObject* row, int sampleRow) {
  auto* related = qobject_cast<AuthorRelated*>(row);
  if (!related || !player_) return;
  const AuthorMediaModel::Item* item = related->samples()->itemAt(sampleRow);
  if (!item) return;
  const QString path = !item->selected_path.isEmpty()
                           ? item->selected_path
                           : audio_paths_.value(item->id).toString();
  if (path.isEmpty()) return;
  player_->load(QStringLiteral("author-audition"), path, 0);
  player_->play();
}

void AuthorController::chooseRelatedAvatar(int row, const QUrl& file) {
  if (row < 0 || row >= related_.size()) return;
  related_.at(row)->chooseAvatar(file);
}

void AuthorController::chooseRelatedSample(int row, int sampleRow, const QUrl& file) {
  if (row < 0 || row >= related_.size()) return;
  related_.at(row)->chooseSample(sampleRow, file);
}

int AuthorController::fieldId(const QString& name) const {
  static const QHash<QString, Field> kIds = {
      {QStringLiteral("title"), FieldTitle},     {QStringLiteral("author"), FieldAuthor},
      {QStringLiteral("version"), FieldVersion}, {QStringLiteral("date"), FieldDate},
      {QStringLiteral("note"), FieldNote},       {QStringLiteral("full_desc"), FieldFullDesc},
      {QStringLiteral("version_note"), FieldVersionNote},
      {QStringLiteral("link_video"), FieldLinkVideo},
      {QStringLiteral("link_wtlive"), FieldLinkWtlive},
      {QStringLiteral("link_bilibili"), FieldLinkBilibili},
      {QStringLiteral("link_liker"), FieldLinkLiker},
      {QStringLiteral("link_qq_group"), FieldLinkQqGroup},
      {QStringLiteral("link_feedback"), FieldLinkFeedback}};
  return static_cast<int>(kIds.value(name, FieldTitle));
}

void AuthorController::removeBankAt(int row) {
  banks_.removeAt(row);
  plan_.clear();
  plan_report_.clear();
  emit planChanged();
  markChanged(false);
}

void AuthorController::renderPlan() {
  if (!i18n_) return;
  if (plan_.isEmpty()) {
    plan_report_.clear();
    emit planChanged();
    return;
  }
  const QVariantList entries = plan_.value(QStringLiteral("entries")).toList();
  qint64 total = 0;
  int banks = 0;
  for (const QVariant& raw : entries) {
    const QVariantMap row = raw.toMap();
    total += row.value(QStringLiteral("size")).toLongLong();
    banks += row.value(QStringLiteral("kind")).toString() == QLatin1String("bank") ? 1 : 0;
  }
  QStringList lines;
  lines << i18n_->text(QStringLiteral("author.plan.entries"),
                       {{QStringLiteral("count"), entries.size()},
                        {QStringLiteral("banks"), banks}});
  lines << i18n_->text(QStringLiteral("author.plan.size"),
                       {{QStringLiteral("mib"), QString::number(total / (1024.0 * 1024.0), 'f', 1)}});
  lines << (plan_.value(QStringLiteral("mode")).toString() == QLatin1String("full")
                ? i18n_->text(QStringLiteral("author.plan.full"))
                : i18n_->text(QStringLiteral("author.plan.split")));
  if (targetExists()) {
    lines << i18n_->text(QStringLiteral("author.plan.overwrite"));
  }
  plan_report_ = lines.join(QLatin1Char('\n'));
  emit planChanged();
}

bool AuthorController::targetExists() const {
  return plan_.value(QStringLiteral("target")).toMap().value(QStringLiteral("exists")).toBool();
}

void AuthorController::runCheck() {
  if (!has_work_ || busy_) return;
  if (dirty_) {
    if (i18n_) status_ = i18n_->text(QStringLiteral("author.status.save_first"));
    emit stateChanged();
    return;
  }
  QVariantList bank_files;
  for (int row = 0; row < banks_.count(); ++row) {
    const AuthorMediaModel::Item* item = banks_.itemAt(row);
    if (!item) continue;
    QVariantMap entry;
    entry.insert(QStringLiteral("path"), item->selected_path);
    entry.insert(QStringLiteral("relative_path"), item->source_name);
    bank_files.append(entry);
  }
  if (bank_files.isEmpty() || output_path_.isEmpty()) {
    if (i18n_) status_ = i18n_->text(QStringLiteral("author.status.check_needs_input"));
    emit stateChanged();
    return;
  }
  request(QStringLiteral("author.check"),
          {{QStringLiteral("bank_files"), bank_files},
           {QStringLiteral("output_path"), output_path_},
           {QStringLiteral("mode"), mode_index_ == 0 ? QStringLiteral("full")
                                                     : QStringLiteral("split")},
           {QStringLiteral("info_bank"), info_bank_},
           {QStringLiteral("cover_bank"), cover_bank_}});
}

void AuthorController::exportPackage() {
  if (!has_work_ || busy_) return;
  if (plan_.isEmpty() || dirty_) {
    if (i18n_) status_ = i18n_->text(QStringLiteral("author.status.check_first"));
    emit stateChanged();
    return;
  }
  if (targetExists()) {
    confirm_kind_ = ConfirmOverwrite;
    emit confirmChanged();
    return;
  }
  request(QStringLiteral("author.build"),
          {{QStringLiteral("plan"), plan_}, {QStringLiteral("overwrite_confirmed"), false}});
}

// ---------------------------------------------------------------- 确认弹窗

void AuthorController::begin() { setActive(true); }

void AuthorController::requestOpen() { emit openRequested(); }

void AuthorController::end() { setActive(false); }

void AuthorController::requestClose() {
  if (dirty_ && !busy_) {
    leaving_ = true;
    confirm_kind_ = ConfirmLeave;
    emit confirmChanged();
    return;
  }
  emit closeRequested();
}

void AuthorController::acceptConfirm() {
  const ConfirmKind kind = confirm_kind_;
  confirm_kind_ = ConfirmNone;
  emit confirmChanged();
  if (kind == ConfirmOverwrite) {
    request(QStringLiteral("author.build"),
            {{QStringLiteral("plan"), plan_}, {QStringLiteral("overwrite_confirmed"), true}});
  } else if (kind == ConfirmLeave) {
    leaving_ = true;
    request(QStringLiteral("author.save"),
            {{QStringLiteral("info"), buildInfo()},
             {QStringLiteral("media_inputs"), buildMediaInputs()},
             {QStringLiteral("expected_revision"), revision_}});
  }
}

void AuthorController::discardAndClose() {
  const ConfirmKind kind = confirm_kind_;
  confirm_kind_ = ConfirmNone;
  emit confirmChanged();
  if (kind != ConfirmLeave) return;
  leaving_ = true;
  request(QStringLiteral("author.draft.discard"),
          {{QStringLiteral("expected_revision"), revision_}});
}

void AuthorController::cancelConfirm() {
  if (confirm_kind_ == ConfirmNone) return;
  confirm_kind_ = ConfirmNone;
  emit confirmChanged();
}

// ---------------------------------------------------------------- 表单合成

bool AuthorController::validateLinks() {
  bool valid = true;
  static const Field kHttpFields[] = {FieldLinkBilibili, FieldLinkWtlive, FieldLinkLiker};
  static const Field kAllLinks[] = {FieldLinkVideo,  FieldLinkWtlive, FieldLinkBilibili,
                                    FieldLinkLiker, FieldLinkQqGroup, FieldLinkFeedback};
  for (const Field field : kAllLinks) {
    const QString value = fields_[field].trimmed();
    if (value.isEmpty()) continue;
    bool http = false;
    for (const Field http_field : kHttpFields) {
      if (http_field == field) { http = true; break; }
    }
    const QUrl url(value, QUrl::StrictMode);
    const bool ok = !http || (url.isValid() && !url.host().isEmpty()
        && (url.scheme().compare(QLatin1String("http"), Qt::CaseInsensitive) == 0
            || url.scheme().compare(QLatin1String("https"), Qt::CaseInsensitive) == 0)
        && !value.contains(QRegularExpression(QStringLiteral("[\\s\\x00-\\x1f\\x7f]")))
        && !url.authority().contains(QLatin1Char('\\')));
    if (!ok) valid = false;
  }
  return valid;
}

QVariantMap AuthorController::buildInfo() const {
  QVariantMap info;
  static const char* kKeys[FieldCount] = {
      "title", "author", "version", "date", "note", "full_desc", "version_note",
      "link_video", "link_wtlive", "link_bilibili", "link_liker", "link_qq_group",
      "link_feedback"};
  static const Field kFieldIds[FieldCount] = {
      FieldTitle, FieldAuthor, FieldVersion, FieldDate, FieldNote, FieldFullDesc,
      FieldVersionNote, FieldLinkVideo, FieldLinkWtlive, FieldLinkBilibili, FieldLinkLiker,
      FieldLinkQqGroup, FieldLinkFeedback};
  for (int index = 0; index < FieldCount; ++index) {
    if (kFieldIds[index] == FieldVersionNote) continue;
    info.insert(QLatin1String(kKeys[index]), fields_[kFieldIds[index]]);
  }
  // Same existing version-note row schema and edit rule as Widgets _info():
  // preserve historical versions; only replace the current version when edited.
  QVariantList notes = version_note_rows_;
  if (fields_[FieldVersionNote] != version_note_baseline_) {
    notes.clear();
    for (const QVariant& row : version_note_rows_) {
      if (row.toMap().value(QStringLiteral("version")).toString() != fields_[FieldVersion])
        notes.append(row);
    }
    if (!fields_[FieldVersionNote].isEmpty())
      notes.append(QVariantMap{{QStringLiteral("version"), fields_[FieldVersion]},
                               {QStringLiteral("note"), fields_[FieldVersionNote]}});
  }
  info.insert(QStringLiteral("version_note"), notes);
  info.insert(QStringLiteral("preview_use_random_bank"), random_preview_);
  info.insert(QStringLiteral("language"), languages_.checkedKeys());
  info.insert(QStringLiteral("tags"), tags_.checkedKeys());
  info.insert(QStringLiteral("preview_audio_files"), samples_.rows());
  QVariantList related;
  for (const AuthorRelated* entry : related_) {
    related.append(const_cast<AuthorRelated*>(entry)->toInfo());
  }
  info.insert(QStringLiteral("related_voicepacks"), related);
  return info;
}

QVariantMap AuthorController::buildMediaInputs() const {
  QVariantMap inputs;
  if (clear_cover_) inputs.insert(QStringLiteral("clear_cover"), true);
  if (!cover_local_.isEmpty()) inputs.insert(QStringLiteral("cover"), cover_local_);
  const QVariantMap selected = samples_.selectedPaths();
  if (!selected.isEmpty()) inputs.insert(QStringLiteral("preview_audio_files"), selected);
  for (const AuthorRelated* entry : related_) {
    const_cast<AuthorRelated*>(entry)->collectInputs(inputs);
  }
  return inputs;
}

// ---------------------------------------------------------------- 请求与事件

void AuthorController::request(const QString& op, const QVariantMap& payload) {
  if (!client_) return;
  const bool direct_write = op == QLatin1String("author.draft.save")
                         || op == QLatin1String("author.draft.discard");
  if (direct_write) {
    busy_ = true;
    emit stateChanged();
  }
  client_->authorRequest(op, payload,
                         [this, op, direct_write](bool ok, const QVariantMap& payload_out, const QString& code,
                                const QVariantMap& params) {
                           if (direct_write) busy_ = false;
                           if (!ok) {
                             setError(code, params.value(QStringLiteral("detail")).toString());
                           } else if (!error_code_.isEmpty()) {
                             error_code_.clear();
                             error_detail_.clear();
                           }
                           // These existing service operations return their document
                           // directly; unlike preview/save/build, no job event follows.
                           if (ok && op == QLatin1String("author.draft.save")) {
                             revision_ = payload_out.value(QStringLiteral("revision")).toInt();
                           } else if (ok && op == QLatin1String("author.draft.discard")) {
                             fillDocument(payload_out);
                             if (leaving_) finishLeave(false);
                           }
                           emit stateChanged();
                         });
}

void AuthorController::setError(const QString& code, const QString& detail) {
  error_code_ = code;
  error_detail_ = detail;
  if (i18n_) {
    status_ = i18n_->message(code, {{QStringLiteral("detail"), detail}});
  }
  emit stateChanged();
}

void AuthorController::markChanged(bool schedule_draft) {
  dirty_ = true;
  plan_.clear();
  plan_report_.clear();
  emit formChanged();
  emit relatedChanged();
  emit planChanged();
  emit stateChanged();
  schedulePreview();
  if (schedule_draft) scheduleDraft();
}

void AuthorController::schedulePreview() {
  preview_generation_++;
  preview_dirty_ = true;
  if (!preview_timer_.isActive()) preview_timer_.start(350);
}

void AuthorController::startPreviewIfIdle() {
  if (!has_work_ || busy_ || !preview_dirty_) return;
  preview_dirty_ = false;
  // 发出时的代次：结果回来时与 preview_generation_ 比对，旧代次不得覆盖新封面。
  preview_sent_generation_ = preview_generation_;
  QVariantMap info = buildInfo();
  // 封面解码不依赖表单完整性（Widgets _refresh_media_preview 同语义）。
  QVariantMap stripped = info;
  stripped.insert(QStringLiteral("preview_audio_files"), QVariantList());
  stripped.insert(QStringLiteral("related_voicepacks"), QVariantList());
  QVariantMap inputs;
  if (clear_cover_) inputs.insert(QStringLiteral("clear_cover"), true);
  if (!cover_local_.isEmpty()) inputs.insert(QStringLiteral("cover"), cover_local_);
  request(QStringLiteral("author.preview"),
          {{QStringLiteral("info"), stripped}, {QStringLiteral("media_inputs"), inputs}});
}

void AuthorController::scheduleDraft() {
  if (!draft_timer_.isActive()) draft_timer_.start(3000);
}

void AuthorController::applyEvent(const QString& op, const QVariantMap& payload) {
  if (op == QLatin1String("author.job")) {
    const QString operation = text_of(payload, "operation");
    const QString status = text_of(payload, "status");
    busy_ = status == QLatin1String("running");
    job_operation_ = operation;
    if (status == QLatin1String("running")) {
      status_ = jobStatusLabel(operation);
      emit stateChanged();
      return;
    }
    const QVariantMap result = payload.value(QStringLiteral("result")).toMap();
    if (status == QLatin1String("failed")) {
      setError(text_of(payload, "code"), text_of(payload, "detail"));
      leaving_ = false;
      emit stateChanged();
      return;
    }
    if (status == QLatin1String("cancelled")) {
      if (i18n_) status_ = i18n_->text(QStringLiteral("author.status.cancelled"));
      emit stateChanged();
      return;
    }
    if (operation == QLatin1String("author_adaptation_save")) {
      fillDocument(result);
      if (i18n_) status_ = i18n_->text(QStringLiteral("author.status.saved"));
      if (leaving_) {
        finishLeave(true);
      } else if (step_ < 2) {
        setStep(step_ + 1);
      }
    } else if (operation == QLatin1String("author_adaptation_preview")) {
      // 代次防旧回调：发出去之后用户又改过（preview_generation_ 前进）→ 丢弃这一拍，
      // 有新输入就立刻补发（busy_ 已在本事件里落 false）。
      if (preview_sent_generation_ != preview_generation_) {
        if (preview_dirty_) preview_timer_.start(0);
        emit stateChanged();
        return;
      }
      const QVariantMap preview = result.value(QStringLiteral("preview")).toMap();
      card_size_text_ = preview.value(QStringLiteral("size_str")).toString();
      audio_paths_ = preview.value(QStringLiteral("audio_paths")).toMap();
      const QString cover = preview.value(QStringLiteral("cover")).toMap()
                                .value(QStringLiteral("path")).toString();
      if (cover_cached_ != cover) ++cover_display_generation_;
      cover_cached_ = cover;
      if (preview_dirty_) {
        preview_timer_.start(0);  // 合并期间又有输入：立刻补一拍
      }
      emit formChanged();
    } else if (operation == QLatin1String("author_adaptation_check")) {
      plan_ = result.value(QStringLiteral("plan")).toMap();
      renderPlan();
      if (i18n_) status_ = i18n_->text(QStringLiteral("author.status.checked"));
    } else if (operation == QLatin1String("author_adaptation_build")) {
      plan_.clear();
      plan_report_.clear();
      emit planChanged();
      if (i18n_) {
        status_ = i18n_->text(QStringLiteral("author.status.published"),
                              {{QStringLiteral("path"), text_of(result, "output_path")},
                               {QStringLiteral("backup"), text_of(result, "backup_path")}});
      }
      requestLoad();  // 发布推进了 revision：重读权威文档（客户端驱动，与服务解耦）
    } else if (operation == QLatin1String("author_adaptation_draft")) {
      revision_ = result.value(QStringLiteral("revision")).toInt();
      if (i18n_) status_ = i18n_->text(QStringLiteral("author.status.draft_saved"));
    } else if (operation == QLatin1String("author_adaptation_discard_draft")) {
      fillDocument(result);
      if (i18n_) status_ = i18n_->text(QStringLiteral("author.status.draft_discarded"));
      if (leaving_) finishLeave(false);
    }
    emit stateChanged();
    return;
  }
  if (op == QLatin1String("author.log")) {
    // 诊断行原样进状态条（Widgets 同口径展示后端诊断；主文案仍由稳定码渲染）。
    status_ = text_of(payload, "line");
    emit stateChanged();
    return;
  }
  if (op == QLatin1String("author.session")) {
    fillDocument(payload);
  }
}

void AuthorController::finishLeave(bool saved) {
  Q_UNUSED(saved);
  leaving_ = false;
  emit closeRequested();  // 覆盖层由 QML 关闭（单窗纪律；关闭即 end()）
}

QStringList AuthorController::stepLabels() const {
  if (!i18n_) return {};
  return {i18n_->text(QStringLiteral("author.step.info")),
          i18n_->text(QStringLiteral("author.step.media")),
          i18n_->text(QStringLiteral("author.step.check"))};
}

void AuthorController::clearError() {
  if (error_code_.isEmpty() && error_detail_.isEmpty()) return;
  error_code_.clear();
  error_detail_.clear();
  emit stateChanged();
}

void AuthorController::setStep(int step) {
  if (step < 0 || step > 2 || step_ == step) return;
  step_ = step;
  emit stepChanged();
}

void AuthorController::goBack() {
  if (busy_ || step_ == 0) return;
  setStep(step_ - 1);
}

QString AuthorController::primaryLabel() const {
  if (!i18n_) return {};
  if (step_ < 2) {
    return i18n_->text(step_ == 0 ? QStringLiteral("author.primary.save")
                                  : QStringLiteral("author.primary.save_next"));
  }
  return i18n_->text(QStringLiteral("author.primary.export"));
}

void AuthorController::primaryAction() {
  if (busy_ || !has_work_) return;
  if (step_ < 2) {
    if (!validateLinks()) {
      if (i18n_) status_ = i18n_->text(QStringLiteral("author.status.fix_links"));
      emit stateChanged();
      return;
    }
    draft_timer_.stop();  // Same writer exclusion as Widgets save_info().
    request(QStringLiteral("author.save"),
            {{QStringLiteral("info"), buildInfo()},
             {QStringLiteral("media_inputs"), buildMediaInputs()},
             {QStringLiteral("expected_revision"), revision_}});
    return;
  }
  exportPackage();
}

void AuthorController::cancelJob() {
  if (!busy_) return;
  request(QStringLiteral("author.cancel"), {});
}

QString AuthorController::errorLabel() const {
  if (!i18n_ || error_code_.isEmpty()) return error_code_;
  return i18n_->message(error_code_, {{QStringLiteral("detail"), error_detail_}});
}

QString AuthorController::jobStatusLabel(const QString& operation) const {
  if (!i18n_) return {};
  QString key;
  if (operation == QLatin1String("author_adaptation_preview")) {
    key = QStringLiteral("author.status.previewing");
  } else if (operation == QLatin1String("author_adaptation_save")) {
    key = QStringLiteral("author.status.saving");
  } else if (operation == QLatin1String("author_adaptation_check")) {
    key = QStringLiteral("author.status.checking");
  } else if (operation == QLatin1String("author_adaptation_build")) {
    key = QStringLiteral("author.status.publishing");
  } else if (operation == QLatin1String("author_adaptation_draft")) {
    key = QStringLiteral("author.status.draft_saving");
  } else {
    key = QStringLiteral("author.job.running");
  }
  return i18n_->text(key);
}

QString AuthorController::jobText() const {
  if (!i18n_ || !busy_) return {};
  return jobStatusLabel(job_operation_);
}

// ---- 卡片 ----

QString AuthorController::cardTitle() const { return fields_[FieldTitle]; }

QString AuthorController::cardSubtitle() const {
  QStringList parts;
  if (!fields_[FieldAuthor].isEmpty()) parts << fields_[FieldAuthor];
  if (!fields_[FieldVersion].isEmpty()) parts << QStringLiteral("v") + fields_[FieldVersion];
  return parts.join(QStringLiteral(" · "));
}

QString AuthorController::cardMeta() const {
  if (!i18n_) return {};
  QStringList labels;
  for (int row = 0; row < languages_.count(); ++row) {
    const QModelIndex index = languages_.index(row, 0);
    if (index.data(static_cast<int>(AuthorOptionModel::CheckedRole)).toBool()) {
      labels << index.data(static_cast<int>(AuthorOptionModel::LabelRole)).toString();
    }
  }
  for (int row = 0; row < tags_.count(); ++row) {
    const QModelIndex index = tags_.index(row, 0);
    if (index.data(static_cast<int>(AuthorOptionModel::CheckedRole)).toBool()) {
      labels << index.data(static_cast<int>(AuthorOptionModel::LabelRole)).toString();
    }
  }
  return labels.join(QStringLiteral(" · "));
}

QString AuthorController::cardNote() const { return fields_[FieldNote]; }

QString AuthorController::separatorText() const {
  // 列表分隔符按目录取（zh 用顿号、en/ja 用逗号类），源码里不放 CJK 字面量。
  return i18n_ ? i18n_->text(QStringLiteral("author.card.separator")) : QStringLiteral(", ");
}

QString AuthorController::cardSamples() const {
  if (!i18n_) return {};
  QStringList names;
  for (int row = 0; row < samples_.count(); ++row) {
    const QString source = samples_.index(row, 0)
                               .data(static_cast<int>(AuthorMediaModel::SourceNameRole)).toString();
    if (!source.isEmpty()) names << source;
  }
  if (names.isEmpty()) return {};
  return i18n_->text(QStringLiteral("author.card.samples"),
                     {{QStringLiteral("names"), names.join(separatorText())}});
}

QString AuthorController::cardRelated() const {
  if (!i18n_) return {};
  QStringList names;
  for (const AuthorRelated* entry : related_) {
    if (!entry->name().isEmpty()) names << entry->name();
  }
  if (names.isEmpty()) return {};
  return i18n_->text(QStringLiteral("author.card.related"),
                     {{QStringLiteral("names"), names.join(separatorText())}});
}

QString AuthorController::cardLinks() const {
  if (!i18n_) return {};
  int count = 0;
  for (int field = FieldLinkVideo; field <= FieldLinkFeedback; ++field) {
    if (!fields_[field].trimmed().isEmpty()) ++count;
  }
  for (const AuthorRelated* entry : related_) {
    if (!entry->link().trimmed().isEmpty()) ++count;
  }
  if (count == 0) return {};
  return i18n_->text(QStringLiteral("author.card.links"), {{QStringLiteral("count"), count}});
}

QString AuthorController::cardCoverSource() const {
  const QString path = coverResolvedPath();
  return path.isEmpty() ? QString() : QStringLiteral("file:///") + path;
}

QString AuthorController::effectiveCoverUrl() const {
  const QString path = coverResolvedPath();
  if (path.isEmpty()) return {};
  QUrl source = QUrl::fromLocalFile(path);
  // Presentation-only cover version: same-path selection must repaint, while
  // typing a title must not reload an unchanged image. No file read/hash.
  source.setQuery(QStringLiteral("preview=") + QString::number(cover_display_generation_));
  return source.toString();
}

QString AuthorController::cardSizeText() const {
  return card_size_text_.isEmpty() ? QString::fromUtf8("—") : card_size_text_;
}

QString AuthorController::confirmTitle() const {
  if (!i18n_) return {};
  if (confirm_kind_ == ConfirmOverwrite) {
    return i18n_->text(QStringLiteral("author.confirm.overwrite.title"));
  }
  if (confirm_kind_ == ConfirmLeave) {
    return i18n_->text(QStringLiteral("author.confirm.leave.title"));
  }
  return {};
}

QString AuthorController::confirmText() const {
  if (!i18n_) return {};
  if (confirm_kind_ == ConfirmOverwrite) {
    return i18n_->text(QStringLiteral("author.confirm.overwrite.text"));
  }
  if (confirm_kind_ == ConfirmLeave) {
    return i18n_->text(QStringLiteral("author.confirm.leave.text"));
  }
  return {};
}

QString AuthorController::confirmAcceptText() const {
  return i18n_ ? i18n_->text(confirm_kind_ == ConfirmLeave
                                 ? QStringLiteral("author.confirm.save_leave")
                                 : QStringLiteral("author.confirm.overwrite.accept"))
               : QString();
}

QString AuthorController::confirmCancelText() const {
  return i18n_ ? i18n_->text(QStringLiteral("author.confirm.stay")) : QString();
}

QString AuthorController::confirmDiscardText() const {
  return i18n_ ? i18n_->text(QStringLiteral("author.confirm.discard")) : QString();
}

}  // namespace vocalis::app
