#include "app/annotation_review_controller.h"
#include "app/i18n_catalog.h"
#include "app/service_client.h"
#include <QPointer>

namespace vocalis::app {
QVariant AnnotationReviewRowModel::data(const QModelIndex& index, int role) const {
  if (!index.isValid() || index.row() < 0 || index.row() >= rows_.size()) return {};
  const auto row = rows_.at(index.row()).toMap();
  switch (role) {
    case ItemIdRole: return row.value(QStringLiteral("item_id"));
    case NameRole: return row.value(QStringLiteral("name"));
    case TextRole: return row.value(QStringLiteral("text"));
    case StatusRole: return row.value(QStringLiteral("marker"));
    case ReviewedRole: return row.value(QStringLiteral("reviewed"));
    default: return {};
  }
}
QHash<int,QByteArray> AnnotationReviewRowModel::roleNames() const {
  return {{ItemIdRole,"itemId"},{NameRole,"nameLabel"},{TextRole,"textLabel"},
          {StatusRole,"statusLabel"},{ReviewedRole,"reviewed"}};
}
void AnnotationReviewRowModel::setRows(QVariantList rows) {
  beginResetModel(); rows_ = std::move(rows); endResetModel(); emit countChanged();
}
void AnnotationReviewRowModel::patch(int i, const QVariantMap& row) {
  if (i < 0 || i >= rows_.size()) return;
  rows_[i] = row;
  emit dataChanged(index(i), index(i), {TextRole, StatusRole, ReviewedRole});
}
QString AnnotationReviewRowModel::idAt(int index) const {
  return index >= 0 && index < rows_.size() ? rows_.at(index).toMap().value(QStringLiteral("item_id")).toString() : QString();
}

AnnotationReviewController::AnnotationReviewController(ServiceClient* client, I18nCatalog* i18n, QObject* parent)
    : QObject(parent), client_(client), i18n_(i18n), rows_(this), player_(this) {
  connect(&player_, &PlaybackController::positionChanged, this, &AnnotationReviewController::playbackChanged);
  connect(&player_, &PlaybackController::durationChanged, this, &AnnotationReviewController::playbackChanged);
  if (client_) {
    connect(client_, &ServiceClient::flowEvent, this, &AnnotationReviewController::applyEvent);
    connect(client_, &ServiceClient::projectOpened, this, [this] {
      setAnnotationEditing(false);
      if (!active_) return;
      ++generation_; busy_ = false; player_.stop();
      fail(QStringLiteral("annotation_editor_context_stale"), {});
    });
  }
  if (i18n_) connect(i18n_, &I18nCatalog::languageChanged, this, [this] {
    rebuild(); emit filterChanged(); emit selectionChanged(); emit changed();
  });
}
AnnotationReviewController::~AnnotationReviewController() { setAnnotationEditing(false); }

QString AnnotationReviewController::label(const QString& key, const QVariantMap& params) const {
  return i18n_ ? i18n_->text(key,params) : key;
}
QString AnnotationReviewController::headerText() const {
  QString text=label(QStringLiteral("annotation.editor.header"),{{QStringLiteral("project"),project_name_.isEmpty()?project_path_:project_name_},
      {QStringLiteral("speaker"),speaker_name_.isEmpty()?speaker_id_:speaker_name_}, {QStringLiteral("revision"),base_revision_}});
  if(dirty()) text+=QStringLiteral(" · ")+label(QStringLiteral("annotation.editor.unsaved_title"));
  return text;
}
QString AnnotationReviewController::countsText() const {
  return label(QStringLiteral("annotation.editor.counts"),{{QStringLiteral("shown"),rows_.count()},
      {QStringLiteral("total"),total_},{QStringLiteral("current"),selected_+1}});
}
QString AnnotationReviewController::statusText() const {
  if (busy_) return label(QStringLiteral("annotation.editor.working"));
  if (phase_ == QLatin1String("saved")) return label(QStringLiteral("annotation.editor.saved"));
  if (phase_ == QLatin1String("exported")) return label(QStringLiteral("annotation.editor.exported"),{{QStringLiteral("path"),export_path_}});
  return label(QStringLiteral("annotation.editor.save_hint"));
}
QString AnnotationReviewController::playbackText() const {
  return label(QStringLiteral("annotation.editor.playback"),
      {{QStringLiteral("position"),QString::number(player_.positionMs()/1000.0,'f',3)},
       {QStringLiteral("duration"),QString::number(player_.durationMs()/1000.0,'f',3)}});
}
QString AnnotationReviewController::errorText() const {
  return error_code_.isEmpty() ? QString() : i18n_ ? i18n_->message(error_code_,error_params_) : error_code_;
}
QStringList AnnotationReviewController::filterLabels() const {
  return {label(QStringLiteral("annotation.editor.filter_all")),label(QStringLiteral("annotation.editor.filter_unreviewed")),
          label(QStringLiteral("annotation.editor.filter_failed"))};
}
void AnnotationReviewController::setQuery(const QString& query) {
  if (query_==query || editingLocked()) return; const QString previous=selected_id_;query_=query; rebuild();
  if(selected_id_!=previous)loadWaveform();emit filterChanged();
}
void AnnotationReviewController::setFilterIndex(int index) {
  if (index<0 || index>2 || index==filter_index_ || editingLocked()) return;
  const QString previous=selected_id_;filter_index_=index; rebuild();
  if(selected_id_!=previous)loadWaveform();emit filterChanged();
}
int AnnotationReviewController::allIndex(const QString& id) const {
  return row_indices_.value(id, -1);
}
QVariantMap AnnotationReviewController::currentRow() const {
  const int i=allIndex(selected_id_);
  return i<0 || i>=all_.size() ? QVariantMap() : all_.at(i).toMap();
}
QString AnnotationReviewController::selectedPath() const { return currentRow().value(QStringLiteral("path")).toString(); }
QString AnnotationReviewController::selectedText() const { return currentRow().value(QStringLiteral("text")).toString(); }
bool AnnotationReviewController::selectedEditable() const { return !editingLocked() && currentRow().value(QStringLiteral("editable")).toBool(); }
bool AnnotationReviewController::selectedReviewed() const { return currentRow().value(QStringLiteral("reviewed")).toBool(); }
bool AnnotationReviewController::canReview() const {
  const auto row=currentRow(); return selectedEditable() && row.value(QStringLiteral("status")).toString()==QLatin1String("succeeded")
      && !selectedText().trimmed().isEmpty();
}
QString AnnotationReviewController::selectedDetails() const {
  const auto row=currentRow();
  if(row.isEmpty()) return QString();
  const QString status=row.value(QStringLiteral("status")).toString();
  const QString statusLabel=label(status==QLatin1String("succeeded")?QStringLiteral("annotation.editor.succeeded")
      :status==QLatin1String("failed")?QStringLiteral("annotation.editor.failed")
      :status==QLatin1String("skipped")?QStringLiteral("annotation.editor.skipped"):QStringLiteral("annotation.editor.pending"));
  return label(QStringLiteral("annotation.editor.details"),{{QStringLiteral("item_id"),selected_id_},{QStringLiteral("language"),row.value(QStringLiteral("language"))},
      {QStringLiteral("source"),row.value(QStringLiteral("source_label"),row.value(QStringLiteral("speaker_label")))},
      {QStringLiteral("status"),statusLabel}, {QStringLiteral("sha"),row.value(QStringLiteral("sha256"))},
      {QStringLiteral("error"),row.value(QStringLiteral("error")).toString().isEmpty()?row.value(QStringLiteral("skip_reason")):row.value(QStringLiteral("error"))}});
}
QString AnnotationReviewController::partialText() const {
  int count=0; for(const auto& raw:all_) {const auto status=raw.toMap().value(QStringLiteral("status")).toString();
    if(status==QLatin1String("failed") || status==QLatin1String("pending")) ++count;}
  return label(QStringLiteral("annotation.editor.partial_body"),{{QStringLiteral("count"),count}});
}
QVariantMap AnnotationReviewController::context() const {
  return {{QStringLiteral("project_id"),project_id_},{QStringLiteral("project_path"),project_path_},
      {QStringLiteral("speaker_id"),speaker_id_},{QStringLiteral("generation"),QVariant::fromValue(generation_)},
      {QStringLiteral("view_id"),view_id_},{QStringLiteral("base_revision"),base_revision_}};
}
void AnnotationReviewController::fail(const QString& code,const QVariantMap& params) {
  busy_=false; error_code_=code; error_params_=params; followup_=None;
  emit changed(); emit selectionChanged();
}
void AnnotationReviewController::request(const QString& action,const QVariantMap& extra) {
  if(!client_) {fail(QStringLiteral("service_not_ready"),{});return;}
  QVariantMap payload=context(); for(auto it=extra.begin();it!=extra.end();++it) payload.insert(it.key(),it.value());
  operation_=action; busy_=true; error_code_.clear(); error_params_.clear();
  emit changed(); emit selectionChanged();
  const auto generation=generation_; QPointer<AnnotationReviewController> guard(this);
  client_->flowRequest(QStringLiteral("flow.annotation.editor.")+action,payload,
      [guard,generation](bool ok,const QVariantMap&,const QString& code,const QVariantMap& params) {
        if(guard && guard->generation_==generation && !ok) guard->fail(code,params);
      });
}
void AnnotationReviewController::beginOpen() {
  ++generation_; active_=true; loaded_=false; selected_=-1; selected_id_.clear();
  project_id_=client_->openedProjectId(); project_path_=client_->openedPath(); project_name_=client_->openedName();
  speaker_id_.clear(); speaker_name_.clear(); view_id_.clear(); base_revision_.clear(); expected_revision_.clear(); phase_.clear();
  all_.clear(); baseline_.clear(); rows_.setRows({}); query_.clear(); filter_index_=0;
  waveform_pending_id_.clear();
  close_confirm_=partial_confirm_=false; followup_=None; peaks_path_.clear(); peaks_sha_.clear(); player_.clear();
  row_indices_.clear();
  dirty_rows_.clear();
  error_code_.clear();
  busy_=true;
  emit filterChanged(); emit changed(); emit selectionChanged();
}

void AnnotationReviewController::openCanvas(const QString& speaker, bool dataset, const QString& directory) {
  if (!client_ || client_->openedPath().isEmpty() || speaker.isEmpty() || busy_) return;
  if (active_ && !(dataset_ && dataset && speaker == speaker_id_)) return;
  canvas_ = true;
  dataset_ = dataset;
  beginOpen();
  speaker_id_ = speaker;
  if (dataset) {
    request(QStringLiteral("open"), {{QStringLiteral("dataset_directory"), directory}});
  } else {
    setAnnotationEditing(true, [this] { request(QStringLiteral("open"), {}); });
  }
}

void AnnotationReviewController::open(const QString& revision) {
  if(active_) {emit openRequested();return;}
  if(!client_ || client_->openedPath().isEmpty()) return;
  canvas_ = dataset_ = false;
  beginOpen();
  emit openRequested();
  const auto generation=generation_; QPointer<AnnotationReviewController> guard(this);
  client_->trainRequest(QStringLiteral("train.snapshot"),{},
      [guard,generation,revision](bool ok,const QVariantMap& snapshot,const QString& code,const QVariantMap& params) {
        if(!guard || !guard->active_ || generation!=guard->generation_) return;
        if(!ok){guard->fail(code,params);return;}
        guard->speaker_id_=snapshot.value(QStringLiteral("speaker_id")).toString();
        guard->setAnnotationEditing(true,[guard,revision] {
          if(guard) guard->request(QStringLiteral("open"),{{QStringLiteral("revision"),revision}});
        });
      });
}

void AnnotationReviewController::setAnnotationEditing(bool editing, std::function<void()> confirmed) {
  if(!client_ || client_->state()!=QLatin1String("ready") || speaker_id_.isEmpty()) return;
  if(editing==annotation_editing_){if(confirmed) confirmed();return;}
  annotation_editing_=editing;
  QVariantMap payload{{QStringLiteral("project_id"),project_id_},{QStringLiteral("project_path"),project_path_},
      {QStringLiteral("speaker_id"),speaker_id_},{QStringLiteral("owner"),QStringLiteral("review")},
      {QStringLiteral("editing"),editing}};
  const auto generation=generation_; QPointer<AnnotationReviewController> guard(this);
  client_->trainRequest(QStringLiteral("train.annotation.editing"),payload,
      [guard,generation,confirmed=std::move(confirmed)](bool ok,const QVariantMap&,const QString& code,const QVariantMap& params) {
        if(!guard || generation!=guard->generation_) return;
        if(!ok){guard->annotation_editing_=false;guard->fail(code,params);return;}
        if(confirmed) confirmed();
      });
}
void AnnotationReviewController::readPage(int offset) {
  auto payload=context(); payload.insert(QStringLiteral("offset"),offset); payload.insert(QStringLiteral("limit"),200);
  const auto generation=generation_; QPointer<AnnotationReviewController> guard(this);
  client_->flowRequest(QStringLiteral("flow.annotation.editor.page"),payload,
      [guard,generation](bool ok,const QVariantMap& result,const QString& code,const QVariantMap& params) {
        if(!guard || guard->generation_!=generation) return;
        if(!ok) {guard->fail(code,params);return;} guard->applyPage(result,false);
      });
}
void AnnotationReviewController::applyPage(const QVariantMap& payload,bool first) {
  if(first) {
    selected_before_load_=selected_id_; all_.clear(); row_indices_.clear(); loaded_=false;
    speaker_id_=payload.value(QStringLiteral("speaker_id")).toString();
    view_id_=payload.value(QStringLiteral("view_id")).toString();
    base_revision_=payload.value(QStringLiteral("base_revision")).toString();
    expected_revision_=payload.value(QStringLiteral("expected_revision")).toString();
    input_revision_=payload.value(QStringLiteral("input_revision")).toInt();
    project_name_=payload.value(QStringLiteral("project_name"),project_name_).toString();
    speaker_name_=payload.value(QStringLiteral("speaker_name")).toString();
    total_=payload.value(QStringLiteral("total")).toInt();
  }
  all_.append(payload.value(QStringLiteral("rows")).toList());
  if(all_.size()<total_) {readPage(all_.size());return;}
  finishLoad();
}
void AnnotationReviewController::finishLoad() {
  baseline_=all_; loaded_=true; busy_=false; selected_id_=selected_before_load_;
  dirty_rows_.clear();
  row_indices_.clear();
  row_indices_.reserve(all_.size());
  for (int i = 0; i < all_.size(); ++i)
    row_indices_.insert(all_.at(i).toMap().value(QStringLiteral("item_id")).toString(), i);
  rebuild();
  if(followup_==Close) {followup_=None;finishClose();return;}
  if(followup_==Export) {followup_=None;beginExport();return;}
  loadWaveform(); emit changed(); emit selectionChanged();
}
void AnnotationReviewController::rebuild() {
  QVariantList visible;
  for(const auto& raw:all_) {
    auto row=raw.toMap(); const auto status=row.value(QStringLiteral("status")).toString();
    if (canvas_ && status == QLatin1String("skipped")) continue;
    if(filter_index_==1 && (row.value(QStringLiteral("reviewed")).toBool() || status==QLatin1String("skipped"))) continue;
    if(filter_index_==2 && status!=QLatin1String("failed") && status!=QLatin1String("pending")) continue;
    const auto haystack=row.value(QStringLiteral("name")).toString()+QLatin1Char(' ')+row.value(QStringLiteral("path")).toString()
        +QLatin1Char(' ')+row.value(QStringLiteral("text")).toString()+QLatin1Char(' ')+status;
    if(!haystack.contains(query_.trimmed(),Qt::CaseInsensitive)) continue;
    const QString marker=status==QLatin1String("skipped") ? QStringLiteral("annotation.editor.skipped")
      : !row.value(QStringLiteral("editable")).toBool() ? QStringLiteral("annotation.editor.language_retry")
      : status!=QLatin1String("succeeded") ? QStringLiteral("annotation.editor.missing_text")
      : row.value(QStringLiteral("reviewed")).toBool() ? QStringLiteral("annotation.editor.reviewed") : QStringLiteral("annotation.editor.unreviewed");
    row.insert(QStringLiteral("marker"),label(marker)); visible.append(row);
  }
  rows_.setRows(visible); selected_=-1;
  for(int i=0;i<rows_.count();++i) if(rows_.idAt(i)==selected_id_) {selected_=i;break;}
  if(selected_<0 && rows_.count()>0) {selected_=0;selected_id_=rows_.idAt(0);}
  if(selected_<0) {selected_id_.clear();player_.clear();}
  emit selectionChanged(); emit changed();
}
void AnnotationReviewController::selectRow(int index) {
  if(editingLocked() || index<0 || index>=rows_.count()) return;
  if(selected_id_==rows_.idAt(index)) return;
  selected_=index;selected_id_=rows_.idAt(index);player_.stop();loadWaveform();emit selectionChanged();emit changed();
}
void AnnotationReviewController::previous(){if(canPrevious()) selectRow(selected_-1);}
void AnnotationReviewController::next(){if(canNext()) selectRow(selected_+1);}
void AnnotationReviewController::loadWaveform(){
  peaks_path_.clear();peaks_sha_.clear();emit waveformChanged();
  if (canvas_) { player_.clear(); return; }  // 概览不显示波形，点击试听才交给现有播放器。
  if(!loaded_ || selected_id_.isEmpty()) return;
  player_.load(selected_id_,selectedPath(),0);
  if(busy_ && operation_==QLatin1String("waveform")){waveform_pending_id_=selected_id_;return;}
  request(QStringLiteral("waveform"),{{QStringLiteral("item_id"),selected_id_}});
}
void AnnotationReviewController::updateRow(int index, QVariantMap row, const QString& marker) {
  all_[index] = row;
  if (all_.at(index) == baseline_.at(index)) dirty_rows_.remove(index);
  else dirty_rows_.insert(index);
  row.insert(QStringLiteral("marker"), label(marker));
  rows_.patch(selected_, row);
  emit selectionChanged();
  emit changed();
}

void AnnotationReviewController::setSelectedText(const QString& text) {
  if(!selectedEditable() || selectedText()==text) return;
  const int index=allIndex(selected_id_); auto row=all_[index].toMap();
  row.insert(QStringLiteral("text"),text);row.insert(QStringLiteral("edited"),true);row.insert(QStringLiteral("reviewed"),false);
  row.insert(QStringLiteral("status"),text.trimmed().isEmpty()?QStringLiteral("failed"):QStringLiteral("succeeded"));
  row.insert(QStringLiteral("error"),text.trimmed().isEmpty()?label(QStringLiteral("annotation.editor.empty_text")):QString());
  updateRow(index, row, text.trimmed().isEmpty() ? QStringLiteral("annotation.editor.missing_text")
                                               : QStringLiteral("annotation.editor.unreviewed"));
}
void AnnotationReviewController::setReviewed(bool reviewed) {
  if(!canReview() || selectedReviewed()==reviewed) return;
  const int index=allIndex(selected_id_);auto row=all_[index].toMap();row.insert(QStringLiteral("reviewed"),reviewed);
  updateRow(index, row, reviewed ? QStringLiteral("annotation.editor.reviewed")
                                 : QStringLiteral("annotation.editor.unreviewed"));
}
void AnnotationReviewController::requestSave() {
  if(!canSave()) return;
  bool missing=false;for(const auto& raw:all_){const auto status=raw.toMap().value(QStringLiteral("status")).toString();
    missing=missing || status==QLatin1String("failed") || status==QLatin1String("pending");}
  if(missing){partial_confirm_=true;emit changed();return;}save(false);
}
void AnnotationReviewController::confirmPartial(){if(partial_confirm_){partial_confirm_=false;save(true);}}
void AnnotationReviewController::cancelPartial(){partial_confirm_=false;followup_=None;emit changed();}
void AnnotationReviewController::save(bool confirmed) {
  QVariantList changes;
  for(int i : dirty_rows_){const auto row=all_[i].toMap(),base=baseline_[i].toMap();QVariantMap patch;
    patch.insert(QStringLiteral("item_id"),row.value(QStringLiteral("item_id")));
    for(const char* field:{"text","reviewed"}){const QString key=QLatin1String(field);if(row.value(key)!=base.value(key))patch.insert(key,row.value(key));}
    if(row.value(QStringLiteral("edited"))!=base.value(QStringLiteral("edited")))patch.insert(QStringLiteral("text"),row.value(QStringLiteral("text")));
    if(patch.size()>1)changes.append(patch);}
  request(QStringLiteral("save"),{{QStringLiteral("changes"),changes},{QStringLiteral("expected_revision"),expected_revision_},
      {QStringLiteral("input_revision"),input_revision_},{QStringLiteral("confirmed_partial"),confirmed}});
}
void AnnotationReviewController::exportList(const QUrl& destination){
  if(!canExport() || !destination.isLocalFile()) return;export_path_=destination.toLocalFile();
  if(dirty()){followup_=Export;requestSave();}else beginExport();
}
void AnnotationReviewController::beginExport(){request(QStringLiteral("export"),{{QStringLiteral("destination"),export_path_}});}
void AnnotationReviewController::requestClose(){if(busy_)return;if(dirty()){close_confirm_=true;emit changed();}else finishClose();}
void AnnotationReviewController::saveAndClose(){if(busy_)return;close_confirm_=false;followup_=Close;requestSave();}
void AnnotationReviewController::discardClose(){if(!busy_){close_confirm_=false;finishClose();}}
void AnnotationReviewController::continueEditing(){close_confirm_=false;emit changed();}
void AnnotationReviewController::finishClose(){
  setAnnotationEditing(false);
  active_ = loaded_ = false;
  dirty_rows_.clear();
  player_.stop();
  emit changed();
  emit closeRequested();
}
void AnnotationReviewController::applyEvent(const QString& op,const QVariantMap& payload){
  if(op!=QLatin1String("flow.annotation.editor.state") || !active_
      || payload.value(QStringLiteral("generation")).toULongLong()!=generation_
      || payload.value(QStringLiteral("project_id")).toString()!=project_id_
      || payload.value(QStringLiteral("project_path")).toString()!=project_path_
      || (!speaker_id_.isEmpty() && payload.value(QStringLiteral("speaker_id")).toString()!=speaker_id_)) return;
  const auto phase=payload.value(QStringLiteral("phase")).toString();
  const auto operation=payload.value(QStringLiteral("operation")).toString();
  if(phase==QLatin1String("failed") || phase==QLatin1String("cancelled")){
    if(operation==QLatin1String("waveform") && !waveform_pending_id_.isEmpty()){
      busy_=false;waveform_pending_id_.clear();loadWaveform();return;
    }
    auto params=payload.value(QStringLiteral("params")).toMap();if(!params.contains(QStringLiteral("detail")))params.insert(QStringLiteral("detail"),payload.value(QStringLiteral("detail")));
    fail(payload.value(QStringLiteral("error_code")).toString(),params);return;}
  if(phase!=QLatin1String("done"))return;
  const auto result=payload.value(QStringLiteral("result")).toMap();
  busy_=operation==QLatin1String("open") || operation==QLatin1String("save");
  if(operation==QLatin1String("open") || operation==QLatin1String("save")){
    if(operation==QLatin1String("save")) {phase_=QStringLiteral("saved");emit saved(result);}
    applyPage(result,true);
  }else if(operation==QLatin1String("waveform")){
    if(result.value(QStringLiteral("item_id")).toString()==selected_id_){
      const auto peaks=result.value(QStringLiteral("peaks")).toMap();peaks_path_=peaks.value(QStringLiteral("path")).toString();peaks_sha_=peaks.value(QStringLiteral("sha256")).toString();
      player_.load(selected_id_,selectedPath(),result.value(QStringLiteral("duration_ms")).toInt());emit waveformChanged();}
    if(!waveform_pending_id_.isEmpty()){waveform_pending_id_.clear();loadWaveform();}
  }else if(operation==QLatin1String("export")){phase_=QStringLiteral("exported");export_path_=result.value(QStringLiteral("path")).toString();}
  emit changed();emit selectionChanged();
}
}  // namespace vocalis::app
