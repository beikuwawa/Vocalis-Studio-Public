#include "app/track_gain_output.h"

#include <QAudioDevice>
#include <QAudioSink>
#include <QDateTime>
#include <QMediaDevices>
#include <QWaveDecoder>
#include <QtEndian>
#include <algorithm>
#include <cmath>
#include <cstdio>

namespace vocalis::app {

TrackGainOutput::TrackGainOutput() {
  clock_.setTimerType(Qt::PreciseTimer);
  clock_.setInterval(16);
  connect(&clock_, &QTimer::timeout, this, &TrackGainOutput::updateTransport);
}

TrackGainOutput::~TrackGainOutput() { stopClip(); }

void TrackGainOutput::playClip(quint64 request, const QString& path, int startMs, int endMs, double db) {
  stopClip();
  request_ = request;
  file_.setFileName(path);
  if (!file_.open(QIODevice::ReadOnly)) return fail(file_.errorString());
  QWaveDecoder wav(&file_);
  if (!wav.open(QIODevice::ReadOnly) || wav.audioFormat().sampleFormat() != QAudioFormat::Int16
      || !wav.audioFormat().isValid() || wav.size() <= 0 || wav.size() > file_.size() - file_.pos())
    return fail(tr("The current track could not be read as a PCM16 WAV."));
  format_ = wav.audioFormat();
  const qint64 frames = wav.size() / format_.bytesPerFrame();
  end_frame_ = endMs < 0 ? frames : std::min(frames, qint64(endMs) * format_.sampleRate() / 1000);
  next_frame_ = first_frame_ = std::min(end_frame_, qint64(startMs) * format_.sampleRate() / 1000);
  if (!file_.seek(file_.pos() + first_frame_ * format_.bytesPerFrame())) return fail(file_.errorString());
  if (next_frame_ == end_frame_) {
    stopClip();
    emit transport(request, startMs, false, {});
    return;
  }
  format_.setSampleFormat(QAudioFormat::Float);
  setGain(db);
  startOutput();
}

void TrackGainOutput::playDraft(quint64 request, QAudioFormat format, qint64 firstFrame,
                                qint64 endFrame, bool repeat, qint64 loopFirst, FrameReader readFrames) {
  stopClip();
  request_ = request;
  format_ = format;
  if (firstFrame < 0 || endFrame <= firstFrame || !format.isValid() ||
      format.sampleFormat() != QAudioFormat::Float || !readFrames)
    return fail(tr("The selected audio range is invalid."));
  first_frame_ = next_frame_ = firstFrame;
  loop_first_ = loopFirst;
  end_frame_ = endFrame;
  draft_reader_ = std::move(readFrames);
  repeat_ = repeat;
  submitted_frames_ = 0;
  startOutput();
}

void TrackGainOutput::startOutput() {
  const auto device = QMediaDevices::defaultAudioOutput();
  if (device.isNull()) return fail(tr("No audio output device is available."));
  read_error_ = false;
  open(QIODevice::ReadOnly | QIODevice::Unbuffered);
  sink_ = std::make_unique<QAudioSink>(device, format_);
  sink_->setBufferSize(format_.bytesForDuration(30000));
  sink_->setVolume(0.9f);
  sink_->start(this);
  if (sink_->state() == QAudio::StoppedState) return fail(tr("The audio output device could not start."));
  emit transport(request_, int(first_frame_ * 1000 / format_.sampleRate()), true, {});
  clock_.start();
}

void TrackGainOutput::setGain(double db) {
  gain_db_.store(db, std::memory_order_relaxed);
  trace_gain_ = qEnvironmentVariableIsSet("VOCALIS_PLAYBACK_TRACE");
}

qint64 TrackGainOutput::bytesAvailable() const {
  if (repeat_ && draft_reader_)
    return format_.bytesForDuration(250000) + QIODevice::bytesAvailable();
  return (end_frame_ - next_frame_) * format_.bytesPerFrame() + QIODevice::bytesAvailable();
}

qint64 TrackGainOutput::readData(char* output, qint64 bytes) {
  if (draft_reader_) {
    const qint64 available = bytes / format_.bytesPerFrame();
    qint64 written = 0;
    while (written < available) {
      if (next_frame_ == end_frame_) {
        if (!repeat_) break;
        next_frame_ = loop_first_;
      }
      const qint64 n = std::min(available - written, end_frame_ - next_frame_);
      draft_reader_(reinterpret_cast<float*>(output) + written * format_.channelCount(), next_frame_, n);
      written += n;
      next_frame_ += n;
    }
    submitted_frames_ += written;
    return written * format_.bytesPerFrame();
  }
  const auto frames = std::min(end_frame_ - next_frame_, bytes / format_.bytesPerFrame());
  if (frames <= 0) return 0;
  const auto samples = frames * format_.channelCount();
  pcm_.resize(samples * qsizetype(sizeof(qint16)));
  const double db = gain_db_.load(std::memory_order_relaxed);
  if (file_.read(pcm_.data(), pcm_.size()) != pcm_.size()) {
    setErrorString(file_.errorString());
    read_error_ = true;
    return -1;
  }
  auto* out = reinterpret_cast<float*>(output);
  const auto* source = reinterpret_cast<const qint16*>(pcm_.constData());
  const float scale = float(std::pow(10.0, db / 20.0));
  for (qsizetype i = 0; i < samples; ++i)
    out[i] = float(qFromLittleEndian(source[i])) * (scale / 32768.0f);
  if (trace_gain_) {
    const auto peak = std::max_element(source, source + samples, [](qint16 a, qint16 b) {
      return std::abs(int(a)) < std::abs(int(b));
    });
    if (*peak) {
      std::fprintf(stderr, "[playback] event=gain_samples epoch_ms=%lld request=%llu frame=%lld db=%.1f input_peak=%.8f output_peak=%.8f source=%s\n",
          QDateTime::currentMSecsSinceEpoch(), request_, next_frame_, db, std::abs(int(*peak)) / 32768.0,
          double(std::abs(out[peak - source])), file_.fileName().toUtf8().constData());
      std::fflush(stderr);
      trace_gain_ = false;
    }
  }
  next_frame_ += frames;
  return frames * format_.bytesPerFrame();
}

void TrackGainOutput::updateTransport() {
  if (!sink_) return;
  if (read_error_ || sink_->state() == QAudio::StoppedState || sink_->error() == QAudio::IOError
      || sink_->error() == QAudio::FatalError)
    return fail(read_error_ ? errorString() : tr("The audio output device stopped."));
  const bool finished = !repeat_ && sink_->state() == QAudio::IdleState && next_frame_ == end_frame_;
  const auto queued = finished ? 0 : std::max<qsizetype>(0, sink_->bufferSize() - sink_->bytesFree()) / format_.bytesPerFrame();
  qint64 audible = std::max(first_frame_, next_frame_ - queued);
  if (draft_reader_) {
    const qint64 played = std::max<qint64>(0, submitted_frames_ - queued);
    // A seek changes the first pass, not the range played on subsequent loops.
    audible = repeat_ ? loop_first_ + (first_frame_ - loop_first_ + played) % (end_frame_ - loop_first_)
                      : std::min(first_frame_ + played, end_frame_);
    emit draftPosition(request_, audible);
  }
  const int position = int(audible * 1000 / format_.sampleRate());
  if (finished) stopClip();
  emit transport(request_, position, !finished, {});
}

void TrackGainOutput::fail(const QString& error) {
  stopClip();
  emit transport(request_, -1, false, error);
}

void TrackGainOutput::stopClip() {
  clock_.stop();
  if (sink_) {
    sink_->reset();
    sink_.reset();
  }
  close();
  file_.close();
  draft_reader_ = {};
  repeat_ = false;
}

}  // namespace vocalis::app
