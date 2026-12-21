#include "wave_workspace_host.h"
#include "wave_release_pin.h"

#include <QCoreApplication>
#include <QCryptographicHash>
#include <QDateTime>
#include <QDir>
#include <QFile>
#include <QJsonDocument>
#include <QJsonObject>
#include <QSaveFile>
#include <QScopeGuard>
#include <QSet>
#include <QThreadPool>
#include <QUuid>
#include <vector>

#ifdef Q_OS_WIN
#include <qt_windows.h>
#include <wincrypt.h>
#endif

namespace vocalis::app {
namespace {
QDir waveProjects() {
  return QDir(QDir(qEnvironmentVariable("VOCALIS_SETTINGS_DIR"))
                  .filePath(QStringLiteral("wave-remix/projects")));
}

bool isProjectId(const QString& id) {
  const QUuid uuid(id);
  return !uuid.isNull() && uuid.toString(QUuid::WithoutBraces) == id;
}

QVariantMap projectRow(const QJsonObject& item, const QString& path) {
  const auto opened = QDateTime::fromString(item.value("last_opened_at").toString(), Qt::ISODate);
  return {{"id", item.value("id").toString()}, {"name", item.value("name").toString().trimmed()},
          {"path", QDir::toNativeSeparators(path)},
          {"lastOpenedLabel", opened.toLocalTime().toString(QStringLiteral("MM-dd HH:mm"))}};
}

QString writeDescriptor(const QString& path, const QJsonObject& item) {
  const auto bytes = QJsonDocument(item).toJson(QJsonDocument::Compact);
  QSaveFile file(path);
  if (!file.open(QIODevice::WriteOnly) || file.write(bytes) != bytes.size() || !file.commit())
    return file.errorString();
  return {};
}
}

WaveProjectStore::WaveProjectStore(QObject* parent) : QObject(parent) {
  const QPointer<WaveProjectStore> store(this);
  const auto root = waveProjects();
  QThreadPool::globalInstance()->start([store, root] {
    QVariantList projects;
    const auto entries = root.entryInfoList({QStringLiteral("*.json")},
                                             QDir::Files | QDir::NoSymLinks, QDir::Time);
    for (const auto& entry : entries) {
      const auto id = entry.completeBaseName();
      if (!isProjectId(id)) continue;
      QFile file(entry.filePath());
      if (!file.open(QIODevice::ReadOnly)) continue;
      const auto item = QJsonDocument::fromJson(file.readAll()).object();
      const auto name = item.value("name").toString().trimmed();
      if (item.value("id").toString() == id && !name.isEmpty())
        projects.append(projectRow(item, entry.filePath()));
    }
    QMetaObject::invokeMethod(qApp, [store, projects] {
      if (!store) return;
      store->projects_ = projects;
      store->busy_ = false;
      emit store->changed();
    }, Qt::QueuedConnection);
  });
}

void WaveProjectStore::createProject(const QString& input) {
  const QString name = input.trimmed();
  if (busy_ || name.isEmpty()) return;
  for (const auto& project : projects_) {
    if (project.toMap().value("name").toString().compare(name, Qt::CaseInsensitive) == 0) {
      error_ = tr("此项目名已使用，请换一个名称。");
      emit changed();
      return;
    }
  }
  error_.clear();
  busy_ = true;
  emit changed();
  const QPointer<WaveProjectStore> store(this);
  const auto root = waveProjects();
  QThreadPool::globalInstance()->start([store, root, name] {
    const auto id = QUuid::createUuid().toString(QUuid::WithoutBraces);
    const QJsonObject item{{"id", id}, {"name", name}};
    const auto path = root.filePath(id + ".json");
    QString error;
    if (!root.mkpath("."))
      error = tr("无法创建 W.A.V.E. 项目目录。");
    else if (const auto reason = writeDescriptor(path, item); !reason.isEmpty())
      error = tr("无法保存项目。%1").arg(reason);
    QMetaObject::invokeMethod(qApp, [store, id, name, item, path, error] {
      if (!store) return;
      store->busy_ = false;
      store->error_ = error;
      if (error.isEmpty()) store->projects_.prepend(projectRow(item, path));
      emit store->changed();
      if (error.isEmpty()) emit store->created(id, name);
    }, Qt::QueuedConnection);
  });
}

// This records entry into the signed project workspace, not a Bank load.
void WaveProjectStore::recordOpened(const QString& projectId) {
  if (!isProjectId(projectId)) return;
  const auto path = waveProjects().filePath(projectId + ".json");
  const auto stamp = QDateTime::currentDateTimeUtc().toString(Qt::ISODate);
  const QPointer<WaveProjectStore> store(this);
  QThreadPool::globalInstance()->start([store, projectId, path, stamp] {
    QFile file(path);
    if (QFileInfo(path).isSymLink() || !file.open(QIODevice::ReadOnly)) return;
    auto item = QJsonDocument::fromJson(file.readAll()).object();
    file.close();
    if (item.value("id").toString() != projectId) return;
    item.insert("last_opened_at", stamp);
    if (const auto error = writeDescriptor(path, item); !error.isEmpty()) {
      qWarning() << "W.A.V.E. project last open:" << error;
      return;
    }
    QMetaObject::invokeMethod(qApp, [store, projectId, path, item] {
      if (!store) return;
      for (auto& row : store->projects_) {
        if (row.toMap().value("id").toString() != projectId) continue;
        row = projectRow(item, path);
        emit store->changed();
        return;
      }
    }, Qt::QueuedConnection);
  });
}

#ifdef Q_OS_WIN
namespace {
struct CloseHandleDeleter {
  void operator()(void* h) const { CloseHandle(h); }
};
using FileHandle = std::unique_ptr<void, CloseHandleDeleter>;
struct ComponentError { QString message; };

FileHandle openPlain(const QString& path, bool directory = false) {
  const auto wide = QDir::toNativeSeparators(path).toStdWString();
  const DWORD flags = FILE_FLAG_OPEN_REPARSE_POINT | (directory ? FILE_FLAG_BACKUP_SEMANTICS : 0);
  FileHandle handle(CreateFileW(wide.c_str(), GENERIC_READ, FILE_SHARE_READ, nullptr,
                                OPEN_EXISTING, flags, nullptr));
  if (handle.get() == INVALID_HANDLE_VALUE) {
    handle.release();
    throw ComponentError{QStringLiteral("组件文件无法打开：%1（Windows %2）").arg(path).arg(GetLastError())};
  }
  BY_HANDLE_FILE_INFORMATION info{};
  if (!GetFileInformationByHandle(handle.get(), &info) ||
      (info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) ||
      bool(info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) != directory)
    throw ComponentError{QStringLiteral("组件路径包含链接或类型不符：%1").arg(path)};
  return handle;
}

QByteArray readControl(const QString& path, std::vector<FileHandle>& held) {
  auto handle = openPlain(path);
  LARGE_INTEGER len{};
  if (!GetFileSizeEx(handle.get(), &len) || len.QuadPart <= 0 || len.QuadPart > 4 * 1024 * 1024)
    throw ComponentError{QStringLiteral("组件清单或签名大小无效：%1").arg(path)};
  QByteArray contents(static_cast<qsizetype>(len.QuadPart), Qt::Uninitialized);
  DWORD bytes = 0;
  if (!ReadFile(handle.get(), contents.data(), static_cast<DWORD>(contents.size()), &bytes, nullptr) ||
      bytes != static_cast<DWORD>(contents.size()))
    throw ComponentError{QStringLiteral("无法读取组件清单或签名：%1").arg(path)};
  held.push_back(std::move(handle));
  return contents;
}

void validateSignature(const QByteArray& manifest, const QByteArray& signature) {
  CRYPT_VERIFY_MESSAGE_PARA parameters{};
  parameters.cbSize = sizeof(parameters);
  parameters.dwMsgAndCertEncodingType = X509_ASN_ENCODING | PKCS_7_ASN_ENCODING;
  const BYTE* data[] = {reinterpret_cast<const BYTE*>(manifest.constData())};
  DWORD sizes[] = {static_cast<DWORD>(manifest.size())};
  PCCERT_CONTEXT signer = nullptr;
  if (!CryptVerifyDetachedMessageSignature(&parameters, 0,
          reinterpret_cast<const BYTE*>(signature.constData()), static_cast<DWORD>(signature.size()),
          1, data, sizes, &signer) || !signer)
    throw ComponentError{QStringLiteral("W.A.V.E. Remix 组件签名验证失败（Windows %1）。").arg(GetLastError())};
  const auto fingerprint = QCryptographicHash::hash(
      QByteArrayView(reinterpret_cast<const char*>(signer->pbCertEncoded), signer->cbCertEncoded),
      QCryptographicHash::Sha256).toHex();
  CertFreeCertificateContext(signer);
  if (fingerprint.toUpper() != QByteArray(kWaveReleaseSignerSha256).toUpper())
    throw ComponentError{QStringLiteral("W.A.V.E. Remix 组件签名来源不匹配。")};
}

void checkFile(const QString& file, const QString& digest, std::vector<FileHandle>& held) {
  auto handle = openPlain(file);
  QCryptographicHash hash(QCryptographicHash::Sha256);
  QByteArray buf(256 * 1024, Qt::Uninitialized);
  DWORD count = 0;
  do {
    if (!ReadFile(handle.get(), buf.data(), DWORD(buf.size()), &count, nullptr))
      throw ComponentError{QStringLiteral("无法读取组件文件：%1").arg(file)};
    hash.addData(QByteArrayView(buf.constData(), count));
  } while (count);
  if (digest.toLatin1().toLower() != hash.result().toHex())
    throw ComponentError{QStringLiteral("组件文件与签名清单不符：%1").arg(file)};
  held.push_back(std::move(handle));
}
}
#endif

struct WaveRelease {
  QString directory;
  QString error;
#ifdef Q_OS_WIN
  std::vector<FileHandle> held;
#endif
};
// The loaded native DLL is process-pinned. Keep the exact matching signed
// resources locked with it, and reuse the verification on subsequent opens.
static std::shared_ptr<WaveRelease> activeRelease;

static std::shared_ptr<WaveRelease> verifyPackage() {
  auto result = std::make_shared<WaveRelease>();
#ifdef Q_OS_WIN
  try {
    const QDir bin(QCoreApplication::applicationDirPath());
    const QString suffix = QStringLiteral("runtime/tool/wave-remix");
    QString path = bin.filePath(suffix);
    if (!QFileInfo::exists(path)) path = QDir::cleanPath(bin.filePath("../" + suffix));
    if (!QFileInfo::exists(path))
      throw ComponentError{QStringLiteral("尚未安装 W.A.V.E. Remix 组件。")};
    QDir root(path);
    for (QDir current = root; !current.isRoot();) {
      const auto attrs = GetFileAttributesW(QDir::toNativeSeparators(current.absolutePath()).toStdWString().c_str());
      if (attrs == INVALID_FILE_ATTRIBUTES || (attrs & FILE_ATTRIBUTE_REPARSE_POINT))
        throw ComponentError{QStringLiteral("组件所在目录不可用或包含链接：%1").arg(current.absolutePath())};
      if (!current.cdUp()) throw ComponentError{QStringLiteral("无法确认组件所在目录。")};
    }
    result->held.push_back(openPlain(root.absolutePath(), true));
    const auto manifest = readControl(root.filePath("release.json"), result->held);
    validateSignature(manifest, readControl(root.filePath("release.json.p7s"), result->held));
    const auto doc = QJsonDocument::fromJson(manifest).object();
    const auto files = doc.value("files").toObject();
    if (doc.value("version").toInt() != 1 || !files.contains("VocalisWaveRemix.dll"))
      throw ComponentError{QStringLiteral("W.A.V.E. Remix 发布清单版本或入口无效。")};

    // Walk actual names, so absolute paths, traversal and alternate streams in
    // a manifest can never become file opens. Keep verified files locked while in use.
    QSet<QString> remaining;
    QSet<QString> directories;
    for (auto it = files.begin(); it != files.end(); ++it) {
      remaining.insert(it.key());
      QString prefix = it.key();
      while (prefix.lastIndexOf('/') >= 0) {
        prefix.truncate(prefix.lastIndexOf('/'));
        directories.insert(prefix);
      }
    }
    QStringList pending{QString()};
    while (!pending.isEmpty()) {
      const auto dirname = pending.takeLast();
      const QDir dir(root.filePath(dirname));
      for (const auto& entry : dir.entryInfoList(QDir::AllEntries | QDir::NoDotAndDotDot | QDir::Hidden | QDir::System)) {
        const auto name = dirname.isEmpty() ? entry.fileName() : dirname + "/" + entry.fileName();
        if (name == QStringLiteral("release.json") || name == QStringLiteral("release.json.p7s")) continue;
        if (entry.isDir() && directories.remove(name)) {
          result->held.push_back(openPlain(entry.absoluteFilePath(), true));
          pending.append(name);
        } else if (remaining.remove(name)) {
          checkFile(entry.absoluteFilePath(), files.value(name).toString(), result->held);
        } else {
          throw ComponentError{QStringLiteral("组件目录中存在未签名的内容：%1").arg(name)};
        }
      }
    }
    if (!remaining.isEmpty())
      throw ComponentError{QStringLiteral("签名清单所需文件不存在：%1").arg(*remaining.cbegin())};
    result->directory = root.absolutePath();
  } catch (const ComponentError& e) {
    result->error = e.message;
  }
#else
  result->error = QStringLiteral("此组件需要 Windows。");
#endif
  return result;
}

WaveWorkspaceHost::WaveWorkspaceHost(QQuickItem* parent) : QQuickItem(parent) {}
WaveWorkspaceHost::~WaveWorkspaceHost() { delete pane_.data(); }

void WaveWorkspaceHost::componentComplete() {
  QQuickItem::componentComplete();
  if (activeRelease) {
    attach(activeRelease);
    return;
  }
  status_ = QStringLiteral("正在验证 W.A.V.E. Remix 组件…");
  emit statusChanged();
  const QPointer<WaveWorkspaceHost> owner(this);
  QThreadPool::globalInstance()->start([owner]() {
    auto release = verifyPackage();
    QMetaObject::invokeMethod(QCoreApplication::instance(), [owner, release]() {
      if (owner) owner->attach(release);
    }, Qt::QueuedConnection);
  });
}

void WaveWorkspaceHost::attach(std::shared_ptr<WaveRelease> release) {
  status_ = release->error;
#ifdef Q_OS_WIN
  if (status_.isEmpty()) {
    const auto path = QDir::toNativeSeparators(release->directory + "/VocalisWaveRemix.dll").toStdWString();
    const auto module = LoadLibraryExW(path.c_str(), nullptr,
        LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_APPLICATION_DIR | LOAD_LIBRARY_SEARCH_SYSTEM32);
    using Create = QQuickItem* (__cdecl *)(QQuickItem*, QObject*);
    const auto create = module ? reinterpret_cast<Create>(GetProcAddress(module, "vocalis_wave_workspace_v1")) : nullptr;
    if (create) {
      directory_ = release->directory;
      release_ = std::move(release);
      if (projectId_.isEmpty()) {
        pane_ = create(this, this);
      } else {
        // v1 snapshots --data in its synchronous factory. Construct detached
        // so the WebView attaches only after restoring Vocalis' settings root.
        const auto original = qEnvironmentVariable("VOCALIS_SETTINGS_DIR").toStdWString();
        const auto profile = waveProjects().filePath(projectId_);
        if (!isProjectId(projectId_) || original.empty() || QFileInfo(profile).isSymLink()
            || _wputenv_s(L"VOCALIS_SETTINGS_DIR", profile.toStdWString().c_str()) != 0) {
          status_ = tr("无法为该项目打开独立的 W.A.V.E. 工作区。");
        } else {
          const auto restore = qScopeGuard([&original] {
            _wputenv_s(L"VOCALIS_SETTINGS_DIR", original.c_str());
          });
          pane_ = create(nullptr, this);
        }
      }
      if (pane_) {
        if (!projectId_.isEmpty()) {
          pane_->setParent(this);
          pane_->setParentItem(this);
        }
        pane_->setSize(size());
        activeRelease = release_;
        if (!projectId_.isEmpty()) emit projectOpened();
      }
      else if (status_.isEmpty()) status_ = QStringLiteral("W.A.V.E. Remix 工作区未能初始化。");
      // Async WebView callbacks can finish after a page closes. Pin the module
      // until process exit, as with the other Qt plugin code in the application.
      HMODULE pinned = nullptr;
      GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_PIN,
                         reinterpret_cast<LPCWSTR>(module), &pinned);
    } else {
      status_ = QStringLiteral("W.A.V.E. Remix 原生入口无法加载（Windows %1）。").arg(GetLastError());
    }
    if (module) FreeLibrary(module);
  }
#endif
  emit statusChanged();
}

bool WaveWorkspaceHost::confirmLeave() {
  if (!pane_) return true;
  bool accepted = false;
  return QMetaObject::invokeMethod(pane_, "confirmLeave", Qt::DirectConnection,
                                   Q_RETURN_ARG(bool, accepted)) && accepted;
}

void WaveWorkspaceHost::geometryChange(const QRectF& next, const QRectF& old) {
  QQuickItem::geometryChange(next, old);
  if (pane_) pane_->setSize(next.size());
}
}
