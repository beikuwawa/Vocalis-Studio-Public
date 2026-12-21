#include "app/playback_controller.h"
#include "app/track_gain_output.h"

#include <QAudioDevice>
#include <QAudioOutput>
#include <QCoreApplication>
#include <QMediaDevices>
#include <QMediaPlayer>
#include <QThread>
#include <QUrl>
#include <algorithm>
#include <cmath>
#include <cstdio>

namespace vocalis::app {
namespace {

// Qt backends do not all emit positionChanged at the display refresh rate.
constexpr int kTickIntervalMs = 16;

}  // namespace

PlaybackController::PlaybackController(QObject* parent) : QObject(parent) {
  connect(qApp, &QCoreApplication::aboutToQuit, this, &PlaybackController::stop);
  tick_.setInterval(kTickIntervalMs);
  tick_.setTimerType(Qt::PreciseTimer);
  connect(&tick_, &QTimer::timeout, this, &PlaybackController::tick);
}

PlaybackController::~PlaybackController() {
  if (player_) disconnect(player_.get(), nullptr, this, nullptr);
  if (gain_thread_) {
    gain_thread_->quit();
    gain_thread_->wait();
  }
}

qreal PlaybackController::positionRatio() const {
  if (duration_ms_ <= 0) return 0.0;
  const double ratio = static_cast<double>(position_ms_) / static_cast<double>(duration_ms_);
  return std::clamp(ratio, 0.0, 1.0);
}

void PlaybackController::ensurePlayer() {
  if (player_) return;
  // 冷启动税在这里（实测 545ms + 217ms）——只付一次，且只在第一次真正播放时付。
  output_ = std::make_unique<QAudioOutput>();
  output_->setVolume(0.9f);
  player_ = std::make_unique<QMediaPlayer>();
  player_->setAudioOutput(output_.get());
  connect(player_.get(), &QMediaPlayer::sourceChanged, this, [this](const QUrl& source) {
    if (qEnvironmentVariableIsSet("VOCALIS_PLAYBACK_TRACE")) {
      std::fprintf(stderr, "[playback] event=source item=%s expected=%s actual=%s\n",
          current_item_id_.toUtf8().constData(), audio_path_.toUtf8().constData(), source.toLocalFile().toUtf8().constData());
      std::fflush(stderr);
    }
  });

  connect(player_.get(), &QMediaPlayer::positionChanged, this, &PlaybackController::tick);
  connect(player_.get(), &QMediaPlayer::durationChanged, this, [this](qint64 ms) {
    if (ms <= 0 || duration_ms_ > 0) return;  // 服务给的时长优先（它带源文件信息）
    duration_ms_ = static_cast<int>(ms);
    emit durationChanged();
    emit positionChanged();
  });
  connect(player_.get(), &QMediaPlayer::playbackStateChanged, this,
          [this](QMediaPlayer::PlaybackState state) {
            if (gain_track_) return;
            const bool playing = state == QMediaPlayer::PlayingState;
            if (playing && qEnvironmentVariableIsSet("VOCALIS_PLAYBACK_TRACE")) {
              std::fprintf(stderr, "[playback] event=playing item=%s expected=%s actual=%s\n",
                  current_item_id_.toUtf8().constData(), audio_path_.toUtf8().constData(),
                  player_->source().toLocalFile().toUtf8().constData());
              std::fflush(stderr);
            }
            setPlaying(playing);
            if (playing) tick_.start(); else tick_.stop();
          });
  connect(player_.get(), &QMediaPlayer::mediaStatusChanged, this,
          [this](QMediaPlayer::MediaStatus status) {
            if (gain_track_) return;
            if (status == QMediaPlayer::InvalidMedia) {
              requested_start_ms_ = -1;
              setError(QStringLiteral("media_invalid"), player_->errorString());
            }
            if (status == QMediaPlayer::LoadedMedia || status == QMediaPlayer::BufferedMedia)
              startLoaded();
            if (status == QMediaPlayer::EndOfMedia) {
              applyPosition(duration_ms_);
            }
          });
  connect(player_.get(), &QMediaPlayer::errorOccurred, this,
          [this](QMediaPlayer::Error error, const QString& detail) {
            if (gain_track_ || error == QMediaPlayer::NoError) return;
            requested_start_ms_ = -1;
            setError(QStringLiteral("media_error"), detail);
          });
}

void PlaybackController::load(const QString& item_id, const QString& audio_path,
                              int duration_ms) {
  loadSource(item_id, audio_path, duration_ms, false, 0);
}

void PlaybackController::loadGainTrack(const QString& itemId, const QString& path, int durationMs, double db) {
  loadSource(itemId, path, durationMs, true, db);
}

void PlaybackController::loadSource(const QString& item_id, const QString& audio_path, int duration_ms,
                                    bool gainTrack, double db) {
  if (gain_track_) stopGainClip();
  if (gainTrack && !gain_track_) {
    tick_.stop();
    setPlaying(false);
  }
  gain_track_ = gainTrack;
  gain_db_ = db;
  requested_start_ms_ = -1;
  range_start_ms_ = 0;
  range_end_ms_ = -1;
  audio_path_ = audio_path;
  current_item_id_ = item_id;
  if (qEnvironmentVariableIsSet("VOCALIS_PLAYBACK_TRACE")) {
    std::fprintf(stderr, "[playback] event=load item=%s path=%s duration_ms=%d\n",
        current_item_id_.toUtf8().constData(), audio_path_.toUtf8().constData(), duration_ms);
    std::fflush(stderr);
  }
  duration_ms_ = std::max(0, duration_ms);
  applyPosition(0);
  setError(QString());
  setReady(!audio_path_.isEmpty());
  if (player_) {
    player_->stop();
    const auto source = gain_track_ || audio_path_.isEmpty() ? QUrl() : QUrl::fromLocalFile(audio_path_);
    if (!source.isEmpty() && player_->source() == source)
      player_->setSource(QUrl());  // A new verified revision can replace bytes at the same path.
    player_->setSource(source);
  }
  emit durationChanged();
  emit readyChanged();
}

void PlaybackController::setTrackGainDb(double db) {
  if (!gain_track_ || !std::isfinite(db) || gain_db_ == db) return;
  gain_db_ = db;
  if (gain_output_)
    QMetaObject::invokeMethod(gain_output_, [out = gain_output_, db] { out->setGain(db); });
}

void PlaybackController::playGainClip(int startMs, int endMs) {
  if (!gain_thread_) {
    gain_thread_ = std::make_unique<QThread>();
    gain_output_ = new TrackGainOutput;
    gain_output_->moveToThread(gain_thread_.get());
    connect(gain_thread_.get(), &QThread::finished, gain_output_, &QObject::deleteLater);
    connect(gain_output_, &TrackGainOutput::transport, this,
            [this](quint64 request, int position, bool playing, const QString& error) {
      if (!gain_track_ || request != gain_request_) return;
      if (!error.isEmpty()) setError(QStringLiteral("media_error"), error);
      if (position >= 0) {
        // UI durations and range endpoints are rounded to milliseconds.
        const int end = range_end_ms_ >= 0 ? range_end_ms_ : duration_ms_;
        applyPosition(!playing && error.isEmpty() ? end : position);
      }
      setPlaying(playing);
    });
    gain_thread_->start();
  }
  QMetaObject::invokeMethod(gain_output_, [out = gain_output_, request = ++gain_request_,
                                          path = audio_path_, startMs, endMs, db = gain_db_] {
    out->playClip(request, path, startMs, endMs, db);
  });
}

void PlaybackController::stopGainClip() {
  ++gain_request_;
  if (gain_output_) QMetaObject::invokeMethod(gain_output_, &TrackGainOutput::stopClip);
  setPlaying(false);
}

void PlaybackController::play() {
  playRange(0, 1);
}

void PlaybackController::playRange(qreal start_ratio, qreal end_ratio) {
  if (!(start_ratio >= 0 && end_ratio > start_ratio && end_ratio <= 1)) return;
  if (audio_path_.isEmpty()) {
    setError(QStringLiteral("no_audio"));
    return;
  }
  setError({});
  const int start = qRound(start_ratio * duration_ms_);
  const int end = end_ratio < 1 ? std::max(start + 1, qRound(end_ratio * duration_ms_)) : -1;
  const bool changed_range = start != range_start_ms_ || end != range_end_ms_;
  range_start_ms_ = start;
  range_end_ms_ = end;
  const bool at_end = (end >= 0 && position_ms_ >= end)
                      || (duration_ms_ > 0 && position_ms_ >= duration_ms_)
                      || (!gain_track_ && player_ && player_->mediaStatus() == QMediaPlayer::EndOfMedia);
  requested_start_ms_ = changed_range || position_ms_ < start || at_end ? start : position_ms_;
  if (gain_track_) {
    const int playFrom = requested_start_ms_;
    requested_start_ms_ = -1;
    playGainClip(playFrom, end);
    return;
  }
  ensurePlayer();
  const auto device = QMediaDevices::defaultAudioOutput();
  if (device.isNull()) {
    requested_start_ms_ = -1;
    setError(QStringLiteral("audio_no_output"), tr("No audio output device is available."));
    return;
  }
  if (output_->device().id() != device.id()) output_->setDevice(device);
  if (player_->source().isEmpty()) player_->setSource(QUrl::fromLocalFile(audio_path_));
  startLoaded();
}

void PlaybackController::startLoaded() {
  if (requested_start_ms_ < 0 || player_->mediaStatus() == QMediaPlayer::LoadingMedia
      || player_->mediaStatus() == QMediaPlayer::NoMedia) return;
  const int start = requested_start_ms_;
  requested_start_ms_ = -1;
  if (player_->mediaStatus() == QMediaPlayer::InvalidMedia) {
    setError(QStringLiteral("media_invalid"), player_->errorString());
    return;
  }
  if (player_->position() != start || player_->mediaStatus() == QMediaPlayer::EndOfMedia)
    player_->setPosition(start);
  player_->play();
}

void PlaybackController::pause() {
  requested_start_ms_ = -1;
  if (gain_track_) { stopGainClip(); return; }
  if (!player_) return;
  player_->pause();
}

void PlaybackController::toggle() {
  if (playing_) {
    pause();
  } else {
    play();
  }
}

void PlaybackController::stop() {
  requested_start_ms_ = -1;
  if (gain_track_) stopGainClip();
  if (player_) player_->stop();
  tick_.stop();
  applyPosition(0);
}

void PlaybackController::seekRatio(qreal ratio) {
  if (duration_ms_ <= 0) return;
  const double clamped = std::clamp(static_cast<double>(ratio), 0.0, 1.0);
  const int target = static_cast<int>(clamped * static_cast<double>(duration_ms_));
  requested_start_ms_ = -1;
  range_start_ms_ = 0;
  range_end_ms_ = -1;
  seeking_ = true;
  if (gain_track_ && playing_) playGainClip(target, -1);
  if (!gain_track_ && player_) player_->setPosition(target);
  seeking_ = false;
  applyPosition(target);
}

void PlaybackController::clear() {
  stop();
  gain_track_ = false;
  gain_db_ = 0;
  if (player_) player_->setSource(QUrl());
  current_item_id_.clear();
  audio_path_.clear();
  duration_ms_ = 0;
  ready_ = false;
  setError({});
  emit durationChanged();
  emit readyChanged();
}

void PlaybackController::tick() {
  if (gain_track_ || !player_ || seeking_ || requested_start_ms_ >= 0) return;
  const int position = static_cast<int>(player_->position());
  if (playing_ && range_end_ms_ >= 0 && position >= range_end_ms_) {
    seeking_ = true;
    pause();
    player_->setPosition(range_end_ms_);
    seeking_ = false;
    applyPosition(range_end_ms_);
    return;
  }
  applyPosition(player_->mediaStatus() == QMediaPlayer::EndOfMedia ? duration_ms_ : position);
}

void PlaybackController::applyPosition(int ms) {
  const int clamped = std::max(0, duration_ms_ > 0 ? std::min(ms, duration_ms_) : ms);
  if (clamped == position_ms_) return;
  position_ms_ = clamped;
  emit positionChanged();
}

void PlaybackController::setError(const QString& code, const QString& detail) {
  if (last_error_code_ == code && last_error_detail_ == detail) return;
  last_error_code_ = code;
  last_error_detail_ = detail;
  emit lastErrorChanged();
}

void PlaybackController::setPlaying(bool value) {
  if (playing_ == value) return;
  playing_ = value;
  emit playingChanged();
}

void PlaybackController::setReady(bool value) {
  if (ready_ == value) return;
  ready_ = value;
  emit readyChanged();
}

}  // namespace vocalis::app
