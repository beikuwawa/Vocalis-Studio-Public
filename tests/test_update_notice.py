"""Offline integration test of the real Qt update client.

Run from an x64 MSVC developer prompt with openssl on PATH and the repo Qt SDK
(or QTDIR): python -m unittest discover -s tests -p test_update_notice.py -v
The ephemeral CA belongs only to the test process. Never import it into Windows.
"""

import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


ROOT = Path(__file__).resolve().parents[1]
QT = Path(os.getenv("QTDIR") or ROOT / "tool/qt/6.7.3/msvc2019_64").resolve()
FRONTEND = ROOT / "frontend_cpp"

# Keep the executable, moc output, key material and all runtime data in one temp dir.
PROBE = r"""
#include "app/update_notice.h"
#include <QCoreApplication>
#include <QDesktopServices>
#include <QElapsedTimer>
#include <QJsonDocument>
#include <QJsonObject>
#include <QNetworkProxy>
#include <QSslConfiguration>
#include <QTimer>
#include <cstdio>

class Browser final : public QObject {
  Q_OBJECT
 public:
  QUrl page;
 public slots:
  void handle(const QUrl& url) { page = url; }
};

int main(int argc, char** argv) {
  QCoreApplication app(argc, argv);
  QNetworkProxy::setApplicationProxy(QNetworkProxy(QNetworkProxy::NoProxy));
  Browser browser;
  QDesktopServices::setUrlHandler("https", &browser, "handle");
  QDesktopServices::setUrlHandler("http", &browser, "handle");
  auto tls = QSslConfiguration::defaultConfiguration();
  tls.setCaCertificates(QSslCertificate::fromPath(QStringLiteral("ca.pem")));
  QSslConfiguration::setDefaultConfiguration(tls);
  QElapsedTimer time;
  time.start();
  vocalis::app::UpdateNotice state(&app);
  int done = 0, starts = 0, ticks = 0;
  QTimer pulse;
  QObject::connect(&pulse, &QTimer::timeout, &app, [&] { ++ticks; });
  pulse.start(20);
  auto finish = [&] {
    const bool unexpected = !browser.page.isEmpty();
    state.openNotes();
    const QJsonObject result{
      {"configured", state.configured()}, {"available", state.available()},
      {"text", state.status()}, {"notes", browser.page.toString()},
      {"unexpectedBrowser", unexpected}, {"checks", starts},
      {"endMS", time.elapsed()}, {"ticks", ticks}
    };
    std::puts(QJsonDocument(result).toJson(QJsonDocument::Compact).constData());
    app.exit(0);
  };
  QObject::connect(&state, &vocalis::app::UpdateNotice::changed, &app, [&] {
    if (state.checking()) {
      ++starts;
      state.check();  // Repeated click during an outstanding request.
    } else if (++done == 1 && argc > 1) {
      QTimer::singleShot(0, &state, &vocalis::app::UpdateNotice::check);
    } else {
      QTimer::singleShot(0, &app, finish);
    }
  });
  if (!state.configured()) QTimer::singleShot(40, &app, finish);
  QTimer::singleShot(9000, &app, [&] { app.exit(3); });
  return app.exec();
}
#include "notice.moc"
"""


class Manifest(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        key = self.path.split("/")[1]
        self.server.paths.append(self.path)
        data = {"channel": "test", "build": 102, "notes": "notes-new.html"}
        data.update({
            "same": {"build": 101}, "older": {"build": 100},
            "bad": {"build": "102"}, "fraction": {"build": 102.1},
            "other": {"channel": "production"},
            "foreign": {"notes": "https://elsewhere.invalid/help.html"},
            "traversal": {"notes": "../help.html"},
        }.get(key, {}))
        if key == "retry" and self.server.paths.count(self.path) == 1:
            data["channel"] = "other"
        body = b'{"missing' if key == "syntax" else json.dumps(data).encode()
        if key == "oversize":
            body += b" " * 16384
        time.sleep({"delay": 0.4, "slow": 7}.get(key, 0))
        try:
            self.send_response({"offline": 503, "redirect": 302}.get(key, 200))
            if key == "redirect":
                self.send_header("Location", "/new/latest.json")
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except OSError:  # The client aborts slow responses.
            pass


def prepare(directory):
    def run(*args):
        result = subprocess.run(args, cwd=directory, capture_output=True)
        if result.returncode:
            raise RuntimeError((result.stdout + result.stderr).decode(errors="replace"))

    (directory / "notice.cpp").write_text(PROBE, encoding="utf-8")
    moc = QT / "bin/moc.exe"
    run(moc, FRONTEND / "app/update_notice.h", "-o", "moc_update_notice.cpp")
    run(moc, "notice.cpp", "-o", "notice.moc")
    run("cl.exe", "/nologo", "/std:c++17", "/Zc:__cplusplus", "/permissive-", "/utf-8",
        "/EHsc", "/MD", "/DNOMINMAX", "/DUNICODE", "/D_UNICODE", f"/I{FRONTEND}",
        *(f"/I{QT / 'include' / path}" for path in ("", "QtCore", "QtGui", "QtNetwork")),
        "notice.cpp", "moc_update_notice.cpp", FRONTEND / "app/update_notice.cpp",
        "/Fe:notice.exe", "/link", f"/LIBPATH:{QT / 'lib'}", "Qt6Core.lib", "Qt6Gui.lib",
        "Qt6Network.lib")

    (directory / "req.cnf").write_text("[req]\ndistinguished_name=dn\n[dn]\n", encoding="ascii")
    key = ["-config", "req.cnf", "-nodes", "-newkey", "rsa:2048"]
    run("openssl", "req", "-x509", *key, "-days", "1", "-keyout", "ca.key", "-out", "ca.pem",
        "-subj", "/CN=Vocalis Loopback QA", "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
        "-addext", "keyUsage=critical,keyCertSign,cRLSign")
    run("openssl", "req", "-new", *key, "-keyout", "server.key", "-out", "server.csr",
        "-subj", "/CN=localhost")
    (directory / "server.ext").write_text(
        "basicConstraints=critical,CA:FALSE\nextendedKeyUsage=serverAuth\n"
        "subjectAltName=IP:127.0.0.1\n", encoding="ascii")
    run("openssl", "x509", "-req", "-in", "server.csr", "-CA", "ca.pem", "-CAkey", "ca.key",
        "-CAcreateserial", "-out", "server.pem", "-days", "1", "-sha256", "-extfile", "server.ext")


@unittest.skipUnless(os.name == "nt" and shutil.which("cl.exe") and shutil.which("openssl")
                     and (QT / "bin/moc.exe").is_file(), "Requires MSVC x64, Qt and OpenSSL")
class UpdateNoticeTests(unittest.TestCase):
    def test_loopback_https(self):
        temp = tempfile.TemporaryDirectory(prefix="vocalis-notice-")
        self.addCleanup(temp.cleanup)
        directory = Path(temp.name)
        prepare(directory)
        server = ThreadingHTTPServer(("127.0.0.1", 0), Manifest)
        self.addCleanup(server.server_close)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(directory / "server.pem", directory / "server.key")
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        server.paths = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        offline = socket.socket()
        self.addCleanup(offline.close)
        offline.bind(("127.0.0.1", 0))  # Reserve the port without listening.
        env = {k: v for k, v in os.environ.items()
               if not k.upper().startswith(("QT", "QML", "VOCALIS_", "SSL_"))}
        env.update(PATH=str(QT / "bin") + os.pathsep + env["PATH"],
                   QT_PLUGIN_PATH=str(QT / "plugins"), TEMP=temp.name, TMP=temp.name,
                   APPDATA=temp.name, LOCALAPPDATA=temp.name)

        disabled = ("none", "no_build", "bad_build", "http")
        for case in ("new", "same", "older", "syntax", "bad", "fraction", "other", "foreign",
                     "traversal", "oversize", "offline", "redirect", "retry", "delay",
                     *disabled, "offline_tcp", "slow"):
            with self.subTest(case=case):
                port = offline.getsockname()[1] if case == "offline_tcp" else server.server_port
                origin = f"https://127.0.0.1:{port}"
                path = f"/{case}/latest.json"
                url = "" if case == "none" else origin + path
                env["VOCALIS_UPDATE_MANIFEST_URL"] = url.replace("https:", "http:") if case == "http" else url
                env["VOCALIS_TEST_BUILD"] = {"bad_build": "1x", "no_build": ""}.get(case, "101")
                before = len(server.paths)
                cmd = [directory / "notice.exe"] + (["retry"] if case == "retry" else [])
                result = subprocess.run(cmd, env=env, cwd=directory, capture_output=True, timeout=12)
                self.assertEqual(result.returncode, 0, result.stderr)
                data = json.loads(result.stdout)
                new = case in ("new", "delay", "retry")
                checks = 2 if case == "retry" else int(case not in disabled)
                self.assertEqual(data["configured"], case not in disabled)
                self.assertEqual(data["available"], new)
                self.assertEqual(data["checks"], checks)
                self.assertFalse(data["unexpectedBrowser"])
                self.assertEqual(data["notes"], f"{origin}/{case}/notes-new.html" if new else "")
                self.assertEqual(server.paths[before:], [] if case == "offline_tcp" else [path] * checks)
                if case in ("same", "older"):
                    self.assertIn("已是最新", data["text"])
                if case == "delay":
                    self.assertGreaterEqual(data["ticks"], 10)
                if case == "slow":
                    self.assertTrue(4000 < data["endMS"] < 7000)
                    self.assertGreater(data["ticks"], 100)


if __name__ == "__main__":
    unittest.main()

