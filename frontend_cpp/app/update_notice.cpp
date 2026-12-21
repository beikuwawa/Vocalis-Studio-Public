#include "app/update_notice.h"

#include <QDesktopServices>
#include <QJsonDocument>
#include <QJsonObject>
#include <QNetworkAccessManager>
#include <QNetworkReply>
#include <QRegularExpression>
#include <QTimer>

namespace vocalis::app {
namespace {
constexpr int kMaxBytes = 16 * 1024;
constexpr qint64 kMaxBuild = 9007199254740991LL;
}  // namespace

UpdateNotice::UpdateNotice(QObject* parent) : QObject(parent) {
  const auto build = qEnvironmentVariable("VOCALIS_TEST_BUILD");
  const auto address = qEnvironmentVariable("VOCALIS_UPDATE_MANIFEST_URL").trimmed();
  if (QRegularExpression(QStringLiteral(R"(\A[1-9][0-9]{0,15}\z)")).match(build).hasMatch())
    current_ = build.toLongLong();
  if (current_ <= 0 || current_ > kMaxBuild) {
    current_ = 0;
    status_ = tr("缺少有效的测试版构建号，未检查更新。");
    return;
  }
  if (address.isEmpty()) {
    status_ = tr("未配置测试版通知地址，未联网。");
    return;
  }
  const QUrl url(address, QUrl::StrictMode);
  if (!url.isValid() || url.scheme() != QStringLiteral("https") || url.host().isEmpty()
      || !url.userInfo().isEmpty() || url.hasQuery() || url.hasFragment()
      || !url.path(QUrl::FullyEncoded).endsWith(QStringLiteral("/latest.json"))) {
    status_ = tr("测试版通知地址无效，请检查 HTTPS 清单地址。");
    return;
  }
  manifest_ = url;
  QTimer::singleShot(0, this, &UpdateNotice::check);
}

void UpdateNotice::check() {
  if (checking_ || manifest_.isEmpty()) return;
  checking_ = true;
  status_ = tr("正在检查测试版更新…");
  emit changed();

  // A dedicated, short-lived request never uses application or browser cookies.
  auto* network = new QNetworkAccessManager(this);
  QNetworkRequest request(manifest_);
  request.setAttribute(QNetworkRequest::RedirectPolicyAttribute, QNetworkRequest::ManualRedirectPolicy);
  request.setRawHeader("Accept", "application/json");
  request.setRawHeader("Cache-Control", "no-cache");
  request.setRawHeader("Accept-Encoding", "identity");
  auto* reply = network->get(request);
  reply->setReadBufferSize(kMaxBytes + 1);
  connect(reply, &QNetworkReply::readyRead, this, [reply] {
    if (reply->bytesAvailable() > kMaxBytes) reply->abort();
  });
  QTimer::singleShot(5000, reply, [reply] {
    if (reply->isRunning()) reply->abort();
  });
  connect(reply, &QNetworkReply::finished, this, [this, network, reply] {
    checking_ = false;
    notes_.clear();
    if (reply->error() != QNetworkReply::NoError
        || reply->attribute(QNetworkRequest::HttpStatusCodeAttribute).toInt() != 200)
      status_ = tr("检查失败，请稍后重试。仍可继续使用当前版本。");
    else
      accept(reply->readAll());
    network->deleteLater();
    emit changed();
  });
}

void UpdateNotice::accept(const QByteArray& body) {
  const auto data = QJsonDocument::fromJson(body).object();
  const auto latest = data.value(QStringLiteral("build")).toInteger();
  const auto file = data.value(QStringLiteral("notes")).toString();
  // The manifest may name a plain HTML file in its own directory, never a URL.
  static const QRegularExpression html(QStringLiteral(R"(\A[A-Za-z0-9][A-Za-z0-9_-]{0,95}\.html\z)"));
  if (data.value(QStringLiteral("channel")).toString() != QStringLiteral("test")
      || latest <= 0 || latest > kMaxBuild || !html.match(file).hasMatch()) {
    status_ = tr("测试版通知清单无效，未确认新版本。");
  } else if (latest > current_) {
    notes_ = manifest_.resolved(QUrl(file));
    status_ = tr("有新测试版 · 构建 %1").arg(latest);
  } else {
    status_ = tr("当前已是最新测试版。");
  }
}

void UpdateNotice::openNotes() {
  if (!notes_.isEmpty() && !QDesktopServices::openUrl(notes_)) {
    status_ = tr("无法打开版本说明，请检查默认浏览器。");
    emit changed();
  }
}

}  // namespace vocalis::app
