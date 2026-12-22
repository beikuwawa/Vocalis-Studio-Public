#pragma once

#include "app/waveform_item.h"
#include <QAudioFormat>
#include <QObject>
#include <QVariantMap>
#include <atomic>
#include <memory>

class QThread;
namespace vocalis::app {
class TrackGainOutput;
struct DeskPcm;
struct DeskRamp { qint64 first; qint64 end; bool fadeIn; };

class DeskWaveModel : public QObject {
  Q_OBJECT
  QML_NAMED_ELEMENT(DeskWaveModel)
  QML_ADDED_IN_VERSION(1, 0)
  Q_PROPERTY(bool loading READ loading NOTIFY sourceChanged)
  Q_PROPERTY(QString error READ error NOTIFY sourceChanged)
  Q_PROPERTY(QString sourceKey READ sourceKey NOTIFY sourceChanged)
  Q_PROPERTY(int sampleRate READ sampleRate NOTIFY sourceChanged)
  Q_PROPERTY(qint64 frameCount READ frameCount NOTIFY editChanged)
  Q_PROPERTY(QVariantList operations READ operations NOTIFY editChanged)
  Q_PROPERTY(bool canUndo READ canUndo NOTIFY editChanged)
  Q_PROPERTY(bool canRedo READ canRedo NOTIFY editChanged)
  Q_PROPERTY(qint64 selectFirst READ selectFirst NOTIFY selectionChanged)
  Q_PROPERTY(qint64 selectEnd READ selectEnd NOTIFY selectionChanged)
  Q_PROPERTY(qint64 viewFirst READ viewFirst NOTIFY viewChanged)
  Q_PROPERTY(qint64 viewEnd READ viewEnd NOTIFY viewChanged)
  Q_PROPERTY(bool playing READ playing NOTIFY playingChanged)
  Q_PROPERTY(qint64 playhead READ playhead NOTIFY playheadChanged)
 public:
  explicit DeskWaveModel(QObject* parent = nullptr);
  ~DeskWaveModel() override;
  bool loading() const { return loading_; }
  QString error() const { return error_; }
  QString sourceKey() const { return key_; }
  int sampleRate() const;
  qint64 frameCount() const { return length_; }
  QVariantList operations() const { return history_.mid(0, cursor_); }
  bool canUndo() const { return cursor_ > 0; }
  bool canRedo() const { return cursor_ < history_.size(); }
  qint64 selectFirst() const { return selFirst_; }
  qint64 selectEnd() const { return selEnd_; }
  qint64 viewFirst() const { return viewFirst_; }
  qint64 viewEnd() const { return viewEnd_; }
  bool playing() const { return playing_; }
  qint64 playhead() const { return playhead_; }
  Q_INVOKABLE void activate(const QString& key, const QString& path, const QVariantMap& state,
                            int sampleRate, int channels, qint64 frames, double gainDb);
  Q_INVOKABLE QVariantMap snapshot() const;
  Q_INVOKABLE void view(qint64 first, qint64 span);
  Q_INVOKABLE void select(qint64 a, qint64 b);
  Q_INVOKABLE qint64 snap(qint64 frame, qint64 radius) const;
  Q_INVOKABLE void apply(const QString& operation);
  Q_INVOKABLE void undo();
  Q_INVOKABLE void redo();
  Q_INVOKABLE void togglePlayback(bool loop);
  Q_INVOKABLE void playAt(qint64 frame, bool loop);
  Q_INVOKABLE void stop();
  PeaksData peaks(int columns, bool overview) const;
 signals:
  void sourceChanged();
  void selectionChanged();
  void viewChanged();
  void editChanged();
  void playingChanged();
  void playheadChanged();
 private:
  void startPlayback(qint64 begin, bool loop);
  void accept(std::shared_ptr<DeskPcm> pcm, const QVariantMap& state);
  bool rebuildEdits();
  void historyChanged();
  QString key_, path_, error_;
  float sourceGain_ = 1;
  bool loading_ = false;
  std::shared_ptr<std::atomic_bool> cancelled_;
  std::shared_ptr<const DeskPcm> pcm_;
  QVariantMap pendingState_;
  QVariantList history_;
  qsizetype cursor_ = 0;
  qint64 origin_ = 0, length_ = 0;
  QVector<DeskRamp> ramps_;
  qint64 selFirst_ = 0, selEnd_ = 0, viewFirst_ = 0, viewEnd_ = 0;
  bool playing_ = false;
  qint64 playhead_ = 0;
  std::atomic<quint64> playRequest_{0};
  std::unique_ptr<QThread> audioThread_;
  TrackGainOutput* output_ = nullptr;
};
}  // namespace vocalis::app
