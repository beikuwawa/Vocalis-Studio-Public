// Native transport, created on first play. During playback the playhead samples
// the media backend's clock, including pauses and decoder stalls.
#pragma once

#include <QObject>
#include <QString>
#include <QTimer>

#include <memory>

class QAudioOutput;
class QMediaPlayer;
class QThread;

namespace vocalis::app {

class TrackGainOutput;

class PlaybackController : public QObject {
  Q_OBJECT
  Q_PROPERTY(int positionMs READ positionMs NOTIFY positionChanged)
  Q_PROPERTY(int durationMs READ durationMs NOTIFY durationChanged)
  Q_PROPERTY(qreal positionRatio READ positionRatio NOTIFY positionChanged)
  Q_PROPERTY(bool playing READ playing NOTIFY playingChanged)
  Q_PROPERTY(bool ready READ ready NOTIFY readyChanged)
  Q_PROPERTY(QString currentItemId READ currentItemId NOTIFY readyChanged)
  Q_PROPERTY(QString lastErrorCode READ lastErrorCode NOTIFY lastErrorChanged)
  Q_PROPERTY(QString lastErrorDetail READ lastErrorDetail NOTIFY lastErrorChanged)

 public:
  explicit PlaybackController(QObject* parent = nullptr);
  ~PlaybackController() override;

  int positionMs() const { return position_ms_; }
  int durationMs() const { return duration_ms_; }
  qreal positionRatio() const;
  bool playing() const { return playing_; }
  bool ready() const { return ready_; }
  QString currentItemId() const { return current_item_id_; }
  QString lastErrorCode() const { return last_error_code_; }
  QString lastErrorDetail() const { return last_error_detail_; }

  // QML 入口（零 JS：所有分支与换算都在这里）。load 只记路径，第一次 play 才建播放器。
  Q_INVOKABLE void load(const QString& item_id, const QString& audio_path, int duration_ms);
  void loadGainTrack(const QString& itemId, const QString& path, int durationMs, double db);
  void setTrackGainDb(double db);
  Q_INVOKABLE void toggle();
  Q_INVOKABLE void play();
  void playRange(qreal start_ratio, qreal end_ratio);
  Q_INVOKABLE void pause();
  Q_INVOKABLE void stop();
  // 波形点击定位：入参是 0..1 的比例，换算成毫秒在 C++ 做。
  Q_INVOKABLE void seekRatio(qreal ratio);
  Q_INVOKABLE void clear();

  // 自检（钉用）：是否已真正构造播放器、插值定时器是否在跑。
  bool playerConstructed() const { return player_ != nullptr; }
  bool ticking() const { return tick_.isActive(); }

 signals:
  void positionChanged();
  void durationChanged();
  void playingChanged();
  void readyChanged();
  void lastErrorChanged();

 private:
  void ensurePlayer();          // 惰性构造（昂贵）
  void loadSource(const QString& itemId, const QString& path, int durationMs, bool gainTrack, double db);
  void playGainClip(int startMs, int endMs);
  void stopGainClip();
  void tick();
  void startLoaded();
  void applyPosition(int ms);   // 单一写入口，统一算比例/发信号
  void setError(const QString& code, const QString& detail = {});
  void setPlaying(bool value);
  void setReady(bool value);

  std::unique_ptr<QMediaPlayer> player_;
  std::unique_ptr<QAudioOutput> output_;
  std::unique_ptr<QThread> gain_thread_;
  TrackGainOutput* gain_output_ = nullptr;
  quint64 gain_request_ = 0;
  double gain_db_ = 0;
  bool gain_track_ = false;
  QTimer tick_;
  int position_ms_ = 0;
  int duration_ms_ = 0;
  int range_start_ms_ = 0;
  int range_end_ms_ = -1;  // -1 means play to the real EndOfMedia.
  int requested_start_ms_ = -1;
  bool playing_ = false;
  bool ready_ = false;
  bool seeking_ = false;
  QString current_item_id_;
  QString audio_path_;
  QString last_error_code_;
  QString last_error_detail_;
};

}  // namespace vocalis::app
