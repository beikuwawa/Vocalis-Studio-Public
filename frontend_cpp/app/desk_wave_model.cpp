#include "app/desk_wave_model.h"
#include "app/track_gain_output.h"
#include <QAudioBuffer>
#include <QAudioDecoder>
#include <QCache>
#include <QCoreApplication>
#include <QDateTime>
#include <QEventLoop>
#include <QFile>
#include <QFileInfo>
#include <QFutureWatcher>
#include <QPromise>
#include <QThread>
#include <QThreadPool>
#include <QTimer>
#include <QUrl>
#include <QWaveDecoder>
#include <QtEndian>
#include <algorithm>
#include <cmath>
#include <cstring>
#include <limits>

namespace vocalis::app {
namespace {
constexpr int blockSize = 64;
constexpr int cacheMiB = 256;
struct Bounds {
  float low = std::numeric_limits<float>::infinity();
  float high = -std::numeric_limits<float>::infinity();
  void add(float sample) { low = std::min(low, sample); high = std::max(high, sample); }
  void add(Bounds value) { low = std::min(low, value.low); high = std::max(high, value.high); }
};

float amplitude(const QVector<DeskRamp>& ramps, qint64 frame) {
  double value = 1;
  for (const auto& ramp : ramps) {
    if (frame < ramp.first || frame >= ramp.end) continue;
    const qint64 span = ramp.end - ramp.first;
    if (span == 1) return 0;
    const double progress = double(frame - ramp.first) / double(span - 1);
    value *= ramp.fadeIn ? progress : (1 - progress);
  }
  return float(value);
}
}  // namespace

struct DeskPcm {
  QAudioFormat format;
  QVector<float> samples;
  QVector<QVector<Bounds>> levels;
  QString error;
  qint64 frames() const { return format.isValid() ? samples.size() / format.channelCount() : 0; }
  Bounds at(qint64 frame) const {
    Bounds result;
    const int channels = format.channelCount();
    const float* start = samples.constData() + frame * channels;
    for (int channel = 0; channel < channels; ++channel) result.add(start[channel]);
    return result;
  }
  void makePyramid(const std::atomic_bool& cancelled) {
    const qint64 count = frames();
    QVector<Bounds> base((count + blockSize - 1) / blockSize);
    for (qint64 block = 0; block < base.size(); ++block) {
      if (cancelled.load(std::memory_order_relaxed)) return;
      const qint64 end = std::min(count, (block + 1) * blockSize) * format.channelCount();
      Bounds bounds;
      for (qint64 i = block * blockSize * format.channelCount(); i < end; ++i) bounds.add(samples[i]);
      base[block] = bounds;
    }
    levels.append(std::move(base));
    while (levels.last().size() > 1 && !cancelled.load(std::memory_order_relaxed)) {
      const auto& children = levels.last();
      QVector<Bounds> parents((children.size() + 1) / 2);
      for (qsizetype i = 0; i < children.size(); ++i) parents[i / 2].add(children[i]);
      levels.append(std::move(parents));
    }
  }

  // Consume only complete hierarchy nodes inside [first,end). Offsets introduced
  // by a trim therefore never borrow peaks from the discarded side of a cut.
  Bounds range(qint64 first, qint64 end) const {
    Bounds bounds;
    while (first < end && first % blockSize) bounds.add(at(first++));
    while (end > first && end % blockSize) bounds.add(at(--end));
    qint64 lo = first / blockSize, hi = end / blockSize;
    for (int level = 0; lo < hi; ++level, lo /= 2, hi /= 2) {
      const auto& peaks = levels[level];
      if (lo % 2) bounds.add(peaks[lo++]);
      if (hi % 2) bounds.add(peaks[--hi]);
    }
    return bounds;
  }
};

namespace {
bool appendPcm(DeskPcm& pcm, QAudioFormat input, const char* bytes, qsizetype size) {
  if (!input.isValid() || size % input.bytesPerFrame()) return false;
  if (pcm.format.isValid() && (pcm.format.channelCount() != input.channelCount() ||
                                pcm.format.sampleRate() != input.sampleRate())) return false;
  pcm.format = input;
  pcm.format.setSampleFormat(QAudioFormat::Float);
  const qsizetype n = size / input.bytesPerSample();
  const qsizetype old = pcm.samples.size();
  pcm.samples.resize(old + n);
  float* dest = pcm.samples.data() + old;
  switch (input.sampleFormat()) {
  case QAudioFormat::Float:
    std::memcpy(dest, bytes, size);
    break;
  case QAudioFormat::Int16: {
    const auto* data = reinterpret_cast<const qint16*>(bytes);
    for (qsizetype i = 0; i < n; ++i) dest[i] = data[i] * (1.0f / 32768.0f);
    break;
  }
  case QAudioFormat::Int32: {
    const auto* data = reinterpret_cast<const qint32*>(bytes);
    for (qsizetype i = 0; i < n; ++i) dest[i] = float(data[i] / 2147483648.0);
    break;
  }
  case QAudioFormat::UInt8:
    for (qsizetype i = 0; i < n; ++i) dest[i] = (quint8(bytes[i]) - 128) / 128.0f;
    break;
  default: return false;
  }
  return true;
}

void decode(const QString& path, DeskPcm& pcm, int rate, int channels, qint64 frameHint,
            const std::atomic_bool& cancelled) {
  QFile file(path);
  if (!file.open(QIODevice::ReadOnly)) { pcm.error = file.errorString(); return; }
  const auto head = file.peek(36);
  // QWaveDecoder advertises 24-bit source material as decoded PCM16. Only
  // bypass the decoder for an explicitly PCM16 WAVE format; other containers
  // and padded/extended formats use Qt's float decoder below.
  if (head.size() == 36 && head.startsWith("RIFF") && head.mid(8, 8) == "WAVEfmt " &&
      qFromLittleEndian<quint32>(head.constData()+16) >= 16 &&
      qFromLittleEndian<quint16>(head.constData()+20) == 1 &&
      qFromLittleEndian<quint16>(head.constData()+34) == 16) {
    QWaveDecoder wav(&file);
    if (wav.open(QIODevice::ReadOnly) && wav.audioFormat().isValid()) {
      const auto format = wav.audioFormat();
      const auto size = wav.size();
      if (size <= 0 || size > file.size() - file.pos() || size % format.bytesPerFrame()) {
        pcm.error = QObject::tr("WAV 数据区不完整。"); return;
      }
      pcm.samples.reserve(size / format.bytesPerSample());
      for (qint64 remaining = size; remaining > 0 && !cancelled.load(); ) {
        const qint64 count = std::min<qint64>(remaining, 16384 * format.bytesPerFrame());
        const auto buffer = file.read(count);
        if (buffer.size() != count || !appendPcm(pcm, format, buffer.constData(), buffer.size())) {
          pcm.error = QObject::tr("读取 WAV 采样失败。"); return;
        }
        remaining -= count;
      }
      return;
    }
  }
  file.close();
  QAudioDecoder decoder;
  QEventLoop events;
  QTimer cancelCheck;
  bool done = false;
  cancelCheck.setInterval(100);
  QObject::connect(&cancelCheck, &QTimer::timeout, &events, [&] {
    if (cancelled.load()) events.quit();
  });
  QObject::connect(&decoder, &QAudioDecoder::finished, &events, [&] { done = true; events.quit(); });
  QObject::connect(&decoder, qOverload<QAudioDecoder::Error>(&QAudioDecoder::error), &events, [&](auto error) {
    if (error != QAudioDecoder::NoError) { pcm.error = decoder.errorString(); done = true; events.quit(); }
  });
  QObject::connect(&decoder, &QAudioDecoder::bufferReady, &events, [&] {
    const QAudioBuffer buf = decoder.read();
    if (!buf.isValid() || !appendPcm(pcm, buf.format(), buf.constData<char>(), buf.byteCount())) {
      pcm.error = QObject::tr("音频采样格式无效或在文件中发生变化。"); done = true; events.quit();
    }
  });
  if (rate > 0 && channels > 0) {
    QAudioFormat requested;
    requested.setSampleRate(rate); requested.setChannelCount(channels);
    requested.setSampleFormat(QAudioFormat::Float);
    decoder.setAudioFormat(requested);
    // Avoid geometric growth evicting a clip that fits the existing cache.
    if (frameHint > 0 && frameHint <= (cacheMiB * 1024 * 1024 / 4) / channels)
      pcm.samples.reserve(frameHint * channels);
  }
  decoder.setSource(QUrl::fromLocalFile(path));
  cancelCheck.start();
  decoder.start();
  if (!done && !cancelled.load()) events.exec();
  decoder.stop();
}

QCache<QString, std::shared_ptr<DeskPcm>>& audioCache() {
  // Cost in MiB. The active edit and an in-flight playback hold independent
  // shared references when the least recently used source is evicted.
  static QCache<QString, std::shared_ptr<DeskPcm>> cache(cacheMiB);
  return cache;
}
}  // namespace

DeskWaveModel::DeskWaveModel(QObject* parent) : QObject(parent) {
  connect(qApp, &QCoreApplication::aboutToQuit, this, &DeskWaveModel::stop);
}
DeskWaveModel::~DeskWaveModel() {
  if (cancelled_) cancelled_->store(true);
  if (audioThread_) {
    QMetaObject::invokeMethod(output_, &TrackGainOutput::stopClip, Qt::BlockingQueuedConnection);
    audioThread_->quit();
    audioThread_->wait();
  }
}
int DeskWaveModel::sampleRate() const { return pcm_ ? pcm_->format.sampleRate() : 0; }

void DeskWaveModel::activate(const QString& key, const QString& path, const QVariantMap& state,
                             int rate, int channels, qint64 frames, double gainDb) {
  const float gain = std::isfinite(gainDb) ? float(std::pow(10.,gainDb/20.)) : 1;
  if (key == key_ && path == path_ && sourceGain_ == gain && (pcm_ || loading_)) return;
  stop();
  if (cancelled_) cancelled_->store(true);
  auto token = std::make_shared<std::atomic_bool>(false);
  cancelled_ = token;
  key_ = key;
  path_ = path;
  sourceGain_ = gain;
  pendingState_ = state;
  pcm_.reset(); history_.clear(); ramps_.clear(); cursor_ = 0;
  selFirst_ = selEnd_ = viewFirst_ = viewEnd_ = length_ = origin_ = playhead_ = 0;
  error_.clear();
  loading_ = !path.isEmpty();
  emit sourceChanged(); emit editChanged(); emit viewChanged(); emit selectionChanged(); emit playheadChanged();
  if (!loading_) return;
  const QString cacheKey = key + QChar::Null + path;
  if (const auto* hit = audioCache().object(cacheKey)) {
    accept(*hit, state); return;
  }
  using Result = std::shared_ptr<DeskPcm>;
  auto* watcher = new QFutureWatcher<Result>(this);
  connect(watcher, &QFutureWatcher<Result>::finished, this, [this, watcher, token, state, cacheKey] {
    const auto pcm = watcher->result();
    watcher->deleteLater();
    if (token->load()) return;
    if (pcm->error.isEmpty()) {
      const qsizetype bytes = pcm->samples.capacity() * sizeof(float);
      const qsizetype cost = std::max<qsizetype>(1, (bytes + bytes / 12) / (1024 * 1024));
      audioCache().insert(cacheKey, new Result(pcm), cost);
    }
    accept(pcm, state);
  });
  QPromise<Result> result;
  result.start(); watcher->setFuture(result.future());
  QThreadPool::globalInstance()->start([=, promise = std::move(result)]() mutable {
    auto pcm = std::make_shared<DeskPcm>();
    try {
      decode(path, *pcm, rate, channels, frames, *token);
      if (!token->load() && pcm->error.isEmpty()) {
        if (pcm->frames() <= 0) pcm->error = QObject::tr("音频没有可用采样。");
        else if ((frames > 0 && frames != pcm->frames()) ||
                 (rate > 0 && rate != pcm->format.sampleRate()) ||
                 (channels > 0 && channels != pcm->format.channelCount()))
          pcm->error = QObject::tr("解码采样与暂存素材的帧数或格式不同，请重新导入素材。");
        else pcm->makePyramid(*token);
      }
    } catch (const std::bad_alloc&) {
      pcm->error = QObject::tr("内存不足，无法载入此素材。");
      pcm->samples.clear();
    }
    promise.addResult(std::move(pcm)); promise.finish();
  });
}

void DeskWaveModel::accept(std::shared_ptr<DeskPcm> pcm, const QVariantMap& state) {
  loading_ = false;
  error_ = pcm->error;
  if (error_.isEmpty()) {
    pcm_ = std::move(pcm);
    history_ = state.value("operations").toList();
    cursor_ = history_.size();
    history_.append(state.value("redo").toList());
    if (!rebuildEdits()) {
      error_ = tr("草稿与素材采样范围不一致，请重新选择素材。");
      pcm_.reset(); length_ = 0;
    }
  }
  emit sourceChanged(); emit editChanged();
  if (!pcm_) return;
  select(state.value("selectionStart").toLongLong(), state.value("selectionEnd").toLongLong());
  const qint64 first = state.value("viewFirst").toLongLong();
  const qint64 end = state.value("viewEnd", length_).toLongLong();
  view(first, end > first ? end - first : length_);
}

bool DeskWaveModel::rebuildEdits() {
  origin_ = 0; length_ = pcm_ ? pcm_->frames() : 0; ramps_.clear();
  for (qsizetype i = 0; i < cursor_; ++i) {
    const auto op = history_[i].toMap();
    const QString action = op.value("op").toString();
    const auto start = op.value("start").toLongLong(), end = op.value("end").toLongLong();
    if (start < 0 || end > length_ || start >= end) return false;
    if (action == "keep") { origin_ += start; length_ = end - start; }
    else if (action == "fade_in" || action == "fade_out")
      ramps_.append({origin_ + start, origin_ + end, action == "fade_in"});
    else return false;
  }
  return true;
}

QVariantMap DeskWaveModel::snapshot() const {
  if (!pcm_) return pendingState_;
  return {{"operations", operations()}, {"redo", history_.mid(cursor_)},
          {"selectionStart", selFirst_}, {"selectionEnd", selEnd_},
          {"viewFirst", viewFirst_}, {"viewEnd", viewEnd_}};
}
void DeskWaveModel::view(qint64 first, qint64 span) {
  if (!length_) return;
  span = std::clamp<qint64>(span, std::min<qint64>(length_, 8), length_);
  first = std::clamp<qint64>(first, 0, length_ - span);
  if (first == viewFirst_ && first + span == viewEnd_) return;
  viewFirst_ = first; viewEnd_ = first + span;
  emit viewChanged();
}
void DeskWaveModel::select(qint64 a, qint64 b) {
  a = std::clamp<qint64>(a, 0, length_);
  b = std::clamp<qint64>(b, 0, length_);
  if (a > b) std::swap(a,b);
  if (a == selFirst_ && b == selEnd_) return;
  selFirst_ = a; selEnd_ = b;
  emit selectionChanged();
}
qint64 DeskWaveModel::snap(qint64 frame, qint64 radius) const {
  frame = std::clamp<qint64>(frame, 0, length_);
  if (!pcm_ || frame == 0 || frame == length_) return frame;
  radius = std::clamp<qint64>(radius, 1, std::max(1, sampleRate() / 250));
  const int channels = pcm_->format.channelCount();
  const auto* source = pcm_->samples.constData() + origin_ * channels;
  // Locate the nearest crossing of the first channel (the usual mono voice).
  for (qint64 d = 0; d <= radius; ++d) {
    for (qint64 point : {frame - d, frame + d}) {
      if (point < 1 || point >= length_) continue;
      const float a = source[(point - 1) * channels], b = source[point * channels];
      if (b == 0 || (a < 0 && b > 0) || (a > 0 && b < 0)) return point;
    }
  }
  return frame;
}
void DeskWaveModel::historyChanged() {
  stop();
  if (!rebuildEdits()) { error_ = tr("草稿的采样范围无效。"); emit sourceChanged(); return; }
  playhead_ = 0; emit playheadChanged();
  emit editChanged();
}
void DeskWaveModel::apply(const QString& action) {
  if (!pcm_ || selEnd_ <= selFirst_ ||
      (action != "keep" && action != "fade_in" && action != "fade_out")) return;
  history_.resize(cursor_);
  history_.append(QVariantMap{{"op", action}, {"start", selFirst_}, {"end", selEnd_}});
  ++cursor_;
  historyChanged();
  if (action == "keep") { select(0,0); view(0,length_); }
}
void DeskWaveModel::undo() {
  if (!pcm_ || !canUndo()) return;
  const auto last = history_[cursor_ - 1].toMap();
  --cursor_; historyChanged();
  select(last.value("start").toLongLong(), last.value("end").toLongLong());
  if (last.value("op").toString() == "keep") view(0,length_);
}
void DeskWaveModel::redo() {
  if (!pcm_ || !canRedo()) return;
  const auto next = history_[cursor_].toMap();
  const auto start = next.value("start").toLongLong(), end = next.value("end").toLongLong();
  if (start < 0 || end > length_ || start >= end) return;
  ++cursor_; historyChanged();
  if (next.value("op").toString() == "keep") { select(0,0); view(0,length_); }
  else select(start,end);
}

PeaksData DeskWaveModel::peaks(int columns, bool overview) const {
  PeaksData result;
  const qint64 start = origin_ + (overview ? 0 : viewFirst_);
  const qint64 end = origin_ + (overview ? length_ : viewEnd_);
  if (!pcm_ || columns < 1 || start >= end || end > pcm_->frames()) return result;
  result.columns = columns;
  result.samples.resize(2 * columns);
  const double step = double(end - start) / columns;
  for (int x = 0; x < columns; ++x) {
    const double left = start + x * step, right = start + (x + 1) * step;
    Bounds b;
    if (step >= 1) {
      const qint64 lo = qint64(left), hi = std::min(end,std::max(lo+1,qint64(right)));
      b = pcm_->range(lo,hi);
      const float gain = amplitude(ramps_, lo + (hi-lo)/2);
      b.low *= gain; b.high *= gain;
    } else {
      // The line is formed only from adjacent real samples. At the sample's
      // actual x coordinate it meets that sample, even when zoomed to one frame.
      for (double position : {left,right}) {
        const qint64 i = std::min(end - 1,qint64(position));
        const qint64 j = std::min(end - 1,i+1);
        const float mix = float(std::clamp(position-double(i),0.,1.));
        const Bounds a = pcm_->at(i), z = pcm_->at(j);
        const float g0 = amplitude(ramps_, i) * (1-mix), g1 = amplitude(ramps_, j) * mix;
        b.add(a.low*g0 + z.low*g1); b.add(a.high*g0 + z.high*g1);
      }
      b.low -= 0.003f; b.high += 0.003f;
    }
    result.samples[2*x] = b.low * sourceGain_; result.samples[2*x+1] = b.high * sourceGain_;
  }
  return result;
}

void DeskWaveModel::togglePlayback(bool loop) {
  if (playing_) { stop(); return; }
  if (!pcm_) return;
  const auto resume = playhead_ < length_ ? playhead_ : 0;
  startPlayback(selEnd_ > selFirst_ ? selFirst_ : resume, loop);
}
void DeskWaveModel::playAt(qint64 frame, bool loop) {
  if (!pcm_ || selEnd_ > selFirst_) return;
  startPlayback(std::clamp(frame, viewFirst_, viewEnd_ - 1), loop);
}
void DeskWaveModel::startPlayback(qint64 begin, bool loop) {
  if (!audioThread_) {
    audioThread_ = std::make_unique<QThread>();
    output_ = new TrackGainOutput();
    output_->moveToThread(audioThread_.get());
    connect(audioThread_.get(), &QThread::finished, output_, &QObject::deleteLater);
    connect(output_, &TrackGainOutput::draftPosition, this, [this](quint64 id, qint64 frame) {
      if (id != playRequest_ || playhead_ == frame) return;
      playhead_ = frame; emit playheadChanged();
    });
    connect(output_, &TrackGainOutput::transport, this, [this](quint64 id, int, bool playing, const QString& error) {
      if (id != playRequest_) return;
      if (playing_ != playing) { playing_ = playing; emit playingChanged(); }
      if (!error.isEmpty()) { error_ = error; emit sourceChanged(); }
    });
    audioThread_->start();
  }
  if (!error_.isEmpty()) { error_.clear(); emit sourceChanged(); }
  const bool selection = selEnd_ > selFirst_;
  const auto loopFirst = selection ? selFirst_ : 0;
  const auto end = selection ? selEnd_ : length_;
  playhead_ = begin; emit playheadChanged();
  if (!playing_) { playing_ = true; emit playingChanged(); }
  const auto id = ++playRequest_;
  QMetaObject::invokeMethod(output_, [this, out=output_, id, pcm=pcm_, ramps=ramps_, offset=origin_, base=sourceGain_, begin,end,loop,loopFirst] {
    if (id != playRequest_) return;  // Skip queued seeks superseded before the sink starts.
    const int channels = pcm->format.channelCount();
    out->playDraft(id, pcm->format, begin, end, loop, loopFirst, [pcm,ramps,offset,base,channels](float* dst, qint64 first, qint64 count) {
      const qint64 abs = offset + first;
      const float* src = pcm->samples.constData() + abs * channels;
      if (ramps.isEmpty() && base == 1) { std::memcpy(dst,src,size_t(count * channels) * sizeof(float)); return; }
      for (qint64 f = 0; f < count; ++f) {
        const float gain = base * amplitude(ramps, abs+f);
        for (int ch = 0; ch < channels; ++ch) *dst++ = *src++ * gain;
      }
    });
  });
}
void DeskWaveModel::stop() {
  ++playRequest_;
  if (output_) QMetaObject::invokeMethod(output_, &TrackGainOutput::stopClip, Qt::QueuedConnection);
  if (playing_) { playing_ = false; emit playingChanged(); }
}
}  // namespace vocalis::app
