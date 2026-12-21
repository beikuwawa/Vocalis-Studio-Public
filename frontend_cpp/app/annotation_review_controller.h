#pragma once

#include <QAbstractListModel>
#include <QHash>
#include <QSet>
#include <QObject>
#include <QVariantList>
#include <QVariantMap>
#include <QUrl>
#include <QStringList>
#include <memory>
#include <functional>

#include "app/playback_controller.h"

namespace vocalis::app {
class ServiceClient;
class I18nCatalog;

class AnnotationReviewRowModel : public QAbstractListModel {
  Q_OBJECT
  Q_PROPERTY(int count READ count NOTIFY countChanged)
 public:
  enum Role { ItemIdRole = Qt::UserRole + 1, NameRole, TextRole, StatusRole, ReviewedRole };
  explicit AnnotationReviewRowModel(QObject* parent = nullptr) : QAbstractListModel(parent) {}
  int rowCount(const QModelIndex& parent = {}) const override { return parent.isValid() ? 0 : rows_.size(); }
  int count() const { return rows_.size(); }
  QVariant data(const QModelIndex& index, int role) const override;
  QHash<int,QByteArray> roleNames() const override;
  void setRows(QVariantList rows);
  void patch(int index, const QVariantMap& row);
  QString idAt(int index) const;
 signals:
  void countChanged();
 private:
  QVariantList rows_;
};

class AnnotationReviewController : public QObject {
  Q_OBJECT
  Q_PROPERTY(AnnotationReviewRowModel* rows READ rows CONSTANT)
  Q_PROPERTY(bool active READ active NOTIFY changed)
  Q_PROPERTY(bool busy READ busy NOTIFY changed)
  Q_PROPERTY(bool editingLocked READ editingLocked NOTIFY changed)
  Q_PROPERTY(bool loaded READ loaded NOTIFY changed)
  Q_PROPERTY(bool dirty READ dirty NOTIFY changed)
  Q_PROPERTY(bool canSave READ canSave NOTIFY changed)
  Q_PROPERTY(bool canExport READ canExport NOTIFY changed)
  Q_PROPERTY(QString headerText READ headerText NOTIFY changed)
  Q_PROPERTY(QString countsText READ countsText NOTIFY changed)
  Q_PROPERTY(QString statusText READ statusText NOTIFY changed)
  Q_PROPERTY(QString errorText READ errorText NOTIFY changed)
  Q_PROPERTY(QString query READ query WRITE setQuery NOTIFY filterChanged)
  Q_PROPERTY(QStringList filterLabels READ filterLabels NOTIFY filterChanged)
  Q_PROPERTY(int filterIndex READ filterIndex WRITE setFilterIndex NOTIFY filterChanged)
  Q_PROPERTY(int selected READ selected NOTIFY selectionChanged)
  Q_PROPERTY(QString selectedId READ selectedId NOTIFY selectionChanged)
  Q_PROPERTY(QString selectedPath READ selectedPath NOTIFY selectionChanged)
  Q_PROPERTY(QString selectedText READ selectedText NOTIFY selectionChanged)
  Q_PROPERTY(QString selectedDetails READ selectedDetails NOTIFY selectionChanged)
  Q_PROPERTY(bool selectedEditable READ selectedEditable NOTIFY selectionChanged)
  Q_PROPERTY(bool selectedReviewed READ selectedReviewed NOTIFY selectionChanged)
  Q_PROPERTY(bool canReview READ canReview NOTIFY selectionChanged)
  Q_PROPERTY(bool canPrevious READ canPrevious NOTIFY selectionChanged)
  Q_PROPERTY(bool canNext READ canNext NOTIFY selectionChanged)
  Q_PROPERTY(bool closeConfirm READ closeConfirm NOTIFY changed)
  Q_PROPERTY(bool partialConfirm READ partialConfirm NOTIFY changed)
  Q_PROPERTY(QString partialText READ partialText NOTIFY changed)
  Q_PROPERTY(PlaybackController* player READ player CONSTANT)
  Q_PROPERTY(QString peaksPath READ peaksPath NOTIFY waveformChanged)
  Q_PROPERTY(QString peaksSha256 READ peaksSha256 NOTIFY waveformChanged)
  Q_PROPERTY(QString playbackText READ playbackText NOTIFY playbackChanged)
 public:
  AnnotationReviewController(ServiceClient* client, I18nCatalog* i18n, QObject* parent = nullptr);
  ~AnnotationReviewController() override;
  AnnotationReviewRowModel* rows() { return &rows_; }
  bool active() const { return active_; }
  bool busy() const { return busy_; }
  bool editingLocked() const { return busy_ && operation_ != QLatin1String("waveform"); }
  bool loaded() const { return loaded_; }
  bool dirty() const { return loaded_ && !dirty_rows_.isEmpty(); }
  bool canSave() const { return loaded_ && !busy_ && (dirty() || base_revision_ != expected_revision_); }
  bool canExport() const { return loaded_ && !busy_; }
  QString headerText() const;
  QString countsText() const;
  QString statusText() const;
  QString errorText() const;
  QString query() const { return query_; }
  void setQuery(const QString& query);
  QStringList filterLabels() const;
  int filterIndex() const { return filter_index_; }
  void setFilterIndex(int index);
  int selected() const { return selected_; }
  QString selectedId() const { return selected_id_; }
  QString selectedPath() const;
  QString selectedText() const;
  QString selectedDetails() const;
  bool selectedEditable() const;
  bool selectedReviewed() const;
  bool canReview() const;
  bool canPrevious() const { return selected_ > 0 && !editingLocked(); }
  bool canNext() const { return selected_ >= 0 && selected_ + 1 < rows_.count() && !editingLocked(); }
  bool closeConfirm() const { return close_confirm_; }
  bool partialConfirm() const { return partial_confirm_; }
  QString partialText() const;
  PlaybackController* player() { return &player_; }
  QString peaksPath() const { return peaks_path_; }
  QString peaksSha256() const { return peaks_sha_; }
  QString playbackText() const;
  Q_INVOKABLE void open(const QString& revision = QString());
  Q_INVOKABLE void openCanvas(const QString& speaker, bool dataset, const QString& directory);
  Q_INVOKABLE void selectRow(int index);
  Q_INVOKABLE void previous();
  Q_INVOKABLE void next();
  Q_INVOKABLE void setSelectedText(const QString& text);
  Q_INVOKABLE void setReviewed(bool reviewed);
  Q_INVOKABLE void requestSave();
  Q_INVOKABLE void confirmPartial();
  Q_INVOKABLE void cancelPartial();
  Q_INVOKABLE void exportList(const QUrl& destination);
  Q_INVOKABLE void requestClose();
  Q_INVOKABLE void saveAndClose();
  Q_INVOKABLE void discardClose();
  Q_INVOKABLE void continueEditing();
  void applyEvent(const QString& op, const QVariantMap& payload);
 signals:
  void changed();
  void filterChanged();
  void selectionChanged();
  void waveformChanged();
  void playbackChanged();
  void openRequested();
  void closeRequested();
  void saved(const QVariantMap& revision);
 private:
  enum Followup { None, Close, Export };
  QVariantMap context() const;
  QVariantMap currentRow() const;
  int allIndex(const QString& id) const;
  void request(const QString& action, const QVariantMap& payload);
  void beginOpen();
  void updateRow(int index, QVariantMap row, const QString& marker);
  void readPage(int offset);
  void applyPage(const QVariantMap& payload, bool first);
  void finishLoad();
  void rebuild();
  void loadWaveform();
  void save(bool confirmed);
  void beginExport();
  void finishClose();
  void setAnnotationEditing(bool editing, std::function<void()> confirmed = {});
  void fail(const QString& code, const QVariantMap& params);
  QString label(const QString& key, const QVariantMap& params = {}) const;
  ServiceClient* client_;
  I18nCatalog* i18n_;
  AnnotationReviewRowModel rows_;
  PlaybackController player_;
  bool active_ = false, busy_ = false, loaded_ = false;
  bool annotation_editing_ = false, canvas_ = false, dataset_ = false;
  bool close_confirm_ = false, partial_confirm_ = false;
  quint64 generation_ = 0;
  QString project_id_, project_path_, speaker_id_, view_id_, base_revision_, expected_revision_;
  QString project_name_, speaker_name_, query_, selected_id_, selected_before_load_;
  QString operation_, phase_, error_code_, peaks_path_, peaks_sha_, export_path_;
  QString waveform_pending_id_;
  QVariantMap error_params_;
  QVariantList all_, baseline_;
  QHash<QString, int> row_indices_;
  QSet<int> dirty_rows_;
  int selected_ = -1, filter_index_ = 0, total_ = 0, input_revision_ = 0;
  Followup followup_ = None;
};
}  // namespace vocalis::app
