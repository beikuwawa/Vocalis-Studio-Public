// 作者适配控制器（M4 B6）：三步编辑表单 + 媒体选择 + 兼容检查/发布的唯一入口。
//
// 语义照搬 Widgets 版（docs/author_adaptation.md + author_adaptation_window.py）：
// - 表单权威在客户端（编辑期不落服务）；保存/草稿走 `author.*` op（revision CAS）；
// - 封面/样音「即时预览」经 `author.preview` 作业，代次防旧回调（低代次结果丢弃）；
// - 兼容检查产出冻结 plan（plan_sha256），发布原样回传；覆盖须显式确认；
// - 离开存在未保存修改时「保存／放弃／取消」三选；草稿自动保存不是离开选项。
//
// 与 Widgets 的差异（登记 docs/frontend_m4_author.md）：表单字段在 QML 里是
// **非绑定**控件（C++ 发 formLoaded() 信号后命令式回填，用户键入经 setter 上行），
// 避免「服务回填 vs 用户编辑」互相打断绑定；语言/标签用模型驱动的切换芯片。
#pragma once

#include <QElapsedTimer>
#include <QObject>
#include <QQmlListProperty>
#include <QString>
#include <QStringList>
#include <QTimer>
#include <QUrl>
#include <QVariantMap>

#include <memory>

#include "app/author_models.h"
#include "app/author_related.h"
#include "app/playback_controller.h"
#include "app/author_window_host.h"

namespace vocalis::app {

class I18nCatalog;
class ServiceClient;

class AuthorController : public QObject {
  Q_OBJECT
  Q_PROPERTY(bool hasWork READ hasWork NOTIFY sessionChanged)
  Q_PROPERTY(int step READ step WRITE setStep NOTIFY stepChanged)
  Q_PROPERTY(QStringList stepLabels READ stepLabels NOTIFY stepChanged)

  // ---- 步骤 1：作品信息（非绑定字段，经 formLoaded() 回填）----
  Q_PROPERTY(QString title READ title NOTIFY formChanged)
  Q_PROPERTY(QString authorName READ authorName NOTIFY formChanged)
  Q_PROPERTY(QString version READ version NOTIFY formChanged)
  Q_PROPERTY(QString date READ date NOTIFY formChanged)
  Q_PROPERTY(QString note READ note NOTIFY formChanged)
  Q_PROPERTY(QString fullDesc READ fullDesc NOTIFY formChanged)
  Q_PROPERTY(QString versionNote READ versionNote NOTIFY formChanged)
  Q_PROPERTY(QString linkVideo READ linkVideo NOTIFY formChanged)
  Q_PROPERTY(QString linkWtlive READ linkWtlive NOTIFY formChanged)
  Q_PROPERTY(QString linkBilibili READ linkBilibili NOTIFY formChanged)
  Q_PROPERTY(QString linkLiker READ linkLiker NOTIFY formChanged)
  Q_PROPERTY(QString linkQqGroup READ linkQqGroup NOTIFY formChanged)
  Q_PROPERTY(QString linkFeedback READ linkFeedback NOTIFY formChanged)
  Q_PROPERTY(AuthorOptionModel* languageOptions READ languageOptions CONSTANT)
  Q_PROPERTY(AuthorOptionModel* tagOptions READ tagOptions CONSTANT)
  Q_PROPERTY(bool canApplyProfile READ canApplyProfile NOTIFY stateChanged)

  // ---- 步骤 2：封面与试听 ----
  Q_PROPERTY(AuthorMediaModel* samples READ samples CONSTANT)
  Q_PROPERTY(QString coverSource READ coverSource NOTIFY formChanged)
  Q_PROPERTY(QString coverLabel READ coverLabel NOTIFY formChanged)
  Q_PROPERTY(bool hasCover READ hasCover NOTIFY formChanged)
  Q_PROPERTY(bool randomPreview READ randomPreview NOTIFY formChanged)
  Q_PROPERTY(QQmlListProperty<AuthorRelated> relatedList READ relatedList NOTIFY relatedChanged)
  Q_PROPERTY(int relatedCount READ relatedCount NOTIFY relatedChanged)
  Q_PROPERTY(bool canAddRelated READ canAddRelated NOTIFY relatedChanged)
  Q_PROPERTY(bool canAddSample READ canAddSample NOTIFY relatedChanged)

  // ---- 步骤 3：兼容检查与发布 ----
  Q_PROPERTY(AuthorMediaModel* bankFiles READ bankFiles CONSTANT)
  Q_PROPERTY(QString outputPath READ outputPath NOTIFY formChanged)
  Q_PROPERTY(QStringList modeOptions READ modeOptions CONSTANT)
  Q_PROPERTY(int modeIndex READ modeIndex NOTIFY formChanged)
  Q_PROPERTY(bool infoBank READ infoBank NOTIFY formChanged)
  Q_PROPERTY(bool coverBank READ coverBank NOTIFY formChanged)
  Q_PROPERTY(QString planReport READ planReport NOTIFY planChanged)
  Q_PROPERTY(bool hasPlan READ hasPlan NOTIFY planChanged)
  Q_PROPERTY(bool targetExists READ targetExists NOTIFY planChanged)
  Q_PROPERTY(int distributionsCount READ distributionsCount NOTIFY stateChanged)

  // ---- 运行态 ----
  Q_PROPERTY(bool busy READ busy NOTIFY stateChanged)
  Q_PROPERTY(bool dirty READ dirty NOTIFY stateChanged)
  Q_PROPERTY(QString primaryLabel READ primaryLabel NOTIFY stepChanged)
  Q_PROPERTY(bool canGoBack READ canGoBack NOTIFY stepChanged)
  Q_PROPERTY(QString statusLabel READ statusLabel NOTIFY stateChanged)
  Q_PROPERTY(QString errorLabel READ errorLabel NOTIFY stateChanged)
  Q_PROPERTY(QString errorDetail READ errorDetail NOTIFY stateChanged)
  Q_PROPERTY(QString jobText READ jobText NOTIFY stateChanged)

  // ---- 卡片（仅展示；AimerWT 识别信息，不执行外链）----
  Q_PROPERTY(QString cardTitle READ cardTitle NOTIFY formChanged)
  Q_PROPERTY(QString cardSubtitle READ cardSubtitle NOTIFY formChanged)
  Q_PROPERTY(QString cardMeta READ cardMeta NOTIFY formChanged)
  Q_PROPERTY(QString cardNote READ cardNote NOTIFY formChanged)
  Q_PROPERTY(QString cardSamples READ cardSamples NOTIFY formChanged)
  Q_PROPERTY(QString cardRelated READ cardRelated NOTIFY formChanged)
  Q_PROPERTY(QString cardLinks READ cardLinks NOTIFY formChanged)
  Q_PROPERTY(QString cardCoverSource READ cardCoverSource NOTIFY formChanged)
  Q_PROPERTY(QString effectiveCoverUrl READ effectiveCoverUrl NOTIFY formChanged)
  Q_PROPERTY(QString cardSizeText READ cardSizeText NOTIFY formChanged)
  Q_PROPERTY(AuthorWindowHost* windowHost READ windowHost CONSTANT)

  // ---- 离开/覆盖确认（同窗 Popup）----
  Q_PROPERTY(bool confirmVisible READ confirmVisible NOTIFY confirmChanged)
  Q_PROPERTY(QString confirmTitle READ confirmTitle NOTIFY confirmChanged)
  Q_PROPERTY(QString confirmText READ confirmText NOTIFY confirmChanged)
  Q_PROPERTY(QString confirmAcceptText READ confirmAcceptText NOTIFY confirmChanged)
  Q_PROPERTY(QString confirmCancelText READ confirmCancelText NOTIFY confirmChanged)
  Q_PROPERTY(QString confirmDiscardText READ confirmDiscardText NOTIFY confirmChanged)

 public:
  AuthorController(ServiceClient* client, I18nCatalog* i18n, QObject* parent = nullptr);
  ~AuthorController() override;

  bool hasWork() const { return has_work_; }
  int step() const { return step_; }
  void setStep(int step);
  QStringList stepLabels() const;

  QString title() const { return fields_[FieldTitle]; }
  QString authorName() const { return fields_[FieldAuthor]; }
  QString version() const { return fields_[FieldVersion]; }
  QString date() const { return fields_[FieldDate]; }
  QString note() const { return fields_[FieldNote]; }
  QString fullDesc() const { return fields_[FieldFullDesc]; }
  QString versionNote() const { return fields_[FieldVersionNote]; }
  QString linkVideo() const { return fields_[FieldLinkVideo]; }
  QString linkWtlive() const { return fields_[FieldLinkWtlive]; }
  QString linkBilibili() const { return fields_[FieldLinkBilibili]; }
  QString linkLiker() const { return fields_[FieldLinkLiker]; }
  QString linkQqGroup() const { return fields_[FieldLinkQqGroup]; }
  QString linkFeedback() const { return fields_[FieldLinkFeedback]; }

  AuthorOptionModel* languageOptions() { return &languages_; }
  AuthorOptionModel* tagOptions() { return &tags_; }
  bool canApplyProfile() const { return has_work_ && !profile_.isEmpty() && !busy_; }

  AuthorMediaModel* samples() { return &samples_; }
  QString coverSource() const;
  QString coverLabel() const;
  bool hasCover() const;
  bool randomPreview() const { return random_preview_; }
  QQmlListProperty<AuthorRelated> relatedList();
  int relatedCount() const { return related_.size(); }
  bool canAddRelated() const { return has_work_ && !busy_ && related_.size() < 2; }
  bool canAddSample() const { return has_work_ && !busy_ && sampleCount() < 3; }

  AuthorMediaModel* bankFiles() { return &banks_; }
  QString outputPath() const { return output_path_; }
  QStringList modeOptions() const;
  int modeIndex() const { return mode_index_; }
  bool infoBank() const { return info_bank_; }
  bool coverBank() const { return cover_bank_; }
  QString planReport() const { return plan_report_; }
  bool hasPlan() const { return !plan_.isEmpty(); }
  bool targetExists() const;
  int distributionsCount() const { return distributions_count_; }

  bool busy() const { return busy_; }
  bool dirty() const { return dirty_; }
  QString primaryLabel() const;
  bool canGoBack() const { return step_ > 0; }
  QString statusLabel() const { return status_; }
  QString errorLabel() const;
  QString errorDetail() const { return error_detail_; }
  QString jobText() const;

  QString cardTitle() const;
  QString cardSubtitle() const;
  QString cardMeta() const;
  QString cardNote() const;
  QString cardSamples() const;
  QString cardRelated() const;
  QString cardLinks() const;
  QString cardCoverSource() const;
  QString effectiveCoverUrl() const;
  QString cardSizeText() const;
  AuthorWindowHost* windowHost() { return &window_host_; }

  bool confirmVisible() const { return confirm_kind_ != ConfirmNone; }
  QString confirmTitle() const;
  QString confirmText() const;
  QString confirmAcceptText() const;
  QString confirmCancelText() const;
  QString confirmDiscardText() const;

  // Shell 调用（纯 C++）：覆盖层打开时接管。
  void setActive(bool active);
  bool active() const { return active_; }

  // ---- 字段回写（QML 非绑定字段：onTextEdited → setter → dirty + 预览/草稿调度）----
  Q_INVOKABLE void setField(int field, const QString& value);
  // 语言/标签芯片（语言「最多 3 项」的门在这里）。
  Q_INVOKABLE void toggleLanguage(int row);
  Q_INVOKABLE void toggleTag(int row);
  Q_INVOKABLE void applyProfile();
  Q_INVOKABLE void setRandomPreview(bool value);

  // ---- 封面/样音/关联 ----
  Q_INVOKABLE void chooseCover(const QUrl& file);
  Q_INVOKABLE void clearCover();
  Q_INVOKABLE void addSample();
  Q_INVOKABLE void removeSample(int row);
  Q_INVOKABLE void chooseSample(int row, const QUrl& file);
  Q_INVOKABLE void auditionSample(int row);
  Q_INVOKABLE void addRelated();
  Q_INVOKABLE void removeRelatedAt(int row);
  // 关联行内部动作直接落在 AuthorRelated 对象上（QML 持有引用）。

  // ---- 兼容检查/发布 ----
  Q_INVOKABLE void chooseOutputFile(const QUrl& file);
  Q_INVOKABLE void chooseOutputFolder(const QUrl& folder);
  Q_INVOKABLE void addBankFile(const QUrl& file);
  Q_INVOKABLE void removeBankAt(int row);
  Q_INVOKABLE void setModeIndex(int index);
  Q_INVOKABLE void setInfoBank(bool value);
  Q_INVOKABLE void setCoverBank(bool value);
  Q_INVOKABLE void runCheck();
  Q_INVOKABLE void exportPackage();
  Q_INVOKABLE void cancelJob();
  Q_INVOKABLE void goBack();
  Q_INVOKABLE void primaryAction();
  Q_INVOKABLE void acceptConfirm();
  // 覆盖层生命周期（QML Popup onAboutToShow/onClosed 调用）。
  Q_INVOKABLE void begin();
  Q_INVOKABLE void end();
  // 外部（--show-author 走查/工具页按钮）请求打开覆盖层：只发信号，QML 开 Popup。
  Q_INVOKABLE void requestOpen();
  // 关闭请求：有未保存修改 → 「保存／放弃／取消」确认；否则直接发 closeRequested。
  Q_INVOKABLE void requestClose();
  Q_INVOKABLE void discardAndClose();
  Q_INVOKABLE void cancelConfirm();
  Q_INVOKABLE void clearError();

  // 协议事件入口（author.job / author.log）：ServiceClient 转发；ctest 注入点。
  void applyEvent(const QString& op, const QVariantMap& payload);

  // 自检（钉用）：已发送的预览代次与「立即发一拍预览」。
  // 生产路径由 preview_timer_ / busy_ 驱动；无 IPC 的 ctest 用这两个口子钉旧代次丢弃。
  int previewGeneration() const { return preview_generation_; }
  void startPreviewNow() { startPreviewIfIdle(); }

  // 字段序号（QML AuthorLine.fieldId 用；与 Field 枚举一一对应）。
  Q_INVOKABLE int fieldId(const QString& name) const;
  // 静态文案（i18n 目录键）：绑定依赖 formChanged（语言切换时控制器重发）。
  Q_INVOKABLE QString label(const QString& key) const;
  Q_INVOKABLE void addBankFiles(const QVariantList& files);
  Q_INVOKABLE void auditionRelated(QObject* row, int sampleRow);
  // 关联行的头像/样音选择（QML 只报行号与文件；对象解析留在 C++）。
  Q_INVOKABLE void chooseRelatedAvatar(int row, const QUrl& file);
  Q_INVOKABLE void chooseRelatedSample(int row, int sampleRow, const QUrl& file);

 signals:
  void sessionChanged();
  void stepChanged();
  void formChanged();
  void relatedChanged();
  void planChanged();
  void stateChanged();
  void confirmChanged();
  void closeRequested();
  void openRequested();
  // 表单回填（命令式）：QML Connections 里给非绑定控件赋值。
  void formLoaded();

 private:
  enum Field {
    FieldTitle = 0, FieldAuthor, FieldVersion, FieldDate, FieldNote, FieldFullDesc,
    FieldVersionNote, FieldLinkVideo, FieldLinkWtlive, FieldLinkBilibili, FieldLinkLiker,
    FieldLinkQqGroup, FieldLinkFeedback, FieldCount
  };
  enum ConfirmKind { ConfirmNone = 0, ConfirmOverwrite, ConfirmLeave };

  void ensureSession();
  void clearSession();
  void refreshOptions();  // 语言/标签芯片：目录标签重建 + 保留勾选
  void fillDocument(const QVariantMap& doc);
  void markChanged(bool schedule_draft = true);
  void schedulePreview();
  void scheduleDraft();
  bool validateLinks();
  QVariantMap buildInfo() const;
  QVariantMap buildMediaInputs() const;
  void request(const QString& op, const QVariantMap& payload);
  void startPreviewIfIdle();
  void setError(const QString& code, const QString& detail);
  void renderPlan();
  QString jobStatusLabel(const QString& operation) const;
  QString separatorText() const;
  QString coverResolvedPath() const;
  QString sampleAuditionPath(int row) const;
  int sampleCount() const { return samples_.count(); }
  void requestLoad();
  void finishLeave(bool saved);

  ServiceClient* client_ = nullptr;
  I18nCatalog* i18n_ = nullptr;
  AuthorOptionModel languages_;
  AuthorOptionModel tags_;
  AuthorMediaModel samples_;
  AuthorMediaModel banks_;
  QList<AuthorRelated*> related_;
  std::unique_ptr<PlaybackController> player_;
  AuthorWindowHost window_host_;
  QString card_size_text_;
  int cover_display_generation_ = 0;

  QString session_path_;
  int applied_generation_ = 0;
  int project_generation_ = 0;
  bool active_ = false;
  bool has_work_ = false;
  int step_ = 0;

  QString fields_[FieldCount];
  bool random_preview_ = true;
  bool cover_saved_ = false;
  bool clear_cover_ = false;
  QString cover_local_;
  QString cover_cached_;       // 已保存封面的缓存路径（sha 物化）
  QString cover_source_name_;
  QVariantMap audio_paths_;    // 样音 id → 试听路径（预览投影）
  QVariantMap profile_;

  QString output_path_;
  int mode_index_ = 0;
  bool info_bank_ = false;
  bool cover_bank_ = false;
  QVariantMap plan_;
  QString plan_report_;
  int distributions_count_ = 0;

  int revision_ = 0;
  bool dirty_ = false;
  bool busy_ = false;
  QString status_;
  QString error_code_;
  QString error_detail_;
  QString job_operation_;

  int preview_generation_ = 0;
  int preview_sent_generation_ = 0;  // 最后一次真正发出 author.preview 的代次
  bool preview_dirty_ = false;
  QTimer preview_timer_;
  QTimer draft_timer_;
  QVariantList version_note_rows_;
  QString version_note_baseline_;

  ConfirmKind confirm_kind_ = ConfirmNone;
  bool leaving_ = false;
};

}  // namespace vocalis::app
