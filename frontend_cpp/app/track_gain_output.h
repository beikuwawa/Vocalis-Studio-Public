#pragma once

#include <QAudioFormat>
#include <QFile>
#include <QIODevice>
#include <QTimer>
#include <memory>
#include <functional>
#include <atomic>

class QAudioSink;

namespace vocalis::app {

// The registered edit WAV is PCM16. Qt 6.7's media player has no decoded
// buffer tap; feed these clips to Qt's audio output in small, gain-adjustable blocks.
class TrackGainOutput final : public QIODevice {
  Q_OBJECT
 public:
  TrackGainOutput();
  ~TrackGainOutput() override;
  void playClip(quint64 request, const QString& path, int startMs, int endMs, double db);
  using FrameReader = std::function<void(float*, qint64, qint64)>;
  void playDraft(quint64 request, QAudioFormat format, qint64 firstFrame, qint64 endFrame,
                 bool repeat, qint64 loopFirst, FrameReader readFrames);
  void stopClip();
  void setGain(double db);
  bool isSequential() const override { return true; }
  qint64 bytesAvailable() const override;

 signals:
  void transport(quint64 request, int position, bool playing, const QString& error);
  void draftPosition(quint64 request, qint64 frame);

 private:
  qint64 readData(char* output, qint64 bytes) override;
  qint64 writeData(const char*, qint64) override { return -1; }
  void updateTransport();
  void startOutput();
  void fail(const QString& error);
  QFile file_{this};
  QTimer clock_{this};
  std::unique_ptr<QAudioSink> sink_;
  QAudioFormat format_;
  QByteArray pcm_;
  quint64 request_ = 0;
  qint64 next_frame_ = 0;
  qint64 first_frame_ = 0;
  qint64 end_frame_ = 0;
  std::atomic<double> gain_db_{0};
  bool trace_gain_ = false;
  bool read_error_ = false;
  FrameReader draft_reader_;
  qint64 loop_first_ = 0;
  qint64 submitted_frames_ = 0;
  bool repeat_ = false;
};

}  // namespace vocalis::app
