#pragma once

#include <QObject>
#include <QString>
#include <QStringList>
#include <QVariantMap>

#include <functional>

namespace vocalis::app {

class ClipToolController;
class I18nCatalog;
class ServiceClient;

class VideoDownloadController : public QObject {
  Q_OBJECT
  Q_PROPERTY(bool busy READ busy NOTIFY stateChanged)
  Q_PROPERTY(double ratio READ ratio NOTIFY stateChanged)
  Q_PROPERTY(QString stageText READ stageText NOTIFY stateChanged)
  Q_PROPERTY(QString statusText READ statusText NOTIFY stateChanged)
  Q_PROPERTY(QString statsText READ statsText NOTIFY stateChanged)
  Q_PROPERTY(QStringList logLines READ logLines NOTIFY stateChanged)
  Q_PROPERTY(QString pythonPath READ pythonPath NOTIFY stateChanged)
  Q_PROPERTY(QString directory READ directory NOTIFY stateChanged)
  Q_PROPERTY(QString libraryRoot READ libraryRoot NOTIFY stateChanged)
  Q_PROPERTY(bool configured READ configured NOTIFY stateChanged)
  Q_PROPERTY(QString probeText READ probeText NOTIFY stateChanged)
  Q_PROPERTY(bool probeOk READ probeOk NOTIFY stateChanged)
  Q_PROPERTY(bool probeHasCurlCffi READ probeHasCurlCffi NOTIFY stateChanged)
  Q_PROPERTY(bool completed READ completed NOTIFY stateChanged)
  Q_PROPERTY(QString resultPath READ resultPath NOTIFY stateChanged)
  Q_PROPERTY(QString resultName READ resultName NOTIFY stateChanged)
  Q_PROPERTY(QString resultDirectory READ resultDirectory NOTIFY stateChanged)

 public:
  VideoDownloadController(ServiceClient* client, I18nCatalog* i18n,
                          ClipToolController* clip = nullptr, QObject* parent = nullptr);

  bool busy() const { return busy_; }
  double ratio() const { return ratio_; }
  QString stageText() const;
  QString statusText() const;
  QString statsText() const;
  QStringList logLines() const { return log_lines_; }
  QString pythonPath() const { return python_path_; }
  QString directory() const { return directory_; }
  QString libraryRoot() const { return library_root_; }
  bool configured() const;
  QString probeText() const;
  bool probeOk() const { return probe_ok_; }
  bool probeHasCurlCffi() const { return probe_has_curl_; }
  bool completed() const { return completed_; }
  QString resultPath() const { return result_path_; }
  QString resultName() const { return result_name_; }
  QString resultDirectory() const { return result_directory_; }

  Q_INVOKABLE void open();
  Q_INVOKABLE void refresh();
  Q_INVOKABLE void start(const QString& url, const QString& quality, bool merge,
                         const QString& cookieFile);
  Q_INVOKABLE void cancel();
  Q_INVOKABLE void setPython(const QString& path);
  Q_INVOKABLE void setDirectory(const QString& path);
  Q_INVOKABLE void probe();
  Q_INVOKABLE void useInClip();

 signals:
  void openRequested();
  void stateChanged();

 private:
  using Reply = std::function<void(bool, const QVariantMap&, const QString&,
                                   const QVariantMap&)>;
  void request(const QString& op, const QVariantMap& payload, Reply done = {});
  void applySettings(const QVariantMap& payload);
  void applyEvent(const QVariantMap& payload);
  void setError(const QString& code, const QVariantMap& params);
  QString sizeLabel(qint64 bytes) const;

  ServiceClient* client_ = nullptr;
  I18nCatalog* i18n_ = nullptr;
  ClipToolController* clip_ = nullptr;

  bool busy_ = false;
  double ratio_ = 0.0;
  QString stage_ = QStringLiteral("idle");
  QString python_path_;
  QString directory_;
  QString library_root_;
  bool probe_attempted_ = false;
  bool probe_ok_ = false;
  bool probe_has_curl_ = false;
  QString probe_code_;
  QString probe_detail_;
  QString probe_version_;
  bool completed_ = false;
  QString result_path_;
  QString result_name_;
  QString result_directory_;
  QString error_code_;
  QVariantMap error_params_;
  qint64 downloaded_bytes_ = 0;
  qint64 total_bytes_ = 0;
  double speed_ = 0.0;
  QStringList log_lines_;
};

}  // namespace vocalis::app
