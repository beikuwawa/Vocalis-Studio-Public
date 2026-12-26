#pragma once

#include <QAudioFormat>
#include <QFile>
#include <QtEndian>

namespace vocalis::app {

// QWaveDecoder can report packed 24-bit WAV as Int16. Keep the source stride
// separate from the float format of the preview device and waveform cache.
struct PcmWave {
  enum Kind { Other, Integer, Invalid };
  QAudioFormat output;
  int width = 0;
  qint64 size = 0;

  int stride() const { return width * output.channelCount(); }

  // On success file.pos() is the first sample. Skip BWF and other metadata
  // by chunk length, including the pad byte after an odd-sized chunk.
  Kind open(QFile& file) {
    const auto header = file.read(12);
    if (header.size() != 12 || !header.startsWith("RIFF") || !header.endsWith("WAVE")) return Other;
    const qint64 limit = 8LL + qFromLittleEndian<quint32>(header.constData() + 4);
    if (limit > file.size()) return Invalid;
    while (file.pos() + 8 <= limit) {
      const auto chunk = file.read(8);
      if (chunk.size() != 8) return Invalid;
      const qint64 length = qFromLittleEndian<quint32>(chunk.constData() + 4);
      const qint64 end = file.pos() + length;
      if (end > limit) return Invalid;
      if (chunk.startsWith("fmt ")) {
        const auto fmt = file.read(qMin<qint64>(length, 40));
        if (fmt.size() < 16) return Invalid;
        const auto word = [&](int i) { return qFromLittleEndian<quint16>(fmt.constData() + i); };
        const int bits = word(14);
        if (word(0) == 0xfffe) {
          if (fmt.size() < 40 || word(16) < 22 || 18 + word(16) > length) return Invalid;
          if (fmt.mid(24) != QByteArray::fromHex("0100000000001000800000aa00389b71")) return Other;
          // Valid bits are left-aligned in the container by WAVEFORMATEXTENSIBLE.
          if (!word(18) || word(18) > bits) return Invalid;
        } else if (word(0) != 1) {
          return Other;
        }
        if (bits != 16 && bits != 24 && bits != 32) return Other;
        width = bits / 8;
        output.setChannelCount(word(2));
        output.setSampleRate(int(qFromLittleEndian<quint32>(fmt.constData() + 4)));
        output.setSampleFormat(QAudioFormat::Float);
        if (!output.isValid() || word(12) != stride() ||
            qFromLittleEndian<quint32>(fmt.constData() + 8) != qint64(output.sampleRate()) * stride()) return Invalid;
      } else if (chunk.startsWith("data")) {
        if (!width || !length || length % stride()) return Invalid;
        size = length;
        return Integer;
      }
      if (!file.seek(end + (length & 1))) return Invalid;
    }
    return Invalid;
  }

  double sample(const char* p) const {
    if (width == 2) return qFromLittleEndian<qint16>(p) / 32768.0;
    if (width == 3) {
      const int signed24 = int(qint8(p[2])) * 65536 + qFromLittleEndian<quint16>(p);
      return signed24 / 8388608.0;
    }
    return qFromLittleEndian<qint32>(p) / 2147483648.0;
  }

  void preview(const char* p, qsizetype count, float* dest, double gain = 1.) const {
    if (width == 2) {
      const float scale = float(gain) / 32768.0f;
      for (qsizetype i = 0; i < count; ++i, p += 2) dest[i] = qFromLittleEndian<qint16>(p) * scale;
      return;
    }
    for (qsizetype i = 0; i < count; ++i, p += width) dest[i] = float(sample(p) * gain);
  }
};

}  // namespace vocalis::app
