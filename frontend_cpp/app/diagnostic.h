#pragma once

#include <QCoreApplication>
#include <QDateTime>
#include <QDir>
#include <QThreadPool>
#ifdef Q_OS_WIN
#include <qt_windows.h>
#else
#include <QFile>
#endif

namespace vocalis::app {

// Pass fixed event names and summaries only. Keep disk I/O off the UI thread.
inline void diagnostic(const QString& op, const QString& message) {
  const QString path = qEnvironmentVariable("VOCALIS_DIAGNOSTIC_LOG");
  if (path.isEmpty() || !QDir::isAbsolutePath(path) || path.startsWith(QLatin1Char(':'))) return;
  const QByteArray line = (QDateTime::currentDateTime().toString(QStringLiteral("yyyy-MM-dd HH:mm:ss.zzz"))
      + QStringLiteral(" PID=") + QString::number(QCoreApplication::applicationPid())
      + QLatin1Char(' ') + op.simplified() + QLatin1Char(' ') + message.simplified()
      + QLatin1Char('\n')).toUtf8();
  struct Writer : QThreadPool { Writer() { setMaxThreadCount(1); } };
  static Writer writer;
  writer.start([path, line] {
    constexpr qint64 limit = 4 * 1024 * 1024;
#ifdef Q_OS_WIN
    // Append at the OS end of file even if the launcher or service just wrote a line.
    const HANDLE file = CreateFileW(reinterpret_cast<LPCWSTR>(path.utf16()),
        FILE_APPEND_DATA | FILE_READ_ATTRIBUTES, FILE_SHARE_READ | FILE_SHARE_WRITE,
        nullptr, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE) return;
    LARGE_INTEGER size{};
    DWORD written = 0;
    if (GetFileSizeEx(file, &size) && size.QuadPart <= limit - line.size())
      WriteFile(file, line.constData(), static_cast<DWORD>(line.size()), &written, nullptr);
    CloseHandle(file);
#else
    QFile file(path);
    if (file.open(QIODevice::WriteOnly | QIODevice::Append) && file.size() <= limit - line.size())
      file.write(line);
#endif
  });
}

inline QString diagnosticAsrRoute(const QString& model, const QString& device) {
  const QString engine = model.section(QLatin1Char(':'), -1);
  const bool known = engine == QLatin1String("faster_whisper") || engine == QLatin1String("funasr")
                  || engine == QLatin1String("qwen_asr");
  const bool supported = device == QLatin1String("cpu") || device == QLatin1String("cuda")
                      || device == QLatin1String("auto");
  return QStringLiteral(" 引擎=%1 设备=%2").arg(known ? engine : QStringLiteral("未知"),
                                           supported ? device : QStringLiteral("未指定"));
}

}  // namespace vocalis::app
