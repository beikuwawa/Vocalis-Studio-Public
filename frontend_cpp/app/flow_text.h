// 四阶段工作台的纯格式化助手（无状态、无 Qt 对象，C++ 侧派生字符串用）。
#pragma once

#include <QString>
#include <QVariant>

#include <cmath>

namespace vocalis::app {

// Missing IPC progress is distinct from a measured zero.
inline qreal flow_progress(const QVariant& value) {
  bool ok = false;
  const double ratio = value.toDouble(&ok);
  return !value.isNull() && ok && ratio >= 0.0 && ratio <= 1.0 ? ratio : -1.0;
}

inline QString flow_duration(int ms) {
  if (ms <= 0) return QStringLiteral("—");
  const int total = static_cast<int>(std::lround(ms / 1000.0));
  const int hours = total / 3600;
  const int minutes = (total % 3600) / 60;
  const int seconds = total % 60;
  if (hours > 0) {
    return QStringLiteral("%1:%2:%3")
        .arg(hours)
        .arg(minutes, 2, 10, QLatin1Char('0'))
        .arg(seconds, 2, 10, QLatin1Char('0'));
  }
  return QStringLiteral("%1:%2")
      .arg(minutes, 2, 10, QLatin1Char('0'))
      .arg(seconds, 2, 10, QLatin1Char('0'));
}

inline QString flow_bytes(qint64 bytes) {
  if (bytes <= 0) return QStringLiteral("0 B");
  static const char* units[] = {"B", "KB", "MB", "GB", "TB"};
  double value = static_cast<double>(bytes);
  int unit = 0;
  while (value >= 1024.0 && unit < 4) {
    value /= 1024.0;
    ++unit;
  }
  const int decimals = unit == 0 ? 0 : (value < 10.0 ? 1 : 0);
  return QStringLiteral("%1 %2").arg(value, 0, 'f', decimals).arg(QLatin1String(units[unit]));
}

// 16 段进度（参考 03 的分段条）：比例 → 已点亮的段数。
inline int flow_segments(qreal ratio) {
  const qreal clamped = ratio < 0.0 ? 0.0 : (ratio > 1.0 ? 1.0 : ratio);
  return static_cast<int>(std::lround(clamped * 16.0));
}

// 页头身份行：项目名 +（有则）说话人可读名。多说话人项目里只写项目名，用户看不出
// 这一页标注/格式化/合成的是谁的声音——而后端 pairs/草稿全按 speaker_id 分开的。
inline QString flow_identity(const QString& name, const QString& speaker) {
  if (name.isEmpty()) return speaker;
  return speaker.isEmpty() ? name : name + QStringLiteral(" · ") + speaker;
}

}  // namespace vocalis::app
