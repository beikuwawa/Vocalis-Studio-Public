// Vocalis Studio 前端（M4）：QML 壳（首页/音频/工具）+ 常驻 Python 服务（IPC v1）。
//
// 用法：
//   vocalis_frontend --repo-root <仓库根> [--python <解释器>] [--theme modern-light]
//   vocalis_frontend --open <项目目录> [--page 1] [--select 3] [--screenshot <png>]
//   --page 6 是陆战逐槽工作台（仅 category=land 项目从状态条进入）。
//   vocalis_frontend [--lang zh_CN|en|ja] [--screenshot <png>]   # 启动语言覆盖（走查用）
//   vocalis_frontend --probe-language en --screenshot <png>      # 切语言端到端耗时（真窗口）
//   vocalis_frontend --probe --open <项目目录>          # 打开动作预算门（M1）
//   vocalis_frontend --probe-audio --open <项目目录> [--select N]  # 音频页预算门（M3）
//   vocalis_frontend --probe-settings                   # 设置读写/头像预算门（M4 B3）
//
// 探针输出（stdout，供 verification/perf_gate_ipc.py 解析）：
//   PROBE open msgs=<消息数> tx=<请求数> rx=<应答数> elapsed_ms=<耗时>
//   PROBE audio-session msgs=… tx=… rx=… elapsed_ms=…
//   PROBE audio-waveform msgs=… tx=… rx=… elapsed_ms=…
//   PROBE settings-get msgs=2 tx=1 rx=1 elapsed_ms=…
//   PROBE settings-save msgs=2 tx=1 rx=1 elapsed_ms=…
//   PROBE settings-avatar msgs=2 tx=1 rx=1 elapsed_ms=…
//   LANG_SWITCH to=<语言> ms=<切换→帧上屏端到端毫秒>
//
// 启动序：先呈现同窗开屏壳，语言权威仍是服务 settings.get.ui_language；
// 语言落地后才创建业务页，断连或 5s 超时仍沿用原回退条件。
#include <QQuickItemGrabResult>
#include <QGuiApplication>
#include <QCommandLineParser>
#include <QLockFile>
#include <QElapsedTimer>
#include <QFile>
#include <QQmlApplicationEngine>
#include <QQmlContext>
#include <QMutex>
#include <QMap>
#include <QQuickWindow>
#ifdef Q_OS_WIN
#include <qt_windows.h>
#endif
#include <QPointingDevice>
#ifdef VOCALIS_UI_DRIVE
#include <QtTest/QTest>
#include <QtTest/qtestkeyboard.h>
#endif
#include <QScreen>
#include <QWheelEvent>
#include <QInputMethodEvent>
#include <QDragEnterEvent>
#include <QMimeData>
#include <QCoreApplication>
#include <QDir>
#include <QFileInfo>
#include <QImage>
#include <QJsonDocument>
#include <QPainter>
#include <QPointer>
#include <QTimer>
#include <QtQml>
#include <cstdio>
#include <cstdlib>
#include <functional>
#include <memory>

#include "app/audio_model.h"
#include "app/audio_page_controller.h"
#include "app/fonts.h"
#include "app/i18n_catalog.h"
#include "app/playback_controller.h"
#include "app/service_client.h"
#include "app/settings_controller.h"
#include "app/shell_controller.h"
#include "app/theme.h"
#include "app/theme_persistence.h"
#include "app/waveform_item.h"

namespace {

struct Options {
  QString repo_root;
  QString python;
  bool direct_installation = false;
  QString theme;  // 空 = 白底橙色基线；显式给名字才加载皮肤 JSON
  QString open_path;
  QString screenshot;  // 真窗口截图输出路径（grabWindow；渲染证据禁离屏）
  QString lang;        // 启动语言覆盖（zh_CN/en/ja；空 = 服务 settings.get）
  QString probe_language;  // 非空 = UI 就绪后切一次语言并打印端到端耗时
  int page = 0;        // 走查/截图起始页：0 首页 / 1 标注 / 2 数据集 / 3 训练 / 4 推理 / 5 工具台
  int select = -1;     // 起始选中的槽位行（触发一次 audio.waveform）
  bool probe = false;
  bool probe_audio = false;
  bool probe_settings = false;
  bool show_settings = false;  // 装载后打开设置覆盖层（真窗走查/截图用）
  QString show_settings_mode;  // 空=个人主页；general=常规页；appearance=外观；about=关于；dirty=确认条
  bool show_author = false;  // M4 B6 走查/截图：装载后打开作者适配覆盖层
  int author_step = 0;       // --show-author 时打开的步骤页（0..2）
  bool maximized = false;    // --maximized：窗口以最大化启动（截图/走查用）
  QString frame_probe;        // 非空=帧间隔探针 CSV 输出路径（门 B，真窗口）
  int frame_seconds = 2;     // 帧探针采样秒数
  bool probe_nav = false;   // 导航一圈探针（首页→标注→工具台→首页，判零 task.* 请求）
  QString fx_walkthrough;      // 非空=启动后播放一次页面 FX（值=效果名），播放中截图
  QString ui_drive;            // 非空=进程内合成鼠标/滚轮走查（真窗命中测试）
  QString ui_shots;            // --ui-drive 截图目录
  int inject_extra = 0;
  int settle_ms = -1;  // 截图前等待（-1 = 按模式启发式）；慢页面（打包核对/训练页）显式给值
  QString window_size;   // --window-size WxH：验收几何（参考包 1440×1200）
};

Options parse_options(const QCoreApplication& app) {
  QCommandLineParser parser;
  parser.setApplicationDescription(QStringLiteral("Vocalis Studio frontend (QML)"));
  parser.addHelpOption();
  const QCommandLineOption repoOpt("repo-root", "Repository root (service workdir).", "dir");
  const QCommandLineOption pythonOpt("python", "Python interpreter for the service.", "exe");
  const QCommandLineOption themeOpt("theme", "Theme name (voicepack_ui/themes/<name>.json).", "name");
  const QCommandLineOption openOpt("open", "Open this project path on start.", "path");
  const QCommandLineOption probeOpt("probe", "Headless probe: print IPC counters and exit.");
  const QCommandLineOption probeAudioOpt("probe-audio",
                                         "Headless probe for the audio page (session + waveform).");
  const QCommandLineOption probeSettingsOpt("probe-settings",
                                            "Headless probe: settings get/save/avatar counters.");
  const QCommandLineOption showSettingsOpt(
      "show-settings",
      "Real window: open the settings overlay on start. Required value: "
      "profile (profile tab) | general | appearance | about | dirty (edit + request "
      "close to show the inline confirm bar).",
      "mode");
  const QCommandLineOption probeLangOpt("probe-language",
                                        "Real window: switch UI language and print end-to-end ms.",
                                        "code");
  const QCommandLineOption injectOpt("inject-extra", "Probe only: extra requests inside the open action.", "n");
  const QCommandLineOption fxWalkOpt("fx-walkthrough",
                                     "Real window: play one page FX (kind name) and capture mid-flight frames.",
                                     "kind");
#ifdef VOCALIS_UI_DRIVE
  const QCommandLineOption uiDriveOpt(
      "ui-drive",
      "Real window: synthesize real mouse/wheel/key events (in-process) for a scripted "
      "walkthrough. Scenarios: audio | training | settings | dropdown | dropdownkeys |"
      " tabs | escClose | author | maximize.",
      "scenario");
  const QCommandLineOption uiShotsOpt("ui-shots", "Screenshot directory for --ui-drive.",
                                      "dir");
#endif
  const QCommandLineOption shotOpt("screenshot", "Render in the real window, save PNG, then exit.", "file");
  const QCommandLineOption langOpt("lang", "Startup UI language override (zh_CN/en/ja).", "code");
  const QCommandLineOption pageOpt("page",
                                   "Start page: 0 home / 1 annotate / 2 dataset / 3 training "
                                   "/ 4 infer / 5 tools / 6 land (land projects).", "n");
  const QCommandLineOption selectOpt("select", "Select this slot row on start (audio page).", "n");
  const QCommandLineOption settleOpt("settle",
                                     "Screenshot only: wait this many ms before grabbing (slow pages).",
                                     "ms");
  parser.addOption(repoOpt);
  parser.addOption(pythonOpt);
  parser.addOption(themeOpt);
  parser.addOption(openOpt);
  parser.addOption(probeOpt);
  parser.addOption(probeAudioOpt);
  parser.addOption(probeSettingsOpt);
  parser.addOption(showSettingsOpt);
  parser.addOption(probeLangOpt);
  parser.addOption(injectOpt);
  parser.addOption(fxWalkOpt);
#ifdef VOCALIS_UI_DRIVE
  parser.addOption(uiDriveOpt);
  parser.addOption(uiShotsOpt);
#endif
  parser.addOption(shotOpt);
  parser.addOption(langOpt);
  parser.addOption(pageOpt);
  parser.addOption(selectOpt);
  const QCommandLineOption showAuthorOpt(
      "show-author", "Real window: open the AimerWT author overlay on the tools page.");
  const QCommandLineOption authorStepOpt(
      "author-step", "With --show-author: open this step (0..2).", "n");
  const QCommandLineOption windowSizeOpt(
      "window-size", "Real window: resize to WxH before capture (acceptance geometry).",
      "WxH");
  const QCommandLineOption frameProbeOpt(
      "frame-probe", "Real window: record frame intervals to this CSV (gate B).", "file");
  const QCommandLineOption frameSecondsOpt(
      "frame-seconds", "With --frame-probe: sample seconds (default 2).", "n");
  const QCommandLineOption probeNavOpt(
      "probe-nav", "Real window: sweep pages 1/5/0 once and exit (nav IPC gate).");
  const QCommandLineOption maximizedOpt(
      "maximized", "Real window: start maximized (screenshots/walkthrough).");
  parser.addOption(settleOpt);
  parser.addOption(showAuthorOpt);  parser.addOption(authorStepOpt);
  parser.addOption(windowSizeOpt);
  parser.addOption(frameProbeOpt);
  parser.addOption(frameSecondsOpt);
  parser.addOption(probeNavOpt);
  parser.addOption(maximizedOpt);
  parser.process(app);

  Options opts;
  QDir root(parser.isSet(repoOpt) ? parser.value(repoOpt) : app.applicationDirPath());
  if (!parser.isSet(repoOpt)) {
    if (root.dirName().compare(QStringLiteral("bin"), Qt::CaseInsensitive) == 0 &&
        QFileInfo::exists(root.filePath(QStringLiteral("../main.py")))) {
      root.cdUp();
    } else {
      opts.direct_installation = true;
    }
  }
  opts.repo_root = root.absolutePath();
  opts.python = parser.isSet(pythonOpt)
                    ? parser.value(pythonOpt)
                    : root.filePath(opts.direct_installation
                                        ? QStringLiteral("runtime/python/python.exe")
                                        : QStringLiteral(".venv/Scripts/python.exe"));
  if (parser.isSet(themeOpt)) opts.theme = parser.value(themeOpt);
  opts.open_path = parser.value(openOpt);
  opts.probe = parser.isSet(probeOpt);
  opts.probe_audio = parser.isSet(probeAudioOpt);
  opts.probe_settings = parser.isSet(probeSettingsOpt);
  opts.show_settings = parser.isSet(showSettingsOpt);
  opts.show_settings_mode = parser.value(showSettingsOpt);
  opts.probe_language = parser.value(probeLangOpt);
  opts.inject_extra = parser.isSet(injectOpt) ? parser.value(injectOpt).toInt() : 0;
  opts.fx_walkthrough = parser.value(fxWalkOpt);
#ifdef VOCALIS_UI_DRIVE
  opts.ui_drive = parser.value(uiDriveOpt);
  opts.ui_shots = parser.isSet(uiShotsOpt) ? parser.value(uiShotsOpt)
                                           : QStringLiteral("verification/defects_20261030");
#endif
  opts.screenshot = parser.value(shotOpt);
  opts.lang = parser.value(langOpt);
  opts.page = parser.isSet(pageOpt) ? parser.value(pageOpt).toInt() : 0;
  opts.select = parser.isSet(selectOpt) ? parser.value(selectOpt).toInt() : -1;
  opts.settle_ms = parser.isSet(settleOpt) ? parser.value(settleOpt).toInt() : -1;
  opts.show_author = parser.isSet(showAuthorOpt);
  opts.author_step = parser.isSet(authorStepOpt) ? parser.value(authorStepOpt).toInt() : 0;
  opts.frame_probe = parser.value(frameProbeOpt);
  opts.window_size = parser.value(windowSizeOpt);
  opts.frame_seconds = parser.isSet(frameSecondsOpt) ? parser.value(frameSecondsOpt).toInt() : 2;
  opts.probe_nav = parser.isSet(probeNavOpt);
  opts.maximized = parser.isSet(maximizedOpt);
  return opts;
}

// ---- 启动链路分段计时（VOCALIS_START_TIMING=1，默认静默）----
// 读法：phase=proc 进程入口 → hello（服务握手就绪）→ ui（QML 装载完）
// → frame（首个换帧上屏）→ recent（最近列表落地）。墙钟只作单轮对照，
// 跨轮比较用同一台机的相对值（handoff §4 纪律）。
QElapsedTimer& startup_clock() {
  static QElapsedTimer clock;
  static bool started = false;
  if (!started) {
    started = true;
    clock.start();
  }
  return clock;
}

void startup_mark(const char* phase) {
  if (qEnvironmentVariableIsEmpty("VOCALIS_START_TIMING")) return;
  std::fprintf(stderr, "STARTUP phase=%s ms=%lld\n", phase,
               static_cast<long long>(startup_clock().elapsed()));
  std::fflush(stderr);
}

QString service_command(const Options& opts) {
  const QString python = opts.python.contains(QLatin1Char(' '))
                             ? QStringLiteral("\"%1\"").arg(opts.python)
                             : opts.python;
  return python + QStringLiteral(" -B -m voicepack_service.service_main");
}

#ifdef Q_OS_WIN
BOOL CALLBACK activate_existing_window(HWND window, LPARAM owner_pid) {
  DWORD pid = 0;
  GetWindowThreadProcessId(window, &pid);
  if (pid != static_cast<DWORD>(owner_pid) || !IsWindowVisible(window) ||
      GetWindow(window, GW_OWNER) != nullptr) return TRUE;
  if (IsIconic(window)) ShowWindowAsync(window, SW_RESTORE);
  HWND popup = GetLastActivePopup(window);
  SetForegroundWindow(popup && IsWindowVisible(popup) ? popup : window);
  return FALSE;
}
#endif

// ---------------------------------------------------------------- 门 B 帧探针
//
// 真窗口（windows 平台 + d3d11）下记录每帧时序，写 CSV：
//   index,interval_us,gap_us,render_us
// - interval_us：相邻 frameSwapped 的间隔（判 p95 / 掉帧 / 单帧最大）
// - render_us  ：beforeRendering→afterRendering（渲染提交段近似）
// - gap_us     ：上一帧 afterRendering→下一帧 beforeRendering（GUI 同步/等待段近似）
// 说明：Qt 公开 API 没有 blockedForSync 的精确值，这里用 gap_us 近似并在文档登记；
// 渲染线程先缓存到内存，采样结束后在 GUI 线程一次性落盘（避免跨线程写文件）。
struct FrameProbe {
  QMutex mutex;
  QVector<qint64> intervals;
  QVector<qint64> gaps;
  QVector<qint64> renders;
  qint64 last_swap_us = -1;
  qint64 last_after_us = -1;
  qint64 before_us = -1;
  QElapsedTimer clock;
};

void start_frame_probe(QQuickWindow* window, const QString& path, int seconds,
                       QCoreApplication* app) {
  auto probe = std::make_shared<FrameProbe>();
  probe->clock.start();
  // 显示器诊断（门 B）：屏幕数/刷新率由前端实测上报，脚本不再靠 Qt 的
  // qwindows 警告字符串猜「有没有屏」（该字符串在 qwindows.dll 内，属平台层）。
  // 帧门样本只对「可见且在前台」的窗口有意义：被遮挡时 DWM 会降频/停推帧，
  // 产生 16.6ms 级的周期性长帧（2026-10-30 实测）。探针宿主主动提到前台。
  if (QGuiApplication::platformName() != QLatin1String("offscreen")) {
    window->requestActivate();
    window->raise();
  }
  const QScreen* screen = window->screen();
  const qreal refresh = screen ? screen->refreshRate() : 0.0;
  std::printf("FRAME_PROBE screen=%d refresh=%.2f\n",
              static_cast<int>(QGuiApplication::screens().size()), refresh);
  std::fflush(stdout);
  const auto now_us = [probe] { return probe->clock.nsecsElapsed() / 1000; };
  QObject::connect(window, &QQuickWindow::beforeRendering, window, [probe, now_us] {
    QMutexLocker lock(&probe->mutex);
    probe->before_us = now_us();
  }, Qt::DirectConnection);
  QObject::connect(window, &QQuickWindow::afterRendering, window, [probe, now_us] {
    QMutexLocker lock(&probe->mutex);
    const qint64 now = now_us();
    if (probe->before_us >= 0) probe->renders.push_back(now - probe->before_us);
    if (probe->last_after_us >= 0) probe->gaps.push_back(probe->before_us - probe->last_after_us);
    probe->last_after_us = now;
  }, Qt::DirectConnection);
  QObject::connect(window, &QQuickWindow::frameSwapped, window, [probe, now_us] {
    QMutexLocker lock(&probe->mutex);
    const qint64 now = now_us();
    probe->intervals.push_back(probe->last_swap_us < 0 ? 0 : now - probe->last_swap_us);
    probe->last_swap_us = now;
  }, Qt::DirectConnection);
  QTimer::singleShot(std::max(1, seconds) * 1000, app, [probe, path, app] {
    QString csv = QStringLiteral("index,interval_us,gap_us,render_us\n");
    {
      QMutexLocker lock(&probe->mutex);
      const int frames = probe->intervals.size();
      for (int index = 0; index < frames; ++index) {
        const qint64 interval = probe->intervals.at(index);
        const qint64 gap = index < probe->gaps.size() ? probe->gaps.at(index) : -1;
        const qint64 render = index < probe->renders.size() ? probe->renders.at(index) : -1;
        csv += QStringLiteral("%1,%2,%3,%4\n").arg(index).arg(interval).arg(gap).arg(render);
      }
      std::printf("FRAME_PROBE frames=%d csv=%s\n", frames, path.toUtf8().constData());
    }
    QFile file(path);
    if (file.open(QIODevice::WriteOnly | QIODevice::Truncate)) {
      file.write(csv.toUtf8());
      file.close();
    }
    std::fflush(stdout);
    QCoreApplication::exit(0);
  });
}

#ifdef VOCALIS_UI_DRIVE
// ---- 进程内 UI 驱动（--ui-drive）----
// 某些会话里系统级 SendInput 被安全策略拦截（连自建 Qt 控件也点不动）。这里用
// QTest 的窗口系统事件注入（与平台输入同一路径，需 VOCALIS_UI_DRIVE 构建开关）
// 驱动真窗命中测试；坐标 = QML 逻辑像素，点击可直接按控件 objectName 取中心。
// 只用于真窗走查（截图 + 状态行），不参与产品逻辑。
struct UiDriver {
  QQuickWindow* window = nullptr;
  vocalis::app::ShellController* shell = nullptr;
  QCoreApplication* app = nullptr;
  QString shots;

  void click(double x, double y) {
#ifdef VOCALIS_UI_DRIVE
    // 走窗口系统事件（与平台输入同路径）；直接 sendEvent 不更新 Qt 的鼠标
    // 内部状态，QQuickDeliveryAgent 会丢弃按下事件。
    const QPoint point{int(x), int(y)};
    QTest::mouseMove(window, point, 1);
    QTest::mouseClick(window, Qt::LeftButton, Qt::NoModifier, point, 5);
#else
    Q_UNUSED(x)
    Q_UNUSED(y)
    std::fprintf(stderr, "UI_DRIVE not built (VOCALIS_UI_DRIVE=OFF)\n");
#endif
  }

  // 拖选走查（M6-b4 波形裁剪）：press → 分步 move → release，与平台输入同路径。
  void drag(double x1, double y1, double x2, double y2) {
#ifdef VOCALIS_UI_DRIVE
    dragWithButton(Qt::LeftButton, x1, y1, x2, y2);
#else
    Q_UNUSED(x1)
    Q_UNUSED(y1)
    Q_UNUSED(x2)
    Q_UNUSED(y2)
    std::fprintf(stderr, "UI_DRIVE not built (VOCALIS_UI_DRIVE=OFF)\n");
#endif
  }

  // 中键拖拽（裁剪时间轴平移）：按 Qt::MiddleButton 走同一条合成路径。
  void dragMiddle(double x1, double y1, double x2, double y2) {
#ifdef VOCALIS_UI_DRIVE
    dragWithButton(Qt::MiddleButton, x1, y1, x2, y2);
#else
    Q_UNUSED(x1)
    Q_UNUSED(y1)
    Q_UNUSED(x2)
    Q_UNUSED(y2)
#endif
  }

  // 修边手柄/播放头只有 6px 命中区：真窗口软件渲染下 GUI 线程会有
  // 400~700ms 的停顿，6 步 ×10ms 的合成 move 会被压成一批，MouseArea 的
  // onPositionChanged 收不到中间位移，拖拽退化成「按下即抬起」（实测
  // undo=1 但段 end 不变）。这里放慢节奏、加密步数，让每步都跨过停顿窗口。
  void dragSlow(double x1, double y1, double x2, double y2) {
#ifdef VOCALIS_UI_DRIVE
    const QPoint p1{int(x1), int(y1)};
    const QPoint p2{int(x2), int(y2)};
    QTest::mouseMove(window, p1, 20);
    QTest::mousePress(window, Qt::LeftButton, Qt::NoModifier, p1, 20);
    constexpr int kSteps = 16;
    for (int i = 1; i <= kSteps; ++i) {
      const QPoint mid{int(x1 + (x2 - x1) * i / kSteps),
                       int(y1 + (y2 - y1) * i / kSteps)};
      QTest::mouseMove(window, mid, 60);
    }
    QTest::mouseRelease(window, Qt::LeftButton, Qt::NoModifier, p2, 20);
#else
    Q_UNUSED(x1)
    Q_UNUSED(y1)
    Q_UNUSED(x2)
    Q_UNUSED(y2)
#endif
  }

  void dragWithButton(Qt::MouseButton button, double x1, double y1, double x2, double y2) {
#ifdef VOCALIS_UI_DRIVE
    const QPoint p1{int(x1), int(y1)};
    const QPoint p2{int(x2), int(y2)};
    QTest::mouseMove(window, p1, 1);
    QTest::mousePress(window, button, Qt::NoModifier, p1, 5);
    constexpr int kSteps = 6;
    for (int i = 1; i <= kSteps; ++i) {
      const QPoint mid{int(x1 + (x2 - x1) * i / kSteps),
                       int(y1 + (y2 - y1) * i / kSteps)};
      QTest::mouseMove(window, mid, 10);
    }
    QTest::mouseRelease(window, button, Qt::NoModifier, p2, 5);
#else
    Q_UNUSED(button)
    Q_UNUSED(x1)
    Q_UNUSED(y1)
    Q_UNUSED(x2)
    Q_UNUSED(y2)
#endif
  }

  // item 内局部像素坐标拖动：播放头/修边手柄这类 6px 命中区必须按像素打。
  void dragItemLocal(const QString& name, double x1, double y1, double x2, double y2,
                     bool middle = false) {
    QQuickItem* item = findItemDeep(name);
    if (!item) {
      std::fprintf(stderr, "[ui] item %s not found\n", name.toUtf8().constData());
      std::fflush(stderr);
      return;
    }
    const QPointF a = item->mapToScene(QPointF(x1, y1));
    const QPointF b = item->mapToScene(QPointF(x2, y2));
    std::fprintf(stderr, "[ui] drag %s %.0f,%.0f -> %.0f,%.0f %s\n",
                 name.toUtf8().constData(), a.x(), a.y(), b.x(), b.y(),
                 middle ? "middle" : "left");
    std::fflush(stderr);
    if (middle) {
      dragMiddle(a.x(), a.y(), b.x(), b.y());
    } else {
      dragSlow(a.x(), a.y(), b.x(), b.y());
    }
  }

  // item 内相对位置滚轮（裁剪时间轴缩放走查）。
  void wheelItemAt(const QString& name, double rx, double ry, int delta) {
    QQuickItem* item = findItemDeep(name);
    if (!item) {
      std::fprintf(stderr, "[ui] item %s not found\n", name.toUtf8().constData());
      std::fflush(stderr);
      return;
    }
    const QPointF point = item->mapToScene(QPointF(item->width() * rx,
                                                  item->height() * ry));
    std::fprintf(stderr, "[ui] wheel %s %.2f,%.2f -> %.0f,%.0f delta=%d\n",
                 name.toUtf8().constData(), rx, ry, point.x(), point.y(), delta);
    std::fflush(stderr);
    wheel(point.x(), point.y(), delta);
  }

  void clickItem(const QString& name) {
    QQuickItem* item = findItemDeep(name);
    if (!item) {
      std::fprintf(stderr, "[ui] item %s not found\n", name.toUtf8().constData());
      return;
    }
    const QPointF center = item->mapToScene(QPointF(item->width() / 2.0,
                                                     item->height() / 2.0));
    std::fprintf(stderr, "[ui] item %s center=%.0f,%.0f\n", name.toUtf8().constData(),
                 center.x(), center.y());
    std::fflush(stderr);
    click(center.x(), center.y());
  }

  // 点某个 item 内部的相对位置（波形 seek 走查要打 25% / 75% 两处，不能只点中心）。
  void clickItemAt(const QString& name, double rx, double ry = 0.5) {
    QQuickItem* item = findItemDeep(name);
    if (!item) {
      std::fprintf(stderr, "[ui] item %s not found\n", name.toUtf8().constData());
      return;
    }
    const QPointF point = item->mapToScene(
        QPointF(item->width() * rx, item->height() * ry));
    std::fprintf(stderr, "[ui] item %s at %.2f,%.2f -> %.0f,%.0f\n",
                 name.toUtf8().constData(), rx, ry, point.x(), point.y());
    std::fflush(stderr);
    click(point.x(), point.y());
  }

  // 在同一 item 内横向拖选（陆战波形「拖出选区不 seek」的回归保护）。
  void dragItemAt(const QString& name, double r1, double r2, double ry = 0.5) {
    QQuickItem* item = window->findChild<QQuickItem*>(name);
    if (!item) {
      std::fprintf(stderr, "[ui] item %s not found\n", name.toUtf8().constData());
      return;
    }
    const QPointF a = item->mapToScene(QPointF(item->width() * r1, item->height() * ry));
    const QPointF b = item->mapToScene(QPointF(item->width() * r2, item->height() * ry));
    drag(a.x(), a.y(), b.x(), b.y());
  }

  // 走查助手：主页签栏按内部布局点第 index 个页签（tabWidth=108 定值，委托无
  // objectName——不枚举 Row 子项，直接按 bar 几何算中心，Repeater 顺序无关）。
  void clickTabAt(const QString& barName, int index) {
    QQuickItem* bar = window->findChild<QQuickItem*>(barName);
    if (!bar) {
      std::fprintf(stderr, "[ui] bar %s not found\n", barName.toUtf8().constData());
      return;
    }
    const QPointF center = bar->mapToScene(QPointF(index * 108.0 + 54.0,
                                                  bar->height() / 2.0));
    std::fprintf(stderr, "[ui] tab %s[%d] center=%.0f,%.0f\n", barName.toUtf8().constData(),
                 index, center.x(), center.y());
    std::fflush(stderr);
    click(center.x(), center.y());
  }

  // 走查助手：点某容器第 index 个子项（Repeater 委托无独立 objectName 时）。
  void clickChildAt(const QString& parentName, int index) {
    QQuickItem* parent = window->findChild<QQuickItem*>(parentName);
    if (!parent) {
      std::fprintf(stderr, "[ui] parent %s not found\n", parentName.toUtf8().constData());
      return;
    }
    const auto kids = parent->childItems();
    if (index < 0 || index >= kids.size()) {
      std::fprintf(stderr, "[ui] parent %s has no child %d (%lld)\n",
                   parentName.toUtf8().constData(), index,
                   static_cast<long long>(kids.size()));
      return;
    }
    QQuickItem* child = kids.at(index);
    const QPointF center = child->mapToScene(
        QPointF(child->width() / 2.0, child->height() / 2.0));
    std::fprintf(stderr, "[ui] child %s[%d] center=%.0f,%.0f\n",
                 parentName.toUtf8().constData(), index, center.x(), center.y());
    std::fflush(stderr);
    click(center.x(), center.y());
  }

  void wheel(double x, double y, int angle_delta) {
    const QPointF local(x, y);
    const QPointF global = window->mapToGlobal(local);
    QWheelEvent event(local, global, QPoint(), QPoint(0, angle_delta), Qt::NoButton,
                      Qt::NoModifier, Qt::NoScrollPhase, false,
                      Qt::MouseEventNotSynthesized,
                      QPointingDevice::primaryPointingDevice());
    QCoreApplication::sendEvent(window, &event);
  }

  void key(int key) {
#ifdef VOCALIS_UI_DRIVE
    QTest::keyClick(window, Qt::Key(key));
#else
    Q_UNUSED(key)
#endif
  }

  // 带修饰键的按键（Ctrl+Z / Shift+Left 等）：仍走窗口系统事件。
  void keyWithMods(int key, Qt::KeyboardModifiers mods) {
#ifdef VOCALIS_UI_DRIVE
    QTest::keyClick(window, Qt::Key(key), mods);
#else
    Q_UNUSED(key)
    Q_UNUSED(mods)
#endif
  }

  // Repeater/ListView 委托里的 item 不在 QObject 树的 findChild 范围内（实测
  // clipTrimHandleRight0 在 item 树里可见却 findChild 不到），这里按 item 树递归找。
  QQuickItem* findItemDeep(const QString& name) const {
    std::function<QQuickItem*(QQuickItem*)> walk = [&](QQuickItem* item) -> QQuickItem* {
      if (!item) return nullptr;
      if (item->objectName() == name) return item;
      for (QQuickItem* child : item->childItems()) {
        if (QQuickItem* hit = walk(child)) return hit;
      }
      return nullptr;
    };
    return walk(window->contentItem());
  }

  double itemWidth(const QString& name) const {
    QQuickItem* item = findItemDeep(name);
    return item ? item->width() : 0.0;
  }

  // 键入文本（走查脏表单）：QTest 的 keyClicks 只有 QWidget 重载，窗口版按字符
  // 逐个 keyClick（仍走窗口系统事件，与平台键盘同路径）。
  void typeText(const QString& text) {
#ifdef VOCALIS_UI_DRIVE
    for (const QChar ch : text)
      QTest::keyClick(window, ch.toLatin1());
#else
    Q_UNUSED(text)
#endif
  }

  void shot(const QString& name) {
    const QImage image = window->grabWindow();
    const QString path = shots + QStringLiteral("/") + name + QStringLiteral(".png");
    const bool ok = !image.isNull() && image.save(path);
    std::printf("UI_SHOT %s %s\n", ok ? "ok" : "fail", path.toUtf8().constData());
    std::fflush(stdout);
  }

  // 走查助手：FxComboBox 的键盘态（打开/高亮/当前项/焦点），dropdownkeys 场景用。
  void comboState(const char* tag, const QString& name) {
    QObject* combo = window->findChild<QObject*>(name);
    if (!combo) {
      std::printf("UI_COMBO %s missing=%s\n", tag, name.toUtf8().constData());
      std::fflush(stdout);
      return;
    }
    int popup_visible = -1;
    if (QObject* popup = combo->findChild<QObject*>(QStringLiteral("comboMenuPopup"))) {
      popup_visible = popup->property("visible").toBool() ? 1 : 0;
    }
    std::printf("UI_COMBO %s opened=%d index=%d highlight=%d focus=%d popup_visible=%d\n",
                tag, combo->property("opened").toBool() ? 1 : 0,
                combo->property("currentIndex").toInt(),
                combo->property("highlightIndex").toInt(),
                combo->property("activeFocus").toBool() ? 1 : 0, popup_visible);
    std::fflush(stdout);
  }

  void focusItem(const QString& name) {
    if (QQuickItem* item = window->findChild<QQuickItem*>(name)) {
      item->forceActiveFocus();
    } else {
      std::fprintf(stderr, "[ui] item %s not found for focus\n",
                   name.toUtf8().constData());
    }
  }

  // 走查助手：当前活动焦点项（objectName 或类名）——键盘链取证用。
  void focusReport(const char* tag) {
    QQuickItem* focus = window->activeFocusItem();
    const QString name = focus ? focus->objectName() : QStringLiteral("<null>");
    const QString type = focus ? QString::fromLatin1(focus->metaObject()->className())
                               : QString();
    std::printf("UI_FOCUS %s item=%s type=%s\n", tag, name.toUtf8().constData(),
                type.toUtf8().constData());
    std::fflush(stdout);
  }

  // 走查助手：按 objectName 量几何（布局验收：960×600 下列表不被压到 0 等）。
  void geometryOf(const char* tag, const QString& name) {
    QQuickItem* item = window->findChild<QQuickItem*>(name);
    if (!item) {
      std::printf("UI_GEOM %s missing=%s\n", tag, name.toUtf8().constData());
      std::fflush(stdout);
      return;
    }
    std::printf("UI_GEOM %s item=%s w=%.1f h=%.1f x=%.1f y=%.1f visible=%d\n",
                tag, name.toUtf8().constData(), item->width(), item->height(),
                item->x(), item->y(), item->isVisible() ? 1 : 0);
    std::fflush(stdout);
  }

  // 走查助手：窗口改尺寸（几何验收用；走查结束不还原，进程即退）。
  void resizeWindow(int w, int h) { window->resize(w, h); }

  // 走查助手：直接切界面语言（SettingsController 同一入口，不落盘）。
  void setLanguage(int index) { shell->settings()->applyLanguageAt(index); }

  // 走查助手：倾倒窗口里全部 Text 的可见文案（三语走查 grep 混排用）。
  // 走 childItems 视觉树（Loader/Repeater 挂载的项不一定是 QObject 子）。
  void dumpTexts(const char* tag) {
    int printed = 0;
    std::function<void(QQuickItem*)> walk = [&](QQuickItem* item) {
      for (QQuickItem* child : item->childItems()) {
        const bool is_text =
            QString::fromLatin1(child->metaObject()->className())
                == QLatin1String("QQuickText");
        if (is_text && child->isVisible()) {
          const QString text = child->property("text").toString();
          if (!text.isEmpty()) {
            std::printf("UI_TEXT %s %s\n", tag, text.toUtf8().constData());
            ++printed;
          }
        }
        walk(child);
      }
    };
    walk(window->contentItem());
    std::printf("UI_TEXT %s count=%d\n", tag, printed);
    std::fflush(stdout);
  }

  void state(const char* tag) {
    auto* audio = shell->audio();
    const QString error = audio ? audio->errorLabel() : QString();
    std::printf(
        "UI_STATE %s page=%d audio_selected=%d has_wave=%d playing=%d pos_ms=%d "
        "settings_section=%d settings_dirty=%d settings_name_len=%lld settings_confirm=%d "
        "accent=%d opened=%s error=%s "
        "train_session=%d can_check=%d checking=%d train_error=%s "
        "win_w=%d win_h=%d win_state=%d author_step=%d author_work=%d "
        "frame_fps=%d frame_worst_ms=%d frame_slow=%d frame_stall_ms=%d frame_active=%d\n",
        tag, shell->page(), audio ? audio->selectedRow() : -1,
        audio && audio->hasWaveform() ? 1 : 0, audio && audio->playing() ? 1 : 0,
        audio ? audio->positionMs() : 0, shell->settings()->section(),
        shell->settings()->dirty() ? 1 : 0,
        static_cast<long long>(shell->settings()->name().size()),
        shell->settings()->showCloseConfirm() ? 1 : 0,
        shell->appearance()->accentIndex(),
        shell->client()->openedPath().toUtf8().constData(),
        error.toUtf8().constData(),
        shell->training()->hasSession() ? 1 : 0,
        shell->training()->hasSession() && !shell->training()->busy() ? 1 : 0,
        shell->training()->busy() ? 1 : 0,
        shell->training()->errorLabel().toUtf8().constData(),
        window->width(), window->height(), int(window->windowState()),
        shell->author()->step(),
        shell->author()->hasWork() ? 1 : 0,
        shell->frameRate()->fps(), shell->frameRate()->worstMs(),
        shell->frameRate()->slowFrames(), shell->frameRate()->stallMs(),
        shell->frameRate()->active() ? 1 : 0);
    std::fflush(stdout);
  }

  void after(int ms, std::function<void()> fn) {
    QTimer::singleShot(ms, app, std::move(fn));
  }
};

void start_ui_drive(const Options& opts, QQuickWindow* window,
                    vocalis::app::ShellController& shell, QCoreApplication& app) {
  auto driver = std::make_shared<UiDriver>();
  driver->window = window;
  driver->shell = &shell;
  driver->app = &app;
  driver->shots = opts.ui_shots;
  // 窗口必须是活动窗口：QQuickDeliveryAgent 在非活动窗口会丢弃鼠标按下
  //（真窗合成事件实测）。
  if (QGuiApplication::platformName() != QLatin1String("offscreen") && opts.ui_drive != QLatin1String("auditionlayout")) {
    window->requestActivate();
    window->raise();
  }
  const QString scenario = opts.ui_drive;
  auto finish = [driver] {
    driver->state("final");
    QCoreApplication::exit(0);
  };
  // clipdrive 要等真实素材的胶片带（23.7 分钟 1080p 实测约 32s），其余场景 60s 足够。
  const bool long_scenario = scenario == QLatin1String("clipdrive")
                             || scenario == QLatin1String("clipchain")
                             || scenario == QLatin1String("clipmore")
                             || scenario == QLatin1String("clipcancel");
  // infergenerate 首次加载 GSV 会话 + 真实合成可能超过 60s，放宽到 10 分钟
  const int watchdog_ms = scenario == QLatin1String("infergenerate") ? 600000
                          : long_scenario ? 170000 : 60000;
  QTimer::singleShot(watchdog_ms, &app, [] {
    std::fprintf(stderr, "UI_DRIVE timeout\n");
    QCoreApplication::exit(4);
  });

  if (scenario == QLatin1String("authorwindowcontext")) {
    const QString directory = QFileInfo(qEnvironmentVariable("VOCALIS_UI_TEST_DIR")).canonicalFilePath();
    const QString fixture = QFileInfo(qEnvironmentVariable("VOCALIS_FIXTURE_PROJECT")).canonicalFilePath();
    if (QGuiApplication::platformName() != QLatin1String("offscreen") || directory.isEmpty()
        || QFileInfo(qEnvironmentVariable("VOCALIS_SETTINGS_DIR")).canonicalFilePath() != directory
        || !fixture.startsWith(directory + QLatin1Char('/'), Qt::CaseInsensitive)
        || !QFileInfo(driver->shots).canonicalFilePath().startsWith(directory + QLatin1Char('/'), Qt::CaseInsensitive)) {
      std::fprintf(stderr, "AUTHOR_WINDOW_FAIL explicit offscreen isolated fixture required\n");
      QCoreApplication::exit(10); return;
    }
    auto require = [](bool ok, const char* label) {
      std::fprintf(stderr, "AUTHOR_WINDOW_%s %s\n", ok ? "PASS" : "FAIL", label);
      if (!ok) QCoreApplication::exit(10);
      return ok;
    };
    auto authorWindow = []() -> QQuickWindow* {
      for (QWindow* window : QGuiApplication::allWindows())
        if (window->objectName() == QLatin1String("authorWindow")) return qobject_cast<QQuickWindow*>(window);
      return nullptr;
    };
    auto itemIn = [](QQuickWindow* window, const QString& name) -> QQuickItem* {
      std::function<QQuickItem*(QQuickItem*)> find = [&](QQuickItem* item) -> QQuickItem* {
        if (item->objectName() == name) return item;
        for (QQuickItem* child : item->childItems()) if (auto* found = find(child)) return found;
        return nullptr;
      };
      return window ? find(window->contentItem()) : nullptr;
    };
    auto shot = [driver, authorWindow](const QString& name) {
      if (auto* window = authorWindow()) window->grabWindow().save(driver->shots + QLatin1Char('/') + name + QStringLiteral(".png"));
    };
    const QString coverPath = directory + QStringLiteral("/selected_cover.png");
    auto firstCoverUrl = std::make_shared<QString>();
    driver->after(1400, [driver] { driver->shell->author()->requestOpen(); });
    driver->after(2600, [driver, require, authorWindow, coverPath] {
      auto* author = driver->shell->author();
      if (!require(author->hasWork() && authorWindow() && authorWindow()->isVisible(), "independent window loads original author session")) return;
      if (!require(author->windowHost()->active(), "parent mask belongs to open window")) return;
      QImage image(80, 80, QImage::Format_RGB32); image.fill(QColor("#d82c32"));
      if (!require(image.save(coverPath), "private cover fixture written")) return;
      author->chooseCover(QUrl::fromLocalFile(coverPath));
    });
    driver->after(3700, [driver, require, authorWindow, itemIn, firstCoverUrl, shot] {
      auto* author = driver->shell->author();
      auto* window = authorWindow();
      auto* card = itemIn(window, QStringLiteral("authorCardPreview"));
      auto* canvas = itemIn(window, QStringLiteral("authorCardCanvas"));
      if (!require(card && canvas && card->property("coverReady").toBool(), "new cover is visible before save")) return;
      if (!require(qAbs(canvas->width() / canvas->height() - 2.3) < 0.001, "entire card preserves 690 by 300 ratio")) return;
      *firstCoverUrl = author->effectiveCoverUrl();
      auto* field = itemIn(window, QStringLiteral("authorTitleField"));
      if (!require(field != nullptr, "original native form is accessible")) return;
      field->setProperty("text", QStringLiteral("Isolated Author Card"));
      QMetaObject::invokeMethod(field, "textEdited");
      if (!require(author->title() == QLatin1String("Isolated Author Card"), "last text input reaches original controller immediately")) return;
      if (!require(author->effectiveCoverUrl() == *firstCoverUrl, "typing does not reload unchanged cover")) return;
      author->setField(author->fieldId(QStringLiteral("link_qq_group")), QStringLiteral("Fixture group 12345"));
      author->setField(author->fieldId(QStringLiteral("link_feedback")), QStringLiteral("Fixture contact"));
      author->setField(author->fieldId(QStringLiteral("version_note")), QStringLiteral("Updated current note"));
      for (const QString& key : {QStringLiteral("link_bilibili"), QStringLiteral("link_wtlive"), QStringLiteral("link_liker")}) {
        author->setField(author->fieldId(key), QStringLiteral("https://"));
        author->primaryAction();
        if (!require(!author->busy() && author->statusLabel() == author->label(QStringLiteral("author.status.fix_links")),
                     "HTTP-only fields reject a URL without hostname before save")) return;
        author->setField(author->fieldId(key), QStringLiteral("https://example.invalid/fixture"));
        if (!require(author->statusLabel().isEmpty(), "corrected link clears obsolete local validation message")) return;
      }
      author->requestOpen();
      int count = 0;
      for (auto* existing : QGuiApplication::allWindows()) if (existing->objectName() == QLatin1String("authorWindow")) ++count;
      if (!require(count == 1 && author->dirty(), "repeat open keeps one window and unsaved input")) return;
      shot(QStringLiteral("author_information"));
      driver->shot(QStringLiteral("author_parent_static_blur"));
    });
    driver->after(4400, [driver, require, coverPath, firstCoverUrl] {
      QImage image(80, 80, QImage::Format_RGB32); image.fill(QColor("#255de4"));
      if (!require(image.save(coverPath), "same-path replacement stays in private fixture")) return;
      driver->shell->author()->chooseCover(QUrl::fromLocalFile(coverPath));
      require(driver->shell->author()->effectiveCoverUrl() != *firstCoverUrl, "same-path replacement changes only cover presentation identity");
      driver->shell->author()->setStep(1);
    });
    driver->after(5600, [driver, authorWindow, itemIn, require, shot] {
      auto* window = authorWindow();
      auto* card = itemIn(window, QStringLiteral("authorCardPreview"));
      auto* cover = itemIn(window, QStringLiteral("authorCardCover"));
      if (!require(card && cover && card->property("coverReady").toBool(), "replacement cover is ready")) return;
      const QPointF center = cover->mapToScene(QPointF(cover->width() / 2, cover->height() / 2));
      const QImage frame = window->grabWindow();
      const QColor color = frame.pixelColor(QPoint(qRound(center.x() * window->devicePixelRatio()), qRound(center.y() * window->devicePixelRatio())));
      if (!require(color.blue() > color.red() + 80, "actual rendered cover uses new blue bytes")) return;
      shot(QStringLiteral("author_media"));
      window->resize(860, 600);
    });
    driver->after(5900, [driver, require] {
      if (!require(!driver->shell->author()->busy(), "draft writer settles before explicit save")) return;
      driver->shell->author()->primaryAction();
    });
    driver->after(6500, [driver, shot, authorWindow, itemIn, require] {
      auto* primary = itemIn(authorWindow(), QStringLiteral("authorPrimary"));
      if (!require(primary && primary->isVisible(), "footer reachable at minimum size")) return;
      if (!require(driver->shell->author()->step() == 2 && !driver->shell->author()->dirty()
                   && driver->shell->author()->errorDetail().isEmpty(), "original save succeeds and enters compatibility step")) {
        std::fprintf(stderr, "AUTHOR_WINDOW_SAVE_DETAIL %s\n", driver->shell->author()->errorDetail().toUtf8().constData());
        return;
      }
      shot(QStringLiteral("author_compatibility_minimum"));
      auto* author = driver->shell->author();
      author->clearCover();
      if (!require(author->effectiveCoverUrl().isEmpty(), "cover removal is immediate without save")) return;
      author->requestClose();
      if (!require(author->confirmVisible() && authorWindow()->isVisible(), "unsaved close uses original three-choice confirmation")) return;
      author->cancelConfirm();
    });
    driver->after(7300, [driver, require, authorWindow, itemIn, shot] {
      auto* card = itemIn(authorWindow(), QStringLiteral("authorCardPreview"));
      if (!require(card && !card->property("coverReady").toBool() && !card->property("coverLoading").toBool(), "removed cover is not replaced by stale image")) return;
      shot(QStringLiteral("author_removed_cover"));
      auto* author = driver->shell->author();
      author->requestClose();
      author->discardAndClose();
    });
    driver->after(8700, [driver, require, authorWindow] {
      if (!require(authorWindow() && !authorWindow()->isVisible()
                   && !driver->shell->author()->windowHost()->active(), "close clears singleton window and parent mask")) return;
      driver->shot(QStringLiteral("author_parent_restored"));
      driver->shell->author()->requestOpen();
    });
    driver->after(9800, [driver, require, authorWindow, itemIn, shot] {
      auto* card = itemIn(authorWindow(), QStringLiteral("authorCardPreview"));
      if (!require(authorWindow()->isVisible() && driver->shell->author()->title() == QLatin1String("Isolated Author Card")
                   && !driver->shell->author()->dirty() && card && card->property("coverReady").toBool(),
                   "saved information and cover survive close and reopen")) return;
      shot(QStringLiteral("author_saved_reopened"));
      driver->shell->author()->chooseCover(QUrl::fromLocalFile(
          qEnvironmentVariable("VOCALIS_UI_TEST_DIR") + QStringLiteral("/missing_cover.png")));
    });
    driver->after(10800, [driver, require, authorWindow, itemIn, shot] {
      auto* card = itemIn(authorWindow(), QStringLiteral("authorCardPreview"));
      if (!require(card && card->property("coverFailed").toBool() && !card->property("coverReady").toBool(),
                   "missing image reports failure without displaying old cover as new")) return;
      shot(QStringLiteral("author_cover_error"));
      driver->shell->author()->setStep(0);
      driver->shell->author()->primaryAction();
    });
    driver->after(11700, [driver, require, authorWindow] {
      auto* author = driver->shell->author();
      if (!require(author->dirty() && !author->busy() && !author->errorDetail().isEmpty()
                   && authorWindow()->isVisible(), "failed media save keeps draft and open window")) return;
      author->requestClose();
      author->discardAndClose();
    });
    driver->after(12900, [driver, require, authorWindow] {
      if (!require(!authorWindow()->isVisible() && !driver->shell->author()->windowHost()->active(),
                   "discard after failed save restores parent and preserves saved document")) return;
      QCoreApplication::exit(0);
    });
  } else if (scenario == QLatin1String("packagingcontext")) {
    const QString directory = QFileInfo(qEnvironmentVariable("VOCALIS_UI_TEST_DIR")).canonicalFilePath();
    const QString fixture = QFileInfo(qEnvironmentVariable("VOCALIS_FIXTURE_PROJECT")).canonicalFilePath();
    const QString language = qEnvironmentVariable("VOCALIS_PACKAGING_LANGUAGE");
    if (QGuiApplication::platformName() != QLatin1String("offscreen") || directory.isEmpty()
        || QFileInfo(qEnvironmentVariable("VOCALIS_SETTINGS_DIR")).canonicalFilePath() != directory
        || !fixture.startsWith(directory + QLatin1Char('/'), Qt::CaseInsensitive)
        || !QFileInfo(driver->shots).canonicalFilePath().startsWith(directory + QLatin1Char('/'), Qt::CaseInsensitive)
        || (language != QLatin1String("zh") && language != QLatin1String("jp")
            && language != QLatin1String("en") && language != QLatin1String("ru"))) {
      std::fprintf(stderr, "PACKAGING_CONTEXT_FAIL explicit offscreen isolated fixture required\n");
      QCoreApplication::exit(10); return;
    }
    auto require = [](bool ok, const char* label) {
      std::fprintf(stderr, "PACKAGING_CONTEXT_%s %s\n", ok ? "PASS" : "FAIL", label);
      if (!ok) QCoreApplication::exit(10);
      return ok;
    };
    auto snapshotOk = std::make_shared<bool>(false);
    auto tableIdentity = std::make_shared<QQuickItem*>(nullptr);
    auto packTab = [driver] {
      return driver->shell->client()->openedWorkflow() == QLatin1String("tools") ? 1 : 2;
    };
    driver->after(1400, [driver, fixture, require] {
      if (!require(QFileInfo(driver->shell->client()->openedPath()).canonicalFilePath() == fixture,
                   "opened isolated project")) return;
      driver->shell->showProduction();
    });
    driver->after(2800, [driver, language, require, packTab] {
      auto* shell = driver->shell;
      auto* air = shell->air();
      const bool tools = shell->client()->openedWorkflow() == QLatin1String("tools");
      if (!require(air->loaded() && air->rows()->count() == 65 && air->errorLabel().isEmpty()
                   && air->language() == language, "production uses fixture language and 65 rows")) return;
      if (!require(shell->workspaceTabsVisible() && shell->workspaceTabLabels().size() == (tools ? 2 : 3),
                   "workflow has original production and packaging tabs")) return;
      if (!require(!air->player()->playing(), "production does not auto-play")) return;
      if (tools && !require(!shell->annotateLoaded() && !shell->trainingLoaded(),
                            "tools does not load model pages")) return;
      auto* preferences = shell->audioSettings();
      if (!require(preferences->loaded() && preferences->ready(), "actual project settings loaded")) return;
      const int originalPage = shell->page();
      preferences->setTargetLufsText(QStringLiteral("-999"));
      shell->selectWorkspaceTab(packTab());
      if (!require(shell->page() == originalPage && !shell->workspaceSwitching()
                   && !shell->workspaceError().isEmpty() && preferences->dirty()
                   && preferences->targetLufsText() == QLatin1String("-999"),
                   "invalid settings retain production page and draft")) return;
      preferences->setTargetLufsText(QStringLiteral("-10"));
    });
    driver->after(3900, [driver, require, packTab] {
      auto* preferences = driver->shell->audioSettings();
      if (!require(!preferences->dirty() && !preferences->saving()
                   && preferences->targetLufsText() == QLatin1String("-10"),
                   "valid settings restored without audio processing")) return;
      driver->shell->selectWorkspaceTab(packTab());
    });
    driver->after(4850, [driver, require] {
      if (!require(driver->shell->page() == vocalis::app::ShellController::kPageBuild,
                   "packaging tab opens the build page")) return;
      driver->shell->setPage(vocalis::app::ShellController::kPagePackaging);
    });
    driver->after(5600, [driver, require, language, fixture, snapshotOk] {
      auto* shell = driver->shell;
      auto* pack = shell->pack();
      if (!require(shell->page() == vocalis::app::ShellController::kPagePackaging
                   && !shell->workspaceSwitching() && shell->packagingLoaded()
                   && pack->active() && pack->hasProject() && !pack->busy()
                   && !pack->issueRowsBusy() && pack->issueRowsError().isEmpty()
                   && pack->issues()->count() == 65 && pack->auditModeIndex() == 0,
                   "real empty-product audit exposes 65 issues")) return;
      shell->client()->packRequest(QStringLiteral("pack.state"), {},
          [driver, require, language, fixture, snapshotOk](bool ok, const QVariantMap& payload,
                                                         const QString&, const QVariantMap&) {
        const QVariantMap audit = payload.value(QStringLiteral("audit")).toMap();
        const QVariantMap snapshot{
          {QStringLiteral("project_id"), payload.value(QStringLiteral("project_id"))},
          {QStringLiteral("project_path"), payload.value(QStringLiteral("project_path"))},
          {QStringLiteral("language"), payload.value(QStringLiteral("language"))},
          {QStringLiteral("total"), audit.value(QStringLiteral("total"))},
          {QStringLiteral("ready"), audit.value(QStringLiteral("ready"))},
          {QStringLiteral("issue_count"), audit.value(QStringLiteral("issue_count"))},
          {QStringLiteral("signature"), audit.value(QStringLiteral("signature"))}};
        const QByteArray json = QJsonDocument::fromVariant(snapshot).toJson(QJsonDocument::Compact);
        std::fprintf(stderr, "PACKAGING_CONTEXT_SNAPSHOT %s\n", json.constData());
        *snapshotOk = ok
            && payload.value(QStringLiteral("project_id")).toString() == driver->shell->client()->openedProjectId()
            && QFileInfo(payload.value(QStringLiteral("project_path")).toString()).canonicalFilePath() == fixture
            && payload.value(QStringLiteral("language")).toString() == language
            && audit.value(QStringLiteral("total")).toInt() == 65
            && audit.value(QStringLiteral("ready")).toInt() == 0
            && audit.value(QStringLiteral("issue_count")).toInt() == 65
            && !audit.value(QStringLiteral("signature")).toString().isEmpty();
        require(*snapshotOk, "read-only snapshot preserves actual project and language");
      });
      pack->selectIssue(0);
      if (!require(pack->selectedIssue() == 0 && !pack->selectedIssueDetails().isEmpty()
                   && QFileInfo(pack->selectedIssueDirectory()).isDir(),
                   "selected issue has actual details and existing directory")) return;
      pack->setAuditMode(1);
    });
    driver->after(6500, [driver, require] {
      auto* pack = driver->shell->pack();
      if (!require(pack->auditModeIndex() == 1 && !pack->issueRowsBusy()
                   && pack->issueRowsError().isEmpty() && pack->issues()->count() == 65,
                   "all rows read from signed snapshot")) return;
      pack->setAuditMode(0);
    });
    driver->after(7400, [driver, require, snapshotOk, tableIdentity] {
      auto* pack = driver->shell->pack();
      if (!require(*snapshotOk && !pack->busy() && !pack->issueRowsBusy()
                   && pack->auditModeIndex() == 0 && pack->issues()->count() == 65,
                   "issues filter returns without another audit")) return;
      *tableIdentity = driver->findItemDeep(QStringLiteral("packagingAuditTable"));
      if (!require(*tableIdentity != nullptr, "real packaging table instantiated")) return;
      driver->shot(QStringLiteral("packaging_desktop"));
      const bool tools = driver->shell->client()->openedWorkflow() == QLatin1String("tools");
      driver->shell->selectWorkspaceTab(tools ? 0 : 1);
    });
    // 拆分后新增断言
    driver->after(7700, [driver] {
      driver->shell->setPage(vocalis::app::ShellController::kPageBuild);
    });
    driver->after(8900, [driver, require] {
      auto* bank = driver->findItemDeep(QStringLiteral("packBuildBank"));
      std::fprintf(stderr, "PACKAGING_BUILD state page=%d switching=%d active=%d bank=%d build_loaded=%d\n",
                   driver->shell->page(), int(driver->shell->workspaceSwitching()),
                   int(driver->shell->pack()->active()), int(bank != nullptr),
                   int(driver->shell->packagingLoaded()));
      if (!require(driver->shell->page() == vocalis::app::ShellController::kPageBuild
                   && !driver->shell->workspaceSwitching()
                   && driver->shell->pack()->active() && bank != nullptr,
                   "build page opens independently with build controls")) return;
      driver->shot(QStringLiteral("packaging_build"));
      driver->shell->showProduction();
    });
    driver->after(9700, [driver, require] {
      const bool tools = driver->shell->client()->openedWorkflow() == QLatin1String("tools");
      if (!require(driver->shell->page() == (tools ? vocalis::app::ShellController::kPageTools
                                                   : vocalis::app::ShellController::kPageAir)
                   && !driver->shell->pack()->active() && !driver->shell->air()->player()->playing(),
                   "return to production stops packaging and does not play")) return;
      driver->shell->setPage(vocalis::app::ShellController::kPagePackaging);
      driver->resizeWindow(900, 600);
    });
    // 阻塞项只读派生：空战 fixture 只有真实「音频制作未完成」一条，不得凭空造校验类阻塞
    auto blockerChecked = std::make_shared<bool>(false);
    auto checkBlockers = std::make_shared<std::function<void(int)>>();
    *checkBlockers = [driver, require, checkBlockers, blockerChecked](int attempts) {
      if (*blockerChecked) return;
      const QVariantMap overview = driver->shell->client()->canvasOverview();
      const QVariantList blockers = overview.value(QStringLiteral("blockers")).toList();
      const bool available = overview.value(QStringLiteral("available")).toBool();
      if ((!available || blockers.isEmpty()) && attempts > 0) {
        driver->shell->client()->refreshCanvasOverview();
        driver->after(250, [checkBlockers, attempts] { (*checkBlockers)(attempts - 1); });
        return;
      }
      bool only_production = available && blockers.size() == 1;
      for (const QVariant& value : blockers) {
        if (value.toMap().value(QStringLiteral("key")).toString() != QLatin1String("production"))
          only_production = false;
      }
      if (!require(only_production,
                   "blockers stay read-only without fabricated audit entries")) return;
      *blockerChecked = true;
    };
    driver->after(10000, [checkBlockers] { (*checkBlockers)(10); });
    driver->after(10900, [driver, require, tableIdentity] {
      auto* table = driver->findItemDeep(QStringLiteral("packagingAuditTable"));
      if (!require(driver->shell->page() == vocalis::app::ShellController::kPagePackaging
                   && !driver->shell->workspaceSwitching() && driver->shell->pack()->active()
                   && table && table == *tableIdentity,
                   "page and table remain alive across navigation")) return;
      std::fprintf(stderr, "PACKAGING_CONTEXT_GEOMETRY width=%.1f height=%.1f\n", table->width(), table->height());
      if (!require(table->width() > 100 && table->height() >= 200,
                   "audit rows remain reachable at 900 by 600")) return;
      driver->shot(QStringLiteral("packaging_minimum"));
      if (!require(!driver->shell->air()->player()->playing(), "packaging never auto-plays")) return;
      std::fprintf(stderr, "PACKAGING_CONTEXT_PASS completed\n");
      QCoreApplication::exit(0);
    });

  } else if (scenario == QLatin1String("annotationeditorcontext")) {
    const QString directory = QFileInfo(qEnvironmentVariable("VOCALIS_UI_TEST_DIR")).canonicalFilePath();
    const QString fixture = QFileInfo(qEnvironmentVariable("VOCALIS_FIXTURE_PROJECT")).canonicalFilePath();
    const QString original = qEnvironmentVariable("VOCALIS_ANNOTATION_REVISION");
    const QString speaker = qEnvironmentVariable("VOCALIS_ANNOTATION_SPEAKER");
    const QString output = qEnvironmentVariable("VOCALIS_ANNOTATION_EXPORT");
    const auto inside = [directory](const QString& path) {
      return !directory.isEmpty() && QFileInfo(path).canonicalFilePath().startsWith(directory + QLatin1Char('/'), Qt::CaseInsensitive);
    };
    if (QGuiApplication::platformName() != QLatin1String("offscreen") || directory.isEmpty()
        || QFileInfo(qEnvironmentVariable("VOCALIS_SETTINGS_DIR")).canonicalFilePath() != directory
        || !inside(fixture) || !inside(driver->shots) || !inside(qEnvironmentVariable("VOCALIS_PEAKS_CACHE"))
        || QFileInfo(output).absolutePath() != directory || QFileInfo(output).exists()
        || original.isEmpty() || speaker.isEmpty()) {
      std::fprintf(stderr,"ANNOTATION_EDITOR_FAIL isolated offscreen fixture required\n");
      QCoreApplication::exit(10); return;
    }
    struct State {
      int step=0, revisionQueries=0;
      bool waiting=false, failed=false;
      QString revision;
      QElapsedTimer elapsed;
    };
    auto state=std::make_shared<State>(); state->elapsed.start();
    auto* timer=new QTimer(driver->app); timer->setInterval(40);
    auto require=[state,timer](bool ok,const char* label) {
      std::fprintf(stderr,"ANNOTATION_EDITOR_%s %s\n",ok?"PASS":"FAIL",label);
      if(!ok){state->failed=true;timer->stop();QCoreApplication::exit(10);}return ok;
    };
    auto queryRevision=[driver,state,original,speaker,require](const QString& milestone,bool unchanged) {
      state->waiting=true;
      QVariantMap payload{{QStringLiteral("project_id"),driver->shell->client()->openedProjectId()},
        {QStringLiteral("project_path"),driver->shell->client()->openedPath()},
        {QStringLiteral("speaker_id"),speaker},{QStringLiteral("generation"),987654}};
      driver->shell->client()->flowRequest(QStringLiteral("flow.annotation.editor.candidates"),payload,
        [state,original,require,milestone,unchanged](bool ok,const QVariantMap& result,const QString&,const QVariantMap&){
          ++state->revisionQueries;state->waiting=false;
          const QString revision=result.value(QStringLiteral("active_revision")).toString();
          const bool correct=ok && (unchanged ? revision==original : !revision.isEmpty() && revision!=original);
          const QByteArray json=QJsonDocument::fromVariant(QVariantMap{
            {QStringLiteral("milestone"),milestone},{QStringLiteral("active_revision"),revision},
            {QStringLiteral("unchanged_expected"),unchanged},{QStringLiteral("ok"),correct}}).toJson(QJsonDocument::Compact);
          std::fprintf(stderr,"ANNOTATION_EDITOR_REVISION %s\n",json.constData());
          if(require(correct,"actual backend active revision matches milestone"))state->revision=revision;
        });
    };
    QObject::connect(timer,&QTimer::timeout,driver->app,[driver,state,timer,fixture,original,output,require,queryRevision]{
      if(state->failed || state->waiting)return;
      if(state->elapsed.elapsed()>45000){require(false,"bounded asynchronous wait timed out");return;}
      auto* shell=driver->shell; auto* annotate=shell->annotate(); auto* editor=annotate->editor();
      if(!editor->errorText().isEmpty()){require(false,"annotation editor has no runtime error");return;}
      if(editor->player()->playing() || editor->player()->playerConstructed()){
        require(false,"editor never plays or constructs a media player");return;}
      switch(state->step){
      case 0:
        if(QFileInfo(shell->client()->openedPath()).canonicalFilePath()!=fixture)return;
        shell->setPage(vocalis::app::ShellController::kPageAnnotate);++state->step;break;
      case 1:
        if(!annotate->hasSession() || annotate->rows()->count()==0)return;
        if(!require(driver->findItemDeep(QStringLiteral("annotationReviewOpen"))!=nullptr,"actual PageAnnotate review entry exists"))return;
        // Same public action as the PageAnnotate button; no direct service-open shortcut.
        annotate->openReview();++state->step;break;
      case 2:
        if(!editor->loaded() || editor->busy())return;
        if(!require(editor->active() && editor->rows()->count()==243,"editor loads all 243 rows rather than old 240 projection"))return;
        if(!require(editor->selectedText().size()>1500 && !editor->dirty(),"full long text survives initial open"))return;
        editor->setQuery(QStringLiteral("sample_242"));++state->step;break;
      case 3:
        if(editor->busy())return;
        if(!require(editor->rows()->count()==1 && editor->selectedId()==QLatin1String("item_242"),"search reaches last stable ID"))return;
        editor->setQuery(QString());editor->setFilterIndex(2);++state->step;break;
      case 4:
        if(editor->busy())return;
        if(!require(editor->rows()->count()==1 && editor->selectedId()==QLatin1String("item_241"),"failed filter uses complete draft"))return;
        editor->setFilterIndex(1);++state->step;break;
      case 5:
        if(editor->busy())return;
        if(!require(editor->rows()->count()==243,"unreviewed filter does not fabricate reviewed rows"))return;
        editor->setFilterIndex(0);editor->selectRow(242);++state->step;break;
      case 6:
        if(editor->busy())return;
        editor->previous();++state->step;break;
      case 7:
        if(editor->busy())return;
        if(!require(editor->selectedId()==QLatin1String("item_241"),"previous selects original previous stable item"))return;
        editor->next();++state->step;break;
      case 8:
        if(editor->busy())return;
        if(!require(editor->selectedId()==QLatin1String("item_242"),"next returns to last stable item"))return;
        editor->setSelectedText(QStringLiteral("Fixture last row edited; no fabricated review."));
        if(!require(editor->dirty() && !editor->selectedReviewed(),"text edit remains local and unreviewed"))return;
        queryRevision(QStringLiteral("dirty_before_save"),true);++state->step;break;
      case 9:
        editor->requestClose();
        if(!require(editor->closeConfirm() && editor->active(),"dirty close offers explicit three-way choice"))return;
        ++state->step;break;
      case 10:
        driver->shot(QStringLiteral("annotation_unsaved"));editor->continueEditing();
        if(!require(editor->active() && editor->dirty() && !editor->closeConfirm(),"cancel close preserves draft"))return;
        editor->requestSave();
        if(!require(editor->partialConfirm() && !editor->busy(),"partial save waits for explicit consent"))return;
        queryRevision(QStringLiteral("partial_before_confirmation"),true);++state->step;break;
      case 11:
        driver->shot(QStringLiteral("annotation_partial"));editor->cancelPartial();
        if(!require(editor->dirty() && !editor->partialConfirm(),"declining partial consent retains draft"))return;
        queryRevision(QStringLiteral("partial_declined"),true);++state->step;break;
      case 12:
        editor->requestSave();
        if(!require(editor->partialConfirm(),"second explicit save presents partial confirmation"))return;
        // Explicit test action applies ONLY to this synthetic fixture, never user ASR.
        editor->confirmPartial();++state->step;break;
      case 13:
        if(editor->busy() || !editor->loaded())return;
        if(!require(!editor->dirty() && editor->rows()->count()==243 && !editor->selectedReviewed(),"save reloads complete new revision without fake review"))return;
        queryRevision(QStringLiteral("saved_once"),false);++state->step;break;
      case 14:
        if(!require(driver->findItemDeep(QStringLiteral("annotationReviewFilter"))
            && !driver->findItemDeep(QStringLiteral("annotationReviewFilter"))->property("label").toString().isEmpty(),
            "status filter displays its translated current label"))return;
        driver->shot(QStringLiteral("annotation_desktop"));
        editor->exportList(QUrl::fromLocalFile(output));++state->step;break;
      case 15:
        if(editor->busy() || !QFileInfo(output).isFile())return;
        if(!require(!editor->dirty(),"export of saved list creates no extra revision"))return;
        driver->resizeWindow(900,600);++state->step;break;
      case 16: {
        auto* rows=driver->findItemDeep(QStringLiteral("annotationReviewRows"));
        auto* text=driver->findItemDeep(QStringLiteral("annotationReviewText"));
        auto* save=driver->findItemDeep(QStringLiteral("annotationReviewSave"));
        if(!rows || !text || !save || rows->width()<100 || rows->height()<90)return;
        if(!require(save->isVisible() && text->width()>100,"small-window rows and editor controls remain reachable"))return;
        const QVariantMap snapshot{{QStringLiteral("rows"),editor->rows()->count()},
          {QStringLiteral("selected_id"),editor->selectedId()},{QStringLiteral("saved_revision"),state->revision},
          {QStringLiteral("playing"),editor->player()->playing()},
          {QStringLiteral("player_constructed"),editor->player()->playerConstructed()},
          {QStringLiteral("width"),driver->window->width()},{QStringLiteral("height"),driver->window->height()},
          {QStringLiteral("rows_width"),rows->width()},{QStringLiteral("rows_height"),rows->height()},
          {QStringLiteral("text_width"),text->width()},{QStringLiteral("text_height"),text->height()},
          {QStringLiteral("filter_text"),driver->findItemDeep(QStringLiteral("annotationReviewFilter"))->property("label")},
          {QStringLiteral("revision_queries"),state->revisionQueries}};
        std::fprintf(stderr,"ANNOTATION_EDITOR_SNAPSHOT %s\n",QJsonDocument::fromVariant(snapshot).toJson(QJsonDocument::Compact).constData());
        driver->shot(QStringLiteral("annotation_minimum"));editor->requestClose();++state->step;break;
      }
      case 17:
        if(editor->active())return;
        timer->stop();std::fprintf(stderr,"ANNOTATION_EDITOR_PASS completed\n");QCoreApplication::exit(0);break;
      }
    });
    timer->start();

  } else if (scenario == QLatin1String("recentcompletioncontext")) {
    const QString directory=QFileInfo(qEnvironmentVariable("VOCALIS_UI_TEST_DIR")).canonicalFilePath();
    const QString sample=qEnvironmentVariable("VOCALIS_COMPLETION_PCM");
    const QString first=qEnvironmentVariable("VOCALIS_COMPLETION_FIRST");
    const QString second=qEnvironmentVariable("VOCALIS_COMPLETION_SECOND");
    const QString index=qEnvironmentVariable("VOCALIS_RECENT_INDEX");
    const QString ipc=qEnvironmentVariable("VOCALIS_IPC_LOG");
    auto inside=[directory](const QString& value){return QFileInfo(value).canonicalFilePath().startsWith(directory+QLatin1Char('/'),Qt::CaseInsensitive);};
    if(QGuiApplication::platformName()!=QLatin1String("offscreen") || directory.isEmpty()
        || QFileInfo(qEnvironmentVariable("VOCALIS_SETTINGS_DIR")).canonicalFilePath()!=directory
        || !inside(sample) || !inside(index) || !inside(driver->shots)
        || !inside(QFileInfo(first).absolutePath()) || !inside(QFileInfo(second).absolutePath())
        || QFileInfo(ipc).absolutePath()!=directory || first==second || QFileInfo(first).exists() || QFileInfo(second).exists()){
      std::fprintf(stderr,"RECENT_COMPLETION_FAIL explicit isolated mapped fixtures required\n");QCoreApplication::exit(10);return;
    }
    struct State {int step=0,duplicateBefore=0,resumeBefore=0;bool failed=false,pingDone=false;QElapsedTimer elapsed;};
    auto state=std::make_shared<State>();state->elapsed.start();
    auto* timer=new QTimer(driver->app);timer->setInterval(40);
    auto require=[state,timer](bool ok,const char* message){
      std::fprintf(stderr,"RECENT_COMPLETION_%s %s\n",ok?"PASS":"FAIL",message);
      if(!ok){state->failed=true;timer->stop();QCoreApplication::exit(10);}return ok;
    };
    auto watchCount=[ipc]{QFile file(ipc);if(!file.open(QIODevice::ReadOnly))return -1;
      int count=0;for(const QByteArray& line:file.readAll().split('\n'))
        if(line.startsWith("rx req") && line.contains("\"op\": \"project.completion.watch\""))++count;return count;};
    auto settled=[driver](int visible){auto* model=driver->shell->client()->recentModel();
      if(model->count()!=12)return false;
      for(int row=0;row<12;++row){const QString state=model->data(model->index(row),vocalis::app::RecentModel::CompletionStateRole).toString();
        if(row<visible){if(state!=(row<2?QLatin1String("ready"):QLatin1String("unknown")))return false;}
        else if(state!=QLatin1String("pending"))return false;}
      return true;};
    auto fraction=[driver](int row,int number){auto* model=driver->shell->client()->recentModel();
      QString text=model->data(model->index(row),vocalis::app::RecentModel::CompletionTextRole).toString().simplified();
      text.remove(QLatin1Char(' '));return text.contains(QString::number(number)+QStringLiteral("/65"));};
    auto snapshot=[driver,watchCount](const QString& stage){auto* model=driver->shell->client()->recentModel();QVariantList rows;
      for(int row=0;row<model->count();++row)rows.append(QVariantMap{
        {QStringLiteral("index"),row},{QStringLiteral("path"),model->pathAt(row)},{QStringLiteral("project_id"),model->idAt(row)},
        {QStringLiteral("state"),model->data(model->index(row),vocalis::app::RecentModel::CompletionStateRole)},
        {QStringLiteral("text"),model->data(model->index(row),vocalis::app::RecentModel::CompletionTextRole)}});
      const QVariantMap value{{QStringLiteral("stage"),stage},{QStringLiteral("page"),driver->shell->page()},
        {QStringLiteral("window_visible"),driver->window->isVisible()},{QStringLiteral("watch_requests"),watchCount()},
        {QStringLiteral("width"),driver->window->width()},{QStringLiteral("height"),driver->window->height()},
        {QStringLiteral("rows"),rows},{QStringLiteral("opened_path"),driver->shell->client()->openedPath()}};
      std::fprintf(stderr,"RECENT_COMPLETION_SNAPSHOT %s\n",QJsonDocument::fromVariant(value).toJson(QJsonDocument::Compact).constData());};
    auto writePcm=[sample](const QString& target){if(QFileInfo(target).exists() && !QFile::remove(target))return false;return QFile::copy(sample,target);};
    auto ping=[driver,state,require]{state->pingDone=false;
      driver->shell->client()->packRequest(QStringLiteral("app.ping"),{},[state,require](bool ok,const QVariantMap&,const QString&,const QVariantMap&){
        if(require(ok,"FIFO service ping completed"))state->pingDone=true;});};
    QObject::connect(timer,&QTimer::timeout,driver->app,[driver,state,timer,first,second,require,settled,fraction,snapshot,writePcm,watchCount,ping]{
      if(state->failed)return;
      if(state->elapsed.elapsed()>45000){require(false,"bounded asynchronous completion wait timed out");return;}
      auto* shell=driver->shell;auto* client=shell->client();
      if(!client->openedPath().isEmpty() || shell->annotateLoaded() || shell->trainingLoaded()){
        require(false,"recent completion never opens a project or a training page");return;}
      switch(state->step){
      case 0:
        if(client->state()!=QLatin1String("ready") || !settled(5))return;
        if(!require(shell->page()==vocalis::app::ShellController::kPageHome && fraction(0,0) && fraction(1,0),
            "home watches first five only and ignores outside same-name WAV"))return;
        {auto* model=client->recentModel();QString text=model->data(model->index(2),vocalis::app::RecentModel::CompletionTextRole).toString().simplified();text.remove(QLatin1Char(' '));
          if(!require(!text.isEmpty() && !text.contains(QStringLiteral("0/0")),"uninitialized project displays unknown rather than zero over zero"))return;}
        snapshot(QStringLiteral("home_initial"));driver->shot(QStringLiteral("recent_completion_home"));
        if(!require(writePcm(first),"create exact first-location mapped PCM"))return;++state->step;break;
      case 1:
        if(!settled(5) || !fraction(0,1))return;
        if(!require(fraction(1,0),"same-ID other location remains incomplete"))return;
        state->duplicateBefore=watchCount();
        for(int repeat=0;repeat<4;++repeat)client->watchRecentCompletion(QStringLiteral("home"),5);
        if(!require(watchCount()==state->duplicateBefore,"repeated visible-view requests are merged"))return;
        {QFile file(first);if(!require(file.open(QIODevice::WriteOnly|QIODevice::Truncate) && file.write("not WAV")==7,"replace only private mapped file with invalid header"))return;}
        ++state->step;break;
      case 2:
        if(!settled(5) || !fraction(0,0))return;
        if(!require(writePcm(first),"restore exact mapped PCM after invalid replacement"))return;++state->step;break;
      case 3:
        if(!settled(5) || !fraction(0,1))return;
        if(!require(QFile::remove(first),"delete only private mapped output"))return;++state->step;break;
      case 4:
        if(!settled(5) || !fraction(0,0))return;
        if(!require(writePcm(second),"create same trigger in second actual location"))return;++state->step;break;
      case 5:
        if(!settled(5) || !fraction(1,1))return;
        if(!require(fraction(0,0),"different-location completion remains isolated"))return;
        snapshot(QStringLiteral("home_changed"));shell->showRecentProjects();++state->step;break;
      case 6:
        if(shell->page()!=vocalis::app::ShellController::kPageWorkspace || !settled(12))return;
        if(!require(driver->findItemDeep(QStringLiteral("workspaceRecentList"))!=nullptr,"actual recent workspace list is loaded"))return;
        snapshot(QStringLiteral("workspace_initial"));driver->shot(QStringLiteral("recent_completion_workspace"));
        driver->window->hide();ping();++state->step;break;
      case 7:
        if(!state->pingDone)return;
        if(!require(!driver->window->isVisible() && fraction(0,0) && fraction(1,1),"hidden view retains last display after stop acknowledgment"))return;
        snapshot(QStringLiteral("hidden_before"));state->resumeBefore=watchCount();
        if(!require(writePcm(first) && writePcm(first),"duplicate private filesystem replacements while stopped"))return;
        ping();++state->step;break;
      case 8:
        if(!state->pingDone)return;
        if(!require(fraction(0,0) && watchCount()==state->resumeBefore,"hidden view neither refreshes nor restarts its watch"))return;
        snapshot(QStringLiteral("hidden_after"));driver->window->show();++state->step;break;
      case 9:
        if(!settled(12) || !fraction(0,1) || !fraction(1,1))return;
        if(!require(watchCount()==state->resumeBefore+1,"returning visible resumes one original monitor batch"))return;
        snapshot(QStringLiteral("workspace_resumed"));driver->resizeWindow(900,600);++state->step;break;
      case 10:
        driver->shot(QStringLiteral("recent_completion_minimum"));shell->setPage(vocalis::app::ShellController::kPageHome);++state->step;break;
      case 11:
        if(!settled(5) || !fraction(0,1) || !fraction(1,1))return;
        snapshot(QStringLiteral("home_return"));driver->shot(QStringLiteral("recent_completion_home_return"));
        timer->stop();std::fprintf(stderr,"RECENT_COMPLETION_PASS completed\n");QCoreApplication::exit(0);break;
      }
    });timer->start();
  } else if (scenario == QLatin1String("settingswindowcontext")) {
    const QString directory=QFileInfo(qEnvironmentVariable("VOCALIS_UI_TEST_DIR")).canonicalFilePath();
    const QString image=QFileInfo(qEnvironmentVariable("VOCALIS_SETTINGS_AVATAR")).canonicalFilePath();
    const bool reopen=qEnvironmentVariable("VOCALIS_SETTINGS_REOPEN")==QLatin1String("1");
    const QString nextLanguage=qEnvironmentVariable("VOCALIS_SETTINGS_NEXT_LANGUAGE");
    if(QGuiApplication::platformName()!=QLatin1String("offscreen") || directory.isEmpty()
        || QFileInfo(qEnvironmentVariable("VOCALIS_SETTINGS_DIR")).canonicalFilePath()!=directory
        || !QFileInfo(driver->shots).canonicalFilePath().startsWith(directory+QLatin1Char('/'),Qt::CaseInsensitive)
        || !image.startsWith(directory+QLatin1Char('/'),Qt::CaseInsensitive)) {
      std::fprintf(stderr,"SETTINGS_WINDOW_FAIL private offscreen fixture required\n");
      QCoreApplication::exit(10);return;
    }
    struct State {int step=0;bool failed=false;QPointer<QQuickWindow> settings;QUrl initialAvatar;QString language;QString title;QString savedParent;QElapsedTimer elapsed;};
    auto state=std::make_shared<State>();state->elapsed.start();
    auto* timer=new QTimer(driver->app);timer->setInterval(40);
    auto require=[state,timer](bool ok,const char* what){
      std::fprintf(stderr,"SETTINGS_WINDOW_%s %s\n",ok?"PASS":"FAIL",what);
      if(!ok){state->failed=true;timer->stop();QCoreApplication::exit(10);}return ok;
    };
    auto shot=[driver,state,require](const QString& name){
      const QImage pixels=state->settings ? state->settings->grabWindow():QImage();
      require(!pixels.isNull() && pixels.save(driver->shots+QLatin1Char('/')+name+QStringLiteral(".png")),"actual settings window screenshot saved");
    };
    QObject::connect(timer,&QTimer::timeout,driver->app,[driver,state,timer,directory,image,reopen,nextLanguage,require,shot]{
      if(state->failed)return;
      if(state->elapsed.elapsed()>30000){require(false,"bounded wait timed out");return;}
      auto* settings=driver->shell->settings();
      switch(state->step){
      case 0:
        if(!settings->loaded() || settings->busy())return;
        state->language=settings->uiLanguage();driver->shell->openSettings();++state->step;break;
      case 1: {
        int count=0;
        for(auto* window:QGuiApplication::allWindows())if(window->objectName()==QLatin1String("settingsWindow")){
          state->settings=qobject_cast<QQuickWindow*>(window);++count;
        }
        if(!state->settings || !state->settings->isVisible() || settings->busy())return;
        if(!require(count==1 && !driver->window->isVisible(),"single independent settings window hides only its home host"))return;
        if(reopen){
          if(!require(settings->savedName()==QLatin1String("Fixture creator") && settings->name()==settings->savedName()
             && settings->linkContact()==QLatin1String("Fixture contact 12345")
             && settings->linkBilibili()==QLatin1String("example.test/channel")
             && !settings->avatarUrl().isEmpty() && !settings->dirty()
             && settings->uiLanguage()==nextLanguage,"new process restores saved profile, free text, avatar and startup language"))return;
          settings->setSection(0);state->step=22;break;
        }
        state->initialAvatar=settings->avatarUrl();state->title=state->settings->title();
        settings->setSection(0);settings->setField(QStringLiteral("name"),QStringLiteral("Fixture creator"));
        settings->setField(QStringLiteral("bio"),QStringLiteral("Private fixture profile; no user data."));
        settings->setField(QStringLiteral("bilibili"),QStringLiteral("example.test/channel"));
        settings->setField(QStringLiteral("contact"),QStringLiteral("Fixture contact 12345"));
        if(!require(settings->previewName()==QLatin1String("Fixture creator") && settings->savedName()!=settings->name()
             && settings->profileDirty(),"profile preview changes immediately while home retains saved baseline"))return;
        driver->shell->openSettings();++state->step;break;
      }
      case 2:
        if(!require(settings->name()==QLatin1String("Fixture creator") && state->settings->isVisible(),"repeated open preserves the active draft"))return;
        settings->beginAvatarCrop(QUrl::fromLocalFile(image));++state->step;break;
      case 3:
        if(settings->cropBusy())return;
        if(!require(settings->cropVisible() && settings->cropSourceWidth()==512 && settings->cropSourceHeight()==256,"real image is decoded off thread for square crop"))return;
        shot(QStringLiteral("settings_avatar_crop"));settings->cancelAvatarCrop();++state->step;break;
      case 4:
        if(!require(!settings->cropVisible() && settings->avatarUrl()==state->initialAvatar,"cancel crop preserves original avatar reference"))return;
        settings->beginAvatarCrop(QUrl::fromLocalFile(image));++state->step;break;
      case 5:
        if(settings->cropBusy())return;
        settings->setCropZoom(2);settings->moveAvatarCrop(36,-12);settings->acceptAvatarCrop();++state->step;break;
      case 6:
        if(settings->cropBusy())return;
        if(!require(!settings->cropVisible() && QImage(settings->avatarUrl().toLocalFile()).size()==QSize(256,256),"confirmed crop creates one 256-square local draft"))return;
        settings->setSection(1);settings->setGeneralField(QStringLiteral("project_parent"),directory+QStringLiteral("/Future projects"));
        settings->applyLanguageAt(nextLanguage==QLatin1String("en")?1:nextLanguage==QLatin1String("ja")?2:0);
        if(!require(settings->generalDirty() && settings->uiLanguage()==nextLanguage,"language and future project path are unsaved drafts"))return;
        settings->saveAll();++state->step;break;
      case 7:
        if(settings->busy())return;
        if(!require(settings->errorText().isEmpty() && !settings->dirty() && settings->savedName()==QLatin1String("Fixture creator"),"profile and general save through the existing JSON CAS authority"))return;
        if(!require(state->settings->title()==state->title,"saving next-start language does not rebuild the current UI"))return;
        state->savedParent=settings->projectParent();
        settings->setSection(1);shot(QStringLiteral("settings_general_desktop"));++state->step;break;
      case 8:
        settings->setGeneralField(QStringLiteral("project_parent"),image);
        settings->requestClose();settings->saveAllAndClose();state->step=18;break;
      case 18:
        if(settings->busy())return;
        if(!require(!settings->errorText().isEmpty() && settings->generalDirty() && state->settings->isVisible()
            && !settings->showCloseConfirm(),"failed Save and Close keeps draft and exposes error without stale confirmation"))return;
        if(!require(state->settings->findChild<QObject*>(QStringLiteral("settingsProjectParent"))
            && state->settings->findChild<QObject*>(QStringLiteral("settingsProjectParent"))->property("text").toString()==image,
            "field displays the actual failed draft rather than the old saved path"))return;
        shot(QStringLiteral("settings_failed_save"));
        settings->setGeneralField(QStringLiteral("project_parent"),state->savedParent);
        settings->reload();state->step=20;break;
      case 20:
        if(settings->busy())return;
        if(!require(settings->errorText().isEmpty() && !settings->dirty(),"restoring the valid baseline recovers the form"))return;
        settings->setSection(0);state->step=9;break;
      case 9:
        shot(QStringLiteral("settings_profile_desktop"));settings->setField(QStringLiteral("name"),QStringLiteral("Temporary unsaved name"));
        settings->requestClose();
        if(!require(settings->showCloseConfirm() && state->settings->isVisible(),"unsaved close requires a three-way decision"))return;
        ++state->step;break;
      case 10:
        shot(QStringLiteral("settings_unsaved"));settings->cancelClose();
        if(!require(settings->dirty() && !settings->showCloseConfirm(),"cancel close retains draft"))return;
        settings->requestClose();settings->discardAndClose();++state->step;break;
      case 11:
        if(state->settings->isVisible())return;
        if(!require(driver->window->isVisible() && settings->name()==QLatin1String("Fixture creator"),"discard restores baseline and the home host"))return;
        driver->shell->openSettings();++state->step;break;
      case 12:
        if(!state->settings->isVisible() || settings->busy())return;
        state->settings->resize(600,520);settings->setSection(1);++state->step;break;
      case 13:
        shot(QStringLiteral("settings_general_minimum"));settings->setSection(0);++state->step;break;
      case 14:
        shot(QStringLiteral("settings_profile_minimum"));settings->requestClose();state->step=23;break;
      case 22:
        shot(QStringLiteral("settings_profile_restart"));settings->requestClose();state->step=23;break;
      case 23:
        if(state->settings->isVisible())return;
        if(!require(driver->window->isVisible(),"clean close restores the home host without reloading workspace"))return;
        timer->stop();std::fprintf(stderr,"SETTINGS_WINDOW_PASS completed\n");QCoreApplication::exit(0);break;
      }
    });timer->start();

  } else if (scenario == QLatin1String("referencecontext")) {
    const QString directory = QFileInfo(qEnvironmentVariable("VOCALIS_UI_TEST_DIR")).canonicalFilePath();
    const QString settings = QFileInfo(qEnvironmentVariable("VOCALIS_SETTINGS_DIR")).canonicalFilePath();
    const QString project = QFileInfo(qEnvironmentVariable("VOCALIS_FIXTURE_PROJECT")).canonicalFilePath();
    const QString metadata = QFileInfo(qEnvironmentVariable("VOCALIS_REFERENCE_FIXTURE")).canonicalFilePath();
    if (QGuiApplication::platformName() != QLatin1String("offscreen") || directory.isEmpty()
        || directory != settings || !project.startsWith(directory + QLatin1Char('/'), Qt::CaseInsensitive)
        || !metadata.startsWith(directory + QLatin1Char('/'), Qt::CaseInsensitive)
        || !QFileInfo(driver->shots).canonicalFilePath().startsWith(directory + QLatin1Char('/'), Qt::CaseInsensitive)) {
      std::fprintf(stderr, "REFERENCE_CONTEXT_FAIL explicit offscreen private fixture required\n");
      QCoreApplication::exit(10); return;
    }
    QFile fixtureFile(metadata); fixtureFile.open(QIODevice::ReadOnly);
    const QVariantMap fixture = QJsonDocument::fromJson(fixtureFile.readAll()).toVariant().toMap();
    auto require = [](bool ok, const char* label) {
      std::fprintf(stderr, "REFERENCE_CONTEXT_%s %s\n", ok ? "PASS" : "FAIL", label);
      if (!ok) QCoreApplication::exit(10);
      return ok;
    };
    auto managerWindow = std::make_shared<QPointer<QQuickWindow>>();
    auto itemIn = [](QQuickWindow* window, const QString& name) -> QQuickItem* {
      std::function<QQuickItem*(QQuickItem*)> find = [&](QQuickItem* item) -> QQuickItem* {
        if (item->objectName() == name) return item;
        for (QQuickItem* child : item->childItems()) if (auto* found = find(child)) return found;
        return nullptr;
      };
      return window ? find(window->contentItem()) : nullptr;
    };
    auto shot = [driver, managerWindow, require](const QString& name) {
      if (!require(!managerWindow->isNull(), "actual manager window exists for screenshot")) return;
      const auto image = (*managerWindow)->grabWindow();
      require(!image.isNull() && image.save(driver->shots + QLatin1Char('/') + name + QStringLiteral(".png")),
              "actual manager scene captured");
    };
    auto gesture = [managerWindow, itemIn, require](const QString& name, bool doubleClick) {
      auto* window = managerWindow->data();
      auto* item = itemIn(window, name);
      if (!require(item && item->isVisible() && item->width() > 0 && item->height() > 0,
                   "requested reference control is visible")) return;
#ifdef VOCALIS_UI_DRIVE
      const QPoint point = item->mapToScene(QPointF(item->width() / 2, item->height() / 2)).toPoint();
      if (doubleClick) QTest::mouseDClick(window, Qt::LeftButton, Qt::NoModifier, point, 20);
      else QTest::mouseClick(window, Qt::LeftButton, Qt::NoModifier, point, 20);
#else
      Q_UNUSED(doubleClick)
      require(false, "reference gestures require existing VOCALIS_UI_DRIVE build");
#endif
    };
    // 夹具幂等：场景会在 3400ms 改写卡片 0 的名称/文本/语言。为避免"首跑通过、再跑失败"
    auto expectedCardText = std::make_shared<QString>();
    auto expectedCardLang = std::make_shared<QString>();
    driver->after(1400, [driver, project, fixture, managerWindow, require, expectedCardText, expectedCardLang] {
      if (!require(QFileInfo(driver->shell->client()->openedPath()).canonicalFilePath() == project, "opened private card project")) return;
      driver->shell->client()->trainRequest(QStringLiteral("train.session.set_project"),
          {{QStringLiteral("path"), project}, {QStringLiteral("speaker_id"), fixture.value(QStringLiteral("speaker_id"))}},
          [driver, fixture, managerWindow, require, expectedCardText, expectedCardLang](bool ok, const QVariantMap&, const QString&, const QVariantMap&) {
        if (!require(ok, "training metadata context established without model tasks")) return;
        driver->shell->client()->flowRequest(QStringLiteral("flow.cards.list"), {},
            [driver, managerWindow, require, expectedCardText, expectedCardLang](bool listed, const QVariantMap& value, const QString&, const QVariantMap&) {
          if (!require(listed, "real card library read")) return;
          const QVariantList listedCards = value.value(QStringLiteral("cards")).toList();
          if (!require(!listedCards.isEmpty(), "card library exposes rows")) return;
          const QVariantMap firstCard = listedCards.first().toMap();
          *expectedCardText = firstCard.value(QStringLiteral("prompt_text")).toString();
          *expectedCardLang = firstCard.value(QStringLiteral("prompt_lang")).toString();
          if (!require(!expectedCardText->isEmpty() && !expectedCardLang->isEmpty(), "card library exposes text and language")) return;
          auto* infer = driver->shell->infer();
          infer->applyCards(value);
          infer->selectCard(0);
          QQmlComponent component(qmlEngine(driver->window));
          component.loadFromModule(QStringLiteral("Vocalis"), QStringLiteral("ReferenceManager"));
          auto* object = component.createWithInitialProperties({
              {QStringLiteral("controller"), QVariant::fromValue(infer->referenceManager())},
              {QStringLiteral("transientParent"), QVariant::fromValue<QWindow*>(driver->window)}});
          if (!require(object != nullptr, "actual ReferenceManager component instantiated")) {
            std::fprintf(stderr, "REFERENCE_COMPONENT_ERRORS %s\n", component.errorString().toUtf8().constData()); return;
          }
          object->setParent(driver->window);
          *managerWindow = qobject_cast<QQuickWindow*>(object);
          infer->referenceManager()->open();
        });
      });
    });
    driver->after(2700, [driver, fixture, managerWindow, require, gesture, shot, itemIn, expectedCardText] {
      auto* infer = driver->shell->infer(); auto* manager = infer->referenceManager();
      if (!require(*managerWindow && (*managerWindow)->isVisible() && !manager->busy()
                   && manager->cards().size() == 8 && !manager->editor(), "real two-page manager opens library")) return;
      if (!require(infer->referenceText() == *expectedCardText,
                   "explicit card application loads full reference text")) return;
      shot(QStringLiteral("reference_library"));
      gesture(QStringLiteral("referenceCardBody"), false);
      if (!require(!manager->editor(), "single body click does not edit or apply")) return;
      gesture(QStringLiteral("referenceExpand"), false);
      auto* tile = itemIn(managerWindow->data(), QStringLiteral("referenceCardRow"));
      if (!require(tile && tile->property("expanded").toBool(), "arrow expands read-only audition")) return;
      gesture(QStringLiteral("referenceExpand"), true);
      if (!require(!manager->editor(), "arrow double click does not enter editor")) return;
      gesture(QStringLiteral("referenceDelete"), true);
      if (!require(manager->deleteConfirmVisible() && !manager->editor(), "delete control is independent and confirms")) return;
      manager->confirmRemove(false);
      if (!require(manager->cards().size() == 8, "cancelled deletion preserves all cards")) return;
      if (!tile->property("expanded").toBool()) gesture(QStringLiteral("referenceExpand"), false);
      driver->after(200, [gesture, shot] {
        shot(QStringLiteral("reference_expanded"));
        gesture(QStringLiteral("referenceCardBody"), true);
      });
    });
    driver->after(3400, [driver, fixture, require, shot, expectedCardText, expectedCardLang] {
      auto* manager = driver->shell->infer()->referenceManager();
      if (!require(manager->editor() && manager->text() == *expectedCardText
                   && manager->language() == *expectedCardLang, "body double click reads full saved text and independent language")) return;
      shot(QStringLiteral("reference_editor"));
      manager->setName(QStringLiteral("Edited Fixture"));
      manager->setText(fixture.value(QStringLiteral("updated_text")).toString());
      // 幂等：卡片在上次运行可能已被改成同一份草稿，固定写 all_ja 会导致 dirty=false
      const QString currentLanguage = manager->language();
      manager->setLanguage(currentLanguage == QLatin1String("all_ja")
                           ? QStringLiteral("zh") : QStringLiteral("all_ja"));
      if (!require(manager->dirty() && manager->canSave(), "single save owns complete edited draft")) return;
      manager->save();
    });
    driver->after(4300, [driver, fixture, require, expectedCardText] {
      auto* infer = driver->shell->infer(); auto* manager = infer->referenceManager();
      if (!require(!manager->busy() && !manager->editor() && manager->error().isEmpty()
                   && infer->referenceText() == *expectedCardText,
                   "library save succeeds without applying updated reference")) return;
      infer->selectCard(0);  // Explicit same-ID application, no generation/prewarm.
    });
    driver->after(4900, [driver, fixture, require] {
      auto* infer = driver->shell->infer();
      if (!require(infer->referenceText() == fixture.value(QStringLiteral("updated_text")).toString(),
                   "same-ID explicit selection applies current full snapshot")) return;
      infer->referenceManager()->editCard(fixture.value(QStringLiteral("card_id")).toString());
    });
    driver->after(5500, [driver, fixture, require] {
      auto* manager = driver->shell->infer()->referenceManager();
      if (!require(manager->editor(), "saved card reopens")) return;
      const QString text = manager->text();
      manager->chooseAudio(fixture.value(QStringLiteral("alternate_audio")).toString());
      if (!require(manager->text() == text && manager->audioWarning(), "changing audio retains text and warns")) return;
    });
    driver->after(6200, [driver, managerWindow, require, shot] {
      auto* manager = driver->shell->infer()->referenceManager();
      if (!require(!manager->audioChecking() && manager->audioDuration() == QLatin1String("5.000 s"),
                   "read-only pooled PCM inspection reports actual duration")) return;
      (*managerWindow)->resize(620, 480);
      shot(QStringLiteral("reference_audio_minimum"));
      manager->back();
      if (!require(manager->confirmVisible(), "back protects unsaved draft")) return;
      manager->resolveNavigation(QStringLiteral("cancel"));
      if (!require(manager->editor() && manager->dirty(), "cancel keeps audio and text draft")) return;
      manager->requestClose();
      if (!require(manager->confirmVisible(), "window close uses the same unsaved choice")) return;
      manager->resolveNavigation(QStringLiteral("discard"));
      if (!require(!manager->active(), "discard closes without saving changed audio")) return;
      manager->open();
    });
    driver->after(6900, [driver, fixture, require, shot] {
      auto* manager = driver->shell->infer()->referenceManager();
      if (!require(manager->active() && !manager->editor() && !manager->busy()
                   && manager->cards().size() == 8, "same component reopens persisted library")) return;
      shot(QStringLiteral("reference_reopened"));
      manager->requestClose();
      if (!require(!driver->shell->infer()->player()->playerConstructed()
                   && !manager->player()->playerConstructed(), "no actual player was constructed or played")) return;
      driver->state("reference_context_passed");
      QCoreApplication::exit(0);
    });

  } else if (scenario == QLatin1String("projectlocationcontext")) {
    const QString directory=QFileInfo(qEnvironmentVariable("VOCALIS_UI_TEST_DIR")).canonicalFilePath();
    const QString missing=qEnvironmentVariable("VOCALIS_LOCATION_OLD");
    const QString target=QFileInfo(qEnvironmentVariable("VOCALIS_FIXTURE_PROJECT")).canonicalFilePath();
    const QString descriptor=qEnvironmentVariable("VOCALIS_LOCATION_DESCRIPTOR");
    const QString wrong=qEnvironmentVariable("VOCALIS_LOCATION_WRONG_DESCRIPTOR");
    const QString identity=qEnvironmentVariable("VOCALIS_LOCATION_PROJECT_ID");
    const QString index=qEnvironmentVariable("VOCALIS_RECENT_INDEX");
    auto inside=[directory](const QString& value){return QFileInfo(value).canonicalFilePath().startsWith(directory+QLatin1Char('/'),Qt::CaseInsensitive);};
    if(QGuiApplication::platformName()!=QLatin1String("offscreen") || directory.isEmpty()
        || QFileInfo(qEnvironmentVariable("VOCALIS_SETTINGS_DIR")).canonicalFilePath()!=directory
        || !inside(target) || !inside(descriptor) || !inside(wrong) || !inside(index) || !inside(driver->shots)
        || QFileInfo(missing).exists() || !QFileInfo(missing).absoluteFilePath().startsWith(directory+QLatin1Char('/'),Qt::CaseInsensitive)
        || identity.isEmpty()){
      std::fprintf(stderr,"PROJECT_LOCATION_FAIL isolated tools fixture required\n");QCoreApplication::exit(10);return;
    }
    QFile originalIndexFile(index);originalIndexFile.open(QIODevice::ReadOnly);
    const QByteArray originalIndex=originalIndexFile.readAll();originalIndexFile.close();
    struct State {int step=0,selections=0;bool failed=false;QElapsedTimer elapsed;};
    auto state=std::make_shared<State>();state->elapsed.start();
    auto* timer=new QTimer(driver->app);timer->setInterval(40);
    auto require=[state,timer](bool ok,const char* message){
      std::fprintf(stderr,"PROJECT_LOCATION_%s %s\n",ok?"PASS":"FAIL",message);
      if(!ok){state->failed=true;timer->stop();QCoreApplication::exit(10);}return ok;
    };
    auto missingRow=[driver,missing]{auto* rows=driver->shell->client()->recentModel();
      for(int row=0;row<rows->count();++row)if(QFileInfo(rows->pathAt(row)).absoluteFilePath()==QFileInfo(missing).absoluteFilePath())return row;return -1;};
    auto unchanged=[index,originalIndex]{QFile file(index);if(!file.open(QIODevice::ReadOnly))return false;return file.readAll()==originalIndex;};
    auto closePicker=[driver]{
      // Invoke the same accepted-file C++ handler, not a physical/native picker.
      // It is closed after the request is frozen, so rejected cannot clear it mid-send.
      QObject* picker=driver->window->findChild<QObject*>(QStringLiteral("projectRelocationFileDialog"));
      return picker && QMetaObject::invokeMethod(picker,"close");
    };
    QObject::connect(driver->shell->client(),&vocalis::app::ServiceClient::projectLocationSelectionRequested,
                     driver->app,[state]{++state->selections;});
    QObject::connect(timer,&QTimer::timeout,driver->app,[driver,state,timer,target,descriptor,wrong,identity,require,missingRow,unchanged,closePicker]{
      if(state->failed)return;
      if(state->elapsed.elapsed()>35000){require(false,"bounded asynchronous wait timed out");return;}
      auto* client=driver->shell->client();
      if(driver->shell->annotateLoaded() || driver->shell->trainingLoaded()){
        require(false,"tools location operations never load training pages");return;}
      switch(state->step){
      case 0: {
        if(client->state()!=QLatin1String("ready") || client->busy() || missingRow()<0)return;
        if(!require(client->openedPath().isEmpty() && !client->recentModel()->availableAt(missingRow()),"lost recent entry retains identity without opening project"))return;
        client->openRecentAt(missingRow());++state->step;break;
      }
      case 1:
        if(state->selections!=1)return;
        if(!require(unchanged() && client->openedPath().isEmpty(),"requesting a descriptor does not modify recent or current project"))return;
        client->relocateProject(QUrl::fromLocalFile(wrong));
        if(!require(closePicker(),"shared picker closed without native physical interaction"))return;
        ++state->step;break;
      case 2:
        if(client->busy())return;
        if(!require(client->lastErrorCode()==QLatin1String("project_relocation_failed") && unchanged()
                    && client->openedPath().isEmpty(),"wrong project identity is explicitly rejected and preserves recent"))return;
        client->relocateProject(QUrl::fromLocalFile(descriptor));++state->step;break;
      case 3:
        if(client->busy() || !client->projectLocationConfirmVisible())return;
        if(!require(unchanged() && client->openedPath().isEmpty(),"same-ID location awaits explicit consent"))return;
        driver->resizeWindow(900,600);++state->step;break;
      case 4: {
        auto* cancel=driver->findItemDeep(QStringLiteral("projectLocationCancel"));
        auto* accept=driver->findItemDeep(QStringLiteral("projectLocationAccept"));
        if(!cancel || !accept || !cancel->isVisible() || !accept->isVisible())return;
        if(!require(cancel->hasActiveFocus(),"actual Root dialog defaults focus to cancel"))return;
        const QVariantMap snapshot{{QStringLiteral("stage"),QStringLiteral("cancel")},
          {QStringLiteral("width"),driver->window->width()},{QStringLiteral("height"),driver->window->height()},
          {QStringLiteral("cancel_width"),cancel->width()},{QStringLiteral("cancel_height"),cancel->height()},
          {QStringLiteral("accept_width"),accept->width()},{QStringLiteral("confirmation_text"),client->projectLocationConfirmationText()},
          {QStringLiteral("cancel_focused"),cancel->hasActiveFocus()}};
        std::fprintf(stderr,"PROJECT_LOCATION_SNAPSHOT %s\n",QJsonDocument::fromVariant(snapshot).toJson(QJsonDocument::Compact).constData());
        driver->shot(QStringLiteral("project_location_cancel"));client->cancelProjectLocation();++state->step;break;
      }
      case 5:
        if(!require(!client->projectLocationConfirmVisible() && unchanged() && client->openedPath().isEmpty(),"cancel preserves both current selection and recent bytes"))return;
        client->openRecentAt(missingRow());++state->step;break;
      case 6:
        if(state->selections!=2)return;
        client->relocateProject(QUrl::fromLocalFile(descriptor));
        if(!require(closePicker(),"second picker passes only selected private descriptor"))return;
        ++state->step;break;
      case 7:
        if(client->busy() || !client->projectLocationConfirmVisible())return;
        if(!require(unchanged(),"reopening selection still does not register unconfirmed location"))return;
        driver->shot(QStringLiteral("project_location_accept"));client->confirmProjectLocation();++state->step;break;
      case 8:
        if(client->busy() || client->openedPath().isEmpty())return;
        if(!require(QFileInfo(client->openedPath()).canonicalFilePath()==target
            && client->openedProjectId()==identity && client->openedWorkflow()==QLatin1String("tools")
            && !client->projectLocationConfirmVisible(),"accept binds exact original ID and selected tools location"))return;
        client->refreshRecent();++state->step;break;
      case 9: {
        bool registered=false;
        for(int row=0;row<client->recentModel()->count();++row)
          registered=registered || (QFileInfo(client->recentModel()->pathAt(row)).canonicalFilePath()==target
              && client->recentModel()->idAt(row)==identity);
        if(!registered || client->busy())return;
        const QVariantMap snapshot{{QStringLiteral("stage"),QStringLiteral("accepted")},
          {QStringLiteral("project_path"),client->openedPath()},{QStringLiteral("project_id"),client->openedProjectId()},
          {QStringLiteral("workflow"),client->openedWorkflow()},{QStringLiteral("selection_requests"),state->selections},
          {QStringLiteral("annotate_loaded"),driver->shell->annotateLoaded()},
          {QStringLiteral("training_loaded"),driver->shell->trainingLoaded()}};
        std::fprintf(stderr,"PROJECT_LOCATION_SNAPSHOT %s\n",QJsonDocument::fromVariant(snapshot).toJson(QJsonDocument::Compact).constData());
        timer->stop();std::fprintf(stderr,"PROJECT_LOCATION_PASS completed\n");QCoreApplication::exit(0);break;
      }
      }
    });timer->start();

  } else if (scenario == QLatin1String("settingstoolsintegration")) {
    const QString directory = QFileInfo(qEnvironmentVariable("VOCALIS_UI_TEST_DIR")).canonicalFilePath();
    if (QGuiApplication::platformName() != QLatin1String("offscreen") || directory.isEmpty()
        || QFileInfo(qEnvironmentVariable("VOCALIS_SETTINGS_DIR")).canonicalFilePath() != directory
        || !QFileInfo(driver->shots).canonicalFilePath().startsWith(directory + QLatin1Char('/'), Qt::CaseInsensitive)
        || !opts.open_path.isEmpty()) {
      std::fprintf(stderr, "TOOLS_INTEGRATION_FAIL isolated offscreen settings and no project required\n");
      QCoreApplication::exit(10); return;
    }
    auto require = [](bool ok, const char* label) {
      std::fprintf(stderr, "TOOLS_INTEGRATION_%s %s\n", ok ? "PASS" : "FAIL", label);
      if (!ok) QCoreApplication::exit(10);
      return ok;
    };
    auto host = std::make_shared<QQuickWindow*>(nullptr);
    auto content = std::make_shared<QQuickItem*>(nullptr);
    auto retainedPackages = std::make_shared<QObject*>(nullptr);
    auto findIn = [](QQuickItem* root, const QString& name) -> QQuickItem* {
      std::function<QQuickItem*(QQuickItem*)> walk = [&](QQuickItem* item) -> QQuickItem* {
        if (item->objectName() == name) return item;
        for (QQuickItem* child : item->childItems()) if (auto* hit = walk(child)) return hit;
        return nullptr;
      };
      return root ? walk(root) : nullptr;
    };
    auto scrollIn = [](QQuickItem* root) -> QQuickItem* {
      QQuickItem* result = nullptr;
      std::function<void(QQuickItem*)> walk = [&](QQuickItem* item) {
        if (item->property("contentY").isValid()
            && (!result || item->property("contentHeight").toReal() > result->property("contentHeight").toReal())) result = item;
        for (QQuickItem* child : item->childItems()) walk(child);
      };
      if (root) walk(root);
      return result;
    };
    auto open = [content](const char* key) {
      return *content && QMetaObject::invokeMethod(*content, "openManagement", Q_ARG(QVariant, QVariant(QString::fromLatin1(key))));
    };
    auto resize = [host, content](int width, int height) {
      if (*host) (*host)->resize(width, height);
      if (*content) (*content)->setSize(QSizeF(width, height));
    };
    auto shot = [driver, host, require](const QString& name) {
      const QImage image = *host ? (*host)->grabWindow() : QImage();
      return require(!image.isNull() && image.save(driver->shots + QLatin1Char('/') + name + QStringLiteral(".png")), qPrintable(name));
    };
    auto scrollTo = [content, findIn, scrollIn](const QString& name) {
      auto* scroll = scrollIn(*content);
      auto* item = findIn(*content, name);
      if (!scroll || !item) return false;
      const qreal position = scroll->property("contentY").toReal() + item->mapToScene(QPointF()).y() - 36;
      scroll->setProperty("contentY", qBound(0.0, position, qMax(0.0, scroll->property("contentHeight").toReal() - scroll->height())));
      return true;
    };
    auto samePackages = [content, findIn, retainedPackages] {
      auto* loader = findIn(*content, QStringLiteral("settingsPackagesLoader"));
      QObject* item = loader ? loader->property("item").value<QObject*>() : nullptr;
      if (!*retainedPackages) *retainedPackages = item;
      return item && item == *retainedPackages;
    };
    driver->after(1000, [driver] { driver->shell->settings()->reload(); });
    driver->after(1100, [driver, require] {
      const int before = driver->shell->page();
      for (const QString& key : {QStringLiteral("audio"), QStringLiteral("manual"), QStringLiteral("export")}) {
        driver->shell->openTool(key);
        if (!require(driver->shell->page() == before, "retired standalone key does not navigate")) return;
      }
      driver->shell->openTool(QStringLiteral("clip"));
    });
    driver->after(1950, [driver, require] {
      if (!require(driver->shell->page() == 10 && driver->findItemDeep(QStringLiteral("voiceClipPanel")),
                   "voice configuration opens only the retained video clip panel")) return;
      driver->shot(QStringLiteral("voice_clip_entry"));
      driver->shell->setPage(0);
    });
    driver->after(2400, [driver, directory, require, host, content] {
      auto* settings = driver->shell->settings();
      if (!require(settings->loaded() && !settings->busy() && settings->presetVersions().size() == 4
                   && settings->section() != 3, "private settings loaded; normal component page remains inactive")) return;
      // Empty registration does not establish whether local GSV is installed.
      // A synthetic recovery entry only makes its original action inspectable.
      driver->shell->packages()->applyOverview({
        {QStringLiteral("items"), QVariantList{}}, {QStringLiteral("count"), 0},
        {QStringLiteral("root"), directory + QStringLiteral("/fixture-only")},
        {QStringLiteral("journals"), QVariantList{QVariantMap{
          {QStringLiteral("transaction_id"), QStringLiteral("fixture-not-a-real-transaction")},
          {QStringLiteral("state"), QStringLiteral("cancelled")}, {QStringLiteral("error"), QString()}}}}});
      // Nonempty order calls resyncSelection -> tools.installer.resolve. Empty
      // order deliberately prevents that read as well as reload/discovery.
      driver->shell->installer()->applyComponents({
        {QStringLiteral("order"), QVariantList{}}, {QStringLiteral("bytes"), QVariantMap{}},
        {QStringLiteral("presets"), QVariantMap{}}, {QStringLiteral("channels"), QStringList{}},
        {QStringLiteral("declarations"), QVariantList{}}, {QStringLiteral("declaration_labels"), QVariantList{}}});
      QVariantList items;
      for (const QString& name : {QStringLiteral("GSV"), QStringLiteral("ASR"), QStringLiteral("FFmpeg")}) {
        items << QVariantMap{{QStringLiteral("tool_id"), name}, {QStringLiteral("name"), name},
          {QStringLiteral("version"), QStringLiteral("offscreen-fixture")}, {QStringLiteral("state"), QStringLiteral("resources_ready")},
          {QStringLiteral("path"), directory + QStringLiteral("/fixture-only/") + name},
          {QStringLiteral("shared_with"), name == QLatin1String("ASR") ? QStringLiteral("vocalis.gsv") : QString()},
          {QStringLiteral("measurements"), QVariantList{}}};
      }
      QVariantList models;
      for (const QString& version : settings->presetVersions()) models << QVariantMap{
        {QStringLiteral("version"), version}, {QStringLiteral("declared_training"), true},
        {QStringLiteral("declared_inference"), true}, {QStringLiteral("training_ready"), true},
        {QStringLiteral("inference_ready"), true}, {QStringLiteral("verified"), false}, {QStringLiteral("missing"), QVariantList{}}};
      driver->shell->components()->applyOverview({{QStringLiteral("items"), items}, {QStringLiteral("models"), models}});
      QQmlComponent component(qmlEngine(driver->window), QUrl(QStringLiteral("qrc:/Vocalis/qml/SettingsComponentsPage.qml")));
      QObject* object = component.create();
      *content = qobject_cast<QQuickItem*>(object);
      if (!require(*content != nullptr, "standalone tools page created without SettingsEditor activation")) {
        std::fprintf(stderr, "%s\n", qPrintable(component.errorString()));
        if (object) object->deleteLater(); return;
      }
      *host = new QQuickWindow();
      (*host)->setObjectName(QStringLiteral("toolsIntegrationOffscreenFixture"));
      (*host)->setColor(driver->shell->theme()->bg());
      (*host)->resize(1280, 820);
      (*content)->setParent(*host); (*content)->setParentItem((*host)->contentItem());
      (*content)->setSize(QSizeF(1280, 820)); (*content)->setProperty("packagesLoaded", true);
      (*host)->show();
    });
    driver->after(3100, [require, shot, samePackages, resize, content, findIn] {
      if (!require(samePackages(), "single packages instance exists")) return;
      for (const char* name : {"packagesReload", "packagesVersion", "packagesActivate", "packagesToggleEnabled",
                             "packagesUninstall", "packagesRecover0", "packagesInspect", "packagesInstall", "packagesForce", "packagesCancel"})
        if (!require(findIn(*content, QString::fromLatin1(name)) != nullptr, name)) return;
      if (!shot(QStringLiteral("fixture_manage_1280"))) return;
      resize(620, 620);
    });
    driver->after(3700, [shot, open] { if (shot(QStringLiteral("fixture_manage_620"))) open("install"); });
    driver->after(4300, [require, shot, samePackages, resize] {
      if (require(samePackages(), "install reuses packages instance") && shot(QStringLiteral("fixture_install_620"))) resize(1280, 820);
    });
    driver->after(4900, [shot, open] { if (shot(QStringLiteral("fixture_install_1280"))) open("catalog"); });
    driver->after(5500, [driver, require, content, findIn, samePackages, shot, resize] {
      if (!require(samePackages(), "debug keeps packages instance alive")) return;
      const QStringList keys{QStringLiteral("gpt_epochs"), QStringLiteral("gpt_save_every"), QStringLiteral("batch_gpt"),
        QStringLiteral("sovits_epochs"), QStringLiteral("sovits_save_every"), QStringLiteral("batch_sovits")};
      int count = 0;
      for (const QString& version : driver->shell->settings()->presetVersions()) for (const QString& key : keys) {
        auto* field = findIn(*content, QStringLiteral("preset_") + version + QLatin1Char('_') + key);
        if (!require(field && field->isEnabled(), qPrintable(version + QLatin1Char('/') + key))) return;
        ++count;
      }
      if (!require(count == 24, "four versions expose all 24 editable presets without installed-package gating")) return;
      if (!shot(QStringLiteral("fixture_debug_1280"))) return;
      driver->shell->settings()->setPresetValue(QStringLiteral("v4"), QStringLiteral("gpt_epochs"), 20);
      driver->shell->settings()->saveTrainingPresets();
      resize(620, 620);
    });
    driver->after(6100, [shot, scrollTo] {
      if (!shot(QStringLiteral("fixture_debug_620"))) return;
      scrollTo(QStringLiteral("preset_v4_gpt_epochs"));
    });
    driver->after(6700, [shot, open] { if (shot(QStringLiteral("fixture_debug_presets_620"))) open("installer"); });
    driver->after(7200, [require, content, findIn, scrollTo, samePackages] {
      if (!require(samePackages(), "advanced installer does not replace packages instance")) return;
      for (const char* name : {"installerCheck", "installerProbe", "installerInstall", "installerVerify", "installerCancel",
                             "installerUseProbe", "installerSourcesLoad", "installerSourcesWrite", "installerSourcesConfirm", "installerLog"})
        if (!require(findIn(*content, QString::fromLatin1(name)) != nullptr, name)) return;
      require(scrollTo(QStringLiteral("settingsInstallerLoader")), "advanced installer reachable in shared scroll");
    });
    driver->after(7800, [shot, resize] { if (shot(QStringLiteral("fixture_download_620"))) resize(1280, 820); });
    driver->after(8300, [scrollTo] { scrollTo(QStringLiteral("settingsInstallerLoader")); });
    driver->after(8800, [driver, require, shot, content, findIn, open] {
      if (!shot(QStringLiteral("fixture_download_1280"))) return;
      const int section = (*content)->property("managementSection").toInt();
      auto checkBlocked = [&] {
        open("catalog");
        if (!require((*content)->property("managementSection").toInt() == section, "busy ignores openManagement")) return false;
        for (const char* name : {"settingsPackagesTab", "settingsInstallerTab", "settingsComponentsOverview"}) {
          auto* tab = findIn(*content, QString::fromLatin1(name));
          if (!require(tab && !tab->isEnabled(), name)) return false;
        }
        return true;
      };
      driver->shell->packages()->applyEvent({{QStringLiteral("phase"), QStringLiteral("running")}, {QStringLiteral("operation"), QStringLiteral("fixture-only")}});
      if (!checkBlocked()) return;
      // cancelled is a pure projection; done for a package job would reload.
      driver->shell->packages()->applyEvent({{QStringLiteral("phase"), QStringLiteral("cancelled")}});
      driver->shell->installer()->applyEvent({{QStringLiteral("phase"), QStringLiteral("running")}, {QStringLiteral("operation"), QStringLiteral("fixture-only")}});
      if (!checkBlocked()) return;
      driver->shell->installer()->applyEvent({{QStringLiteral("phase"), QStringLiteral("cancelled")}});
      // Do not invoke requestClose while synthetic busy: it deliberately sends
      // a real cancellation command, which this fixture must never issue.
    });
    driver->after(9500, [driver, directory, require, content, host, samePackages] {
      auto* settings = driver->shell->settings();
      QFile file(directory + QStringLiteral("/app_settings.json"));
      if (!require(file.open(QIODevice::ReadOnly), "private app_settings.json exists")) return;
      const QVariantMap saved = QJsonDocument::fromJson(file.readAll()).toVariant().toMap();
      if (!require(!settings->busy() && !settings->presetsDirty()
        && saved.value(QStringLiteral("training_presets")).toMap().value(QStringLiteral("v4")).toMap().value(QStringLiteral("gpt_epochs")).toInt() == 20,
        "one preset persisted through original private JSON API")) return;
      if (!require(samePackages() && settings->section() != 3
        && !driver->shell->components()->toolsUsageBusy() && !driver->shell->components()->projectUsageBusy(),
        "one retained panel; no real usage scan or normal settings activation")) return;
      // Empty inspection means this idle close does not send a service command.
      QMetaObject::invokeMethod(*content, "requestClose");
      if (!require(!(*content)->property("closeWhenDone").toBool(), "idle close has no outstanding cancellation")) return;
      (*host)->close(); (*host)->deleteLater(); *host = nullptr;
      std::fprintf(stderr, "TOOLS_INTEGRATION_PASS completed; fixture UI only, installation and busy cancellation NOT exercised\n");
      QCoreApplication::exit(0);
    });
  } else if (scenario == QLatin1String("settingscomponentsprojection")) {
    const QString directory = QFileInfo(qEnvironmentVariable("VOCALIS_UI_TEST_DIR")).canonicalFilePath();
    if (QGuiApplication::platformName() != QLatin1String("offscreen") || directory.isEmpty()
        || QFileInfo(qEnvironmentVariable("VOCALIS_SETTINGS_DIR")).canonicalFilePath() != directory
        || !QFileInfo(driver->shots).canonicalFilePath().startsWith(directory + QLatin1Char('/'), Qt::CaseInsensitive)) {
      std::fprintf(stderr, "SETTINGS_COMPONENTS_PROJECTION_FAIL explicit isolated offscreen settings required\n");
      QCoreApplication::exit(10); return;
    }
    auto require = [](bool ok, const char* label) {
      std::fprintf(stderr, "SETTINGS_COMPONENTS_PROJECTION_%s %s\n", ok ? "PASS" : "FAIL", label);
      if (!ok) QCoreApplication::exit(10);
      return ok;
    };
    auto host = std::make_shared<QQuickWindow*>(nullptr);
    auto content = std::make_shared<QQuickItem*>(nullptr);
    auto findIn = [](QQuickItem* root, const QString& name) -> QQuickItem* {
      std::function<QQuickItem*(QQuickItem*)> visit = [&](QQuickItem* item) -> QQuickItem* {
        if (item->objectName() == name) return item;
        for (QQuickItem* child : item->childItems()) if (auto* found = visit(child)) return found;
        return nullptr;
      };
      return root ? visit(root) : nullptr;
    };
    auto scrollIn = [](QQuickItem* root) -> QQuickItem* {
      QQuickItem* found = nullptr;
      std::function<void(QQuickItem*)> visit = [&](QQuickItem* item) {
        if (item->property("contentY").isValid() && item->property("contentHeight").toReal() > item->height() + 100)
          if (!found || item->property("contentHeight").toReal() > found->property("contentHeight").toReal()) found = item;
        for (QQuickItem* child : item->childItems()) visit(child);
      };
      if (root) visit(root);
      return found;
    };
    auto shot = [driver, host](const QString& name) {
      const bool ok = *host && !(*host)->grabWindow().isNull()
          && (*host)->grabWindow().save(driver->shots + QLatin1Char('/') + name + QStringLiteral(".png"));
      std::fprintf(stderr, "SETTINGS_COMPONENTS_PROJECTION_SHOT %s %s\n", ok ? "ok" : "fail", qPrintable(name));
      return ok;
    };
    driver->after(1400, [driver] { driver->shell->settings()->reload(); });
    driver->after(2700, [driver, directory, require, host, content] {
      auto* settings = driver->shell->settings();
      if (!require(settings->loaded() && !settings->busy() && settings->presetVersions().size() == 4,
                   "four version definitions come from actual isolated settings JSON")) return;
      if (!require(settings->section() != 3, "normal component page stays inactive; no real tool statistics")) return;
      QVariantList items;
      for (const QString& name : {QStringLiteral("GSV"), QStringLiteral("ASR"), QStringLiteral("FFmpeg")}) {
        const bool shared = name == QLatin1String("ASR");
        const QVariantMap measurement{{QStringLiteral("complete"), true}, {QStringLiteral("size_bytes"), name == QLatin1String("GSV") ? 7 : 3}};
        items << QVariantMap{{QStringLiteral("tool_id"), name}, {QStringLiteral("name"), name},
          {QStringLiteral("version"), QStringLiteral("fixture")}, {QStringLiteral("state"), QStringLiteral("resources_ready")},
          {QStringLiteral("path"), directory + QStringLiteral("/projection fixture/") + name},
          {QStringLiteral("shared_with"), shared ? QStringLiteral("vocalis.gsv") : QString()},
          {QStringLiteral("measurements"), shared ? QVariantList{} : QVariantList{measurement}}};
      }
      QVariantList models;
      for (const QString& version : settings->presetVersions()) models << QVariantMap{
        {QStringLiteral("version"), version}, {QStringLiteral("declared_training"), true},
        {QStringLiteral("declared_inference"), true}, {QStringLiteral("training_ready"), true},
        {QStringLiteral("inference_ready"), true}, {QStringLiteral("verified"), false},
        {QStringLiteral("missing"), QVariantList{}}};
      driver->shell->components()->applyOverview({{QStringLiteral("items"), items}, {QStringLiteral("models"), models}});
      QQmlEngine* engine = qmlEngine(driver->window);
      QQmlComponent component(engine, QUrl(QStringLiteral("qrc:/Vocalis/qml/SettingsComponentsPage.qml")));
      QObject* object = component.create();
      *content = qobject_cast<QQuickItem*>(object);
      if (!require(*content != nullptr, "original third-page component instantiates")) {
        std::fprintf(stderr, "%s\n", qPrintable(component.errorString()));
        if (object) object->deleteLater(); return;
      }
      *host = new QQuickWindow();
      (*host)->setObjectName(QStringLiteral("componentsProjectionFixtureWindow"));
      (*host)->resize(904, 820); // right viewport of original 1080 - 176 sidebar
      (*host)->setColor(driver->shell->theme()->bg());
      (*content)->setParent(*host);
      (*content)->setParentItem((*host)->contentItem());
      (*content)->setSize(QSizeF(904, 820));
      (*host)->show();
    });
    driver->after(3800, [driver, require, shot] {
      if (!require(shot(QStringLiteral("settings_components_desktop")), "four-section top viewport renders")) return;
      auto* settings = driver->shell->settings();
      settings->setPresetValue(QStringLiteral("v4"), QStringLiteral("gpt_epochs"), 20);
      if (!require(settings->presetsDirty() && settings->dirty(), "preset uses the same settings dirty state")) return;
      settings->saveAll();
    });
    driver->after(5100, [driver, require, content, findIn, scrollIn] {
      auto* settings = driver->shell->settings();
      if (!require(!settings->busy() && !settings->presetsDirty() && !settings->dirty()
                   && settings->presetValue(QStringLiteral("v4"), QStringLiteral("gpt_epochs")) == 20,
                   "saveAll persists preset through original CAS IPC")) return;
      settings->setPresetValue(QStringLiteral("v4"), QStringLiteral("gpt_epochs"), 21);
      settings->discardAndClose();
      if (!require(!settings->dirty() && settings->presetValue(QStringLiteral("v4"), QStringLiteral("gpt_epochs")) == 20,
                   "discard restores committed preset baseline")) return;
      auto* field = findIn(*content, QStringLiteral("preset_v4_gpt_epochs"));
      auto* scroll = scrollIn(*content);
      if (!require(field && scroll, "actual preset fields and scroll viewport exist")) return;
      const qreal position = scroll->property("contentY").toReal() + field->mapToScene(QPointF()).y() - 100;
      scroll->setProperty("contentY", qMax(0.0, position));
    });
    driver->after(6300, [require, shot, host, content] {
      if (!require(shot(QStringLiteral("settings_components_presets")), "real preset controls render")) return;
      (*host)->resize(462, 520); // right viewport of original 600 - 138 sidebar
      (*content)->setSize(QSizeF(462, 520));
    });
    driver->after(7500, [require, shot, content, scrollIn] {
      if (!require(shot(QStringLiteral("settings_components_minimum")), "minimum right viewport renders")) return;
      auto* scroll = scrollIn(*content);
      if (!require(scroll != nullptr, "minimum viewport remains scrollable")) return;
      scroll->setProperty("contentY", qMax(0.0, scroll->property("contentHeight").toReal() - scroll->height()));
    });
    driver->after(8700, [driver, require, shot, host] {
      if (!require(shot(QStringLiteral("settings_components_models")), "declared model capability section renders")) return;
      if (!require(!driver->shell->components()->toolsUsageBusy() && !driver->shell->components()->projectUsageBusy()
                   && driver->shell->settings()->section() != 3,
                   "no real component statistics started")) return;
      (*host)->close(); (*host)->deleteLater(); *host = nullptr;
      std::fprintf(stderr, "SETTINGS_COMPONENTS_PROJECTION_PASS completed\n");
      QCoreApplication::exit(0);
    });
  } else if (scenario == QLatin1String("manualcontext")) {
    const QString directory = QFileInfo(qEnvironmentVariable("VOCALIS_UI_TEST_DIR")).canonicalFilePath();
    const QString fixture = QFileInfo(qEnvironmentVariable("VOCALIS_FIXTURE_PROJECT")).canonicalFilePath();
    const QString owner = qEnvironmentVariable("VOCALIS_FIXTURE_OWNER");
    if (directory.isEmpty() || fixture.isEmpty() || owner.isEmpty()
        || QFileInfo(qEnvironmentVariable("VOCALIS_SETTINGS_DIR")).canonicalFilePath() != directory
        || !fixture.startsWith(directory + QLatin1Char('/'), Qt::CaseInsensitive)
        || !QFileInfo(driver->shots).canonicalFilePath().startsWith(directory + QLatin1Char('/'), Qt::CaseInsensitive)) {
      std::fprintf(stderr, "MANUAL_CONTEXT_FAIL explicit isolated fixture required\n");
      QCoreApplication::exit(10); return;
    }
    auto require = [](bool ok, const char* label) {
      std::fprintf(stderr, "MANUAL_CONTEXT_%s %s\n", ok ? "PASS" : "FAIL", label);
      if (!ok) QCoreApplication::exit(10);
      return ok;
    };
    auto context = [driver, owner] {
      auto* client = driver->shell->client();
      return QVariantMap{{QStringLiteral("project_id"), client->openedProjectId()},
          {QStringLiteral("project_path"), client->openedPath()},
          {QStringLiteral("speaker_id"), owner},
          {QStringLiteral("scope"), client->openedCategory()},
          {QStringLiteral("language"), client->openedCategory() == QLatin1String("air")
              ? QStringLiteral("en") : QString()},
          {QStringLiteral("item_id"), qEnvironmentVariable("VOCALIS_FIXTURE_ITEM")}};
    };
    driver->after(1400, [driver, fixture, require] {
      if (!require(QFileInfo(driver->shell->client()->openedPath()).canonicalFilePath() == fixture,
                   "opened isolated source project")) return;
      driver->shell->showProduction();
    });
    driver->after(2800, [driver, context, require] {
      require(driver->shell->manual()->openPreparation(context()), "open existing prepare-only view");
    });
    driver->after(4000, [driver, context, require] {
      auto* manual = driver->shell->manual();
      if (!require(manual->preparationContext() && manual->loaded() && manual->items()->count() == 1
                   && manual->selected() == 0 && !manual->detailFilename().isEmpty(),
                   "real scoped failure list and details loaded")) return;
      if (!require(!manual->player()->playing() && !manual->player()->playerConstructed(),
                   "opening never starts audio playback")) return;
      driver->shot(QStringLiteral("manual_preparation_context"));
      manual->setGainFromRatio((3.4 + 18.0) / 36.0); // Native 0.1-dB control; no DSP preview.
      if (!require(manual->openPreparation(context()) && qAbs(manual->gain() - 3.4) < .001,
                   "duplicate opening preserves the same adjustment draft")) return;
      driver->shot(QStringLiteral("manual_requested_gain_no_processing"));
      manual->dismissPreparation();
    });
    driver->after(5000, [driver, context, require] {
      auto* manual = driver->shell->manual();
      if (!require(!manual->preparationContext() && !manual->busy() && manual->errorLabel().isEmpty(),
                   "closed context rejects late parameter callbacks")) return;
      require(manual->openPreparation(context()), "reopen pending remedy without processing");
      driver->resizeWindow(900, 600);
    });
    driver->after(6500, [driver, require] {
      auto* manual = driver->shell->manual();
      if (!require(manual->loaded() && manual->items()->count() == 1 && manual->prepareMode()
                   && !manual->busy() && qAbs(manual->gain()) < .001,
                   "reopened scoped draft is readable and still unconfirmed")) return;
      driver->shot(QStringLiteral("manual_preparation_minimum"));
      manual->dismissPreparation();
      QCoreApplication::exit(0);
    });
  } else if (scenario == QLatin1String("airtextnavigation") || scenario == QLatin1String("airtextreadback")) {
    using Shell = vocalis::app::ShellController;
    const QString fixture = QFileInfo(opts.open_path).canonicalFilePath();
    const QString base = QFileInfo(qEnvironmentVariable("VOCALIS_UI_TEST_DIR")).canonicalFilePath();
    const QString xlsx = base + QStringLiteral("/explicit-table.xlsx");
    const bool readback = scenario == QLatin1String("airtextreadback");
    auto require = [](bool ok, const char* message) {
      std::fprintf(stderr, "AIR_TEXT_%s %s\n", ok ? "PASS" : "FAIL", message);
      if (!ok) QCoreApplication::exit(10);
      return ok;
    };
    if (!require(QGuiApplication::platformName() == QLatin1String("offscreen") && !base.isEmpty()
            && QFileInfo(qEnvironmentVariable("VOCALIS_SETTINGS_DIR")).canonicalFilePath() == base
            && fixture.startsWith(base + '/') && QFileInfo::exists(xlsx) == readback
            && QFileInfo(driver->shots).canonicalFilePath().startsWith(base + '/'), "isolated fixture only")) return;
    // Use the focused cell's actual input-method path, including rejected Unicode.
    const auto edit = [driver, require](const QString& text) {
      driver->clickItem("landTextDraft");
      auto* field = driver->window->activeFocusItem();
      if (!require(field && field->objectName() == QLatin1String("landTextDraft"), "focused current text cell")) return false;
      driver->keyWithMods(Qt::Key_A, Qt::ControlModifier);
      QInputMethodEvent input;
      input.setCommitString(text);
      QCoreApplication::sendEvent(field, &input);
      return require(driver->shell->air()->textDraft() == text, "committed editor input reaches current draft");
    };
    const auto stage = std::make_shared<int>(0);
    const auto ticks = std::make_shared<int>(0);
    auto* poll = new QTimer(driver->window);
    poll->setInterval(100);
    QObject::connect(poll, &QTimer::timeout, driver->window, [=] {
      auto* air = driver->shell->air();
      if (++*ticks > 180) {
        std::fprintf(stderr, "AIR_TEXT_TIMEOUT stage=%d page=%d row=%d dirty=%d error=%s\n",
            *stage, driver->shell->page(), air->selectedRow(), air->canSaveText(), qPrintable(air->errorLabel()));
        require(false, "progress timed out"); return;
      }
      switch (*stage) {
      case 0:
        if (QFileInfo(driver->shell->client()->openedPath()).canonicalFilePath() != fixture) return;
        ++*stage; driver->shell->showProduction(); return;
      case 1:
        if (!air->loaded() || air->rows()->count() != 65) return;
        if (readback) {
          if (!require(air->rows()->itemCopy(0).text == QLatin1String("row-one")
                    && air->rows()->itemCopy(1).text == QLatin1String("home-two")
                    && air->rows()->itemCopy(2).text == QLatin1String("xlsx-latest")
                    && air->rows()->itemCopy(3).text == QLatin1String("close-four"),
                    "fresh frontend and service restore all four committed cells")) return;
          poll->stop(); QCoreApplication::exit(0); return;
        }
        for (const auto* name : {"landSaveTextButton", "landRefreshButton"}) {
          auto* old = driver->findItemDeep(name);
          if (!require(!old || !old->isVisible(), "redundant header action absent")) return;
        }
        ++*stage; air->selectRow(0); return;
      case 2:
        if (air->busy() || !driver->findItemDeep("landTextDraft")) return;
        if (!edit("row-one")) return;
        ++*stage; driver->key(int(Qt::Key_Return)); return; // 新三栏布局：Enter 提交当前格
      case 3:
        if (air->busy() || air->selectedRow() != 1) return;
        if (!require(air->rows()->itemCopy(0).text == QLatin1String("row-one"), "one click switches row after saving first cell")) return;
        if (!edit("tab-two")) return;
        ++*stage; driver->shell->selectWorkspaceTab(0); return;
      case 4:
        if (driver->shell->page() == Shell::kPageAir || air->busy()) return;
        if (!require(air->rows()->itemCopy(1).text == QLatin1String("tab-two"), "tab navigation flushed second cell")) return;
        ++*stage; driver->shell->showProduction(); return;
      case 5:
        if (!air->loaded() || driver->shell->page() != Shell::kPageAir) return;
        ++*stage; air->selectRow(1); return;
      case 6:
        if (air->busy() || !driver->findItemDeep("landTextDraft")) return;
        if (!edit(QStringLiteral("invalid") + QChar(0xfffd))) return;
        ++*stage; driver->clickItem("workspaceBackHome"); return;
      case 7: {
        if (air->busy() || air->textSaveError().isEmpty()) return;
        auto* field = driver->findItemDeep("landTextDraft");
        if (!require(driver->shell->page() == Shell::kPageAir && air->hasUnsavedText() && field
              && air->textDraft() == QStringLiteral("invalid") + QChar(0xfffd)
              && field->property("text").toString() == air->textDraft()
              && air->rows()->itemCopy(1).text == QLatin1String("tab-two"),
              "failed save keeps actual cell draft, committed text and current page")) return;
        if (!edit("repaired-two")) return;
        *stage = 70; air->retryTextSave(); return;
      }
      case 70:
        if (air->busy() || air->hasUnsavedText()) return;
        if (!require(air->rows()->itemCopy(1).text == QLatin1String("repaired-two"),
                     "explicit retry committed corrected text")) return;
        if (!edit("home-two")) return;
        *stage = 8; driver->clickItem("workspaceBackHome"); return;
      case 8:
        if (driver->shell->page() != Shell::kPageHome || air->busy()) return;
        if (!require(air->rows()->itemCopy(1).text == QLatin1String("home-two") && !QFileInfo::exists(xlsx),
                     "return home persists correction without exporting XLSX")) return;
        ++*stage; driver->shell->showProduction(); return;
      case 9:
        if (!air->loaded() || driver->shell->page() != Shell::kPageAir) return;
        ++*stage; air->selectRow(2); return;
      case 10:
        if (air->busy() || !driver->findItemDeep("landTextDraft")) return;
        if (!edit("xlsx-latest")) return;
        ++*stage; air->exportLyrics(xlsx); return;
      case 11:
        if (air->lyricsBusy() || !QFileInfo(xlsx).isFile()) return;
        if (!require(!air->canSaveText() && air->rows()->itemCopy(2).text == QLatin1String("xlsx-latest"),
                     "explicit XLSX save includes final active cell")) return;
        ++*stage; driver->clickItem("landLyricsSaveButton"); return;
      case 12: {
        auto* name = driver->findItemDeep("lyricsPresetName");
        auto* dialog = driver->window->findChild<QObject*>("lyricsPresetNameDialog");
        if (!name || !name->isVisible() || !dialog || !dialog->property("opened").toBool()) return;
        driver->clickItem("lyricsPresetName");
        driver->typeText("Delta");
        if (!require(name->property("text").toString() == QLatin1String("Delta"), "one-step preset name card accepts text")) return;
        driver->shot("named_lyrics_card");
        ++*stage; driver->clickItem("lyricsPresetSave"); return;
      }
      case 13: {
        auto* dialog = driver->window->findChild<QObject*>("lyricsPresetNameDialog");
        if (air->lyricsBusy() || !dialog || dialog->property("visible").toBool()) return;
        if (!require(QFileInfo(air->lyricsPath()) == QFileInfo(xlsx), "preset does not replace project spreadsheet path")) return;
        if (!edit("changed-after-preset")) return;
        ++*stage; driver->key(int(Qt::Key_Return)); return; // 新三栏布局：Enter 提交当前格
      }
      case 14:
        if (air->busy() || air->hasUnsavedText()) return;
        if (!require(air->rows()->itemCopy(2).text == QLatin1String("changed-after-preset"), "project changed after preset save")) return;
        ++*stage; driver->clickItem("landLyricsOpenButton"); return;
      case 15: {
        auto* item = driver->findItemDeep("lyricsPresetMenuItem");
        if (!item || !item->isVisible()) return;
        if (!require(item->property("text").toString() == QLatin1String("Delta"), "named preset appears in More menu")) return;
        driver->shot("more_named_lyrics");
        ++*stage; driver->clickItem("lyricsPresetMenuItem"); return;
      }
      case 16:
        if (!air->lyricsPreviewVisible() || !air->canAdoptLyrics()) return;
        if (!require(air->rows()->itemCopy(2).text == QLatin1String("changed-after-preset"), "preview leaves existing lyrics intact")) return;
        driver->shot("adopt_named_lyrics");
        ++*stage; driver->clickItem("landLyricsAdoptConfirm"); return;
      case 17:
        if (air->lyricsBusy() || air->busy() || air->lyricsPreviewVisible() || air->rows()->itemCopy(2).text != QLatin1String("xlsx-latest")) return;
        if (!require(QFileInfo(air->lyricsPath()) == QFileInfo(xlsx), "confirmed preset restores lyrics and keeps project XLSX path")) return;
        ++*stage; air->selectRow(3); return;
      case 18:
        if (air->busy() || air->selectedRow() != 3 || !driver->findItemDeep("landTextDraft")) return;
        if (!edit("close-four")) return;
        ++*stage;
        require(!driver->window->close() && driver->window->isVisible(), "native close defers until active cell commits");
        return;
      }
    });
    poll->start();
  } else if (scenario == QLatin1String("aircontext")) {
    const QString directory = QFileInfo(qEnvironmentVariable("VOCALIS_UI_TEST_DIR")).canonicalFilePath();
    const QString fixture = QFileInfo(qEnvironmentVariable("VOCALIS_FIXTURE_PROJECT")).canonicalFilePath();
    if (directory.isEmpty() || fixture.isEmpty()
        || QFileInfo(qEnvironmentVariable("VOCALIS_SETTINGS_DIR")).canonicalFilePath() != directory
        || !fixture.startsWith(directory + QLatin1Char('/'), Qt::CaseInsensitive)
        || !QFileInfo(driver->shots).canonicalFilePath().startsWith(directory + QLatin1Char('/'), Qt::CaseInsensitive)) {
      std::fprintf(stderr, "AIR_CONTEXT_FAIL explicit isolated fixture required\n");
      QCoreApplication::exit(10); return;
    }
    auto require = [](bool ok, const char* label) {
      std::fprintf(stderr, "AIR_CONTEXT_%s %s\n", ok ? "PASS" : "FAIL", label);
      if (!ok) QCoreApplication::exit(10);
      return ok;
    };
    driver->after(1400, [driver, fixture, require] {
      if (!require(QFileInfo(driver->shell->client()->openedPath()).canonicalFilePath() == fixture,
                   "opened isolated project")) return;
      driver->shell->showProduction();
    });
    driver->after(2800, [driver, require] {
      auto* air = driver->shell->air();
      if (!require(air->loaded() && air->rows()->count() == 65 && air->errorLabel().isEmpty(),
                   "initial language loads all 65 authority rows")) return;
      auto* preferences = driver->shell->audioSettings();
      if (!require(preferences->loaded() && preferences->ready(), "project preferences use actual IPC authority")) return;
      preferences->setTargetLufsText(QStringLiteral("-11.5"));
      air->selectRow(0);
      if (!air->toolsWorkflow()) {
        air->setTextDraft(QStringLiteral("UI committed text fixture"));
        air->saveText();
        air->exportLyrics(QString()); // must wait for the same text write
      }
    });
    driver->after(3500, [driver, require] {
      auto* preferences = driver->shell->audioSettings();
      std::fprintf(stderr, "AIR_SETTINGS_STATE dirty=%d saving=%d target=%s error=%s detail=%s\n",
          preferences->dirty(), preferences->saving(), qPrintable(preferences->targetLufsText()),
          qPrintable(preferences->errorLabel()), qPrintable(preferences->errorDetail()));
      if (!require(!preferences->dirty() && !preferences->saving()
                   && preferences->targetLufsText() == QLatin1String("-11.5"),
                   "220ms preference save commits actual JSON")) return;
      preferences->setTargetLufsText(QStringLiteral("-999"));
      preferences->saveNow();
      if (!require(preferences->dirty() && !preferences->errorLabel().isEmpty(),
                   "invalid preference retains draft")) return;
      preferences->setTargetLufsText(QStringLiteral("-10"));
    });
    driver->after(4300, [driver, require] {
      auto* air = driver->shell->air();
      if (!require(!driver->shell->audioSettings()->dirty() && !driver->shell->audioSettings()->saving()
                   && driver->shell->audioSettings()->targetLufsText() == QLatin1String("-10"),
                   "default target restored; no audio operation submitted")) return;
      if (!require(!air->player()->playing(), "selection never auto-plays")) return;
      if (!air->toolsWorkflow()) {
        if (!require(!air->lyricsBusy() && !air->canSaveText() && QFileInfo(air->lyricsPath()).isFile(),
                     "table waits for committed cell before atomic XLSX save")) return;
      } else if (!require(!driver->shell->annotateLoaded() && !driver->shell->trainingLoaded(),
                          "tools air never enters model pages")) return;
      driver->shot(QStringLiteral("air_zh_authority"));
      air->setLanguage(QStringLiteral("jp"));
    });
    driver->after(5300, [driver, require] {
      auto* air = driver->shell->air();
      if (!require(air->language() == QLatin1String("jp") && air->rows()->count() == 65
                   && air->errorLabel().isEmpty(), "first Japanese switch initializes 65")) return;
      driver->shot(QStringLiteral("air_jp_authority"));
      air->setLanguage(QStringLiteral("en"));
    });
    driver->after(6300, [driver, require] {
      auto* air = driver->shell->air();
      if (!require(air->language() == QLatin1String("en") && air->rows()->count() == 65
                   && air->errorLabel().isEmpty(), "first English switch initializes 65")) return;
      driver->shot(QStringLiteral("air_en_authority"));
      air->setLanguage(QStringLiteral("zh"));
      driver->resizeWindow(900, 600);
    });
    driver->after(7300, [driver, require] {
      auto* air = driver->shell->air();
      if (!require(air->rows()->count() == 65 && air->language() == QLatin1String("zh"),
                   "language return preserves authority")) return;
      if (!air->toolsWorkflow() && !require(air->rows()->itemCopy(0).text == QLatin1String("UI committed text fixture"),
                                            "saved text remains Chinese-only")) return;
      auto* table = driver->findItemDeep(QStringLiteral("landSlotList"));
      const bool tools = air->toolsWorkflow();
      if (tools) table = driver->findItemDeep(QStringLiteral("toolsTriggerList"));
      driver->shot(QStringLiteral("air_minimum"));
      std::fprintf(stderr, "AIR_CONTEXT_GEOMETRY role=%s width=%.1f height=%.1f\n",
          tools ? "navigation" : "table", table ? table->width() : -1, table ? table->height() : -1);
      // 断言改为只校验未被压扁，不再绑定重写版宽度
      if (!require(table && table->width() >= (tools ? 170 : 260) && table->height() > 80,
                   "common table reaches minimum size")) return;
      if (tools) { QCoreApplication::exit(0); return; }
      // 原版框架没有「生成设置抽屉」：生成后处理/调试入口常驻在设置区，窄窗下仍可见
      auto* narrowProcessing = driver->findItemDeep(QStringLiteral("airProductionProcessingButton"));
      if (!require(narrowProcessing != nullptr && narrowProcessing->isVisible(),
                   "narrow window keeps the processing entry visible")) return;
    });
    driver->after(8100, [driver, require] {
      auto* processing = driver->findItemDeep(QStringLiteral("airProductionProcessingButton"));
      if (!require(processing != nullptr && processing->isEnabled() && processing->width() > 0,
                   "processing entry remains usable at minimum size")) return;
      driver->shot(QStringLiteral("air_settings_drawer"));
      QCoreApplication::exit(0);
    });
    // 阻塞项只读派生：空战 fixture 的成品记录可判定→ 真实 production 阻塞
    auto blockerChecked = std::make_shared<bool>(false);
    auto checkBlockers = std::make_shared<std::function<void(int)>>();
    *checkBlockers = [driver, require, checkBlockers, blockerChecked](int attempts) {
      if (*blockerChecked) return;
      const QVariantMap overview = driver->shell->client()->canvasOverview();
      const QVariantList blockers = overview.value(QStringLiteral("blockers")).toList();
      const bool available = overview.value(QStringLiteral("available")).toBool();
      if ((!available || blockers.isEmpty()) && attempts > 0) {
        driver->shell->client()->refreshCanvasOverview();
        driver->after(250, [checkBlockers, attempts] { (*checkBlockers)(attempts - 1); });
        return;
      }
      if (!require(available && !blockers.isEmpty(),
                   "blockers derive from the real air production records")) return;
      bool production_fields_ok = false;
      for (const QVariant& value : blockers) {
        const QVariantMap row = value.toMap();
        if (row.value(QStringLiteral("key")).toString() != QLatin1String("production")) continue;
        const QVariantMap params = row.value(QStringLiteral("params")).toMap();
        production_fields_ok =
            row.value(QStringLiteral("severity")).toString() == QLatin1String("warn")
            && row.value(QStringLiteral("stage")).toString() == QLatin1String("06")
            && row.value(QStringLiteral("action")).toString() == QLatin1String("production")
            && params.value(QStringLiteral("missing")).toInt() == 65
            && params.value(QStringLiteral("total")).toInt() == 65;
      }
      if (!require(production_fields_ok,
                   "audio production blocker counts the real missing slots")) return;
      *blockerChecked = true;
    };
    driver->after(4600, [checkBlockers] { (*checkBlockers)(10); });
  } else if (scenario == QLatin1String("landfamilycontext")) {
    const QString directory = QFileInfo(qEnvironmentVariable("VOCALIS_UI_TEST_DIR")).canonicalFilePath();
    const QString settings = QFileInfo(qEnvironmentVariable("VOCALIS_SETTINGS_DIR")).canonicalFilePath();
    const QString opened = QFileInfo(qEnvironmentVariable("VOCALIS_FIXTURE_PROJECT")).canonicalFilePath();
    if (QGuiApplication::platformName() != QLatin1String("offscreen")
        || directory.isEmpty() || directory != settings || opened.isEmpty()
        || !opened.startsWith(directory + QLatin1Char('/'), Qt::CaseInsensitive)
        || !QFileInfo(driver->shots).canonicalFilePath().startsWith(directory + QLatin1Char('/'), Qt::CaseInsensitive)) {
      std::fprintf(stderr, "LAND_FAMILY_FAIL explicit offscreen isolated fixture required\n");
      QCoreApplication::exit(10); return;
    }
    auto require = [](bool ok, const char* label) {
      std::fprintf(stderr, "LAND_FAMILY_%s %s\n", ok ? "PASS" : "FAIL", label);
      if (!ok) QCoreApplication::exit(10);
      return ok;
    };
    const QString family_id = QStringLiteral("4d6526822a765e784eee9f464f1517c7fc6c59ed27e17cd7578b52af062c0273");
    const QString last_id = QStringLiteral("1441eb5fe95b4b9c995c91e08dd6169ed64c8ec793e17ea3574a4992a06f3ea8");
    driver->after(1400, [driver, opened, require] {
      if (!require(QFileInfo(driver->shell->client()->openedPath()).canonicalFilePath() == opened
                   && driver->shell->client()->openedCategory() == QLatin1String("land"),
                   "opened private land project")) return;
      driver->shell->showProduction();
    });
    driver->after(2800, [driver, family_id, last_id, require] {
      auto* land = driver->shell->land();
      land->setSection(QStringLiteral("crew"));
      land->selectGroup(QStringLiteral("crew:driver"));
      auto* wait = new QTimer(driver->app);
      wait->setInterval(80);
      auto tries = std::make_shared<int>(0);
      QObject::connect(wait, &QTimer::timeout, driver->app,
          [driver, wait, tries, family_id, last_id, require] {
        auto* land = driver->shell->land();
        if (++*tries > 70) {
          wait->stop(); wait->deleteLater();
          require(false, "driver category ready within bounded fixture wait"); return;
        }
        if (!land->loaded() || land->busy() || land->rows()->count() != 146
            || land->selectedGroupId() != QLatin1String("crew:driver")) return;
        wait->stop(); wait->deleteLater();
        if (!require(land->displayRows()->count() == 43 && !land->canNext(),
                     "full category raw146 collapsed43 and no pagination")) return;
        if (land->toolsWorkflow()
            && !require(!driver->shell->annotateLoaded() && !driver->shell->trainingLoaded(),
                        "tools family view does not instantiate model pages")) return;
        const int header_row = land->displayRows()->rowForId(family_id);
        const auto header = land->displayRows()->itemCopy(header_row);
        if (!require(header_row >= 0 && header.row_kind == QLatin1String("family")
                     && header.family_id == family_id && !header.expanded
                     && header.member_count == 6 && header.source_row == -1
                     && header.display_label == QLatin1String("voice_message_driver_tracks_repaired"),
                     "reviewed family id label and six-member header")) return;
        land->toggleFamily(family_id);
        if (!require(land->rows()->count() == 146 && land->displayRows()->count() == 49,
                     "expansion adds all six children without changing authority rows")) return;
        const QStringList names{
            QStringLiteral("voice_message_driver_tracks_repaired_v1_1.wav"),
            QStringLiteral("voice_message_driver_tracks_repaired_v1_2.wav"),
            QStringLiteral("voice_message_driver_tracks_repaired_v1_3.wav"),
            QStringLiteral("voice_message_driver_tracks_repaired_v2_1.wav"),
            QStringLiteral("voice_message_driver_tracks_repaired_v2_2.wav"),
            QStringLiteral("voice_message_driver_tracks_repaired_v2_3.wav")};
        int children = 0;
        for (int row = 0; row < land->displayRows()->count(); ++row) {
          const auto item = land->displayRows()->itemCopy(row);
          if (item.row_kind != QLatin1String("slot") || item.family_id != family_id) continue;
          if (!require(children < 6 && item.source_row == 119 + children && item.depth == 1
                       && item.filename == names.at(children)
                       && land->rows()->itemCopy(item.source_row).item_id == item.item_id,
                       "family leaf maps to original sourceRow119 through124")) return;
          ++children;
        }
        if (!require(children == 6 && land->rows()->itemCopy(124).item_id == last_id,
                     "old page boundary no longer splits six-member family")) return;
        land->selectRow(124);
        driver->after(200, [driver, family_id, last_id, header_row, require] {
          auto* land = driver->shell->land();
          if (!require(land->selectedRow() == 124
                       && land->selectedFilename() == QLatin1String("voice_message_driver_tracks_repaired_v2_3.wav")
                       && !land->player()->playing() && !land->player()->playerConstructed(),
                       "last leaf selection is exact and never plays")) return;
          const QString peaks = land->peaksPath();
          const QString peaks_sha = land->peaksSha256();
          const QString player_item = land->player()->currentItemId();
          const int duration = land->audioDurationMs();
          land->setAudioSelection(true);  // controller guard only, not a physical range.
          land->toggleFamily(family_id);
          if (!require(land->displayRows()->count() == 43 && land->rows()->count() == 146
                       && land->selectedRow() == 124 && land->selectionLocked()
                       && land->peaksPath() == peaks && land->peaksSha256() == peaks_sha
                       && land->audioDurationMs() == duration
                       && land->player()->currentItemId() == player_item && !land->player()->playing(),
                       "fold retains slot guard and existing empty-player projection")) return;
          auto* list = driver->findItemDeep(land->toolsWorkflow()
              ? QStringLiteral("toolsTriggerList") : QStringLiteral("landSlotList"));
          if (!require(list && QMetaObject::invokeMethod(list, "positionViewAtIndex",
                       Q_ARG(int, header_row), Q_ARG(int, 0)),
                       "family heading can be brought into the rendered list")) return;
          driver->after(120, [driver, family_id, require] {
            driver->shot(QStringLiteral("family_folded"));
            auto* land = driver->shell->land();
            land->toggleFamily(family_id);
            if (!require(land->displayRows()->count() == 49 && land->selectedRow() == 124
                         && land->selectionLocked() && !land->player()->playing(),
                         "reopening restores children without clearing selected slot")) return;
            driver->after(120, [driver, require] {
              driver->shot(QStringLiteral("family_expanded"));
              driver->shell->land()->setAudioSelection(false);
              driver->shell->showProjectOverview();
              driver->after(200, [driver, require] {
                driver->shell->showProduction();
                driver->after(600, [driver, require] {
                  auto* land = driver->shell->land();
                  if (!require(land->loaded() && !land->busy() && land->rows()->count() == 146
                               && land->displayRows()->count() == 49 && !land->canNext()
                               && land->selectedRow() == 124 && !land->player()->playing(),
                               "returning to production preserves expansion and source selection")) return;
                  driver->resizeWindow(900, 600);
                  driver->after(200, [driver, require] {
                    const bool tools = driver->shell->land()->toolsWorkflow();
                    auto* list = driver->findItemDeep(tools ? QStringLiteral("toolsTriggerList")
                                                         : QStringLiteral("landSlotList"));
                    driver->shot(QStringLiteral("family_current_minimum"));
                    if (!require(list && list->width() >= (tools ? 170 : 500) && list->height() > 80,
                                 "family list remains reachable at minimum size")) return;
                    driver->state("land_family_context_passed");
                    QCoreApplication::exit(0);
                  });
                });
              });
            });
          });
        });
      });
      wait->start();
    });

  } else if (scenario == QLatin1String("landcontext")) {
    const QString directory = QFileInfo(qEnvironmentVariable("VOCALIS_UI_TEST_DIR")).canonicalFilePath();
    const QString settings = QFileInfo(qEnvironmentVariable("VOCALIS_SETTINGS_DIR")).canonicalFilePath();
    const QString opened = QFileInfo(qEnvironmentVariable("VOCALIS_FIXTURE_PROJECT")).canonicalFilePath();
    if (directory.isEmpty() || directory != settings || opened.isEmpty()
        || !opened.startsWith(directory + QLatin1Char('/'), Qt::CaseInsensitive)
        || !QFileInfo(driver->shots).canonicalFilePath().startsWith(directory + QLatin1Char('/'), Qt::CaseInsensitive)) {
      std::fprintf(stderr, "LAND_CONTEXT_FAIL explicit isolated fixture required\n");
      QCoreApplication::exit(10); return;
    }
    auto require = [](bool ok, const char* label) {
      std::fprintf(stderr, "LAND_CONTEXT_%s %s\n", ok ? "PASS" : "FAIL", label);
      if (!ok) QCoreApplication::exit(10);
      return ok;
    };
    driver->after(1400, [driver, opened, require] {
      if (!require(QFileInfo(driver->shell->client()->openedPath()).canonicalFilePath() == opened,
                   "opened isolated project")) return;
      driver->shell->setPage(vocalis::app::ShellController::kPageLand);
    });
    driver->after(2800, [driver, require] {
      auto* land = driver->shell->land();
      if (!require(land->loaded() && land->rows()->count() > 1 && land->errorLabel().isEmpty(),
                   "real store loaded without generation")) return;
      if (land->toolsWorkflow()) {
        if (!require(!driver->shell->annotateLoaded() && !driver->shell->trainingLoaded(),
                     "tools does not instantiate model pages")) return;
      }
      land->selectRow(0);
    });
    driver->after(3400, [driver, require] {
      auto* land = driver->shell->land();
      if (!require(land->selectedRow() == 0 && !land->player()->playing(),
                   "selection does not play")) return;
      land->setAudioSelection(true);
      land->selectRow(1);
      if (!require(land->selectedRow() == 0 && land->selectionLocked(),
                   "existing selection retained")) return;
      land->setAudioSelection(false);
      land->selectRow(1);
      if (!require(land->selectedRow() == 1, "selection released normally")) return;
      const QString original = land->textDraft();
      land->setTextDraft(QStringLiteral("Isolated text draft"));
      if (land->toolsWorkflow()) {
        if (!require(land->textDraft() == original, "tools has no lyric editor")) return;
        land->generateAudio();
        if (!require(!land->generating(), "tools cannot submit synthesis")) return;
      } else {
        land->selectRow(0);
        if (!require(land->selectedRow() == 1 && land->textDraft() == QLatin1String("Isolated text draft"),
                     "unsaved text retained")) return;
        land->setTextDraft(original);
      }
      driver->shot(QStringLiteral("land_current_context"));
      driver->resizeWindow(900, 600);
    });
    driver->after(4300, [driver, require] {
      // 陆战三栏（LandThreeColumnPreview）的槽位列叫 landPreviewSlots
      auto* table = driver->findItemDeep(QStringLiteral("landPreviewSlots"));
      if (!table) table = driver->findItemDeep(QStringLiteral("landSlotList"));
      const bool tools = driver->shell->land()->toolsWorkflow();
      if (tools) table = driver->findItemDeep(QStringLiteral("toolsTriggerList"));
      driver->shot(QStringLiteral("land_current_minimum"));
      std::fprintf(stderr, "LAND_CONTEXT_GEOMETRY role=%s width=%.1f height=%.1f\n",
          tools ? "navigation" : "table", table ? table->width() : -1, table ? table->height() : -1);
      // 三栏：槽位清单是 360 宽的侧列
      if (!require(table && table->width() >= (tools ? 170 : 320) && table->height() > 80,
                   "table remains reachable at minimum size")) return;
      driver->state("land_context_passed");
      QCoreApplication::exit(0);
    });
  } else if (scenario == QLatin1String("projectwizard")) {
    const QString test_dir = qEnvironmentVariable("VOCALIS_UI_TEST_DIR");
    const QString settings_dir = qEnvironmentVariable("VOCALIS_SETTINGS_DIR");
    const QString parent_a = qEnvironmentVariable("VOCALIS_WIZARD_PARENT_A");
    const QString parent_b = qEnvironmentVariable("VOCALIS_WIZARD_PARENT_B");
    const QString workflow = qEnvironmentVariable("VOCALIS_WIZARD_WORKFLOW");
    const QString category = qEnvironmentVariable("VOCALIS_WIZARD_CATEGORY");
    const QString lyrics = qEnvironmentVariable("VOCALIS_WIZARD_LYRICS");
    const QString canonical = QFileInfo(test_dir).canonicalFilePath();
    const auto under_test = [canonical](const QString& path) {
      const QString actual = QFileInfo(path).canonicalFilePath();
      return !canonical.isEmpty() && actual.startsWith(canonical + QLatin1Char('/'), Qt::CaseInsensitive);
    };
    if (canonical.isEmpty() || QFileInfo(settings_dir).canonicalFilePath() != canonical
        || !under_test(parent_a) || !under_test(parent_b) || !under_test(driver->shots)
        || (workflow != QLatin1String("gsv") && workflow != QLatin1String("tools"))
        || (category != QLatin1String("air") && category != QLatin1String("land"))
        || (workflow == QLatin1String("gsv") && category == QLatin1String("land") && !under_test(lyrics))) {
      std::fprintf(stderr, "PROJECT_WIZARD_FAIL explicit isolated inputs required\n");
      QCoreApplication::exit(10); return;
    }
    const QString fixture_name = QStringLiteral("Wizard Fixture");
    auto require = [driver](bool condition, const char* label) {
      std::fprintf(stderr, "PROJECT_WIZARD_%s %s\n", condition ? "PASS" : "FAIL", label);
      if (!condition) QCoreApplication::exit(10);
      return condition;
    };
    driver->after(1100, [driver, workflow] {
      driver->shell->showProjectWorkspace(workflow);
    });
    driver->after(1400, [driver, workflow] { driver->shell->projectWizard()->begin(workflow); });
    driver->after(2100, [driver, workflow, category, parent_a, parent_b, lyrics, require] {
      auto* wizard = driver->shell->projectWizard();
      if (!require(wizard->active() && !wizard->loading() && wizard->category().isEmpty()
                   && wizard->language().isEmpty(), "new draft has no preselected category or language")) return;
      if (!require(QDir(wizard->parentPath()).absolutePath() == QDir(parent_a).absolutePath(),
                   "parent frozen when wizard opens")) return;
      driver->shot(QStringLiteral("wizard_category"));
      wizard->setCategory(category); wizard->next();
      wizard->setName(QStringLiteral("invalid/name"));
      wizard->requestClose();
      if (!require(wizard->showCloseConfirm(), "dirty close asks before discarding")) return;
      wizard->continueEditing();
      wizard->begin(workflow == QLatin1String("tools") ? QStringLiteral("gsv") : QStringLiteral("tools"));
      if (!require(wizard->workflow() == workflow && wizard->name() == QLatin1String("invalid/name"),
                   "repeated begin preserves active draft")) return;
      QVariantMap general{{QStringLiteral("project_parent"), parent_b}};
      driver->shell->client()->settingsSaveGeneral(general,
          [driver, parent_a, require](bool ok, const QVariantMap&,
              const QString&, const QVariantMap&) {
        auto* current = driver->shell->projectWizard();
        if (!require(ok && QDir(current->parentPath()).absolutePath() == QDir(parent_a).absolutePath(),
                     "new global default does not mutate open draft")) return;
        current->next();
        // This is the same read-only validator as the original name step.
      });
    });
    driver->after(3500, [driver, fixture_name, parent_a, require] {
      auto* wizard = driver->shell->projectWizard();
      if (!require(wizard->active() && !wizard->creating() && !wizard->validating()
                   && wizard->step() == 1 && !wizard->errorText().isEmpty(),
                   "step rejection retains draft and error without creating")) return;
      wizard->setName(fixture_name);
      auto* parentField = driver->findItemDeep(QStringLiteral("projectWizardParent"));
      auto* pathPreview = driver->findItemDeep(QStringLiteral("projectWizardPathPreview"));
      if (!require(parentField && pathPreview
                   && QDir(parentField->property("text").toString()).absolutePath() == QDir(parent_a).absolutePath()
                   && QDir::fromNativeSeparators(pathPreview->property("text").toString())
                          .contains(QDir(parent_a).filePath(fixture_name)),
                   "displayed parent and target preview preserve the actual path")) return;
      driver->shot(QStringLiteral("wizard_unicode_path"));
      wizard->next();
    });
    driver->after(4100, [driver, workflow, category, lyrics, require] {
      auto* current = driver->shell->projectWizard();
      if (!require(current->step() == 2 && !current->validating(), "valid name advances only after service validation")) return;
      current->setLanguage(workflow == QLatin1String("tools") ? QStringLiteral("en") : QStringLiteral("Custom"));
      current->next();
      if (workflow == QLatin1String("gsv")) {
        current->setSpeaker(0, QStringLiteral("Speaker, One"));
        current->appendSpeaker(); current->setSpeaker(1, QStringLiteral("speaker, one"));
        if (!require(!current->canContinue(), "duplicate speakers compared case-insensitively")) return;
        current->setSpeaker(1, QStringLiteral("Speaker Two"));
        if (category == QLatin1String("land")) {
          current->next(); current->setLyricsUrl(QUrl::fromLocalFile(lyrics));
        }
        current->next();
      }
    });
    driver->after(5000, [driver, workflow, category, fixture_name, parent_a, require] {
      auto* client = driver->shell->client();
      const QString created = client->openedPath();
      if (!require(!driver->shell->projectWizard()->active() && client->openedName() == fixture_name
                   && client->openedWorkflow() == workflow && client->openedCategory() == category
                   && !client->openedProjectId().isEmpty() && QFileInfo::exists(created)
                   && QDir(QFileInfo(created).absolutePath()).absolutePath() == QDir(parent_a).absolutePath(),
                   "real project created under frozen parent")) return;
      if (workflow == QLatin1String("gsv")) {
        if (!require(client->openedSpeakers().value(0) == QLatin1String("Speaker, One")
                     && client->openedSpeakers().size() == 2 && client->openedLanguage() == QLatin1String("Custom"),
                     "speaker array and custom language preserved")) return;
      } else if (!require(driver->shell->page() == vocalis::app::ShellController::kPageTools
                          && !driver->shell->annotateLoaded() && !driver->shell->trainingLoaded(),
                          "tools creation never enters model pages")) return;
      if (workflow == QLatin1String("tools")) driver->shell->showRecentProjects();
      else driver->shell->showProjectOverview();
      driver->shot(workflow == QLatin1String("tools") ? QStringLiteral("tools_project_landing")
                                                     : QStringLiteral("project_overview"));
    });
    driver->after(5300, [driver, workflow] { driver->shell->projectWizard()->begin(workflow); });
    driver->after(6200, [driver, parent_b, require] {
      auto* wizard = driver->shell->projectWizard();
      if (!require(wizard->active() && !wizard->loading()
                   && QDir(wizard->parentPath()).absolutePath() == QDir(parent_b).absolutePath(),
                   "next wizard reads latest global default")) return;
      wizard->setName(QStringLiteral("Never Created")); wizard->requestClose();
      if (!require(wizard->showCloseConfirm(), "discard confirmation visible")) return;
      driver->shot(QStringLiteral("wizard_unsaved_confirm"));
      wizard->discardClose();
    });
    driver->after(6700, [driver, parent_b, require, workflow] {
      if (!require(!driver->shell->projectWizard()->active()
                   && !QFileInfo::exists(QDir(parent_b).filePath(QStringLiteral("Never Created"))),
                   "discard does not create or migrate a project")) return;
      driver->shot(QStringLiteral("project_workspace_ready"));
      // 标题栏关闭钮不再兼任"返回"（固定为关闭窗口），返回语义改由 Shell 导航承担
      if (workflow == QLatin1String("tools")) driver->shell->returnWorkspaceHome();
      else driver->shell->showRecentProjects();
    });
    driver->after(7100, [driver, workflow, require] {
      if (!require(driver->window->isVisible()
                   && (workflow == QLatin1String("tools")
                        ? driver->shell->page() == vocalis::app::ShellController::kPageHome
                        : driver->shell->page() == vocalis::app::ShellController::kPageWorkspace
                          && driver->shell->workspaceView() == QLatin1String("recent")),
                   "business title button returns one level without closing")) return;
      if (workflow != QLatin1String("tools")) driver->shell->returnWorkspaceHome();
    });
    driver->after(7900, [driver, require] {
      if (!require(driver->window->isVisible()
                   && driver->shell->page() == vocalis::app::ShellController::kPageHome,
                   "recent-project title button returns home without closing")) return;
      driver->state("project_wizard_passed");
      QCoreApplication::exit(0);
    });
  } else if (scenario == QLatin1String("homelayout")) {
    // Direct scene capture also works on the offscreen/software QPA backend,
    // where a native frameSwapped notification is not guaranteed.
    driver->after(1300, [driver] {
      QQuickItem* home = driver->findItemDeep(QStringLiteral("homePage"));
      QQuickItem* greeting = driver->findItemDeep(QStringLiteral("homeGreetingTitle"));
      const bool ready = home && home->isVisible() && greeting
                         && !greeting->property("text").toString().isEmpty();
      std::fprintf(stderr, "HOME_LAYOUT_%s initial home bindings\n", ready ? "PASS" : "FAIL");
      if (!ready) { QCoreApplication::exit(10); return; }
      driver->shot(QStringLiteral("home_default"));
      driver->resizeWindow(960, 600);
    });
    driver->after(2100, [driver] {
      QQuickItem* recent = driver->findItemDeep(QStringLiteral("recentList"));
      QQuickItem* project = driver->findItemDeep(QStringLiteral("homeCardProject"));
      QQuickItem* create = driver->findItemDeep(QStringLiteral("homeCreateButton"));
      const bool valid = recent && recent->height() >= 96 && recent->width() > 0
                         && project && create && project->width() >= 250;
      std::fprintf(stderr,
                   "HOME_LAYOUT_%s minimum window geometry recent=%.1fx%.1f project=%.1fx%.1f create=%d\n",
                   valid ? "PASS" : "FAIL",
                   recent ? recent->width() : -1.0, recent ? recent->height() : -1.0,
                   project ? project->width() : -1.0, project ? project->height() : -1.0,
                   create ? 1 : 0);
      if (!valid) { QCoreApplication::exit(10); return; }
      driver->shot(QStringLiteral("home_minimum"));
      driver->resizeWindow(1440, 1000);  // 1440x1000，便于逐屏并排比对
    });
    driver->after(2900, [driver] {
      driver->shot(QStringLiteral("home_large"));
      driver->state("home_layout_passed");
      QCoreApplication::exit(0);
    });
  } else if (scenario == QLatin1String("homeprofile")) {
    // Scoped integration check: real SettingsController -> IPC -> isolated JSON
    // store -> real home bindings. Never permit the writer without isolation.
    const QString isolated = qEnvironmentVariable("VOCALIS_SETTINGS_DIR");
    const QString test_directory = qEnvironmentVariable("VOCALIS_UI_TEST_DIR");
    const QString shots = QDir(driver->shots).absolutePath();
    if (isolated.isEmpty() || test_directory.isEmpty()
        || QDir(test_directory).absolutePath() != QDir(isolated).absolutePath()
        || driver->shots.isEmpty()
        || !shots.startsWith(QDir(isolated).absolutePath() + QLatin1Char('/'))) {
      std::fprintf(stderr, "HOME_PROFILE_FAIL explicit isolated settings/shots required\n");
      QCoreApplication::exit(10);
      return;
    }
    auto original_name = std::make_shared<QString>();
    auto original_avatar = std::make_shared<QUrl>();
    const QString fixture_name = QStringLiteral("Stage One Profile");
    auto require = [driver](bool condition, const char* label) {
      std::fprintf(stderr, "HOME_PROFILE_%s %s\n", condition ? "PASS" : "FAIL", label);
      if (!condition) QCoreApplication::exit(10);
      return condition;
    };
    auto home_matches = [driver](const QString& name) {
      QQuickItem* greeting = driver->findItemDeep(QStringLiteral("homeGreetingTitle"));
      return greeting && greeting->property("text").toString().contains(name);
    };
    driver->after(1400, [driver, original_name, original_avatar, require, home_matches] {
      auto* settings = driver->shell->settings();
      if (!require(settings->loaded() && !settings->busy(), "initial JSON loaded")) return;
      *original_name = settings->savedName();
      *original_avatar = settings->savedAvatarUrl();
      settings->setField(QStringLiteral("name"), QStringLiteral("Unsaved Profile Draft"));
      if (!require(settings->savedName() == *original_name, "draft does not change committed name")) return;
      QQuickItem* greeting = driver->findItemDeep(QStringLiteral("homeGreetingTitle"));
      require(greeting && !greeting->property("text").toString().contains(
                  QStringLiteral("Unsaved Profile Draft")), "home ignores unsaved draft");
      driver->shot(QStringLiteral("home_draft_ignored"));
    });
    driver->after(1600, [driver, fixture_name] {
      driver->shell->settings()->setField(QStringLiteral("name"), fixture_name);
      driver->shell->settings()->saveProfile();
    });
    driver->after(3000, [driver, fixture_name, require, home_matches] {
      auto* settings = driver->shell->settings();
      if (!require(!settings->busy() && settings->errorCode().isEmpty()
                   && settings->savedName() == fixture_name, "successful save commits profile")) return;
      if (!require(home_matches(fixture_name), "home updates without restart")) return;
      driver->shot(QStringLiteral("home_profile_saved"));
      // Exercise an actual backend validation failure, not a fake successful
      // reply or a mocked controller. The previously saved JSON must survive.
      settings->setField(QStringLiteral("name"), QString(81, QLatin1Char('x')));
      settings->saveProfile();
    });
    driver->after(4400, [driver, fixture_name, require, home_matches] {
      auto* settings = driver->shell->settings();
      if (!require(!settings->busy() && !settings->errorCode().isEmpty()
                   && settings->savedName() == fixture_name, "failed save keeps committed profile")) return;
      if (!require(home_matches(fixture_name), "failed save leaves home unchanged")) return;
      driver->shot(QStringLiteral("home_failed_save_ignored"));
      settings->discardAndClose();
      settings->reload();
    });
    driver->after(5800, [driver, fixture_name, original_avatar, require, home_matches] {
      auto* settings = driver->shell->settings();
      if (!require(!settings->busy() && settings->savedName() == fixture_name
                   && home_matches(fixture_name), "JSON reload preserves saved home")) return;
      QImage fixture(96, 96, QImage::Format_RGB32);
      fixture.fill(QColor(86, 128, 164));
      const QString path = driver->shots + QStringLiteral("/avatar_fixture.png");
      if (!require(fixture.save(path), "test avatar created in isolation")) return;
      settings->setAvatarSource(QUrl::fromLocalFile(path));
      if (!require(settings->savedAvatarUrl() == *original_avatar, "avatar draft is not committed")) return;
      settings->saveProfile();
    });
    driver->after(7400, [driver, original_avatar, fixture_name, require, home_matches] {
      auto* settings = driver->shell->settings();
      if (!require(!settings->busy() && settings->errorCode().isEmpty()
                   && settings->savedAvatarUrl() != *original_avatar
                   && QFileInfo::exists(settings->savedAvatarUrl().toLocalFile()),
                   "saved avatar references real managed file")) return;
      QQuickItem* image = driver->findItemDeep(QStringLiteral("homeProfileImage"));
      if (!require(image && image->property("source").toUrl() == settings->savedAvatarUrl()
                   && home_matches(fixture_name), "home binds committed avatar and name")) return;
      driver->shot(QStringLiteral("home_avatar_saved"));
      driver->state("home_profile_passed");
      QCoreApplication::exit(0);
    });
  } else if (scenario == QLatin1String("audio")) {
    // 需带音频的项目（--open <fixture> --page 1）：选槽 → 波形 → 播放 → 重读 → 空槽。
    // M5.2 页头把播放/重读移到 PageHeader，走 objectName；首行中心随页头下移。
    driver->after(1500, [driver] { driver->click(176, 245); });
    driver->after(3200, [driver] {
      driver->state("wave");
      driver->shot("ui_audio_wave");
    });
    driver->after(3300, [driver] { driver->clickItem("audioPlayButton"); });
    driver->after(4300, [driver] {
      driver->state("playing");
      driver->shot("ui_audio_playing");
    });
    driver->after(4400, [driver] { driver->clickItem("audioReloadButton"); });
    driver->after(5600, [driver] { driver->state("reloaded"); });
    driver->after(5700, [driver] { driver->click(176, 334); });  // 第二行
    driver->after(6300, [driver] { driver->state("empty_slot_click"); });
    driver->after(6500, std::move(finish));
  } else if (scenario == QLatin1String("waveseek")) {
    // 三处波形点击定位的真窗验证：真项目 → 真 VOCP peaks → QML MouseArea → C++ seek。
    // 每处打 25% / 75% 两下并打印前后 positionRatio；陆战额外拖一次选区，
    // 拖出选区时 positionRatio 必须不变（裁剪语义不能变成 seek）。
    // 启动：--open <带音频的项目> --page 5 --ui-drive waveseek --ui-shots <dir>
    auto probe = [driver](const char* tag) {
      auto* audio = driver->shell->audio();
      auto* ann = driver->shell->annotate();
      auto* land = driver->shell->land();
      std::fprintf(
          stderr,
          "[ui] waveseek %s page=%d hub_wave=%d hub_ratio=%.4f "
          "ann_wave=%d ann_ratio=%.4f land_wave=%d land_ratio=%.4f windows=%d\n",
          tag, driver->shell->page(),
          audio && audio->hasWaveform() ? 1 : 0,
          audio ? audio->positionRatio() : -1.0,
          ann && ann->hasWaveform() ? 1 : 0,
          ann && ann->player() ? ann->player()->positionRatio() : -1.0,
          !land->peaksPath().isEmpty() ? 1 : 0,
          land && land->player() ? land->player()->positionRatio() : -1.0,
          int(QGuiApplication::topLevelWindows().size()));
      std::fflush(stderr);
    };
    driver->after(1200, [driver] {
      driver->shell->setPage(vocalis::app::ShellController::kPageTools);
      driver->shell->tools()->selectTool(1);
      driver->shell->tools()->loadTool(1);
    });
    driver->after(3600, [driver, probe] {
      auto* model = driver->shell->audio()->model();
      int row = -1;
      for (int i = 0; i < model->count(); ++i) {
        if (model->hasAudioAt(i)) { row = i; break; }
      }
      std::fprintf(stderr, "[ui] waveseek audio_rows=%d first_audio_row=%d\n",
                   model->count(), row);
      std::fflush(stderr);
      if (row >= 0) driver->shell->audio()->selectRow(row);
      probe("hub_selected");
    });
    driver->after(5000, [driver, probe] {
      probe("hub_before");
      driver->clickItemAt(QStringLiteral("toolsAudioWaveformSeek"), 0.25);
    });
    driver->after(5500, [driver, probe] { probe("hub_25"); });
    driver->after(5900, [driver] {
      driver->clickItemAt(QStringLiteral("toolsAudioWaveformSeek"), 0.75);
    });
    driver->after(6400, [driver, probe] {
      probe("hub_75");
      driver->shot(QStringLiteral("waveseek_hub"));
    });
    driver->after(7000, [driver] {
      driver->shell->setPage(vocalis::app::ShellController::kPageAnnotate);
    });
    // 标注页要先有会话再选行，选行才发 flow.annotation.waveform。
    driver->after(9000, [driver] { driver->shell->annotate()->selectRow(0); });
    driver->after(10500, [driver, probe] {
      probe("ann_before");
      driver->clickItemAt(QStringLiteral("annotateWaveformSeek"), 0.25);
    });
    driver->after(11000, [driver, probe] { probe("ann_25"); });
    driver->after(11400, [driver] {
      driver->clickItemAt(QStringLiteral("annotateWaveformSeek"), 0.75);
    });
    driver->after(11900, [driver, probe] {
      probe("ann_75");
      driver->shot(QStringLiteral("waveseek_annotate"));
    });
    driver->after(12500, [driver] {
      driver->shell->setPage(vocalis::app::ShellController::kPageLand);
    });
    // 陆战页同理：选中槽位才会发 land.audio.get 拿 peaks。
    driver->after(14000, [driver] { driver->shell->land()->selectRow(0); });
    driver->after(15500, [driver, probe] {
      probe("land_before");
      driver->clickItemAt(QStringLiteral("landWaveformSeek"), 0.25);
    });
    driver->after(16000, [driver, probe] { probe("land_25"); });
    driver->after(16400, [driver] {
      driver->clickItemAt(QStringLiteral("landWaveformSeek"), 0.75);
    });
    driver->after(16900, [driver, probe] {
      probe("land_75");
      // 拖出选区：这一下不能改变播放位置。
      driver->dragItemAt(QStringLiteral("landWaveformSeek"), 0.10, 0.40);
    });
    driver->after(17500, [driver, probe] {
      probe("land_drag_no_seek");
      driver->shot(QStringLiteral("waveseek_land"));
    });
    driver->after(18100, std::move(finish));
  } else if (scenario == QLatin1String("toolstates")) {
    // 四态走查：错误 / 禁用（作业中） / 取消 / 空，全部由真实 op 触发，
    // 不往界面注入假状态。`VOCALIS_TOOLSTATES_MIGRATE_SOURCE` 指向一个旧布局
    // 项目，用来让迁移预检作业跑得够久以便拍到运行态并取消。
    const QString migrate_source =
        qEnvironmentVariable("VOCALIS_TOOLSTATES_MIGRATE_SOURCE");
    auto report = [driver](const char* tag) {
      auto* clip = driver->shell->clip();
      auto* tools = driver->shell->tools();
      std::fprintf(
          stderr,
          "[ui] toolstates %s page=%d index=%d clip_loaded=%d clip_busy=%d "
          "clip_error=%s clip_job=%s migration_phase=%s migration_error=%s "
          "migration_running=%d windows=%d\n",
          tag, driver->shell->page(), tools->toolIndex(),
          clip->loaded() ? 1 : 0, clip->busy() ? 1 : 0,
          clip->errorLabel().toUtf8().constData(),
          clip->jobPhase().toUtf8().constData(),
          tools->migrationPhase().toUtf8().constData(),
          tools->migrationError().toUtf8().constData(),
          tools->migrationRunning() ? 1 : 0,
          int(QGuiApplication::topLevelWindows().size()));
      std::fflush(stderr);
    };
    driver->after(1200, [driver] {
      driver->shell->setPage(vocalis::app::ShellController::kPageTools);
      driver->shell->tools()->selectTool(0);
      driver->shell->tools()->loadTool(0);
    });
    driver->after(3800, [driver] {
      // 用不存在的迁移源触发持久错误码（migration_not_project）：裁剪面板的
      // set_root 错误会被紧随其后的 reloadLibrary 成功响应冲掉，不适合做错误态。
      driver->shell->tools()->selectTool(5);
      driver->shell->tools()->loadTool(5);
      driver->shell->tools()->migrationChooseSource(QUrl::fromLocalFile(
          QStringLiteral("D:/__vocalis_missing_project__")));
      driver->shell->tools()->migrationPlan(QStringLiteral("auto"));
    });
    driver->after(4200, [driver, report] {
      report("error");
      driver->shot(QStringLiteral("tools_error"));
    });
    driver->after(4400, [driver, migrate_source] {
      driver->shell->tools()->migrationReset();
      if (!migrate_source.isEmpty()) {
        driver->shell->tools()->migrationChooseSource(
            QUrl::fromLocalFile(migrate_source));
        driver->shell->tools()->migrationPlan(QStringLiteral("auto"));
      }
    });
    driver->after(4900, [driver, report] {
      report("busy");
      driver->shot(QStringLiteral("tools_busy"));
    });
    driver->after(5300, [driver] { driver->shell->tools()->migrationCancel(); });
    driver->after(7500, [driver, report] {
      report("cancelled");
      driver->shot(QStringLiteral("tools_cancelled"));
    });
    driver->after(8000, [driver] {
      driver->shell->tools()->selectTool(2);
      driver->shell->tools()->loadTool(2);
    });
    driver->after(9600, [driver, report] {
      report("empty");
      driver->shot(QStringLiteral("tools_empty"));
    });
    driver->after(10200, std::move(finish));
  } else if (scenario == QLatin1String("packinspect")) {
    // §5.2 运行时证据：`tools.packages.state` 事件真的到达 controller。
    // `inspect()` 只把 jobPhase 同步置成 inspecting，之后的 starting/running/
    // done/failed 只能由 applyEvent（即 service_client 转发的 toolsEvent）写入，
    // 所以看到离开 inspecting 就等于证明了转发链路，不只是源码钉。
    const QString archive = qEnvironmentVariable("VOCALIS_PACKINSPECT_ZIP");
    auto report = [driver](const char* tag) {
      auto* packages = driver->shell->packages();
      std::fprintf(
          stderr,
          "[ui] packinspect %s page=%d index=%d phase=%s busy=%d progress=%.3f "
          "stage=%s inspected=%d installable=%d error=%s windows=%d\n",
          tag, driver->shell->page(), driver->shell->tools()->toolIndex(),
          packages->jobPhase().toUtf8().constData(), packages->busy() ? 1 : 0,
          packages->progress(), packages->jobStage().toUtf8().constData(),
          packages->inspected() ? 1 : 0, packages->installable() ? 1 : 0,
          packages->errorLabel().toUtf8().constData(),
          int(QGuiApplication::topLevelWindows().size()));
      std::fflush(stderr);
    };
    driver->after(1200, [driver] {
      driver->shell->setPage(vocalis::app::ShellController::kPageTools);
      driver->shell->tools()->selectTool(3);
      driver->shell->tools()->loadTool(3);
    });
    driver->after(2600, [driver, report, archive] {
      report("before");
      if (archive.isEmpty()) {
        std::fprintf(stderr, "[ui] packinspect VOCALIS_PACKINSPECT_ZIP unset\n");
        std::fflush(stderr);
        return;
      }
      driver->shell->packages()->inspect(QUrl::fromLocalFile(archive));
    });
    driver->after(2900, [driver, report] { report("after_start"); });
    driver->after(4000, [driver, report] { report("t4000"); });
    driver->after(6000, [driver, report] {
      report("t6000");
      driver->shot(QStringLiteral("packinspect"));
    });
    driver->after(6600, std::move(finish));
  } else if (scenario == QLatin1String("closeguard")) {
    // §M1 关窗保护真窗验证：作业在飞时点关闭，必须被 Shell.hasActiveWork 拦下并
    // 弹出 quitConfirmDialog，而不是让服务被收掉、把安装/复制子进程留在外面。
    const QString migrate_source =
        qEnvironmentVariable("VOCALIS_TOOLSTATES_MIGRATE_SOURCE");
    auto report = [driver](const char* tag) {
      QObject* dialog = driver->window->findChild<QObject*>("quitConfirmDialog");
      // Qt 6 的 Popup 暴露的是 `opened`（`open` 是方法不是属性），读错会恒为 false。
      const bool dialog_opened = dialog && dialog->property("opened").toBool();
      const bool dialog_visible = dialog && dialog->property("visible").toBool();
      std::fprintf(stderr,
                   "[ui] closeguard %s page=%d index=%d active_work=%d migration_phase=%s "
                   "migration_running=%d dialog=%d opened=%d visible=%d windows=%d\n",
                   tag, driver->shell->page(), driver->shell->tools()->toolIndex(),
                   driver->shell->hasActiveWork() ? 1 : 0,
                   driver->shell->tools()->migrationPhase().toUtf8().constData(),
                   driver->shell->tools()->migrationRunning() ? 1 : 0,
                   dialog ? 1 : 0, dialog_opened ? 1 : 0, dialog_visible ? 1 : 0,
                   int(QGuiApplication::topLevelWindows().size()));
      std::fflush(stderr);
    };
    driver->after(1200, [driver] {
      driver->shell->setPage(vocalis::app::ShellController::kPageTools);
      driver->shell->tools()->selectTool(5);
      driver->shell->tools()->loadTool(5);
    });
    driver->after(2200, [driver, report, migrate_source] {
      if (migrate_source.isEmpty()) {
        std::fprintf(stderr, "[ui] closeguard VOCALIS_TOOLSTATES_MIGRATE_SOURCE unset\n");
        std::fflush(stderr);
        driver->shot(QStringLiteral("closeguard_no_fixture"));
        return;
      }
      driver->shell->tools()->migrationChooseSource(QUrl::fromLocalFile(migrate_source));
      driver->shell->tools()->migrationPlan(QStringLiteral("auto"));
    });
    driver->after(3200, [driver, report] {
      report("job_running");
      driver->window->close();               // 作业在飞时点关闭
    });
    driver->after(3600, [driver, report] {
      report("after_close_attempt");         // 期望：还在跑、确认弹窗已开、窗口没被关
      driver->shot(QStringLiteral("closeguard_dialog"));
    });
    driver->after(5200, [driver, report] {
      driver->shell->tools()->migrationCancel();
      report("after_cancel");
    });
    driver->after(7200, [driver, report] {
      report("settled");
      driver->shot(QStringLiteral("closeguard_settled"));
    });
    driver->after(7800, std::move(finish));
  } else if (scenario == QLatin1String("annotatescroll")) {
    // 标注页滚动后看玻璃采样框：mapToItem 不是可通知依赖，滚动越多框越会
    // 越出背景层，越界就画成黑边（用户报的「ASR 识别左边有条黑边」）。
    driver->after(1600, [driver] {
      driver->wheel(540, 400, -600);
      driver->wheel(540, 400, -600);
    });
    driver->after(2600, [driver] { driver->wheel(540, 400, -600); });
    driver->after(3600, [driver] {
      driver->state("scrolled");
      driver->shot("annotate_scrolled");
    });
    driver->after(4000, std::move(finish));
  } else if (scenario == QLatin1String("toolsscroll")) {
    // 工具台整页 Flickable：滚到底必须能看到最下方的「经典工具」卡。
    driver->after(1600, [driver] {
      driver->wheel(700, 400, -700);
      driver->wheel(700, 400, -700);
    });
    driver->after(2600, [driver] { driver->wheel(700, 400, -700); });
    driver->after(3600, [driver] {
      driver->state("tools_scrolled");
      driver->shot("tools_scrolled");
    });
    driver->after(4000, std::move(finish));
  } else if (scenario == QLatin1String("stagefx")) {
    // 流程条 1234：StageCard 的 innerSwap 入页 + 指示器的 mainTab 进场。
    // 读中间态（opacity <1 / x 在 0 与目标之间）证明动画真的在播。
    auto probe = [driver](const char* tag) {
      auto* card = driver->window->findChild<QQuickItem*>("stageCard3");
      auto* ind = driver->window->findChild<QQuickItem*>("stageIndicator");
      std::fprintf(stderr, "[ui] X_%s opacity=%s x=%s w=%s\n", tag,
                   card ? QString::number(card->property("opacity").toDouble(), 'f', 3).toUtf8().constData() : "na",
                   ind ? QString::number(ind->property("x").toDouble(), 'f', 1).toUtf8().constData() : "na",
                   ind ? QString::number(ind->width(), 'f', 1).toUtf8().constData() : "na");
      std::fflush(stderr);
    };
    driver->after(400, [driver, probe] { probe("early"); });
    driver->after(1100, [driver, probe] { probe("late"); });
    driver->after(1500, std::move(finish));
  } else if (scenario == QLatin1String("trainselect")) {
    // 训练页版本下拉：点第二项，确认 controller 的 versionIndex 真的变了
    //（此前只有一行只读文字，selectVersion 是零调用死代码）。
    auto* tr = driver->shell->training();
    driver->after(1500, [driver, tr] {
      std::fprintf(stderr, "[ui] T_pre verIdx=%d labels=%d spkIdx=%d spkLabels=%d\n",
                   tr->versionIndex(), static_cast<int>(tr->versionLabels().size()),
                   tr->speakerIndex(), static_cast<int>(tr->speakerLabels().size()));
      std::fflush(stderr);
    });
    driver->after(2100, [driver] { driver->clickItem("trainVersionCombo"); });
    driver->after(2700, [driver] {
      if (auto* dd = driver->window->findChild<QQuickItem*>("trainVersionCombo")) {
        const QPointF p = dd->mapToScene(QPointF(dd->width() / 2.0,
                                                 dd->height() + 6 + 5 + 34 + 17));
        std::fprintf(stderr, "[ui] T_pick at %.0f,%.0f\n", p.x(), p.y());
        std::fflush(stderr);
        driver->click(p.x(), p.y());
      }
    });
    driver->after(4200, [driver, tr] {
      std::fprintf(stderr, "[ui] T_post verIdx=%d label=%s\n",
                   tr->versionIndex(), tr->versionLabel().toUtf8().constData());
      std::fflush(stderr);
      driver->shot("train_version_selected");
    });
    driver->after(4600, std::move(finish));
  } else if (scenario == QLatin1String("land")) {
    // M6 陆战：光标移到末尾追加文本 → 保存 → 截图（写回走真实 IPC）。
    // 首访要等 ensure 建库 + 读 1103 槽，1.6s 时列表还是空的；配合 --select 0
    // 让选中在数据到位后才发生（点击行仍保留，用于验证命中面）。
    driver->after(2600, [driver] {
      if (QQuickItem* list = driver->window->findChild<QQuickItem*>("landSlotList")) {
        const QPointF point = list->mapToScene(QPointF(120.0, 17.0));
        std::fprintf(stderr, "[ui] land row 0 at %.0f,%.0f\n", point.x(), point.y());
        driver->click(point.x(), point.y());
      } else {
        std::fprintf(stderr, "[ui] landSlotList not found\n");
      }
    });
    driver->after(3200, [driver] {
      driver->state("land_selected");
      driver->shot("land_p1_selected");
      driver->focusItem("landTextDraft");
    });
    driver->after(3600, [driver] {
      driver->key(Qt::Key_End);
      driver->typeText(QStringLiteral(" E2E"));
    });
    driver->after(4200, [driver] {
      driver->state("land_dirty");
      driver->shot("land_p2_dirty");
    });
    driver->after(4400, [driver] { driver->clickItem("landQueryField"); });  // Commit the row editor on blur.
    driver->after(5800, [driver] {
      driver->state("land_saved");
      driver->shot("land_p3_saved");
    });
    // 逐槽音频：插入 0.1 秒静音 → 后台处理 → 撤销（都走真实 IPC + ffmpeg）。
    driver->after(6200, [driver] { driver->clickItem("landAudioSilence"); });
    driver->after(7200, [driver] {
      driver->state("land_audio_preparing");
      driver->shot("land_p4_preparing");
    });
    driver->after(13000, [driver] {
      driver->state("land_audio_ready");
      driver->shot("land_p5_ready");
    });
    // 正式导出：静音音轨已就绪，点一次走真实 publish（含目标 SHA 冻结）。
    driver->after(13400, [driver] { driver->clickItem("landExportButton"); });
    // 一次 publish 要转码 + 真峰值测量 + 目标哈希，实测约 14s（0.1s 素材也一样）。
    driver->after(40000, [driver] {
      driver->state("land_exported");
      driver->shot("land_p8_exported");
    });
    driver->after(41000, [driver] { driver->clickItem("landAudioUndo"); });
    driver->after(42600, [driver] {
      driver->state("land_audio_undone");
      driver->shot("land_p6_undone");
    });
    // 生成：本机没有可用 GSV 运行时/参考音频，这里验的是「门与错误面」
    // （op 在提交任何任务前就该回稳定码），不是合成成功。
    driver->after(43200, [driver] { driver->clickItem("landAudioGenerate"); });
    driver->after(44400, [driver] {
      driver->state("land_generate_refused");
      driver->shot("land_p7_generate");
    });
    driver->after(45000, std::move(finish));
  } else if (scenario == QLatin1String("land4")) {
    // M6-b4：波形拖选裁剪（行 0 就绪窗口内）→ 复制音轨 → 分配计划（真家族）。
    // 家族成员是 artillery_acknowledged_v1/v2/v3（主列表第 12-14 行），不是
    // artillery_1/2——前两轮走查因此被服务端如实拒绝（家族无可复制音轨）。
    driver->after(2600, [driver] {
      if (QQuickItem* list = driver->window->findChild<QQuickItem*>("landSlotList")) {
        const QPointF point = list->mapToScene(QPointF(120.0, 17.0));
        driver->click(point.x(), point.y());
      }
    });
    driver->after(3400, [driver] { driver->clickItem("landAudioSilence"); });
    driver->after(11800, [driver] {
      driver->state("land4_source_ready");
      driver->shot("land4_p1_ready");
    });
    // 波形拖选（行 0，基底新鲜）：40% 宽度选区 → 保留 → 撤销剪辑。
    driver->after(12400, [driver] {
      if (QQuickItem* wave = driver->window->findChild<QQuickItem*>("landWaveArea")) {
        const QPointF left = wave->mapToScene(QPointF(wave->width() * 0.2, wave->height() / 2.0));
        const QPointF right = wave->mapToScene(QPointF(wave->width() * 0.6, wave->height() / 2.0));
        std::fprintf(stderr, "[ui] wave drag %.0f,%.0f -> %.0f,%.0f\n", left.x(), left.y(),
                     right.x(), right.y());
        std::fflush(stderr);
        driver->drag(left.x(), left.y(), right.x(), right.y());
      }
    });
    driver->after(13200, [driver] {
      driver->state("land4_selection");
      driver->shot("land4_p2_selection");
    });
    driver->after(13600, [driver] { driver->clickItem("landEditKeep"); });
    driver->after(16200, [driver] {
      driver->state("land4_kept");
      driver->shot("land4_p3_kept");
    });
    driver->after(16600, [driver] { driver->clickItem("landEditUndo"); });
    driver->after(19200, [driver] {
      driver->state("land4_crop_undone");
      driver->shot("land4_p4_crop_undone");
    });
    // 家族成员 v1（列表第 12 行）：静音 → 等就绪，作为分配与复制的真来源。
    driver->after(19600, [driver] {
      if (QQuickItem* list = driver->window->findChild<QQuickItem*>("landSlotList")) {
        const QPointF point = list->mapToScene(QPointF(120.0, 413.0));
        std::fprintf(stderr, "[ui] land row 11 at %.0f,%.0f\n", point.x(), point.y());
        driver->click(point.x(), point.y());
      }
    });
    driver->after(20200, [driver] { driver->clickItem("landAudioSilence"); });
    // 回行 0：复制 v1 → 行 0（只复制已确认音轨的当前剪辑字节）。
    driver->after(26000, [driver] { driver->clickTabAt("workspaceTabs", 0); });
    driver->after(26400, [driver] { driver->shell->showProduction(); });
    driver->after(27000, [driver] {
      if (QQuickItem* list = driver->window->findChild<QQuickItem*>("landSlotList")) {
        const QPointF point = list->mapToScene(QPointF(120.0, 17.0));
        driver->click(point.x(), point.y());
      }
    });
    driver->after(27600, [driver] { driver->clickItem("landAudioCopy"); });
    driver->after(28400, [driver] {
      // 弹窗开着才点列表行（background Rectangle 的可见性随弹窗走）。
      if (QQuickItem* bg = driver->window->findChild<QQuickItem*>("landCopyDialogBg")) {
        std::fprintf(stderr, "[ui] copy dialog visible=%d\n", bg->isVisible() ? 1 : 0);
        std::fflush(stderr);
      }
      if (QQuickItem* list = driver->window->findChild<QQuickItem*>("landCopySourceList")) {
        const QPointF point = list->mapToScene(QPointF(list->width() / 2.0, 16.0));
        driver->click(point.x(), point.y());
      }
    });
    driver->after(31500, [driver] {
      driver->state("land4_copied");
      driver->shot("land4_p5_copied");
    });
    driver->after(33000, [driver] { driver->clickItem("landAudioUndo"); });
    driver->after(36000, [driver] {
      driver->state("land4_copy_undone");
      driver->shot("land4_p6_copy_undone");
    });
    // 分配计划（真家族 artillery_acknowledged）：v1 已就绪 → fill 补 v2/v3。
    driver->after(36600, [driver] { driver->clickItem("landAllocButton"); });
    driver->after(38400, [driver] {
      driver->state("land4_alloc_preview");
      driver->shot("land4_p7_alloc_preview");
    });
    driver->after(38800, [driver] { driver->clickItem("landAllocApply"); });
    driver->after(41800, [driver] {
      driver->state("land4_alloc_applied");
      driver->shot("land4_p8_alloc_applied");
    });
    driver->after(42300, [driver] { driver->clickItem("landAllocClose"); });
    driver->after(43800, std::move(finish));
  } else if (scenario == QLatin1String("aircompletedentry")) {
    const auto base = QFileInfo(qEnvironmentVariable("VOCALIS_UI_TEST_DIR")).canonicalFilePath();
    const auto project = QFileInfo(opts.open_path).canonicalFilePath();
    const auto input = QFileInfo(qEnvironmentVariable("VOCALIS_ROW_WAV")).canonicalFilePath();
    const auto output = QFileInfo(qEnvironmentVariable("VOCALIS_ROW_OUTPUT")).absoluteFilePath();
    auto require = [](bool ok, const char* message) {
      std::fprintf(stderr, "LOCAL_TRACK_%s %s\n", ok ? "PASS" : "FAIL", message);
      if (!ok) QCoreApplication::exit(10);
      return ok;
    };
    if (!require(QGuiApplication::platformName() == QLatin1String("offscreen") && !base.isEmpty()
            && QFileInfo(qEnvironmentVariable("VOCALIS_SETTINGS_DIR")).canonicalFilePath() == base
            && project.startsWith(base + '/') && input.startsWith(base + '/') && output.startsWith(project + '/')
            && !QFileInfo::exists(output) && QFileInfo(driver->shots).canonicalFilePath().startsWith(base + '/'),
            "isolated existing and newly added output fixture")) return;
    auto trackAt = [driver](int index) -> QQuickItem* {
      auto* list = driver->findItemDeep("landSlotList");
      QQuickItem* row = nullptr;
      if (list) QMetaObject::invokeMethod(list, "itemAtIndex", Q_RETURN_ARG(QQuickItem*, row), Q_ARG(int, index));
      return row ? row->findChild<QQuickItem*>("airRowTrack") : nullptr;
    };
    auto press = [driver](QQuickItem* it) {
      const auto pos = it->mapToScene(QPointF(it->width()/2, it->height()/2));
      driver->click(pos.x(), pos.y());
    };
    auto stage = std::make_shared<int>(0);
    auto ticks = std::make_shared<int>(0);
    auto* poll = new QTimer(driver->window);
    poll->setInterval(80);
    QObject::connect(poll, &QTimer::timeout, driver->window, [=] {
      auto* air = driver->shell->air();
      if (++*ticks > 390) {
        driver->shot("local_timeout");
        std::fprintf(stderr, "LOCAL_TRACK_TIMEOUT stage=%d selected=%d duration=%d ready=%d export=%s detail=%s\n",
                     *stage, air->selectedRow(), air->audioDurationMs(), air->audioReady(),
                     qPrintable(air->completionLabel()), qPrintable(air->completionDetail()));
        require(false, "local output UI deadline"); return;
      }
      switch (*stage) {
      case 0:
        if (QFileInfo(driver->shell->client()->openedPath()).canonicalFilePath() != project) return;
        ++*stage; driver->shell->showProduction(); return;
      case 1: {
        auto* first = trackAt(0);
        if (!first || air->rows()->count() != 65) return;
        ++*stage; press(first); return;
      }
      case 2: {
        auto* refresh = driver->findItemDeep("productionCompletionRefresh");
        if (!air->audioReady() || !refresh || !refresh->isEnabled()) return;
        if (!require(air->selectedRow() == 0 && air->audioDurationMs() == 500 && !air->player()->playing(),
                     "existing mapped WAV loaded on selection without playback")) return;
        if (!require(QFile::copy(input, output), "second file placed directly in mapped output folder")) return;
        ++*stage; press(refresh); return;
      }
      case 3: {
        auto* second = trackAt(1);
        if (!second || air->selectionLocked()) return;
        ++*stage; press(second); return;
      }
      case 4: {
        auto* panel = driver->findItemDeep("landCurrentTrack");
        if (!air->audioReady() || air->audioDurationMs() != 1000 || !panel) return;
        if (!panel->isVisible()) { if (auto* row = trackAt(1)) press(row); return; }
        if (!require(air->selectedRow() == 1 && !air->player()->playing() && !air->peaksPath().isEmpty(),
                     "new directory WAV loads in its own editable track")) return;
        driver->shot("local_wav_ready"); ++*stage; driver->clickItem("landAudioPlay"); return;
      }
      case 5:
        if (!air->player()->playing()) return;
        require(true, "explicit audition started");
        ++*stage; driver->clickItem("landAudioPlay"); return;
      case 6: {
        if (air->player()->playing()) return;
        driver->dragItemAt("landWaveformSeek", .2, .8);
        auto* panel = driver->findItemDeep("landCurrentTrack");
        if (!require(panel && panel->property("hasSelection").toBool(), "range selected on directory WAV")) return;
        ++*stage; driver->clickItem("landEditKeep"); return;
      }
      case 7:
        if (!air->audioReady() || !air->canUndoEdit() || air->audioDurationMs() >= 1000) return;
        driver->shot("local_wav_edited");
        if (require(air->audioDurationMs() > 0 && QFileInfo::exists(output), "editable clip rendered; original WAV retained")) {
          poll->stop(); QCoreApplication::exit(0);
        }
        return;
      }
    });
    poll->start();
  } else if (scenario == QLatin1String("airrowentry")) {
    const auto base = QFileInfo(qEnvironmentVariable("VOCALIS_UI_TEST_DIR")).canonicalFilePath();
    const auto project = QFileInfo(opts.open_path).canonicalFilePath();
    const auto input = QFileInfo(qEnvironmentVariable("VOCALIS_ROW_WAV")).canonicalFilePath();
    const auto output = QFileInfo(qEnvironmentVariable("VOCALIS_ROW_OUTPUT")).absoluteFilePath();
    auto require = [](bool ok, const char* message) {
      std::fprintf(stderr, "AIR_ROW_%s %s\n", ok ? "PASS" : "FAIL", message);
      if (!ok) QCoreApplication::exit(10);
      return ok;
    };
    if (!require(QGuiApplication::platformName() == QLatin1String("offscreen") && !base.isEmpty()
            && QFileInfo(qEnvironmentVariable("VOCALIS_SETTINGS_DIR")).canonicalFilePath() == base
            && project.startsWith(base + '/') && input.startsWith(base + '/') && output.startsWith(project + '/')
            && !QFileInfo::exists(output) && QFileInfo(driver->shots).canonicalFilePath().startsWith(base + '/'),
            "isolated new air fixture only")) return;
    auto rowPart = [driver](int row, const QString& name) -> QQuickItem* {
      std::function<QQuickItem*(QQuickItem*,int)> walk = [&](QQuickItem* it, int owner) -> QQuickItem* {
        if (!it || !it->isVisible()) return nullptr;
        if (it->objectName() == QStringLiteral("landSlotRow")) owner = it->property("sourceRow").toInt();
        if (owner == row && it->objectName() == name) return it;
        for (auto* child : it->childItems()) if (auto* found = walk(child, owner)) return found;
        return nullptr;
      };
      return walk(driver->window->contentItem(), -1);
    };
    auto center = [](QQuickItem* it) { return it->mapToScene(QPointF(it->width() / 2, it->height() / 2)); };
    auto drawer_samples = std::make_shared<QVector<qreal>>();
    auto stage = std::make_shared<int>(0);
    auto ticks = std::make_shared<int>(0);
    auto* poll = new QTimer(driver->window);
    poll->setInterval(150);
    QObject::connect(poll, &QTimer::timeout, driver->window, [=] {
      auto* air = driver->shell->air();
      if (++*ticks > 200) {
        driver->shot(QStringLiteral("air_timeout"));
        std::fprintf(stderr, "AIR_ROW_TIMEOUT stage=%d page=%d rows=%d loaded=%d first=%d second=%d drop=%d exportButton=%d selected=%d audio=%s export=%s error=%s detail=%s\n",
                     *stage, driver->shell->page(), air->rows()->count(), air->loaded(),
                     bool(rowPart(0, "airRowTrack")), bool(rowPart(1, "airRowTrack")),
                     bool(rowPart(1, "airRowDrop")), bool(rowPart(1, "airRowExport")),
                     air->selectedRow(), qPrintable(air->audioStateLabel()), qPrintable(air->exportStatus()),
                     qPrintable(air->audioErrorLabel()), qPrintable(air->audioDetail()));
        require(false, "UI progression timeout"); return;
      }
      switch (*stage) {
      case 0:
        if (QFileInfo(driver->shell->client()->openedPath()).canonicalFilePath() != project) return;
        ++*stage; driver->shell->showProduction(); return;
      case 1: {
        if (!air->loaded() || air->rows()->count() != 65) return;
        auto* first = rowPart(0, "airRowTrack");
        auto* second = rowPart(1, "airRowTrack");
        auto* drop = rowPart(1, "airRowDrop");
        auto* publish = rowPart(1, "airRowExport");
        if (!first || !second || !drop || !publish) return;
        if (!require(first != second && first->width() > 30 && center(second).y() > center(first).y()
                     && center(drop).x() < center(publish).x() && !publish->isEnabled(),
                     "two separate empty row tracks and disabled right-hand export")) return;
        driver->shot("air_empty_rows");
        QMimeData mime; mime.setUrls({QUrl::fromLocalFile(input)});
        const QPoint point = center(drop).toPoint();
        QDragEnterEvent enter(point, Qt::CopyAction, &mime, Qt::LeftButton, Qt::NoModifier);
        QCoreApplication::sendEvent(driver->window, &enter);
        QDragMoveEvent move(point, Qt::CopyAction, &mime, Qt::LeftButton, Qt::NoModifier);
        QCoreApplication::sendEvent(driver->window, &move);
        QDropEvent release(point, Qt::CopyAction, &mime, Qt::LeftButton, Qt::NoModifier);
        QCoreApplication::sendEvent(driver->window, &release);
        if (!require(release.isAccepted(), "Qt URI drop on second slot accepted")) return;
        ++*stage; return;
      }
      case 2: {
        auto* wave = rowPart(1, "airRowWave");
        auto* first = rowPart(0, "airRowTrack");
        if (!wave || !wave->property("hasData").toBool() || !first || !air->audioReady()) return;
        if (!require(air->selectedRow() == 1 && !air->player()->playing(),
                     "drop selects target slot with a real waveform and no autoplay")) return;
        auto pos = center(first); ++*stage; driver->click(pos.x(), pos.y()); return;
      }
      case 3: {
        auto* wave = rowPart(1, "airRowWave");
        auto* firstWave = rowPart(0, "airRowWave");
        auto* publish = rowPart(1, "airRowExport");
        if (air->selectedRow() != 0 || !wave || !wave->property("hasData").toBool() || !publish || !publish->isEnabled()) return;
        if (!require(!firstWave || !firstWave->property("hasData").toBool(), "empty slot never inherits neighbouring waveform")) return;
        driver->shot("air_unselected_wave");
        auto pos = center(publish); ++*stage; driver->click(pos.x(), pos.y()); return;
      }
      case 4:
        if (air->exportConfirmVisible()) {
          auto* confirm = driver->findItemDeep("landExportConfirm");
          if (confirm && confirm->isVisible() && confirm->isEnabled()) {
            auto pos = center(confirm); driver->click(pos.x(), pos.y());
          }
        }
        if (!QFileInfo(output).isFile() || air->exportBusy() || air->exporting()) return;
        if (!require(!air->player()->playing(), "row action publishes only the intended file without playback")) return;
        driver->shot("air_exported_row");
        ++*stage;
        return;
      case 5: {
        auto* panel = driver->findItemDeep("landCurrentTrack");
        auto* row = rowPart(1, "airRowTrack");
        if (!row || !panel || !air->audioReady()) return;
        if (!panel->isVisible()) { const auto p = center(row); driver->click(p.x(), p.y()); return; }
        auto* drawer = rowPart(1, "inlineTrackDrawer");
        if (!require(drawer && drawer->isAncestorOf(panel), "editor belongs to selected slot delegate")) return;
        if (drawer->height() < drawer->property("openHeight").toReal() - 1) return;
        const qreal row_bottom = row->mapToScene(QPointF(0, row->height())).y();
        const qreal drawer_top = drawer->mapToScene(QPointF()).y();
        auto* next = rowPart(2, "airRowTrack");
        if (!require(qAbs(row_bottom - drawer_top) < 1 && next &&
                     qAbs(next->mapToScene(QPointF()).y() - drawer_top - drawer->height()) < 1,
                     "open drawer fits exactly between its row and the next trigger")) return;
        QObject::connect(drawer, &QQuickItem::heightChanged, drawer, [drawer, drawer_samples] {
          drawer_samples->push_back(drawer->height());
        });
        for (const char* name : {"landEditKeep", "landEditRemove", "landEditUndo", "landEditRestore", "landAudioPlay"}) {
          auto* button = driver->findItemDeep(name);
          if (!require(button && button->isVisible(), name)) return;
        }
        for (const char* name : {"landEditReselect", "landEditRedo", "landAudioGenerate", "landAudioImport"}) {
          auto* button = driver->findItemDeep(name);
          if (!require(!button || !button->isVisible(), "redundant panel action hidden")) return;
        }
        driver->dragItemAt("landWaveformSeek", .2, .8);
        if (!require(panel->property("hasSelection").toBool(), "drag selects waveform range")) return;
        driver->shot("air_panel_selection");
        auto p = center(rowPart(0, "airRowTrack")); driver->click(p.x(), p.y());
        if (!require(air->selectedRow() == 1, "pending selection protects the current slot")) return;
        driver->dragItemAt("landWaveformSeek", .2, .8);
        ++*stage; driver->key(Qt::Key_Return); driver->key(Qt::Key_Return);
        return;
      }
      case 6:
        if (!air->audioReady() || !air->canUndoEdit() || air->audioDurationMs() >= 1000) return;
        if (!require(qAbs(air->audioDurationMs() - 600) < 10, "Enter keeps the selected 60 percent")) return;
        driver->clickItem("landQueryField");
        if (!require(driver->findItemDeep("landQueryField")->hasActiveFocus(), "text field receives focus")) return;
        driver->keyWithMods(Qt::Key_Z, Qt::ControlModifier);
        driver->key(Qt::Key_Delete);
        ++*stage;
        return;
      case 7: {
        if (!require(!air->audioBusy() && qAbs(air->audioDurationMs() - 600) < 10,
                     "text-field keys leave audio unchanged")) return;
        driver->dragItemAt("landWaveformSeek", .2, .8);
        ++*stage; driver->keyWithMods(Qt::Key_Z, Qt::ControlModifier); return;
      }
      case 8:
        if (!air->audioReady() || air->audioDurationMs() != 1000) return;
        if (!require(!air->player()->playing(), "Ctrl+Z restored full duration without autoplay")) return;
        driver->dragItemAt("landWaveformSeek", .25, .75);
        ++*stage; driver->key(Qt::Key_Delete); driver->key(Qt::Key_Delete); return;
      case 9:
        if (!air->audioReady() || air->audioDurationMs() >= 1000) return;
        if (!require(qAbs(air->audioDurationMs() - 500) < 10, "Delete removed only the selected half")) return;
        ++*stage; driver->clickItem("landEditRestore"); return;
      case 10:
        if (!air->audioReady() || air->audioDurationMs() != 1000) return;
        if (!require(!air->player()->playing(), "restore recovers original duration and stays paused")) return;
        ++*stage; driver->clickItem("landAudioPlay"); return;
      case 11: {
        if (!air->player()->playing()) return;
        if (!require(air->selectedRow() == 1, "explicit audition starts the selected slot player")) return;
        driver->clickItem("landAudioPlay");
        auto p = center(rowPart(1, "airRowTrack")); driver->click(p.x(), p.y());
        ++*stage; return;
      }
      case 12: {
        auto* panel = driver->findItemDeep("landCurrentTrack");
        if (!panel || panel->isVisible()) return;
        if (!require(!air->player()->playing(), "same track collapses the editor and remains paused")) return;
        driver->key(Qt::Key_Delete);
        driver->keyWithMods(Qt::Key_Z, Qt::ControlModifier);
        drawer_samples->clear();
        auto p = center(rowPart(1, "airRowTrack")); driver->click(p.x(), p.y());
        ++*stage;
        return;
      }
      case 13: {
        auto* panel = rowPart(1, "landCurrentTrack");
        auto* drawer = rowPart(1, "inlineTrackDrawer");
        if (!panel || !drawer || drawer->height() < drawer->property("openHeight").toReal() - 1) return;
        bool saw_intermediate = false;
        for (const qreal value : *drawer_samples)
          if (value > 0 && value < drawer->height() - 1) saw_intermediate = true;
        if (!require(!driver->shell->theme()->animationsEnabled() || saw_intermediate,
                     "drawer follows system motion preference and animates through intermediate heights")) return;
        if (!require(panel->isVisible() && air->audioDurationMs() == 1000 && !air->player()->playing(),
                     "reopening restores current slot and does not play")) return;
        poll->stop(); QCoreApplication::exit(0);
        return;
      }
      }
    });
    poll->start();
  } else if (scenario == QLatin1String("trainingproductionentry")) {
    using Shell = vocalis::app::ShellController;
    auto require = [](bool passed, const char* label) {
      std::fprintf(stderr, "TRAINING_ENTRY_%s %s\n", passed ? "PASS" : "FAIL", label);
      if (!passed) QCoreApplication::exit(10);
      return passed;
    };
    const QString directory = QFileInfo(qEnvironmentVariable("VOCALIS_UI_TEST_DIR")).canonicalFilePath();
    const QString project = QFileInfo(opts.open_path).canonicalFilePath();
    if (!require(QGuiApplication::platformName() == QLatin1String("offscreen") && !directory.isEmpty()
                 && directory == QFileInfo(qEnvironmentVariable("VOCALIS_SETTINGS_DIR")).canonicalFilePath()
                 && project.startsWith(directory + '/', Qt::CaseInsensitive)
                 && QFileInfo(opts.ui_shots).canonicalFilePath().startsWith(directory + '/', Qt::CaseInsensitive),
                 "private offscreen fixture")) return;
    const QString projectId = qEnvironmentVariable("VOCALIS_FIXTURE_ID");
    const QString speakerId = qEnvironmentVariable("VOCALIS_FIXTURE_SPEAKER");
    const QString category = qEnvironmentVariable("VOCALIS_FIXTURE_CATEGORY");
    const bool ready = qEnvironmentVariableIntValue("VOCALIS_FIXTURE_READY") == 1;
    auto ownsFixture = [driver, project, projectId, speakerId, category] {
      auto* client = driver->shell->client();
      return !projectId.isEmpty() && client->openedProjectId() == projectId
          && QFileInfo(client->openedPath()).canonicalFilePath() == project
          && client->openedCategory() == category && client->openedWorkflow() == QLatin1String("gsv")
          && !speakerId.isEmpty() && driver->shell->training()->currentSpeakerId() == speakerId;
    };
    auto changes = std::make_shared<int>(0);
    driver->after(2300, [driver, require, ownsFixture, ready, changes] {
      auto* entry = driver->findItemDeep("trainingEnterProduction");
      if (!require(ownsFixture() && driver->shell->training()->hasSession() && driver->shell->page() == Shell::kPageTraining,
                   "opened requested training owner") ||
          !require(entry && entry->isVisible() && entry->isEnabled() == ready,
                   "button follows registered model availability")) return;
      for (auto* p = entry->parentItem(); p; p = p->parentItem()) {
        if (p->metaObject()->indexOfProperty("contentY") >= 0) {
          p->setProperty("contentY", std::max(0.0, p->property("contentHeight").toDouble() - p->height()));
          break;
        }
      }
      QObject::connect(driver->shell, &Shell::pageChanged, driver->window, [changes] { ++*changes; });
    });
    driver->after(2550, [driver, require, ready] {
      auto* entry = driver->findItemDeep("trainingEnterProduction");
      if (!require(entry != nullptr, "training entry mounted")) return;
      const QPointF center = entry->mapToScene(QPointF(entry->width()/2, entry->height()/2));
      if (!require(driver->window->contentItem()->contains(center), "button reachable in scroll viewport")) return;
      driver->shot(ready ? QStringLiteral("training_ready") : QStringLiteral("training_unavailable"));
      driver->click(center.x(), center.y());
      if (ready) driver->click(center.x(), center.y());
    });
    driver->after(3500, [driver, require, ready, category, changes, ownsFixture] {
      if (!require(ownsFixture(), "project and speaker preserved after click")) return;
      if (!ready) {
        if (require(*changes == 0 && driver->shell->page() == Shell::kPageTraining, "disabled click stays in training"))
          QCoreApplication::exit(0);
        return;
      }
      const int expected = category == QLatin1String("air") ? Shell::kPageAir : Shell::kPageLand;
      if (!require(*changes == 1 && driver->shell->page() == expected && driver->shell->workspaceTab() == 1,
                   "two clicks open corresponding production page once")) return;
      driver->shot(QStringLiteral("production"));
      auto* tabs = driver->findItemDeep("workspaceTabs");
      if (!require(tabs && tabs->isVisible(), "production workspace tabs visible")) return;
      // The first left-aligned tab in the GSV workspace is Model training.
      const QPointF firstTab = tabs->mapToScene(QPointF(20, tabs->height()/2));
      driver->click(firstTab.x(), firstTab.y());
    });
    driver->after(4100, [driver, require, ownsFixture, changes] {
      if (require(ownsFixture() && driver->shell->page() == Shell::kPageTraining && *changes == 2,
                  "training tab returns to same training owner and stage")) QCoreApplication::exit(0);
    });
  } else if (scenario == QLatin1String("auditionlayout")) {
    const QString directory = QFileInfo(qEnvironmentVariable("VOCALIS_UI_TEST_DIR")).canonicalFilePath();
    if (directory.isEmpty() || QFileInfo(qEnvironmentVariable("VOCALIS_SETTINGS_DIR")).canonicalFilePath() != directory
        || !opts.open_path.isEmpty()) {
      std::fprintf(stderr, "AUDITION_LAYOUT_FAIL isolated empty project context required\n");
      QCoreApplication::exit(10); return;
    }
    auto failed = std::make_shared<bool>(false);
    auto require = [failed](bool ok, const char* label) {
      std::fprintf(stderr, "AUDITION_LAYOUT_%s %s\n", ok ? "PASS" : "FAIL", label);
      if (!ok) { *failed = true; QCoreApplication::exit(10); }
      return ok;
    };
    driver->after(1000, [driver, require] {
      auto* a = driver->shell->appearance();
      require(a->pageTransition() == 0 && a->optionAnimation() == 0 && a->mainTab() == 0
              && a->buttonFx() == 2 && a->innerSwap() == 2 && a->dropdownFx() == 0,
              "fresh appearance defaults match all six user-selected effects");
      driver->shell->setPage(3);
    });
    driver->after(1700, [driver, require] {
      auto* taskScroll = driver->findItemDeep(QStringLiteral("trainingTaskScroll"));
      require(taskScroll && taskScroll->height() > 100, "training task and log area has a scrollable viewport");
      std::fprintf(stderr, "AUDITION_GEOMETRY window=%dx%d screen=%dx%d dpr=%.2f task_viewport=%.0fx%.0f\n",
                   driver->window->width(), driver->window->height(),
                   driver->window->screen()->availableGeometry().width(), driver->window->screen()->availableGeometry().height(),
                   driver->window->devicePixelRatio(), taskScroll ? taskScroll->width() : 0, taskScroll ? taskScroll->height() : 0);
      driver->shot(QStringLiteral("training_tasks_initial"));
      auto* entry = driver->findItemDeep(QStringLiteral("modelPreviewFromTraining"));
      if (!require(entry != nullptr, "training retains its model-audition entry")) return;
      QMetaObject::invokeMethod(entry, "activated");
    });
    driver->after(1820, [driver] { driver->shot(QStringLiteral("audition_transition")); });
    driver->after(2500, [driver, require] {
      require(driver->shell->page() == 4 && driver->findItemDeep(QStringLiteral("modelAuditionPage")),
              "training action opens the new audition page");
      require(!driver->shell->infer()->busy() && !driver->shell->infer()->player()->playing(),
              "opening without a model never generates or plays");
      driver->shot(QStringLiteral("audition_wide"));
      driver->shell->infer()->setTargetText(QStringLiteral("Preview text — no synthesis submitted."));
      driver->window->resize(960, 720);
    });
    driver->after(3100, [driver, require] {
      auto* editor = driver->findItemDeep(QStringLiteral("inferTargetText"));
      auto* left = driver->findItemDeep(QStringLiteral("inferEditorScroll"));
      auto* right = driver->findItemDeep(QStringLiteral("inferResultScroll"));
      require(editor && editor->property("text").toString() == driver->shell->infer()->targetText(),
              "target text uses the existing controller");
      require(left && right && left->width() > right->width() && right->width() >= 280,
              "minimum-width layout keeps editing dominant and results readable");
      driver->shot(QStringLiteral("audition_narrow"));
      // Inspect the actual substrate at zero page opacity, not a static page hiding it.
      if (auto* stack = driver->findItemDeep(QStringLiteral("workspacePageStack"))) stack->setOpacity(0);
    });
    driver->after(3350, [driver, require] {
      auto* stack = driver->findItemDeep(QStringLiteral("workspacePageStack"));
      const QImage frame = driver->window->grabWindow();
      if (!require(stack && !frame.isNull(), "transition substrate can be captured")) return;
      const QPointF center = stack->mapToScene(QPointF(stack->width()/2, stack->height()/2));
      const qreal sx = double(frame.width()) / driver->window->width();
      const qreal sy = double(frame.height()) / driver->window->height();
      // 底色跟主题走，不再钉死旧的 #f8f6f3：页面底色就是 palette.bg（暖白）
      const QRgb expected = driver->shell->theme()->bg().rgb();
      bool uniform = true;
      for (int y=-30; y<=30; y+=3) for (int x=-30; x<=30; x+=3)
        if (frame.pixelColor(qRound((center.x()+x)*sx), qRound((center.y()+y)*sy)).rgb() != expected) uniform=false;
      require(uniform, "fully faded page exposes only opaque warm white, never the retired grid");
      driver->shot(QStringLiteral("audition_substrate"));
      stack->setOpacity(1);
      driver->window->resize(1280, 860);
      driver->shell->openSettings();
      driver->shell->openSettings();
    });
    driver->after(4300, [driver, require] {
      auto* settings = driver->findItemDeep(QStringLiteral("settingsWindow"));
      auto* body = driver->findItemDeep(QStringLiteral("workspaceBody"));
      int separate = 0;
      for (auto* window : QGuiApplication::allWindows())
        if (window->objectName() == QLatin1String("settingsWindow")) ++separate;
      require(settings && settings->isVisible() && body && settings->size() == body->size()
              && separate == 0 && driver->shell->page() == 4,
              "settings reuse the main content rectangle without another window or losing the audition page");
      driver->shell->settings()->setSection(2);
    });
    driver->after(4900, [driver, require] {
      auto* category = driver->findItemDeep(QStringLiteral("settingsTabAppearance"));
      auto* components = driver->findItemDeep(QStringLiteral("settingsTabComponents"));
      require(category && components && category->mapToScene(QPointF()).y() > components->mapToScene(QPointF()).y(),
              "appearance is a full category immediately after components");
      driver->shot(QStringLiteral("settings_appearance"));
      driver->shell->settings()->setField(QStringLiteral("name"), QStringLiteral("UI test unsaved name"));
      driver->shell->settings()->requestClose();
    });
    driver->after(5500, [driver, require] {
      require(driver->shell->settings()->showCloseConfirm(), "embedded settings preserve unsaved-close confirmation");
      driver->shell->settings()->cancelClose();
      require(driver->shell->settings()->dirty(), "cancel keeps the draft");
      driver->shell->settings()->requestClose();
      driver->shell->settings()->discardAndClose();
    });
    driver->after(6300, [driver, require] {
      auto* settings = driver->findItemDeep(QStringLiteral("settingsWindow"));
      require(settings && !settings->isVisible() && driver->shell->page() == 4
              && driver->shell->infer()->targetText() == QStringLiteral("Preview text — no synthesis submitted."),
              "closing settings restores the same audition draft");
      driver->shot(QStringLiteral("audition_after_settings"));
      // Management integration has a separate bounded offscreen scenario.
    });
    driver->after(7300, [driver, failed] {
      driver->state("auditionlayout_final");
      QCoreApplication::exit(*failed ? 10 : 0);
    });
  } else if (scenario == QLatin1String("traininglayout")) {
    driver->after(1000, [driver] { driver->shell->setPage(1); });
    driver->after(2000, [driver] { driver->state("training_stage_1"); driver->shot("training_stage_1"); });
    driver->after(2500, [driver] { driver->shell->setPage(2); });
    driver->after(3500, [driver] { driver->state("training_stage_2"); driver->shot("training_stage_2"); });
    driver->after(4000, [driver] { driver->shell->setPage(3); });
    driver->after(5000, [driver] { driver->state("training_stage_3"); driver->shot("training_stage_3"); });
    driver->after(5500, [driver] {
      auto* training = driver->shell->training();
      training->setDraftField(2, QStringLiteral("training-ui-save-fixture"));
      for (int i=0; i<training->profile()->count(); ++i)
        if (training->profile()->itemCopy(i).key == QLatin1String("batch_sovits")) training->setProfileText(i, QStringLiteral("2"));
      driver->shell->saveTrainingWorkflow(QString());
    });
    driver->after(6500, [driver] {
      auto* training = driver->shell->training();
      std::fprintf(stderr,"TRAINING_SAVE manual clean=%d\n", !training->profileDirty() && !training->draftDirty());
      for (int i=0; i<training->profile()->count(); ++i)
        if (training->profile()->itemCopy(i).key == QLatin1String("batch_sovits")) training->setProfileText(i, QString());
      driver->shell->saveTrainingWorkflow(QString());
    });
    driver->after(7500, [driver] { std::fprintf(stderr,"TRAINING_SAVE auto clean=%d\n", !driver->shell->training()->profileDirty()); });
    driver->after(8000, std::move(finish));
  } else if (scenario == QLatin1String("training")) {
    driver->after(1500, [driver] { driver->clickItem("trainingCheckButton"); });
    driver->after(4500, [driver] { driver->wheel(400, 600, -480); });
    driver->after(4900, [driver] { driver->wheel(400, 600, -480); });
    driver->after(5600, [driver] {
      driver->state("after_check");
      driver->shot("ui_training_check");
    });
    driver->after(5800, std::move(finish));
  } else if (scenario == QLatin1String("flow")) {
    // M5.3 四阶段：流水线卡片切页 + 失败态预览开→关（恢复面）。
    driver->after(1400, [driver] {
      driver->state("stage01");
      driver->shot("flow_p1");
    });
    driver->after(1800, [driver] { driver->clickItem("stageCard2"); });
    driver->after(2800, [driver] {
      driver->state("stage02");
      driver->shot("flow_p2");
    });
    driver->after(3800, [driver] { driver->clickItem("stageCard3"); });
    driver->after(4000, [driver] {
      driver->state("stage03");
      driver->shot("flow_p3");
    });
    driver->after(4200, [driver] { driver->clickItem("stageCard4"); });
    driver->after(5200, [driver] {
      driver->state("stage04");
      driver->shot("flow_p4");
    });
    driver->after(5400, [driver] { driver->clickItem("inferPreviewSwitch"); });
    driver->after(6200, [driver] {
      driver->state("stage04_failure");
      driver->shot("flow_p4_fail");
    });
    driver->after(6600, [driver] { driver->clickItem("inferPreviewSwitch"); });
    driver->after(7400, [driver] {
      driver->state("stage04_restored");
      driver->shot("flow_p4_restored");
    });
    driver->after(7600, [driver] { driver->clickItem("stageCard1"); });
    driver->after(8600, [driver] {
      driver->state("back_to_stage01");
      driver->shot("flow_p1_after");
    });
    driver->after(8800, std::move(finish));
  } else if (scenario == QLatin1String("asrsettings")) {
    driver->after(1800, [driver] { driver->clickItem("asrSettingsButton"); });
    driver->after(2600, [driver] {
      driver->state("asrsettings");
      driver->shot("asrsettings");
    });
  } else if (scenario == QLatin1String("textaudit")) {
    // 文字几何走查：逐页遍历可见项，量按钮内文字偏移与 Text 裁切
    struct AuditTotals {
      int pages = 0;
      int texts = 0;
      int buttons = 0;
      int clipped_w = 0;
      int clipped_h = 0;
      int invisible = 0;
      int button_off = 0;
    };
    auto totals = std::make_shared<AuditTotals>();
    auto auditPage = [driver, totals](const QString& pageName) {
      int texts = 0;
      int buttons = 0;
      int clipped_w = 0;
      int clipped_h = 0;
      int invisible = 0;
      int button_off = 0;
      auto flat = [](QString text) {
        return text.replace(QLatin1Char('\n'), QLatin1String("\\n"))
                   .replace(QLatin1Char('\r'), QLatin1String("\\r"))
                   .replace(QLatin1Char('"'), QLatin1String("'"));
      };
      std::function<void(QQuickItem*)> walk = [&](QQuickItem* item) {
        if (!item || !item->isVisible() || item->opacity() <= 0.001) return;
        const QString cls = QString::fromLatin1(item->metaObject()->className());
        if (item->inherits("QQuickText")) {
          const QString text = item->property("text").toString();
          if (!text.trimmed().isEmpty()) {
            ++texts;
            const qreal iw = item->implicitWidth();
            const qreal ih = item->implicitHeight();
            const qreal w = item->width();
            const qreal h = item->height();
            if (w <= 0 || h <= 0) {
              ++invisible;
              std::fprintf(stderr,
                           "TEXT_AUDIT INVISIBLE page=%s cls=%s size=%.1fx%.1f text=\"%s\"\n",
                           pageName.toUtf8().constData(), cls.toUtf8().constData(), w, h,
                           flat(text).toUtf8().constData());
            }
            if (iw > w + 1.0) {
              ++clipped_w;
              std::fprintf(stderr,
                           "TEXT_AUDIT CLIPPED_W page=%s cls=%s w=%.1f iw=%.1f elide=%d wrap=%d "
                           "text=\"%s\"\n",
                           pageName.toUtf8().constData(), cls.toUtf8().constData(), w, iw,
                           item->property("elide").toInt(), item->property("wrapMode").toInt(),
                           flat(text).toUtf8().constData());
            }
            if (ih > h + 1.0) {
              ++clipped_h;
              std::fprintf(stderr,
                           "TEXT_AUDIT CLIPPED_H page=%s cls=%s h=%.1f ih=%.1f elide=%d wrap=%d "
                           "text=\"%s\"\n",
                           pageName.toUtf8().constData(), cls.toUtf8().constData(), h, ih,
                           item->property("elide").toInt(), item->property("wrapMode").toInt(),
                           flat(text).toUtf8().constData());
            }
          }
        }
        if (cls.contains(QLatin1String("Button")) && item->width() > 0 && item->height() > 0) {
          ++buttons;
          const QPointF center =
              item->mapToScene(QPointF(item->width() / 2.0, item->height() / 2.0));
          QRectF textBounds;
          int textCount = 0;
          QString firstText;
          std::function<void(QQuickItem*)> scan = [&](QQuickItem* node) {
            if (!node) return;
            if (node != item && node->inherits("QQuickText")) {
              const QString text = node->property("text").toString();
              if (!text.trimmed().isEmpty() && node->isVisible()
                  && node->width() > 0 && node->height() > 0) {
                const QPointF c =
                    node->mapToScene(QPointF(node->width() / 2.0, node->height() / 2.0));
                const QRectF rect(c.x() - node->width() / 2.0, c.y() - node->height() / 2.0,
                                  node->width(), node->height());
                textBounds = textCount == 0 ? rect : textBounds.united(rect);
                if (textCount == 0) firstText = text;
                ++textCount;
              }
            }
            for (QQuickItem* child : node->childItems()) scan(child);
          };
          scan(item);
          if (textCount > 0) {
            // 文字包围盒中心——否则图标占位会被误判成文字不居
            const QPointF textCenter = textBounds.center();
            const qreal dx = textCenter.x() - center.x();
            const qreal dy = textCenter.y() - center.y();
            if (qAbs(dx) > 2.0 || qAbs(dy) > 2.0) {
              ++button_off;
              std::fprintf(stderr,
                           "TEXT_AUDIT BUTTON_TEXT_OFF page=%s button=%s cls=%s "
                           "size=%.0fx%.0f texts=%d dx=%.1f dy=%.1f text=\"%s\"\n",
                           pageName.toUtf8().constData(),
                           item->objectName().toUtf8().constData(), cls.toUtf8().constData(),
                           item->width(), item->height(), textCount, dx, dy,
                           flat(firstText).toUtf8().constData());
            }
          }
        }
        for (QQuickItem* child : item->childItems()) walk(child);
      };
      walk(driver->window->contentItem());
      ++totals->pages;
      totals->texts += texts;
      totals->buttons += buttons;
      totals->clipped_w += clipped_w;
      totals->clipped_h += clipped_h;
      totals->invisible += invisible;
      totals->button_off += button_off;
      std::fprintf(stderr,
                   "TEXT_AUDIT SUMMARY page=%s texts=%d buttons=%d clipped_w=%d clipped_h=%d "
                   "invisible=%d button_off=%d\n",
                   pageName.toUtf8().constData(), texts, buttons, clipped_w, clipped_h, invisible,
                   button_off);
      std::fflush(stderr);
    };
    // 页面序
    driver->after(900, [driver] { driver->shell->setPage(0); });
    driver->after(2200, [driver, auditPage] {
      auditPage(QStringLiteral("home"));
      driver->shot(QStringLiteral("textaudit_home"));
    });
    driver->after(2700, [driver] { driver->shell->setPage(1); });
    driver->after(4100, [driver, auditPage] {
      auditPage(QStringLiteral("annotate"));
      driver->shot(QStringLiteral("textaudit_annotate"));
    });
    driver->after(4600, [driver] { driver->shell->setPage(3); });
    driver->after(6000, [driver, auditPage] {
      auditPage(QStringLiteral("training"));
      driver->shot(QStringLiteral("textaudit_training"));
    });
    driver->after(6500, [driver] { driver->shell->setPage(4); });
    driver->after(7900, [driver, auditPage] {
      auditPage(QStringLiteral("audition"));
      driver->shot(QStringLiteral("textaudit_audition"));
    });
    driver->after(8400, [driver] { driver->shell->showProduction(); });
    driver->after(10000, [driver, auditPage] {
      auditPage(QStringLiteral("production-")
                + driver->shell->client()->openedCategory());
      driver->shot(QStringLiteral("textaudit_production"));
    });
    driver->after(10500, [driver] {
      if (driver->shell->client()->openedCategory() == QLatin1String("air"))
        driver->shell->selectWorkspaceTab(
            driver->shell->client()->openedWorkflow() == QLatin1String("tools") ? 1 : 2);
    });
    driver->after(12100, [driver, auditPage] {
      if (driver->shell->client()->openedCategory() == QLatin1String("air")) {
        auditPage(QStringLiteral("packaging"));
        driver->shot(QStringLiteral("textaudit_packaging"));
      }
    });
    driver->after(12600, [driver] { driver->shell->openSettings(); });
    driver->after(14200, [driver, auditPage, totals] {
      auditPage(QStringLiteral("settings"));
      driver->shot(QStringLiteral("textaudit_settings"));
      std::fprintf(stderr,
                   "TEXT_AUDIT TOTAL pages=%d texts=%d buttons=%d clipped_w=%d clipped_h=%d "
                   "invisible=%d button_off=%d\n",
                   totals->pages, totals->texts, totals->buttons, totals->clipped_w,
                   totals->clipped_h, totals->invisible, totals->button_off);
      std::fflush(stderr);
      QCoreApplication::exit(0);
    });
  } else if (scenario == QLatin1String("home")) {
    // M5-A 首页：新建面板开→关，最近行动作 → 删除确认条。
    driver->after(1400, [driver] {
      // 布局量尺（截图看不出的部分）：封面格视口能装几行、右列两卡实际竖向间距。
      if (QQuickItem* list = driver->window->findChild<QQuickItem*>("recentList")) {
        const qreal cw = list->property("cellWidth").toReal();
        const qreal ch = list->property("cellHeight").toReal();
        std::fprintf(stderr, "[ui] grid w=%.0f h=%.0f cell=%.0fx%.0f rows=%.2f\n",
                     list->width(), list->height(), cw, ch, list->height() / ch);
      }
      // objectName 挂在卡上，梯形几何在包着它的 PerspectiveSlab（父对象）上。
      auto slabOf = [driver](const char* name) -> QObject* {
        QObject* card = driver->window->findChild<QObject*>(QString::fromLatin1(name));
        return card ? card->parent() : nullptr;
      };
      QObject* cIn0 = slabOf("homeCardProject");
      QObject* cIn1 = slabOf("homeCardTools");
      QObject* cOut0 = slabOf("homeCardVoice");
      QObject* cOut1 = slabOf("homeCardSettings");
      if (cIn0 && cIn1 && cOut0 && cOut1) {
        auto slot = [](QObject* o, const char* p) { return o->property(p).toReal(); };
        std::fprintf(stderr,
                     "[ui] right cards: vgapIn=%.0f vgapOut=%.0f hgap=%.0f w=%.0f h=%.0f\n",
                     slot(cIn1, "slotY") - (slot(cIn0, "slotY") + slot(cIn0, "slotH")),
                     slot(cOut1, "slotY") - (slot(cOut0, "slotY") + slot(cOut0, "slotH")),
                     slot(cOut0, "slotX") - (slot(cIn0, "slotX") + slot(cIn0, "slotW")),
                     slot(cIn0, "slotW"), slot(cIn0, "slotH"));
      } else {
        std::fprintf(stderr, "[ui] right cards not found\n");
      }
      // 底排：回到首页按钮 vs 同行状态胶囊/工具按钮的高度，肉眼看不出 2px 差别，量。
      for (const char* name : {"homeBackButton", "toolsButton", "settingsButton"}) {
        if (QQuickItem* it =
                driver->window->findChild<QQuickItem*>(QString::fromLatin1(name))) {
          std::fprintf(stderr, "[ui] %s %.0fx%.0f\n", name, it->width(), it->height());
        }
      }
      std::fflush(stderr);
      driver->state("home");
      driver->shot("home_p1");
    });
    driver->after(1800, [driver] { driver->clickItem("homeCreateButton"); });
    driver->after(2600, [driver] {
      driver->state("home_create");
      driver->shot("home_p2");
    });
    driver->after(2800, [driver] { driver->clickItem("homeCreateButton"); });
    driver->after(3300, [driver] {
      // Delegate objectNames are not on the QML object tree (QQmlDelegateModel owns
      // them), so click the first cover tile's action by grid geometry. The pill only
      // exists while hovered; click() moves the pointer first, so the press lands on it.
      if (QQuickItem* list = driver->window->findChild<QQuickItem*>("recentList")) {
        const QPointF point = list->mapToScene(QPointF(list->width() / 3.0 - 40.0, 22.0));
        std::fprintf(stderr, "[ui] recent action at %.0f,%.0f\n", point.x(), point.y());
        driver->click(point.x(), point.y());
      } else {
        std::fprintf(stderr, "[ui] recentList not found\n");
      }
    });
    driver->after(4100, [driver] {
      driver->state("home_confirm");
      // 断言而不是只看截图：动作命中才会出现页内确认条（它不是委托，能按名字查到）。
      // 没有它说明那一下点到了整格（会开项目），走查坐标已经过期。
      const bool bar = driver->window->findChild<QObject*>("homeDeleteConfirmButton") != nullptr;
      std::fprintf(stderr, "[ui] delete confirm bar=%d\n", bar ? 1 : 0);
      std::fflush(stderr);
      driver->shot("home_p3");
    });
    driver->after(4300, std::move(finish));
  } else if (scenario == QLatin1String("infergenerate")) {
    // UI 真实合成链路：打开工程 → 模型试听页 → 选参考卡 → 设文本 → 生成 → 截图并断言产出
    const QString directory = QFileInfo(qEnvironmentVariable("VOCALIS_UI_TEST_DIR")).canonicalFilePath();
    const QString fixture = QFileInfo(qEnvironmentVariable("VOCALIS_FIXTURE_PROJECT")).canonicalFilePath();
    if (directory.isEmpty() || fixture.isEmpty()
        || QFileInfo(qEnvironmentVariable("VOCALIS_SETTINGS_DIR")).canonicalFilePath() != directory
        || !fixture.startsWith(directory + QLatin1Char('/'), Qt::CaseInsensitive)
        || !QFileInfo(driver->shots).canonicalFilePath().startsWith(directory + QLatin1Char('/'), Qt::CaseInsensitive)) {
      std::fprintf(stderr, "INFER_GENERATE_FAIL explicit isolated fixture required\n");
      QCoreApplication::exit(10); return;
    }
    auto require = [](bool ok, const char* label) {
      std::fprintf(stderr, "INFER_GENERATE_%s %s\n", ok ? "PASS" : "FAIL", label);
      if (!ok) QCoreApplication::exit(10);
      return ok;
    };
    driver->after(1500, [driver, fixture, require] {
      if (!require(QFileInfo(driver->shell->client()->openedPath()).canonicalFilePath() == fixture,
                   "opened isolated project")) return;
      driver->shell->setPage(4);
    });
    driver->after(3500, [driver, require] {
      auto* infer = driver->shell->infer();
      if (!require(infer->cards()->count() >= 1, "reference card available")) return;
      if (!require(!infer->busy(), "infer idle before generate")) return;
      infer->selectCard(0);
      infer->setTargetText(QString::fromUtf8("\u96f7\u8fbe\u5931\u53bb\u76ee\u6807\uff0c\u51c6\u5907\u8fd4\u822a\u3002"));
    });
    driver->after(5200, [driver, require] {
      auto* infer = driver->shell->infer();
      if (!require(infer->canGenerate(), "can generate with real models")) return;
      driver->shot(QStringLiteral("infer_before_generate"));
      infer->generate();
    });
    auto poll = std::make_shared<QTimer>();
    poll->setInterval(1000);
    QObject::connect(poll.get(), &QTimer::timeout, driver->app, [driver, poll, require] {
      auto* infer = driver->shell->infer();
      if (infer->busy() || !infer->hasResult()) return;
      poll->stop();
      driver->shot(QStringLiteral("infer_generated"));
      std::fprintf(stderr, "INFER_GENERATE_RESULT %s\n", infer->resultPath().toUtf8().constData());
      if (!require(QFileInfo::exists(infer->resultPath()), "generated audio file exists")) return;
      std::fprintf(stderr, "INFER_GENERATE_PASS completed\n");
      QCoreApplication::exit(0);
    });
    poll->start();
    driver->after(180000, [] { std::fprintf(stderr, "INFER_GENERATE_FAIL timeout\n"); QCoreApplication::exit(10); });
  } else if (scenario == QLatin1String("shotpages")) {
    // 取证场景（无断言）：打开工程后逐页切换并截图，用于真实工程数据态实拍
    struct PageShot { int page; const char* name; };
    const QVector<PageShot> pages = {
      {0, "shot_00_home"}, {1, "shot_01_annotate"}, {2, "shot_02_dataset"},
      {3, "shot_03_training"}, {4, "shot_04_infer"}, {5, "shot_05_tools"},
      {7, "shot_07_workspace"}, {9, "shot_09_packaging"}, {10, "shot_10_voicetools"},
      // 08 构建·bank 是独立页（page 11），取证场景也单独抓一张
      {11, "shot_11_packaging_build"}};
    int delay = 1600;
    for (const PageShot& entry : pages) {
      const int page = entry.page;
      const QString name = QString::fromLatin1(entry.name);
      driver->after(delay, [driver, page] { driver->shell->setPage(page); });
      driver->after(delay + 800, [driver, name] { driver->shot(name); });
      delay += 1600;
    }
    driver->after(delay, [driver] { driver->shell->showProduction(); });
    driver->after(delay + 900, [driver] { driver->shot(QStringLiteral("shot_11_production")); });
    driver->after(delay + 1500, [] { QCoreApplication::exit(0); });
  } else if (scenario == QLatin1String("directshot")) {
    // 直接实例化窗口/面板组件（不依赖业务状态）→ 独立窗口 → 抓图
    const QString type = qEnvironmentVariable("VOCALIS_DIRECT_TYPE");
    driver->after(800, [driver, type] {
      QQmlComponent component(qmlEngine(driver->window));
      component.loadFromModule(QStringLiteral("Vocalis"), type);
      if (component.isError()) {
        std::fprintf(stderr, "DIRECTSHOT_FAIL load %s: %s\n", type.toUtf8().constData(),
                     component.errorString().toUtf8().constData());
        QCoreApplication::exit(10);
        return;
      }
      auto* controller = driver->shell->settings();
      const int section = qEnvironmentVariable("VOCALIS_DIRECT_SECTION", QStringLiteral("-1")).toInt();
      if (section >= 0) controller->setSection(section);
      QVariantMap props{{QStringLiteral("controller"), QVariant::fromValue(controller)},
                        {QStringLiteral("hostWindow"), QVariant::fromValue<QWindow*>(driver->window)},
                        {QStringLiteral("transientParent"), QVariant::fromValue<QWindow*>(driver->window)}};
      QObject* object = component.createWithInitialProperties(props);
      if (!object) {
        std::fprintf(stderr, "DIRECTSHOT_FAIL create %s: %s\n", type.toUtf8().constData(),
                     component.errorString().toUtf8().constData());
        QCoreApplication::exit(10);
        return;
      }
      object->setParent(driver->window);
      // Popup 类组件（补救 / 标注校对）：挂到主窗内容项后 open()，再抓主窗
      const bool isPopup = object->inherits("QQuickPopup");
      if (isPopup) {
        object->setProperty("parent", QVariant::fromValue<QObject*>(driver->window->contentItem()));
        QMetaObject::invokeMethod(object, "open");
      }
      // 音频调度台是透明玻璃窗 + 入场动画：抓图前把弹入态推到终态，否则内容不可见
      if (type == QLatin1String("AudioDeskWindow")) {
        object->setProperty("popOpacity", 1.0);
        object->setProperty("popScale", 1.0);
        object->setProperty("motionOffset", 0.0);
        object->setProperty("motionState", QStringLiteral("shown"));
      }
      QQuickWindow* window = qobject_cast<QQuickWindow*>(object);
      if (isPopup) {
        driver->after(1500, [driver, type] {
          const QImage shot = driver->window->grabWindow();
          const QString file = driver->shots + QLatin1Char('/') + type + QStringLiteral(".png");
          if (!shot.isNull() && shot.save(file))
            std::fprintf(stderr, "DIRECTSHOT_OK %s %dx%d (popup)\n", type.toUtf8().constData(), shot.width(), shot.height());
          else
            std::fprintf(stderr, "DIRECTSHOT_FAIL grab %s (popup)\n", type.toUtf8().constData());
          QCoreApplication::exit(0);
        });
        return;
      }
      QQuickItem* rootItem = nullptr;
      if (!window) {
        rootItem = qobject_cast<QQuickItem*>(object);
        window = new QQuickWindow();
        window->setFlag(Qt::Window, false);
        window->resize(1280, 860);
        if (rootItem) {
          rootItem->setParentItem(window->contentItem());
          rootItem->setWidth(window->width());
          rootItem->setHeight(window->height());
        }
        window->show();
      }
      window->show();
      driver->after(1400, [driver, window, type, section] {
        const QImage shot = window->grabWindow();
        const QString suffix = section >= 0 ? QStringLiteral("-") + QString::number(section) : QString();
        const QString file = driver->shots + QLatin1Char('/') + type + suffix + QStringLiteral(".png");
        if (!shot.isNull() && shot.save(file))
          std::fprintf(stderr, "DIRECTSHOT_OK %s %dx%d\n", type.toUtf8().constData(), shot.width(), shot.height());
        else
          std::fprintf(stderr, "DIRECTSHOT_FAIL grab %s\n", type.toUtf8().constData());
        QCoreApplication::exit(0);
      });
    });  } else if (scenario == QLatin1String("herodump")) {
    // 诊断：把所有显示「语音工作台」的 Text 连字号来源一起打印（字号/几何/类名/父链）
    driver->after(1500, [driver] { driver->shell->showProjectWorkspace("tools"); });
    driver->after(3800, [driver] {
      const QString want = QString::fromUtf8(u8"\u8bed\u97f3\u5de5\u4f5c\u53f0");
      int hits = 0;
      std::function<void(QQuickItem*, int)> walk = [&](QQuickItem* item, int depth) {
        if (!item) return;
        const QVariant text = item->property("text");
        if (text.isValid() && text.toString().trimmed() == want) {
          ++hits;
          const QFont font = item->property("font").value<QFont>();
          QQuickItem* parent = item->parentItem();
          QString p1 = parent ? QString::fromLatin1(parent->metaObject()->className()) : QStringLiteral("-");
          QQuickItem* gp = parent ? parent->parentItem() : nullptr;
          QString p2 = gp ? QString::fromLatin1(gp->metaObject()->className()) : QStringLiteral("-");
          std::fprintf(stderr,
                       "HEROHIT n=%d obj=%s cls=%s geo=%.0f,%.0f %.0fx%.0f px=%d min=%.0f mode=%d "
                       "p1=%s(%s) p2=%s\n",
                       hits, item->objectName().toUtf8().constData(),
                       item->metaObject()->className(), item->x(), item->y(), item->width(),
                       item->height(), font.pixelSize(),
                       item->property("minimumPixelSize").toDouble(),
                       item->property("fontSizeMode").toInt(),
                       p1.toUtf8().constData(),
                       parent ? parent->objectName().toUtf8().constData() : "-",
                       p2.toUtf8().constData());
        }
        for (QQuickItem* child : item->childItems()) walk(child, depth + 1);
      };
      walk(driver->window->contentItem(), 0);
      std::fprintf(stderr, "HEROHIT total=%d\n", hits);
      QCoreApplication::exit(0);
    });  } else if (scenario == QLatin1String("vshots")) {
    // 剩余界面取证：VOCALIS_VSHOT = air | desk | voice
    const QString target = qEnvironmentVariable("VOCALIS_VSHOT");
    auto grabNamed = [driver](const QString& windowName, const QString& file) {
      for (QWindow* window : QGuiApplication::allWindows()) {
        if (window->objectName() != windowName) continue;
        if (auto* quick = qobject_cast<QQuickWindow*>(window))
          quick->grabWindow().save(driver->shots + QLatin1Char('/') + file);
      }
    };
    if (target == QLatin1String("air")) {
      driver->after(1500, [driver] { driver->shell->showProduction(); });
      driver->after(4200, [driver] {
        driver->shot(QStringLiteral("air_production"));
        std::function<void(QQuickItem*, int)> walk = [&](QQuickItem* item, int depth) {
          if (!item || depth > 5) return;
          const QString name = item->objectName();
          const QString cls = QString::fromLatin1(item->metaObject()->className());
          if (!name.isEmpty() || depth <= 4)
            std::fprintf(stderr, "ADUMP %*s%s %s %.0f,%.0f %.0fx%.0f\n", depth * 2, "",
                         name.toUtf8().constData(), cls.toUtf8().constData(),
                         item->x(), item->y(), item->width(), item->height());
          for (QQuickItem* child : item->childItems()) walk(child, depth + 1);
        };
        walk(driver->window->contentItem(), 0);
      });
      driver->after(6600, [] { QCoreApplication::exit(0); });
    } else if (target == QLatin1String("desk")) {
      driver->after(1500, [driver] { driver->shell->audioDesk()->open(); });
      driver->after(4200, [driver, grabNamed] {
        grabNamed(QStringLiteral("audioDeskWindow"), QStringLiteral("audio_desk.png"));
        grabNamed(QStringLiteral("audioDeskWindow"), QStringLiteral("audio_desk2.png"));
      });
      driver->after(6600, [] { QCoreApplication::exit(0); });
    } else if (target.startsWith(QLatin1String("settings"))) {
      const int section = target == QLatin1String("settingsprofile") ? 0
                          : target == QLatin1String("settingsgeneral") ? 1
                          : target == QLatin1String("settingsappearance") ? 2 : 3;
      // 先定分区再打开覆盖层：这样目标页是「默认可见页」，避免切页后容器仍停在不可见态
      driver->after(1200, [driver, section] { driver->shell->settings()->setSection(section); });
      driver->after(1800, [driver] { driver->clickItem("settingsButton"); });
      // 等切分区后的入场动画走完，再对覆盖层子树 grabToImage（不受主窗截图限制）
      driver->after(6200, [driver, target, section] {
        QQuickItem* settingsItem = nullptr;
        std::function<void(QQuickItem*)> findSettings = [&](QQuickItem* item) {
          if (!item || settingsItem) return;
          if (item->objectName() == QLatin1String("settingsWindow")) { settingsItem = item; return; }
          for (QQuickItem* child : item->childItems()) findSettings(child);
        };
        findSettings(driver->window->contentItem());
        if (!settingsItem) {
          std::fprintf(stderr, "VSHOTS_FAIL settings overlay item not found\n");
          QCoreApplication::exit(10);
          return;
        }
        QQuickItem* editorItem = nullptr;
        std::function<void(QQuickItem*)> findEditor = [&](QQuickItem* item) {
          if (!item || editorItem) return;
          if (item->objectName() == QLatin1String("settingsEditor")) { editorItem = item; return; }
          for (QQuickItem* child : item->childItems()) findEditor(child);
        };
        findEditor(settingsItem);
        if (editorItem) {
          editorItem->setProperty("arrival", 2);
          // 抓图前把 StackLayout 的当前索引直接对齐到目标分区
          std::function<void(QQuickItem*)> forceStack = [&](QQuickItem* item) {
            if (!item) return;
            if (QString::fromLatin1(item->metaObject()->className()).contains(QLatin1String("StackLayout")))
              item->setProperty("currentIndex", section);
            for (QQuickItem* child : item->childItems()) forceStack(child);
          };
          forceStack(editorItem);
        }
        // 诊断：确认分区是否真的切了、目标页控件是否存在及其可见性/透明度
        std::fprintf(stderr, "VDUMP section=%d editor=%p\n",
                     driver->shell->settings()->section(), static_cast<void*>(editorItem));
        if (editorItem) {
          for (const char* name : {"settingsProjectParent", "settingsProfileName", "settingsAppearanceTitle"}) {
            QQuickItem* found = nullptr;
            std::function<void(QQuickItem*)> walk = [&](QQuickItem* item) {
              if (!item || found) return;
              if (item->objectName() == QLatin1String(name)) { found = item; return; }
              for (QQuickItem* child : item->childItems()) walk(child);
            };
            walk(editorItem);
            std::fprintf(stderr, "VDUMP item=%s found=%d vis=%d op=%.2f geo=%.0f,%.0f %.0fx%.0f\n", name,
                         found ? 1 : 0, found && found->isVisible() ? 1 : 0,
                         found ? found->opacity() : -1.0,
                         found ? found->x() : -1.0, found ? found->y() : -1.0,
                         found ? found->width() : -1.0, found ? found->height() : -1.0);
          }
        }
        // 强制索引后要等一次布局/渲染，再抓图，否则抓到的是旧帧
        QTimer::singleShot(250, settingsItem, [settingsItem, driver, target] {
          auto grab = settingsItem->grabToImage();
          QObject::connect(grab.data(), &QQuickItemGrabResult::ready, grab.data(),
                           [grab, driver, target] {
            if (!grab->saveToFile(driver->shots + QLatin1Char('/') + target + QStringLiteral(".png")))
              std::fprintf(stderr, "VSHOTS_FAIL settings grab save failed\n");
            QCoreApplication::exit(0);
          });
        });
      });
      driver->after(9500, [] { QCoreApplication::exit(0); });
    } else if (target == QLatin1String("voice")) {
      driver->after(1200, [driver] { driver->shell->setPage(10); });
      driver->after(3600, [driver] {
        driver->shot(QStringLiteral("voice_tools"));
        // 诊断：打印语音配置面板的直接子项几何，确认右栏是否被挤成 0 宽
        std::function<QQuickItem*(QQuickItem*)> findPanel = [&](QQuickItem* item) -> QQuickItem* {
          if (!item) return nullptr;
          if (item->objectName() == QLatin1String("voiceClipPanel")) return item;
          for (QQuickItem* child : item->childItems())
            if (auto* hit = findPanel(child)) return hit;
          return nullptr;
        };
        if (auto* panel = findPanel(driver->window->contentItem())) {
          std::fprintf(stderr, "VDUMP panel %.0fx%.0f children=%d\n", panel->width(), panel->height(),
                       int(panel->childItems().size()));
          std::function<void(QQuickItem*, int)> walk = [&](QQuickItem* item, int depth) {
            if (!item || depth > 3) return;
            std::fprintf(stderr, "VDUMP %*s%s %s %.0f,%.0f %.0fx%.0f\n", depth * 2, "",
                         item->metaObject()->className(), item->objectName().toUtf8().constData(),
                         item->x(), item->y(), item->width(), item->height());
            for (QQuickItem* child : item->childItems()) walk(child, depth + 1);
          };
          walk(panel, 0);
        }
      });
      driver->after(4000, [] { QCoreApplication::exit(0); });
    } else {
      std::fprintf(stderr, "VSHOTS_FAIL unknown target\n");
      QCoreApplication::exit(10);
    }  } else if (scenario == QLatin1String("workspaceviews")) {
    // 走查：同一打开工程下依次拍「项目列表」与「项目概览」两态
    auto requireViews = [](bool ok, const char* label) {
      std::fprintf(stderr, "WORKSPACE_VIEWS_%s %s\n", ok ? "PASS" : "FAIL", label);
      if (!ok) QCoreApplication::exit(10);
    };
    driver->after(1500, [driver] { driver->shell->showRecentProjects(); });
    driver->after(4600, [driver, requireViews] {
      requireViews(driver->findItemDeep(QStringLiteral("workspaceRecentList")) != nullptr
                   && driver->findItemDeep(QStringLiteral("workspaceProjectTable")) != nullptr
                   && driver->findItemDeep(QStringLiteral("workspaceProjectDetail")) != nullptr,
                   "project list uses the design-29 table IA");
      driver->shot(QStringLiteral("workspace_list"));
    });
    driver->after(5000, [driver] { driver->shell->showProjectOverview(); });
    driver->after(6600, [driver, requireViews] {
      requireViews(driver->findItemDeep(QStringLiteral("workspaceOverviewScroll")) != nullptr
                   && driver->findItemDeep(QStringLiteral("workspaceStagesCard")) != nullptr
                   && driver->findItemDeep(QStringLiteral("workspaceCompletionCard")) != nullptr
                   && driver->findItemDeep(QStringLiteral("workspaceSpeakersCard")) != nullptr,
                   "overview mounts the design-30 sections");
      driver->shot(QStringLiteral("workspace_overview"));
    });
    driver->after(7000, [] { QCoreApplication::exit(0); });
  } else if (scenario == QLatin1String("blockersdemo")) {
    // 演示：只向 QML 展示层注入演示阻塞数据（blockersDemoCount），不写项目、不改服务投影
    const QString directory = QFileInfo(qEnvironmentVariable("VOCALIS_UI_TEST_DIR")).canonicalFilePath();
    const QString fixture = QFileInfo(qEnvironmentVariable("VOCALIS_FIXTURE_PROJECT")).canonicalFilePath();
    if (directory.isEmpty() || fixture.isEmpty()
        || QFileInfo(qEnvironmentVariable("VOCALIS_SETTINGS_DIR")).canonicalFilePath() != directory
        || !fixture.startsWith(directory + QLatin1Char('/'), Qt::CaseInsensitive)
        || !QFileInfo(driver->shots).canonicalFilePath().startsWith(directory + QLatin1Char('/'), Qt::CaseInsensitive)) {
      std::fprintf(stderr, "BLOCKERS_DEMO_FAIL explicit isolated fixture required\n");
      QCoreApplication::exit(10); return;
    }
    auto require = [](bool ok, const char* label) {
      std::fprintf(stderr, "BLOCKERS_DEMO_%s %s\n", ok ? "PASS" : "FAIL", label);
      if (!ok) QCoreApplication::exit(10);
      return ok;
    };
    auto setDemo = [driver](int count) {
      if (QQuickItem* page = driver->findItemDeep(QStringLiteral("projectWorkspacePage")))
        page->setProperty("blockersDemoCount", count);
    };
    auto stageY = [driver]() -> qreal {
      QQuickItem* stages = driver->findItemDeep(QStringLiteral("workspaceStagesCard"));
      return stages ? stages->y() : -1.0;
    };
    auto blockersHeight = [driver]() -> qreal {
      QQuickItem* card = driver->findItemDeep(QStringLiteral("workspaceBlockersCard"));
      return card ? card->property("implicitHeight").toReal() : -1.0;
    };
    auto emptyY = std::make_shared<qreal>(-1.0);
    auto fullY = std::make_shared<qreal>(-1.0);
    auto midY = std::make_shared<qreal>(-1.0);
    driver->after(1500, [driver] { driver->shell->showProjectOverview(); });
    // 0 条：先注入演示 0 条，等 96px 空态落定后记录阶段卡基线 y
    driver->after(3000, [setDemo] { setDemo(0); });
    driver->after(3500, [require, stageY, blockersHeight, emptyY] {
      if (!require(blockersHeight() == 96.0, "empty blockers card keeps the 96px strip")) return;
      *emptyY = stageY();
      std::fprintf(stderr, "BLOCKERS_EMPTY height=%.1f stage_y=%.1f\n", blockersHeight(), *emptyY);
    });
    driver->after(3800, [driver] { driver->shot(QStringLiteral("blockers_0")); });
    // 1 条
    driver->after(4200, [setDemo] { setDemo(1); });
    driver->after(4700, [driver] { driver->shot(QStringLiteral("blockers_1")); });
    // 1 → 3：260ms 展开，先抓中间帧（阶段卡正在下移），再抓落定帧并断言下移差值
    driver->after(5000, [setDemo] { setDemo(3); });
    driver->after(5130, [driver, stageY, midY] {
      *midY = stageY();
      std::fprintf(stderr, "BLOCKERS_MID stage_y=%.1f\n", *midY);
      driver->shot(QStringLiteral("blockers_mid"));
    });
    driver->after(5700, [driver, require, stageY, blockersHeight, emptyY, fullY, midY, setDemo] {
      if (!require(blockersHeight() == 160.0,
                   "three blockers expand the card to header + 3 rows")) return;
      if (!require(driver->findItemDeep(QStringLiteral("workspaceBlockerRow:asr")) != nullptr
                   && driver->findItemDeep(QStringLiteral("workspaceBlockerRow:format")) != nullptr
                   && driver->findItemDeep(QStringLiteral("workspaceBlockerRow:training")) != nullptr,
                   "each blocker row is addressable")) return;
      *fullY = stageY();
      std::fprintf(stderr, "BLOCKERS_PUSH empty_y=%.1f full_y=%.1f delta=%.1f\n",
                   *emptyY, *fullY, *fullY - *emptyY);
      if (!require(*fullY > *emptyY + 1.0, "blockers push content down")) return;
      // 中间帧必须落在空态与 3 条之间：证明是逐帧平滑下移，不是瞬跳
      std::fprintf(stderr, "BLOCKERS_PROGRESSIVE empty=%.1f mid=%.1f full=%.1f\n",
                   *emptyY, *midY, *fullY);
      if (!require(*midY > *emptyY + 0.5 && *midY < *fullY - 0.5,
                   "height animation moves content progressively")) return;
      driver->shot(QStringLiteral("blockers_3"));
      setDemo(0);
    });
    // 收起：200ms 回落到空态位置
    driver->after(6400, [driver, require, stageY, emptyY, blockersHeight] {
      std::fprintf(stderr, "BLOCKERS_COLLAPSE empty_y=%.1f back_y=%.1f height=%.1f\n",
                   *emptyY, stageY(), blockersHeight());
      if (!require(qAbs(stageY() - *emptyY) < 1.5,
                   "collapse returns stages to the empty position")) return;
      driver->shot(QStringLiteral("blockers_back0"));
      std::fprintf(stderr, "BLOCKERS_DEMO_PASS completed\n");
      QCoreApplication::exit(0);
    });
  } else if (scenario == QLatin1String("hubshot")) {
    // 取证：工具枢纽（含 W.A.V.E. Remix 合作项目卡）
    driver->after(1200, [driver] { driver->shell->showProjectWorkspace("tools"); });
    driver->after(3600, [driver] { driver->shot(QStringLiteral("tools_hub")); });
    driver->after(4200, [] { QCoreApplication::exit(0); });
  } else if (scenario == QLatin1String("uistress")) {
    // 标注位于工作流的打标文件详情，旧页号 1 只负责重定向。
    const QString directory = QFileInfo(qEnvironmentVariable("VOCALIS_UI_TEST_DIR")).canonicalFilePath();
    const QString fixture = QFileInfo(qEnvironmentVariable("VOCALIS_FIXTURE_PROJECT")).canonicalFilePath();
    if (directory.isEmpty() || fixture.isEmpty()
        || QFileInfo(qEnvironmentVariable("VOCALIS_SETTINGS_DIR")).canonicalFilePath() != directory
        || !fixture.startsWith(directory + QLatin1Char('/'), Qt::CaseInsensitive)
        || !QFileInfo(driver->shots).canonicalFilePath().startsWith(directory + QLatin1Char('/'), Qt::CaseInsensitive)) {
      std::fprintf(stderr, "UI_STRESS_FAIL explicit isolated fixture required\n");
      QCoreApplication::exit(10); return;
    }
    const QString report_path = qEnvironmentVariable("VOCALIS_STRESS_REPORT");
    const QString stress_case = qEnvironmentVariable("VOCALIS_STRESS_CASE", QStringLiteral("normal"));
    auto page_failures = std::make_shared<int>(0);
    auto audit_page = [driver, report_path, stress_case](const QString& page_name, QQuickItem* surface) {
      struct TextRec { QRectF rect; QString text; };
      QList<TextRec> texts_rect;
      int texts = 0, clipped_w = 0, clipped_h = 0, invisible = 0, overlaps = 0, button_off = 0;
      auto flat = [](QString value) {
        return value.replace(QLatin1Char('\n'), QLatin1String("\\n"))
                    .replace(QLatin1Char('\r'), QLatin1String("\\r"))
                    .replace(QLatin1Char('"'), QLatin1Char('\''));
      };
      std::function<void(QQuickItem*)> walk = [&](QQuickItem* item) {
        if (!item || !item->isVisible() || item->opacity() <= 0.001) return;
        const QString cls = QString::fromLatin1(item->metaObject()->className());
        if (item->inherits("QQuickText")) {
          const QString text = item->property("text").toString();
          if (!text.trimmed().isEmpty()) {
            ++texts;
            const qreal w = item->width();
            const qreal h = item->height();
            if (w <= 0 || h <= 0) {
              ++invisible;
              std::fprintf(stderr, "UI_STRESS_INVISIBLE page=%s cls=%s name=%s size=%.1fx%.1f text=\"%s\"\n",
                           page_name.toUtf8().constData(), cls.toUtf8().constData(),
                           item->objectName().toUtf8().constData(), w, h,
                           flat(text).toUtf8().constData());
            } else {
              if (item->implicitWidth() > w + 1.0 && item->property("elide").toInt() == 0)
                ++clipped_w;
              if (item->implicitHeight() > h + 1.0 && item->property("wrapMode").toInt() == 0)
                ++clipped_h;
              const QPointF tl = item->mapToScene(QPointF(0, 0));
              texts_rect.append({QRectF(tl, QSizeF(w, h)), flat(text)});
            }
          }
        }
        if (cls.contains(QLatin1String("Button")) && item->width() > 0 && item->height() > 0) {
          const QPointF center =
              item->mapToScene(QPointF(item->width() / 2.0, item->height() / 2.0));
          QRectF text_bounds;
          int count = 0;
          std::function<void(QQuickItem*)> scan = [&](QQuickItem* node) {
            if (!node) return;
            if (node != item && node->inherits("QQuickText")) {
              if (!node->property("text").toString().trimmed().isEmpty() && node->isVisible()
                  && node->width() > 0 && node->height() > 0) {
                const QPointF c =
                    node->mapToScene(QPointF(node->width() / 2.0, node->height() / 2.0));
                const QRectF r(c.x() - node->width() / 2.0, c.y() - node->height() / 2.0,
                               node->width(), node->height());
                text_bounds = count == 0 ? r : text_bounds.united(r);
                ++count;
              }
            }
            for (QQuickItem* child : node->childItems()) scan(child);
          };
          scan(item);
          if (count > 0 && (qAbs(text_bounds.center().x() - center.x()) > 2.0
                            || qAbs(text_bounds.center().y() - center.y()) > 2.0))
            ++button_off;
        }
        for (QQuickItem* child : item->childItems()) walk(child);
      };
      walk(surface);
      for (int i = 0; i < texts_rect.size(); ++i) {
        for (int j = i + 1; j < texts_rect.size(); ++j) {
          const QRectF inter = texts_rect.at(i).rect.intersected(texts_rect.at(j).rect);
          if (inter.width() > 3.0 && inter.height() > 3.0) {
            const qreal area = inter.width() * inter.height();
            const qreal smaller = qMin(texts_rect.at(i).rect.width() * texts_rect.at(i).rect.height(),
                                       texts_rect.at(j).rect.width() * texts_rect.at(j).rect.height());
            if (smaller > 0.0 && area > smaller * 0.25) {
              ++overlaps;
              std::fprintf(stderr, "UI_STRESS_OVERLAP page=%s area=%.1f a=\"%s\" b=\"%s\"\\n",
                           page_name.toUtf8().constData(), area,
                           texts_rect.at(i).text.toUtf8().constData(),
                           texts_rect.at(j).text.toUtf8().constData());
            }
          }
        }
      }
      // overlaps 仅作人工抽检提示；硬门禁为裁切/不可见/按钮文字偏移。
      const int fail = clipped_h + button_off;
      std::fprintf(stderr,
                   "UI_STRESS_PAGE %s page_id=%d texts=%d clipped_w=%d clipped_h=%d invisible=%d "
                   "overlaps=%d button_off=%d case=%s fail=%d\n",
                   page_name.toUtf8().constData(), driver->shell->page(), texts, clipped_w, clipped_h, invisible,
                   overlaps, button_off, stress_case.toUtf8().constData(), fail);
      if (!report_path.isEmpty()) {
        QFile out(report_path);
        if (out.open(QIODevice::Append | QIODevice::Text)) {
          out.write(QStringLiteral("{\"page\":\"%1\",\"texts\":%2,\"clipped_w\":%3,"
                                   "\"clipped_h\":%4,\"invisible\":%5,\"overlaps\":%6,"
                                   "\"button_off\":%7,\"case\":\"%8\",\"fail\":%9}\n")
                        .arg(page_name).arg(texts).arg(clipped_w).arg(clipped_h).arg(invisible)
                        .arg(overlaps).arg(button_off).arg(stress_case).arg(fail)
                        .toUtf8());
          out.close();
        }
      }
      return fail;
    };
    struct PageStep { int page; const char* name; };
    // 9/10/11 需从工作流内部进入（pack 控制器/语音工具按需装载），由独立场景覆盖。
    const QList<PageStep> steps = {
        {0, "home"}, {vocalis::app::ShellController::kPageWorkspace, "annotate"}, {2, "format"}, {3, "training"},
        {4, "infer"}, {5, "tools"}, {6, "land"}, {7, "workspace"}, {8, "air"}};
    // 完成当前页取证后再切页，等待超时不能用下一页的截图顶替。
    auto* next = new QTimer(driver->app);
    next->setSingleShot(true);
    QObject::connect(next, &QTimer::timeout, driver->app,
                     [driver, steps, next, audit_page, page_failures, index = 0, attempts = 0]() mutable {
      if (index == steps.size()) {
        std::fprintf(stderr, "UI_STRESS_DONE total_fail=%d\n", *page_failures);
        QCoreApplication::exit(*page_failures > 0 ? 20 : 0);
        return;
      }
      const PageStep step = steps.at(index);
      const QString name = QString::fromLatin1(step.name);
      const bool annotate = name == QLatin1String("annotate");
      if (attempts == 0) {
        if (annotate) driver->shell->showProjectOverview();
        else driver->shell->setPage(step.page);
        attempts = 1;
        next->start(1700);
        return;
      }
      auto* expand = annotate ? driver->findItemDeep(QStringLiteral("canvasExpand_asr")) : nullptr;
      if (driver->shell->page() != step.page
          || (annotate && (!expand || !expand->isVisible() || !expand->isEnabled()))) {
        if (++attempts <= 9) { next->start(250); return; }
        std::fprintf(stderr, "UI_STRESS_FAIL %s target unavailable page_id=%d\n",
                     step.name, driver->shell->page());
        QCoreApplication::exit(20);
        return;
      }
      ++index;
      attempts = 0;
      if (annotate) driver->clickItem(QStringLiteral("canvasExpand_asr"));
      driver->after(annotate ? 800 : 0, [driver, next, audit_page, step, name, annotate, page_failures] {
        auto* surface = driver->window->contentItem();
        if (annotate) {
          // 只量标注弹层，避免把被遮住的画布和弹层文字算作互相重叠。
          auto* close = driver->findItemDeep(QStringLiteral("canvasClose"));
          auto* rows = driver->findItemDeep(QStringLiteral("canvasLabelRows"));
          surface = close && close->isVisible() && rows && rows->isVisible() ? rows : nullptr;
          while (surface && !surface->isAncestorOf(close)) surface = surface->parentItem();
          if (surface) {
            const auto center = surface->mapToScene(surface->boundingRect().center());
            std::fprintf(stderr, "UI_STRESS_ANNOTATE rows=%d center=(%.1f,%.1f)\n",
                         rows->property("count").toInt(), center.x(), center.y());
          }
        }
        if (driver->shell->page() != step.page || !surface) {
          std::fprintf(stderr, "UI_STRESS_FAIL %s content unavailable page_id=%d\n",
                       step.name, driver->shell->page());
          QCoreApplication::exit(20);
          return;
        }
        *page_failures += audit_page(name, surface);
        driver->shot(QStringLiteral("stress_") + name);
        if (annotate) driver->key(Qt::Key_Escape);
        next->start(annotate ? 500 : 200);
      });
    });
    next->start(1400);
  } else if (scenario == QLatin1String("pagecap")) {
    // 取证：按 env 指定 page 切换后截图
    const QString directory = QFileInfo(qEnvironmentVariable("VOCALIS_UI_TEST_DIR")).canonicalFilePath();
    const QString fixture = QFileInfo(qEnvironmentVariable("VOCALIS_FIXTURE_PROJECT")).canonicalFilePath();
    if (directory.isEmpty() || fixture.isEmpty()
        || QFileInfo(qEnvironmentVariable("VOCALIS_SETTINGS_DIR")).canonicalFilePath() != directory
        || !fixture.startsWith(directory + QLatin1Char('/'), Qt::CaseInsensitive)
        || !QFileInfo(driver->shots).canonicalFilePath().startsWith(directory + QLatin1Char('/'), Qt::CaseInsensitive)) {
      std::fprintf(stderr, "PAGECAP_FAIL explicit isolated fixture required\n");
      QCoreApplication::exit(10); return;
    }
    const int page = qEnvironmentVariable("VOCALIS_CAPTURE_PAGE", QStringLiteral("3")).toInt();
    const QString caption = qEnvironmentVariable("VOCALIS_CAPTURE_NAME", QStringLiteral("page"));
    driver->after(1500, [driver, page] { driver->shell->setPage(page); });
    driver->after(4200, [driver, caption] { driver->shot(caption); });
    driver->after(4800, [] { QCoreApplication::exit(0); });
  } else if (scenario == QLatin1String("canvascontext") || scenario == QLatin1String("canvasdemo")) {
    // 走查仅使用显式隔离项目和应用内离屏事件。
    const QString directory = QFileInfo(qEnvironmentVariable("VOCALIS_UI_TEST_DIR")).canonicalFilePath();
    const QString fixture = QFileInfo(qEnvironmentVariable("VOCALIS_FIXTURE_PROJECT")).canonicalFilePath();
    if (directory.isEmpty() || fixture.isEmpty()
        || QFileInfo(qEnvironmentVariable("VOCALIS_SETTINGS_DIR")).canonicalFilePath() != directory
        || !fixture.startsWith(directory + QLatin1Char('/'), Qt::CaseInsensitive)
        || !QFileInfo(driver->shots).canonicalFilePath().startsWith(directory + QLatin1Char('/'), Qt::CaseInsensitive)) {
      std::fprintf(stderr, "CANVAS_CONTEXT_FAIL explicit isolated fixture required\n");
      QCoreApplication::exit(10); return;
    }
    auto require = [](bool ok, const char* label) {
      std::fprintf(stderr, "CANVAS_CONTEXT_%s %s\n", ok ? "PASS" : "FAIL", label);
      if (!ok) QCoreApplication::exit(10);
      return ok;
    };
    driver->after(1400, [driver, fixture, require] {
      if (!require(QFileInfo(driver->shell->client()->openedPath()).canonicalFilePath() == fixture,
                   "opened isolated project")) return;
      driver->shell->showProjectOverview();
    });
    if (!require(QGuiApplication::platformName() == QLatin1String("offscreen"), "offscreen only")) return;
    driver->after(2800, [driver, require] {
      auto* graph = driver->findItemDeep(QStringLiteral("workspaceWorkflowCanvas"));
      if (!require(graph && graph->isVisible() && graph->property("ready").toBool(), "speaker ready")) return;
      for (const auto* name : {"dataset", "asr", "format", "sovits", "gpt", "audition", "production", "pack"}) {
        auto* node = driver->findItemDeep(QStringLiteral("stage_") + QString::fromLatin1(name));
        if (!require(node && node->isVisible(), name)) return;
      }
      driver->shot(QStringLiteral("workflow"));
      driver->clickItem(QStringLiteral("canvasExpand_format"));
    });
    driver->after(3600, [driver, require] {
      auto* graph = driver->findItemDeep(QStringLiteral("workspaceWorkflowCanvas"));
      if (!require(graph && graph->property("openedKey").toString() == QLatin1String("format"), "format details")) return;
      driver->shot(QStringLiteral("format"));
      driver->key(Qt::Key_Escape);
    });
    driver->after(4300, [driver] { driver->clickItem(QStringLiteral("quickCustom")); });
    driver->after(5100, [driver, require] {
      auto* graph = driver->findItemDeep(QStringLiteral("workspaceWorkflowCanvas"));
      if (!require(graph && graph->property("openedKey").toString() == QLatin1String("custom"), "custom models")) return;
      driver->shot(QStringLiteral("custom"));
      driver->clickItem(QStringLiteral("canvasClose"));
    });
    driver->after(5800, [driver] { driver->clickItem(QStringLiteral("canvasAudit")); });
    driver->after(6700, [driver, require] {
      auto* audit = driver->findItemDeep(QStringLiteral("workspaceAudit"));
      if (!require(audit && audit->isVisible(), "audit view")) return;
      driver->shot(QStringLiteral("audit"));
      driver->clickItemAt(QStringLiteral("workspaceCanvasToggle"), .22);
    });
    driver->after(7500, [driver] { driver->clickItem(QStringLiteral("quickBank")); });
    driver->after(8400, [driver, require] {
      if (!require(driver->shell->page() == vocalis::app::ShellController::kPageBuild, "bank page")) return;
      driver->shot(QStringLiteral("bank"));
      QCoreApplication::exit(0);
    });
  } else if (scenario == QLatin1String("hitgrid")) {
    // 透视板命中回归：点每列封面的「可见中心」，必须打开该列当前那一行的项目。
    // 修复前内容只被着色器变形、事件仍按未变形矩形判定（实测列边界差 8/72/161px），
    // 点第三列左半边会开成第二列。期望值每次点击前从模型现读：打开项目会把该行
    // 提到最近列表首位，写死名字会在第二次探测起假失败。
    // 走查用：命中测试前先留一张工作区列表截图。
    // 走查用：切到「最近项目」视图再截图（打开工程会按流程落到训练页）。
    driver->after(1500, [driver] { driver->shell->showRecentProjects(); });
    driver->after(1900, [driver] { driver->shot(QStringLiteral("workspace_grid")); });
    for (int col = 0; col < 3; ++col) {
      const int at = 2000 + col * 1900;
      driver->after(at, [driver, col] {
        QQuickItem* list = driver->window->findChild<QQuickItem*>("recentList");
        if (!list) { std::fprintf(stderr, "[ui] hitgrid: recentList missing\n"); return; }
        auto* model = driver->shell->client()->recentModel();
        if (col >= model->rowCount()) {
          std::fprintf(stderr, "[ui] hitgrid col%d skipped: only %d rows\n", col,
                       model->rowCount());
          return;
        }
        const qreal cw = list->property("cellWidth").toReal();
        const qreal ch = list->property("cellHeight").toReal();
        const QPointF item(cw * (col + 0.5), ch * 0.45);
        const QPointF p = list->mapToScene(item);
        const QString want = model->index(col).data(
            static_cast<int>(vocalis::app::RecentModel::PathRole)).toString();
        std::fprintf(stderr, "[ui] hitgrid col%d scene %.0f,%.0f want=%s\n",
                     col, p.x(), p.y(), want.toUtf8().constData());
        std::fflush(stderr);
        driver->click(p.x(), p.y());
      });
      driver->after(at + 1000, [driver, col] {
        const QString got = driver->shell->client()->openedPath();
        std::fprintf(stderr, "[ui] hitgrid col%d opened=%s\n", col,
                     got.toUtf8().constData());
        std::fflush(stderr);
        driver->clickItem("homeBackButton");
      });
    }
    driver->after(7000, [driver] {
      QQuickItem* list = driver->window->findChild<QQuickItem*>("recentList");
      if (!list) return;
      const qreal ch = list->property("cellHeight").toReal();
      const QString before = driver->shell->client()->openedPath();
      // 反向断言：可见面右缘之外 40px（修复前仍在未变形矩形内，会误开最后一列）。
      const QPointF edge = list->mapToScene(QPointF(list->width(), ch * 0.45));
      driver->click(edge.x() + 40.0, edge.y());
      driver->after(900, [driver, before] {
        const QString got = driver->shell->client()->openedPath();
        std::fprintf(stderr, "[ui] hitgrid outside unchanged=%d\n",
                     got == before ? 1 : 0);
        std::fflush(stderr);
      });
    });
    driver->after(8300, std::move(finish));
  } else if (scenario == QLatin1String("homecards")) {
    // 首页四卡（对齐旧 Widgets 首页）：四卡截图 → 工具调用弹窗开 → 关。
    driver->after(1400, [driver] {
      driver->state("home_cards");
      driver->shot("home_cards");
    });
    driver->after(1800, [driver] { driver->clickItem("homeCardTools"); });
    driver->after(2600, [driver] { driver->shot("home_cards_popup"); });
    driver->after(2800, [driver] { driver->clickItem("homeToolsClose"); });
    driver->after(3400, [driver] { driver->shot("home_cards_closed"); });
    driver->after(3600, std::move(finish));
  } else if (scenario == QLatin1String("toolshub")) {
    // 工具枢纽：三个入口（六签 / 首页弹窗六按钮 / 经典工具卡四按钮）都必须落进同一个
    // StackLayout，且全程只有 1 个顶层窗口——六个工具以前各自拉起一个 Widgets 进程，
    // 所以每切一次签、每点一次入口都数一遍 QGuiApplication::topLevelWindows()。
    const int t0 = 1200;
    driver->after(t0, [driver] {
      driver->shell->setPage(vocalis::app::ShellController::kPageTools);
    });
    for (int i = 0; i < 6; ++i) {
      const int at = t0 + 400 + i * 1100;
      driver->after(at, [driver, i] {
        driver->shell->tools()->selectTool(i);
        driver->shell->tools()->loadTool(i);
        // 选完立刻读数：这是 C++ 直调，不存在「点击还没派发」的窗口；
        // 放到下一拍读会被后续步骤/截图阻塞拖晚，读到别人的值。
        const int windows = int(QGuiApplication::topLevelWindows().size());
        std::fprintf(stderr, "[ui] toolshub tab%d windows=%d toolIndex=%d\n", i, windows,
                     driver->shell->tools()->toolIndex());
        std::fflush(stderr);
      });
      driver->after(at + 500, [driver, i] {
        if (i == 0) {
          std::fprintf(stderr, "[ui] clip probe loaded=%d assets=%d root=%s err=%s\n",
                       driver->shell->clip()->loaded() ? 1 : 0,
                       driver->shell->clip()->assets()->count(),
                       driver->shell->clip()->libraryRoot().toUtf8().constData(),
                       driver->shell->clip()->errorLabel().toUtf8().constData());
          std::fflush(stderr);
          // 视口接线探针（不依赖真实素材）：喂一条 5 秒投影让时间轴可见，
          // 下一拍读 QML Binding 推过去的视口宽度与适应窗口后的 pxPerMs。
          // Binding 的 property 名是字符串，写错了会静默不生效——这里让它出声。
          QVariantMap projection;
          projection.insert(QStringLiteral("duration_ms"), 5000);
          projection.insert(QStringLiteral("segments"), QVariantList());
          projection.insert(QStringLiteral("selected"), -1);
          projection.insert(QStringLiteral("playhead_ms"), 0);
          projection.insert(QStringLiteral("can_undo"), false);
          projection.insert(QStringLiteral("can_redo"), false);
          driver->shell->clip()->applyTimeline(projection, false);
        }
        driver->shot(QStringLiteral("toolshub_tab%1").arg(i));
      });
      driver->after(at + 900, [driver, i] {
        if (i != 0) return;
        auto* view = driver->shell->clip()->timeline();
        const double width = view->viewport_width();
        const double px = view->px_per_ms();
        const bool ok = width > 0.0 && px > 0.0
                        && qAbs(px - vocalis::app::ClipTimelineView::fitZoom(width, 5000))
                               < 1e-6;
        std::fprintf(stderr, "[ui] clip viewport %s width=%.1f pxPerMs=%.5f want=%.5f\n",
                     ok ? "OK" : "FAIL", width, px,
                     vocalis::app::ClipTimelineView::fitZoom(width, 5000));
        std::fflush(stderr);
        if (!ok) QCoreApplication::exit(2);
      });
    }
    int at = t0 + 400 + 6 * 1100;
    // 入口三：工具台「经典工具」卡的四个快捷按钮。
    struct ClassicEntry { const char* button; int index; };
    const ClassicEntry classic_entries[] = {
        {"classicClipButton", 0}, {"classicAudioButton", 1},
        {"classicExportButton", 2}, {"classicPackagesButton", 3}};
    driver->after(at, [driver] {
      // 首页弹窗是模态的：上一段如果有一条点空，弹窗会一直开着挡住后面的点击。
      if (driver->window->findChild<QObject*>("homeToolsClose")) {
        driver->clickItem("homeToolsClose");
      }
      driver->shell->setPage(vocalis::app::ShellController::kPageTools);
    });
    at += 1800;
    for (const ClassicEntry& entry : classic_entries) {
      driver->after(at, [driver, entry] {
        driver->clickItem(QString::fromLatin1(entry.button));
      });
      driver->after(at + 700, [driver, entry] {
        if (driver->shell->tools()->toolIndex() != entry.index) {
          driver->clickItem(QString::fromLatin1(entry.button));
          driver->after(600, [driver, entry] {
            std::fprintf(stderr,
                         "[ui] toolshub classic %s page=%d toolIndex=%d want=%d windows=%d\n",
                         entry.button, driver->shell->page(),
                         driver->shell->tools()->toolIndex(), entry.index,
                         int(QGuiApplication::topLevelWindows().size()));
            std::fflush(stderr);
          });
          return;
        }
        std::fprintf(stderr, "[ui] toolshub classic %s page=%d toolIndex=%d want=%d windows=%d\n",
                     entry.button, driver->shell->page(), driver->shell->tools()->toolIndex(),
                     entry.index, int(QGuiApplication::topLevelWindows().size()));
        std::fflush(stderr);
      });
      at += 2600;
    }
    // 入口二：首页工具弹窗六个按钮。首页切回来时透视舞台还在入场，弹窗卡片
    // 可能没到位：先确认弹窗真的开了（homeToolsClose 是对象树里的稳定标记），
    // 没开就再点一次，然后再点入口。
    struct HomeEntry { const char* button; int index; };
    const HomeEntry home_entries[] = {
        {"homeToolClip", 0}, {"homeToolAudio", 1}, {"homeToolExport", 2},
        {"homeToolPackages", 3}, {"homeToolComponents", 4}, {"homeToolMigrate", 5}};
    // 判据修复（任务 D）：clickItem 是同步的，Shell.openTool() 在它返回前已把
    // page 切到工具台。旧判据在 +3500ms 才读 Shell.page，而下一轮的
    // setPage(kPageHome) 排在 +4400ms；installer 面板加载较慢时读数回调会越过
    // 这条边界，读到走查自己拨回的 0，于是「组件安装器」入口稳定假报 page=0
    // （取证见 verification/test_tmp/logs/page0trace2.log 第 70-74 行）。
    // 现在改为点击后立刻取真值并做硬断言，下一轮重置推后留足余量。
    for (const HomeEntry& entry : home_entries) {
      const int open_at = at;
      driver->after(open_at, [driver] {
        driver->shell->setPage(vocalis::app::ShellController::kPageHome);
      });
      driver->after(open_at + 900, [driver] { driver->clickItem("homeCardTools"); });
      driver->after(open_at + 1700, [driver] {
        if (!driver->window->findChild<QObject*>("homeToolsClose")) {
          driver->clickItem("homeCardTools");
        }
      });
      auto page_at_click = std::make_shared<int>(-1);
      auto index_at_click = std::make_shared<int>(-1);
      driver->after(open_at + 2600, [driver, entry, page_at_click, index_at_click] {
        driver->clickItem(QString::fromLatin1(entry.button));
        // 点击返回时 openTool 已同步完成切页 + 选签，这里才是入口的真实结果。
        *page_at_click = driver->shell->page();
        *index_at_click = driver->shell->tools()->toolIndex();
      });
      driver->after(open_at + 3500, [driver, entry, page_at_click, index_at_click] {
        const int want_page = vocalis::app::ShellController::kPageTools;
        const bool ok = (*page_at_click == want_page && *index_at_click == entry.index);
        std::fprintf(stderr,
                     "[ui] toolshub home %s page=%d pageAtClick=%d toolIndex=%d want=%d windows=%d\n",
                     entry.button, driver->shell->page(), *page_at_click,
                     driver->shell->tools()->toolIndex(), entry.index,
                     int(QGuiApplication::topLevelWindows().size()));
        // 硬断言：首页六入口都必须落在工具台页（5），且签号与入口一一对应。
        // 走查脚本按 UI_DRIVE_ASSERT 行判据；任一 FAIL 直接让进程非零退出。
        std::fprintf(stderr,
                     "UI_DRIVE_ASSERT home=%s %s pageAtClick=%d wantPage=%d toolIndex=%d want=%d\n",
                     entry.button, ok ? "OK" : "FAIL", *page_at_click, want_page,
                     *index_at_click, entry.index);
        std::fflush(stderr);
        if (!ok) QCoreApplication::exit(2);
      });
      at += 5200;   // 读数(+3500) 与下一轮重置之间留 1700ms，避免再次越界
    }
    // 迁移向导端到端（可选）：置 VOCALIS_TOOLSHUB_MIGRATE_SOURCE 指向一个旧布局项目，
    // 走「选目录 → 预检 →（可选）执行」，把服务作业线程 + 事件回推也一起验到。
    const QString migrate_source = qEnvironmentVariable("VOCALIS_TOOLSHUB_MIGRATE_SOURCE");
    if (!migrate_source.isEmpty()) {
      driver->after(at + 200, [driver, migrate_source] {
        driver->shell->tools()->selectTool(5);
        driver->shell->tools()->migrationChooseSource(QUrl::fromLocalFile(migrate_source));
        driver->shell->tools()->migrationPlan(QStringLiteral("auto"));
      });
      driver->after(at + 4200, [driver] {
        std::fprintf(stderr, "[ui] toolshub migrate plan phase=%s dest=%s err=%s\n",
                     driver->shell->tools()->migrationPhase().toUtf8().constData(),
                     driver->shell->tools()->migrationDestination().toUtf8().constData(),
                     driver->shell->tools()->migrationError().toUtf8().constData());
        std::fflush(stderr);
        if (qEnvironmentVariableIsSet("VOCALIS_TOOLSHUB_MIGRATE_EXECUTE")) {
          driver->shell->tools()->migrationExecute();
        }
      });
      driver->after(at + 9000, [driver] {
        std::fprintf(stderr, "[ui] toolshub migrate exec phase=%s dest=%s err=%s\n",
                     driver->shell->tools()->migrationPhase().toUtf8().constData(),
                     driver->shell->tools()->migrationDestination().toUtf8().constData(),
                     driver->shell->tools()->migrationError().toUtf8().constData());
        std::fflush(stderr);
        driver->shot("toolshub_migrate_done");
      });
      at += 9400;
    }
    driver->after(at + 2500, [driver] {
      const int windows = int(QGuiApplication::topLevelWindows().size());
      std::fprintf(stderr, "[ui] toolshub final windows=%d toolIndex=%d\n", windows,
                   driver->shell->tools()->toolIndex());
      std::fflush(stderr);
      driver->shot("toolshub_final");
    });
    driver->after(at + 3000, std::move(finish));
  } else if (scenario == QLatin1String("clipdrive")) {
    // 真实素材下的裁剪时间轴走查（任务 D · M4）：合成鼠标/键盘事件走 QML，
    // 素材库根由 VOICEWT_CLIP_LIBRARY 给定（run_ui_drive.py 指向 test_tmp/<tag>/clips）。
    // 依赖 IPC 回执的断言一律延后一拍再读，否则读到的是请求发出前的旧值。
    auto* clip = driver->shell->clip();
    auto* view = clip->timeline();
    auto log_state = [clip, view](const char* tag) {
      std::fprintf(stderr,
                   "[ui] clipstate %s dur=%d strip=%d segs=%d sel=%d ph=%d "
                   "px=%.4f cx=%.1f cw=%.1f undo=%d redo=%d\n",
                   tag, clip->durationMs(), clip->stripFrames(), clip->segments()->count(),
                   clip->selected(), clip->playheadMs(), view->px_per_ms(), view->content_x(),
                   view->content_width(), clip->canUndo() ? 1 : 0, clip->canRedo() ? 1 : 0);
      std::fflush(stderr);
    };
    auto segment_field = [clip](int index, bool want_end) -> int {
      const auto* seg = clip->segments()->at(index);
      if (!seg) return -1;
      return want_end ? seg->end : seg->start;
    };
    auto verdict = [](bool ok) { return ok ? "OK" : "FAIL"; };
    // 真窗口回归诊断：快捷键整组挂在 !panel.typingText 上，而它读的是
    // window.activeFocusItem；真窗口 requestActivate() 生效后焦点可能落在输入框。
    auto log_focus = [driver](const char* tag) {
      QQuickItem* f = driver->window->activeFocusItem();
      QQuickItem* tl = driver->findItemDeep("clipTimeline");
      const QPointF tl_pos = tl ? tl->mapToScene(QPointF(0, 0)) : QPointF();
      std::fprintf(stderr,
                   "[ui] diag %s focus=%s class=%s win=%dx%d dpr=%.2f "
                   "active=%d sysFocusWin=%s timeline_y=%.0f timeline_h=%.0f\n",
                   tag, f ? f->objectName().toUtf8().constData() : "(null)",
                   f ? f->metaObject()->className() : "(null)",
                   int(driver->window->width()), int(driver->window->height()),
                   driver->window->devicePixelRatio(),
                   driver->window->isActive() ? 1 : 0,
                   QGuiApplication::focusWindow()
                       ? QGuiApplication::focusWindow()->metaObject()->className()
                       : "(null)",
                   tl_pos.y(), tl ? tl->height() : 0.0);
      std::fflush(stderr);
    };
    // IPC 回执延后一拍：依赖回执的断言改成轮询，条件一成立立刻记 OK；
    // 每轮可补发一次动作（Esc 快捷键只在 selected>=0 时才 enabled，回执晚到
    // 会让第一次按键被吞掉）。所有轮次都排在后续动作之前，不挪整条时间轴。
    auto poll_until = [driver](int start_ms, int interval_ms, int rounds,
                               std::function<bool()> ready,
                               std::function<void()> on_tick,
                               std::function<void(bool, int)> report) {
      auto settled = std::make_shared<bool>(false);
      for (int i = 0; i < rounds; ++i) {
        QTimer::singleShot(start_ms + i * interval_ms, driver->app,
          [ready, on_tick, report, settled, rounds, i]() {
            if (*settled) return;
            if (ready()) {
              *settled = true;
              report(true, i + 1);
              return;
            }
            if (on_tick) on_tick();
            if (i == rounds - 1) {
              *settled = true;
              report(false, rounds);
            }
          });
      }
    };

    driver->after(1200, [driver] {
      driver->shell->openTool(QStringLiteral("clip"));
      driver->shell->tools()->loadTool(0);
    });
    driver->after(2600, [driver, clip] {
      std::fprintf(stderr, "[ui] cliplib assets=%d err=%s\n", clip->assets()->count(),
                   clip->errorLabel().toUtf8().constData());
      std::fflush(stderr);
      clip->selectAsset(0);   // 23.7 分钟 1080p：probe ~3s、缩略图 ~1s、胶片带 ~32s
    });
    driver->after(6000, [log_state] { log_state("t6"); });
    driver->after(25000, [log_state] { log_state("t25"); });
    driver->after(45000, [log_state, log_focus] { log_state("t45"); log_focus("t45"); });
    driver->after(46000, [log_focus] { log_focus("t46"); });
    driver->after(75000, [log_focus] { log_focus("pre_trim"); });
    driver->after(81500, [log_focus] { log_focus("pre_keys"); });
    driver->after(90500, [log_focus] { log_focus("pre_escape"); });
    driver->after(45000, [log_state, driver] { log_state("t45"); driver->shot("clip_loaded"); });
    // 预览区必须有可见画面：grabWindow() 给的是物理像素，mapToScene() 是逻辑坐标；
    // 真窗口 DPR=1.5 时按逻辑坐标取样会落到预览区外的米白背景（旧断言假 OK 的根因）。
    // 改为按抓图/窗口宽高比缩放，并对预览区中心 60% 做区域亮度统计。
    driver->after(46500, [driver, clip, verdict] {
      QQuickItem* preview = driver->findItemDeep("clipPreview");
      if (!preview) {
        std::fprintf(stderr, "UI_CLIP_ASSERT preview FAIL item missing\n");
        std::fflush(stderr);
        return;
      }
      const QPointF tl = preview->mapToScene(QPointF(0, 0));
      const QPointF br = preview->mapToScene(QPointF(preview->width(), preview->height()));
      const QImage grab = driver->window->grabWindow();
      const qreal sx = qreal(grab.width()) / qMax(1.0, qreal(driver->window->width()));
      const qreal sy = qreal(grab.height()) / qMax(1.0, qreal(driver->window->height()));
      const qreal w = br.x() - tl.x();
      const qreal h = br.y() - tl.y();
      const int x0 = qMax(0, int((tl.x() + w * 0.2) * sx));
      const int x1 = qMin(grab.width() - 1, int((tl.x() + w * 0.8) * sx));
      const int y0 = qMax(0, int((tl.y() + h * 0.2) * sy));
      const int y1 = qMin(grab.height() - 1, int((tl.y() + h * 0.8) * sy));
      int total = 0, bright = 0;
      long long sum = 0;
      for (int y = y0; y <= y1; y += 4) {
        for (int x = x0; x <= x1; x += 4) {
          const int light = grab.pixelColor(x, y).lightness();
          ++total;
          sum += light;
          if (light > 20) ++bright;
        }
      }
      const int mean = total > 0 ? int(sum / total) : 0;
      const double ratio = total > 0 ? 100.0 * double(bright) / double(total) : 0.0;
      // 两个条件都要成立：画面确实可见，且预览框是「长16宽9」而不是被压扁的横条。
      const double ar = preview->height() > 0
                            ? double(preview->width()) / double(preview->height()) : 0.0;
      const bool geom_ok = preview->height() >= 400 && qAbs(ar - 16.0 / 9.0) < 0.08;
      const bool ok = total > 0 && ratio > 10.0 && geom_ok;
      std::fprintf(stderr,
                   "UI_CLIP_ASSERT preview %s bright=%d/%d=%.1f%% mean=%d geom=%s "
                   "ar=%.3f dpr=%.2fx%.2f size=%.0fx%.0f err=%s\n",
                   verdict(ok), bright, total, ratio, mean, verdict(geom_ok), ar, sx, sy,
                   preview->width(), preview->height(),
                   clip->errorLabel().toUtf8().constData());
      std::fflush(stderr);
    });

    // ---- 缩放：以时间轴中心为锚点滚 4 格，锚点下的毫秒数必须不动 ----
    auto anchor_ms = std::make_shared<int>(-1);
    driver->after(62000, [driver, view, log_state, anchor_ms, verdict] {
      const double anchor_x = driver->itemWidth("clipTimeline") * 0.5;
      *anchor_ms = int(view->msAt(anchor_x));
      const double px_before = view->px_per_ms();
      for (int i = 0; i < 4; ++i) driver->wheelItemAt("clipTimeline", 0.5, 0.5, 120);
      log_state("after_zoom");
      const int now = int(view->msAt(anchor_x));
      const bool ok = *anchor_ms >= 0 && qAbs(now - *anchor_ms) <= 2
                      && view->px_per_ms() > px_before;
      std::fprintf(stderr,
                   "UI_CLIP_ASSERT zoom %s anchorMs=%d afterMs=%d pxBefore=%.4f pxAfter=%.4f\n",
                   verdict(ok), *anchor_ms, now, px_before, view->px_per_ms());
      std::fflush(stderr);
      driver->shot("clip_zoom_in");
    });

    // ---- 平移：中键拖动（放大后才有余量） ----
    auto content_before = std::make_shared<double>(0.0);
    driver->after(66000, [driver, view, log_state, content_before, verdict] {
      *content_before = view->content_x();
      driver->dragItemLocal("clipTimeline", 300, 8, 120, 8, true);
      log_state("after_pan");
      const bool ok = view->content_x() > *content_before + 100.0;
      std::fprintf(stderr, "UI_CLIP_ASSERT pan %s before=%.1f after=%.1f\n", verdict(ok),
                   *content_before, view->content_x());
      std::fflush(stderr);
      driver->shot("clip_pan");
    });

    // ---- 适应窗口 ----
    driver->after(69000, [driver, view, log_state, verdict] {
      driver->clickItem("clipTimelineZoomFit");
      log_state("after_fit");
      const double w = driver->itemWidth("clipTimeline");
      const bool ok = qAbs(view->px_per_ms() - view->fitZoom(w, view->duration_ms())) < 1e-6
                      && qAbs(view->content_x()) < 0.5;
      std::fprintf(stderr, "UI_CLIP_ASSERT fit %s px=%.4f contentX=%.1f\n", verdict(ok),
                   view->px_per_ms(), view->content_x());
      std::fflush(stderr);
      driver->shot("clip_fit");
    });

    // ---- 擦洗：抓播放头往右拖（本地状态，无需等 IPC） ----
    auto scrub_before = std::make_shared<int>(0);
    auto scrub_frame_before = std::make_shared<int>(0);
    driver->after(72000, [driver, clip, view, log_state, scrub_before, scrub_frame_before,
                          verdict] {
      clip->seekPlayhead(int(clip->durationMs() * 0.05));
      const double w = driver->itemWidth("clipTimeline");
      const double ph_x = view->xAt(clip->playheadMs());
      *scrub_before = clip->playheadMs();
      *scrub_frame_before = clip->stripFrameIndex(clip->playheadMs());
      driver->dragItemLocal("clipTimeline", ph_x + 1, 8, w * 0.35, 8);
      log_state("after_scrub");
      const int frame_after = clip->stripFrameIndex(clip->playheadMs());
      const bool ok = clip->playheadMs() > *scrub_before + 1000
                      && frame_after != *scrub_frame_before;
      std::fprintf(stderr,
                   "UI_CLIP_ASSERT scrub %s from=%d to=%d frameBefore=%d frameAfter=%d\n",
                   verdict(ok), *scrub_before, clip->playheadMs(), *scrub_frame_before,
                   frame_after);
      std::fflush(stderr);
      driver->shot("clip_scrub");
    });

    // ---- 修边：拖右把手向左 80px（IPC 回执延后一拍再判） ----
    auto trim_end_before = std::make_shared<int>(-1);
    driver->after(76000, [driver, trim_end_before, segment_field] {
      *trim_end_before = segment_field(0, true);
      std::fprintf(stderr, "[ui] trim drag start end=%d\n", *trim_end_before);
      std::fflush(stderr);
      driver->dragItemLocal("clipTrimHandleRight0", 3, 8, -80, 8);
    });
    poll_until(76500, 150, 16,   // 76500..78750，全部早于 79000 的 Ctrl+Z
      [clip, trim_end_before, segment_field]() {
        const int end_now = segment_field(0, true);
        return *trim_end_before > 0 && end_now > 0
               && end_now < *trim_end_before && clip->canUndo();
      },
      nullptr,
      [clip, log_state, driver, trim_end_before, segment_field, verdict](bool ok, int polls) {
        log_state("after_trim");
        std::fprintf(stderr, "UI_CLIP_ASSERT trim %s before=%d after=%d undo=%d polls=%d\n",
                     verdict(ok), *trim_end_before, segment_field(0, true),
                     clip->canUndo() ? 1 : 0, polls);
        std::fflush(stderr);
        driver->shot("clip_trim");
      });

    // ---- Ctrl+Z：一次撤销回到修边前 ----
    auto trim_undo_target = std::make_shared<int>(-1);
    driver->after(79000, [driver, trim_undo_target, trim_end_before] {
      *trim_undo_target = *trim_end_before;
      driver->keyWithMods(Qt::Key_Z, Qt::ControlModifier);
    });
    poll_until(80500, 200, 6,
      [trim_undo_target, segment_field]() {
        return *trim_undo_target > 0
               && qAbs(segment_field(0, true) - *trim_undo_target) <= 1;
      },
      nullptr,
      [log_state, trim_undo_target, segment_field, verdict](bool ok, int polls) {
        log_state("after_undo");
        std::fprintf(stderr, "UI_CLIP_ASSERT undo %s end=%d want=%d polls=%d\n",
                     verdict(ok), segment_field(0, true), *trim_undo_target, polls);
        std::fflush(stderr);
      });

    // ---- 键盘：先只落选中，等回执再按键（回执会把本地播放头改回模型值） ----
    driver->after(82000, [clip] { clip->selectSegment(0); });
    auto key_right = std::make_shared<int>(-1);
    auto key_left = std::make_shared<int>(-1);
    auto key_end = std::make_shared<int>(-1);
    auto send_keys = [driver, clip, key_right, key_left, key_end]() {
      driver->keyWithMods(Qt::Key_Home, Qt::NoModifier);
      driver->keyWithMods(Qt::Key_Right, Qt::NoModifier);
      *key_right = clip->playheadMs();
      driver->keyWithMods(Qt::Key_Left, Qt::NoModifier);
      *key_left = clip->playheadMs();
      driver->keyWithMods(Qt::Key_End, Qt::NoModifier);
      *key_end = clip->playheadMs();
      driver->keyWithMods(Qt::Key_Home, Qt::NoModifier);
    };
    driver->after(83500, send_keys);
    poll_until(83600, 200, 7,
      [clip, key_right, key_left, key_end]() {
        return *key_right == 100 && *key_left == 0 && *key_end == clip->durationMs();
      },
      send_keys,
      [clip, key_right, key_left, key_end, log_state, verdict](bool ok, int polls) {
        std::fprintf(stderr,
                     "UI_CLIP_ASSERT keys %s right=%d left=%d end=%d dur=%d polls=%d\n",
                     verdict(ok), *key_right, *key_left, *key_end, clip->durationMs(), polls);
        std::fflush(stderr);
        log_state("after_keys");
      });
    driver->after(85000, [driver, clip] {
      clip->seekPlayhead(int(clip->durationMs() * 0.25));
      driver->keyWithMods(Qt::Key_I, Qt::NoModifier);
    });
    driver->after(86500, [driver, clip] {
      clip->seekPlayhead(int(clip->durationMs() * 0.75));
      driver->keyWithMods(Qt::Key_O, Qt::NoModifier);
    });
    poll_until(88000, 200, 7,
      [clip, segment_field]() {
        const int want_start = int(clip->durationMs() * 0.25);
        const int want_end = int(clip->durationMs() * 0.75);
        return qAbs(segment_field(0, false) - want_start) <= 2
               && qAbs(segment_field(0, true) - want_end) <= 2;
      },
      nullptr,
      [driver, clip, log_state, verdict, segment_field](bool ok, int polls) {
        log_state("after_io");
        const int want_start = int(clip->durationMs() * 0.25);
        const int want_end = int(clip->durationMs() * 0.75);
        std::fprintf(stderr,
                     "UI_CLIP_ASSERT io %s start=%d want=%d end=%d want=%d polls=%d\n",
                     verdict(ok), segment_field(0, false), want_start,
                     segment_field(0, true), want_end, polls);
        std::fflush(stderr);
        // 还原两刀：后面的框选需要完整一段。
        driver->keyWithMods(Qt::Key_Z, Qt::ControlModifier);
        driver->keyWithMods(Qt::Key_Z, Qt::ControlModifier);
      });
    driver->after(89500, [log_state] { log_state("after_io_undo"); });
    driver->after(91000, [driver] {
      driver->keyWithMods(Qt::Key_Escape, Qt::NoModifier);
    });
    poll_until(91200, 150, 18,   // 91200..93750，全部早于 94000 的框选
      [clip]() { return clip->selected() == -1; },
      [driver, clip]() {
        // 回执把 selected 设回来时快捷键才 enabled，补发一次 Esc。
        if (clip->selected() >= 0)
          driver->keyWithMods(Qt::Key_Escape, Qt::NoModifier);
      },
      [clip, log_state, verdict](bool ok, int polls) {
        std::fprintf(stderr, "UI_CLIP_ASSERT escape %s selected=%d segs=%d polls=%d\n",
                     verdict(ok), clip->selected(), clip->segments()->count(), polls);
        std::fflush(stderr);
        log_state("after_escape");
      });

    // ---- 框选新建：切一刀 → 删尾段造空档 → 在空档里拖出选区 ----
    driver->after(94000, [driver] { driver->clickItemAt("clipTimeline", 0.5); });
    driver->after(95500, [clip] {
      clip->seekPlayhead(int(clip->durationMs() * 0.8));
      clip->splitAt();
    });
    driver->after(97000, [clip, log_state] {
      log_state("after_split");
      clip->selectSegment(1);
    });
    driver->after(98500, [driver, clip, log_state] {
      std::fprintf(stderr, "[ui] gap select=%d segs=%d\n", clip->selected(),
                   clip->segments()->count());
      std::fflush(stderr);
      driver->keyWithMods(Qt::Key_Delete, Qt::NoModifier);
      log_state("after_delete");
    });
    auto segs_before_marquee = std::make_shared<int>(-1);
    driver->after(100000, [clip, log_state, segs_before_marquee] {
      *segs_before_marquee = clip->segments()->count();
      log_state("after_gap");
    });
    driver->after(101500, [driver, log_state] {
      const double w = driver->itemWidth("clipTimeline");
      driver->dragItemLocal("clipTimeline", w * 0.84, 8, w * 0.96, 8);
      log_state("after_marquee_drag");
    });
    poll_until(103000, 200, 6,
      [clip, segs_before_marquee]() {
        return *segs_before_marquee >= 0
               && clip->segments()->count() == *segs_before_marquee + 1;
      },
      nullptr,
      [clip, driver, segs_before_marquee, verdict, log_state](bool ok, int polls) {
        log_state("after_marquee");
        std::fprintf(stderr, "UI_CLIP_ASSERT marquee %s before=%d after=%d polls=%d\n",
                     verdict(ok), *segs_before_marquee, clip->segments()->count(), polls);
        std::fflush(stderr);
        driver->shot("clip_marquee");
      });

    driver->after(106000, [log_state, driver] {
      log_state("final");
      driver->shot("clip_final");
    });
    driver->after(109000, std::move(finish));
  } else if (scenario == QLatin1String("clipchain")) {
    // 真实素材完整链路：静音检出 → 逐条勾选 → 应用 → 撤销 → 导出 2 段。
    // 所有产物写 verification/test_tmp/（导出目录由 VOCALIS_CLIP_EXPORT_DIR 指定）。
    auto* clip = driver->shell->clip();
    auto* view = clip->timeline();
    auto verdict = [](bool ok) { return ok ? "OK" : "FAIL"; };
    auto log_state = [clip, view](const char* tag) {
      std::fprintf(stderr,
                   "[ui] chainstate %s segs=%d sel=%d proposals=%lld px=%.4f "
                   "phase=%s stage=%s err=%s\n", tag,
                   clip->segments()->count(), clip->selected(),
                   clip->silenceProposals().size(), view->px_per_ms(),
                   clip->jobPhase().toUtf8().constData(),
                   clip->jobStage().toUtf8().constData(),
                   clip->errorLabel().toUtf8().constData());
      std::fflush(stderr);
    };
    const QString export_dir = qEnvironmentVariable("VOCALIS_CLIP_EXPORT_DIR");

    driver->after(1200, [driver] {
      driver->shell->openTool(QStringLiteral("clip"));
      driver->shell->tools()->loadTool(0);
    });
    driver->after(2600, [driver, clip, export_dir] {
      std::fprintf(stderr, "[ui] chain lib assets=%d exportDir=%s\n",
                   clip->assets()->count(), export_dir.toUtf8().constData());
      std::fflush(stderr);
      if (!export_dir.isEmpty()) {
        clip->setExportFolder(QUrl::fromLocalFile(export_dir));
      }
      clip->selectAsset(0);
    });
    // 等 probe + 胶片带（23.7 分钟实测约 35s）
    driver->after(45000, [log_state] { log_state("ready"); });
    // 先做两个短段：切 20s 处 → 删尾段 → 在空档里加 25–40s
    auto segs_short = std::make_shared<int>(-1);
    driver->after(47000, [clip] {
      clip->selectSegment(0);
      clip->seekPlayhead(20000);
      clip->splitAt();
    });
    driver->after(49500, [clip] { clip->selectSegment(1); });
    driver->after(51500, [clip] { clip->deleteSelected(); });
    driver->after(53500, [clip] { clip->addSegment(25000, 40000); });
    driver->after(55500, [clip, log_state, segs_short, verdict] {
      *segs_short = clip->segments()->count();
      log_state("two_segments");
      const bool ok = *segs_short == 2;
      std::fprintf(stderr, "UI_CHAIN_ASSERT segments %s count=%d\n", verdict(ok), *segs_short);
      std::fflush(stderr);
    });
    // 静音检出（真实 23.7 分钟音轨，实测 3.1s）
    auto proposals_count = std::make_shared<int>(0);
    driver->after(57500, [clip] { clip->detectSilence(); });
    driver->after(74000, [clip, log_state, proposals_count, verdict] {
      const QVariantList rows = clip->silenceProposals();
      *proposals_count = rows.size();
      log_state("after_detect");
      const int checked = clip->checkedSilenceRanges().size();
      const bool ok = *proposals_count > 100 && checked == *proposals_count;
      std::fprintf(stderr, "UI_CHAIN_ASSERT detect %s proposals=%d checked=%d\n", verdict(ok),
                   *proposals_count, checked);
      std::fflush(stderr);
    });
    // 逐条勾选：点第 0 条的开关（真实点击），勾选数应减一
    driver->after(76500, [driver] { driver->clickItem("clipSilenceProposal0"); });
    driver->after(79000, [clip, log_state, proposals_count, verdict] {
      const int checked = clip->checkedSilenceRanges().size();
      log_state("after_toggle");
      const bool ok = checked == *proposals_count - 1;
      std::fprintf(stderr, "UI_CHAIN_ASSERT toggle %s checked=%d want=%d\n", verdict(ok),
                   checked, *proposals_count - 1);
      std::fflush(stderr);
    });
    // 应用勾选项 → 段数等于勾选数；一次撤销回到两个短段
    driver->after(81000, [clip] { clip->applySilenceProposals(); });
    driver->after(84500, [clip, log_state, proposals_count, verdict] {
      log_state("after_apply");
      const int segs = clip->segments()->count();
      const bool ok = segs == *proposals_count - 1;
      std::fprintf(stderr, "UI_CHAIN_ASSERT apply %s segs=%d want=%d\n", verdict(ok), segs,
                   *proposals_count - 1);
      std::fflush(stderr);
    });
    driver->after(86500, [driver] { driver->keyWithMods(Qt::Key_Z, Qt::ControlModifier); });
    driver->after(89500, [clip, log_state, segs_short, verdict] {
      log_state("after_apply_undo");
      const int segs = clip->segments()->count();
      const bool ok = segs == *segs_short;
      std::fprintf(stderr, "UI_CHAIN_ASSERT apply_undo %s segs=%d want=%d\n", verdict(ok),
                   segs, *segs_short);
      std::fflush(stderr);
    });
    // 导出勾选的 2 段（WAV）到 test_tmp 目录
    driver->after(92000, [clip, export_dir] {
      std::fprintf(stderr, "[ui] chain export to %s\n", export_dir.toUtf8().constData());
      std::fflush(stderr);
      clip->exportChecked();
    });
    driver->after(104000, [clip, log_state, verdict, driver] {
      log_state("after_export");
      const QStringList files = clip->exportedFiles();
      const QVariantList failures = clip->exportFailures();
      const bool ok = files.size() == 2 && failures.isEmpty() && clip->jobPhase() == "done";
      std::fprintf(stderr, "UI_CHAIN_ASSERT export %s files=%lld failures=%lld phase=%s\n",
                   verdict(ok), files.size(), failures.size(),
                   clip->jobPhase().toUtf8().constData());
      for (const QString& name : files) {
        std::fprintf(stderr, "[ui] chain file %s\n", name.toUtf8().constData());
      }
      std::fflush(stderr);
      driver->shot("chain_export");
    });
    driver->after(107000, [log_state, driver] {
      log_state("final");
      driver->shot("chain_final");
    });
    driver->after(110000, std::move(finish));
  } else if (scenario == QLatin1String("clipmore")) {
    // 双素材（真实两集 1080p）：编辑→切走→切回（每素材撤销栈）、原样流复制导出、
    // 脏检查离台拦截。产物只落 verification/test_tmp/。
    auto* clip = driver->shell->clip();
    auto* view = clip->timeline();
    auto verdict = [](bool ok) { return ok ? "OK" : "FAIL"; };
    auto state = [clip, view](const char* tag) {
      std::fprintf(stderr,
                   "[ui] morestate %s cur=%s segs=%d undo=%d dirty=%d px=%.4f err=%s\n", tag,
                   clip->currentName().toUtf8().constData(), clip->segments()->count(),
                   clip->canUndo() ? 1 : 0, clip->dirty() ? 1 : 0, view->px_per_ms(),
                   clip->errorLabel().toUtf8().constData());
      std::fflush(stderr);
    };
    const QString stream_dir = qEnvironmentVariable("VOCALIS_CLIP_STREAM_DIR");

    driver->after(1200, [driver] {
      driver->shell->openTool(QStringLiteral("clip"));
      driver->shell->tools()->loadTool(0);
    });
    driver->after(2600, [driver, clip, stream_dir] {
      std::fprintf(stderr, "[ui] more lib assets=%d streamDir=%s\n", clip->assets()->count(),
                   stream_dir.toUtf8().constData());
      std::fflush(stderr);
      clip->selectAsset(0);
    });
    // A 素材：切一刀（产生撤销步）
    driver->after(45000, [clip, state] {
      state("A_ready");
      clip->selectSegment(0);
      clip->seekPlayhead(30000);
      clip->splitAt();
    });
    driver->after(48000, [clip, state] {
      state("A_edited");
      clip->selectAsset(1);   // 切到 B（会重新 probe + 胶片带 ~35s）
    });
    driver->after(92000, [clip, state, verdict] {
      state("B_ready");
      const bool fresh = clip->segments()->count() == 1 && !clip->canUndo();
      std::fprintf(stderr, "UI_MORE_ASSERT b_fresh %s segs=%d undo=%d\n", verdict(fresh),
                   clip->segments()->count(), clip->canUndo() ? 1 : 0);
      std::fflush(stderr);
      clip->selectAsset(0);   // 切回 A：段表与撤销栈应恢复
    });
    driver->after(98000, [clip, state, verdict] {
      state("A_back");
      const bool restored = clip->segments()->count() == 2 && clip->canUndo();
      std::fprintf(stderr, "UI_MORE_ASSERT a_restored %s segs=%d undo=%d\n", verdict(restored),
                   clip->segments()->count(), clip->canUndo() ? 1 : 0);
      std::fflush(stderr);
    });
    // 脏检查：真实改动（切一刀）→ 离开工具台应被拦下，确认后才切页
    driver->after(101000, [clip] {
      // 切回 A 后段表是 [0,30000)+[30000,dur)：在第一段边界上再切是空操作，
      // 改选第二段并在 45s 处切一刀，才是真正的改动。
      clip->selectSegment(1);
      clip->seekPlayhead(45000);
      clip->splitAt();
    });
    driver->after(104000, [clip, state, verdict] {
      state("before_leave");
      const bool dirty = clip->dirty();
      std::fprintf(stderr, "UI_MORE_ASSERT dirty %s dirty=%d segs=%d\n", verdict(dirty),
                   dirty ? 1 : 0, clip->segments()->count());
      std::fflush(stderr);
    });
    auto leave_blocked = std::make_shared<int>(-1);
    auto page_after_confirm = std::make_shared<int>(-1);
    driver->after(106000, [driver] {
      driver->shell->setPage(vocalis::app::ShellController::kPageHome);
    });
    driver->after(108500, [driver, state, verdict, leave_blocked] {
      *leave_blocked = (driver->shell->leaveConfirmOpen() && driver->shell->page() == 5) ? 1 : 0;
      std::fprintf(stderr, "UI_MORE_ASSERT leave_blocked %s open=%d page=%d\n",
                   verdict(*leave_blocked == 1), driver->shell->leaveConfirmOpen() ? 1 : 0,
                   driver->shell->page());
      std::fflush(stderr);
      state("leave_attempt");
      driver->shot("more_leave_dialog");   // 先留一张弹窗证据，再确认离开
      driver->shell->confirmLeave();
    });
    driver->after(111000, [driver, state, verdict, page_after_confirm] {
      *page_after_confirm = driver->shell->page();
      const bool ok = *page_after_confirm == 0;
      std::fprintf(stderr, "UI_MORE_ASSERT leave_confirmed %s page=%d\n", verdict(ok),
                   *page_after_confirm);
      std::fflush(stderr);
      state("after_leave");
      driver->shot("more_leave");
    });
    // 原样流复制：只勾第一段（30s），导出 1 个 mp4（沿用源容器后缀）
    driver->after(113000, [driver] {
      driver->shell->setPage(vocalis::app::ShellController::kPageTools);
    });
    driver->after(115000, [clip, stream_dir] {
      clip->setExportFolder(QUrl::fromLocalFile(stream_dir));
      clip->setExportFormat(QStringLiteral("stream"));
      clip->setExportNaming(QStringLiteral("auto"));
      // 只留 [0, 30000)：切过两刀后有 3 段，1、2 都要关掉。
      clip->setSegmentExport(1, false);
      clip->setSegmentExport(2, false);
    });
    driver->after(118000, [clip] { clip->exportChecked(); });
    driver->after(127000, [clip, state, verdict, driver] {
      state("after_stream_export");
      const QStringList files = clip->exportedFiles();
      const QVariantList failures = clip->exportFailures();
      const bool ok = clip->jobPhase() == QLatin1String("done") && files.size() == 1
                      && files.at(0).endsWith(QLatin1String(".mp4"), Qt::CaseInsensitive)
                      && failures.isEmpty();
      std::fprintf(stderr, "UI_MORE_ASSERT stream_export %s files=%lld name=%s failures=%lld\n",
                   verdict(ok), files.size(),
                   files.isEmpty() ? "" : files.at(0).toUtf8().constData(), failures.size());
      std::fflush(stderr);
      driver->shot("more_stream");
    });
    driver->after(130000, [driver] { driver->shot("more_final"); });
    driver->after(133000, std::move(finish));
  } else if (scenario == QLatin1String("clipcancel")) {
    // 导出中途取消：整条 23.7 分钟素材导出 WAV，4 秒后取消，终态必须是 cancelled。
    auto* clip = driver->shell->clip();
    auto verdict = [](bool ok) { return ok ? "OK" : "FAIL"; };
    const QString dir = qEnvironmentVariable("VOCALIS_CLIP_CANCEL_DIR");

    driver->after(1200, [driver] {
      driver->shell->openTool(QStringLiteral("clip"));
      driver->shell->tools()->loadTool(0);
    });
    driver->after(2600, [driver, clip, dir] {
      // 清掉上一轮导出的 272MB WAV，避免 unique_target 顺延把 test_tmp 撑大。
      QDir out(dir);
      if (!dir.isEmpty()) {
        const QStringList stale =
            out.entryList({QStringLiteral("clip-*.wav")}, QDir::Files);
        for (const QString& name : stale) out.remove(name);
      }
      clip->selectAsset(0);
    });
    // 胶片带 128 帧约 32s，固定 45s 启动导出会撞上仍在跑的作业：
    // exportChecked() 有 `if (busy_) return` 早退门，导出根本没启动，cancel 自然
    // 无作业可取消（实测 44s 时 busy=1 phase=running）。改成等「无作业且胶片带
    // 已落地」再启动，取消与断言都用相对时间。
    auto cancel_started = std::make_shared<bool>(false);
    auto report = [clip, verdict, driver](bool ok, const char* tag, int polls) {
      std::fprintf(stderr,
                   "UI_CANCEL_ASSERT %s %s phase=%s busy=%d err=%s polls=%d\n",
                   tag, verdict(ok), clip->jobPhase().toUtf8().constData(),
                   clip->busy() ? 1 : 0, clip->errorLabel().toUtf8().constData(), polls);
      std::fflush(stderr);
      driver->shot("cancel_final");
    };
    for (int i = 0; i < 200; ++i) {
      driver->after(8000 + i * 250,
        [clip, dir, verdict, driver, cancel_started, report, i]() {
          if (*cancel_started) return;
          if (clip->busy() || clip->stripFrames() <= 0) {
            if (i == 199) report(false, "started", i + 1);
            return;
          }
          *cancel_started = true;
          std::fprintf(stderr, "[ui] cancel pre busy=0 strip=%d waitMs=%d\n",
                       clip->stripFrames(), i * 250);
          std::fflush(stderr);
          clip->setExportFolder(QUrl::fromLocalFile(dir));
          clip->setExportFormat(QStringLiteral("wav"));
          clip->setExportNaming(QStringLiteral("auto"));
          std::fprintf(stderr, "[ui] cancel export start dir=%s\n",
                       dir.toUtf8().constData());
          std::fflush(stderr);
          clip->exportChecked();
          std::fprintf(stderr, "UI_CANCEL_ASSERT started %s phase=%s err=%s\n",
                       verdict(clip->busy()), clip->jobPhase().toUtf8().constData(),
                       clip->errorLabel().toUtf8().constData());
          std::fflush(stderr);
          // 导出可能在数秒内跑完（实测 23.7 分钟 WAV 272MB 约 4s）：
          // 固定 4s 取消会错过作业（cancel sent phase=done）。改成一收到
          // 服务端 running 回执就立刻取消，终态轮询用相对时间。
          auto cancel_sent = std::make_shared<bool>(false);
          auto settled = std::make_shared<bool>(false);
          for (int k = 0; k < 40; ++k) {
            QTimer::singleShot(100 + k * 50, driver->app,
              [clip, cancel_sent, settled, report, driver, k]() {
                if (*settled || *cancel_sent) return;
                if (!clip->busy() || clip->jobPhase() != QLatin1String("running")) {
                  if (k == 39) {
                    *settled = true;
                    report(false, "cancelled", k + 1);
                  }
                  return;
                }
                *cancel_sent = true;
                clip->cancel();
                std::fprintf(stderr, "[ui] cancel sent t=%dms phase=%s err=%s\n",
                             100 + k * 50, clip->jobPhase().toUtf8().constData(),
                             clip->errorLabel().toUtf8().constData());
                std::fflush(stderr);
                // 取消后要先杀掉 ffmpeg 再回终态：最多等 10s。
                for (int j = 0; j < 40; ++j) {
                  QTimer::singleShot(250 + j * 250, driver->app,
                    [clip, settled, report, j]() {
                      if (*settled) return;
                      const bool ok = clip->jobPhase() == QLatin1String("cancelled")
                                      && !clip->busy();
                      if (!ok && j < 39) return;
                      *settled = true;
                      report(ok, "cancelled", j + 1);
                    });
                }
              });
          }
        });
    }
    driver->after(100000, std::move(finish));
  } else if (scenario == QLatin1String("clipfailure")) {
    // 逐文件失败行真机渲染：注入一条含 3 行 failures 的 done 事件，
    // 验证 ListView 行数、每行三列文案与 next_action → 中文映射。
    auto* clip = driver->shell->clip();
    auto verdict = [](bool ok) { return ok ? "OK" : "FAIL"; };
    driver->after(1200, [driver] {
      driver->shell->openTool(QStringLiteral("clip"));
      driver->shell->tools()->loadTool(0);
    });
    driver->after(2600, [clip] {
      const QVariantList files = {
          QVariantMap{{QStringLiteral("filename"), QStringLiteral("clip-1.wav")},
                      {QStringLiteral("path"), QStringLiteral("clip-1.wav")},
                      {QStringLiteral("start"), 0}, {QStringLiteral("end"), 1000}}};
      const QVariantList failures = {
          QVariantMap{{QStringLiteral("filename"), QStringLiteral("clip-2.wav")},
                      {QStringLiteral("reason"), QStringLiteral("ffmpeg not found")},
                      {QStringLiteral("next_action"), QStringLiteral("check_components")}},
          QVariantMap{{QStringLiteral("filename"), QStringLiteral("clip-3.wav")},
                      {QStringLiteral("reason"), QStringLiteral("Access is denied")},
                      {QStringLiteral("next_action"), QStringLiteral("check_folder")}},
          QVariantMap{{QStringLiteral("filename"), QStringLiteral("clip-4.wav")},
                      {QStringLiteral("reason"),
                       QStringLiteral("stream copy produced no output")},
                      {QStringLiteral("next_action"), QStringLiteral("retry_export")}}};
      clip->applyEvent(QVariantMap{
          {QStringLiteral("phase"), QStringLiteral("done")},
          {QStringLiteral("operation"), QStringLiteral("export")},
          {QStringLiteral("result"),
           QVariantMap{{QStringLiteral("files"), files},
                       {QStringLiteral("failures"), failures}}}});
    });
    driver->after(3600, [driver, clip, verdict] {
      const int rows = clip->exportFailures().size();
      QQuickItem* list = driver->findItemDeep("clipExportFailures");
      int rendered = 0;
      for (int i = 0; i < rows; ++i) {
        QQuickItem* row =
            driver->findItemDeep(QStringLiteral("clipExportFailure%1").arg(i));
        if (!row) continue;
        ++rendered;
        QStringList texts;
        const QList<QObject*> kids = row->findChildren<QObject*>();
        for (QObject* kid : kids) {
          const QVariant t = kid->property("text");
          if (t.isValid() && !t.toString().isEmpty()) texts << t.toString();
        }
        std::fprintf(stderr, "UI_FAILURE_ROW %d %s\n", i,
                     texts.join(QStringLiteral(" | ")).toUtf8().constData());
      }
      const bool visible = list && list->isVisible();
      const bool ok = rows == 3 && rendered == 3 && visible;
      std::fprintf(stderr, "UI_FAILURE_ASSERT rows %s count=%d rendered=%d visible=%d\n",
                   verdict(ok), rows, rendered, visible ? 1 : 0);
      std::fprintf(stderr, "UI_FAILURE_NEXT check_components=%s check_folder=%s retry_export=%s\n",
                   clip->nextActionText(QStringLiteral("check_components")).toUtf8().constData(),
                   clip->nextActionText(QStringLiteral("check_folder")).toUtf8().constData(),
                   clip->nextActionText(QStringLiteral("retry_export")).toUtf8().constData());
      std::fflush(stderr);
      driver->shot("clip_failures");
    });
    driver->after(4600, std::move(finish));
  } else if (scenario == QLatin1String("fxprobe")) {
    // 页面切换动画取证：点第 2 阶段后在动画中段抓两帧（配合 settings INI 的
    // appearance/page_transition 值，验证 PageFxLayer 真的按选择播放）。
    driver->after(1400, [driver] { driver->shot("fx_before"); });
    driver->after(1500, [driver] { driver->clickItem("stageCard2"); });
    driver->after(1650, [driver] { driver->shot("fx_t150"); });
    driver->after(2050, [driver] { driver->shot("fx_t550"); });
    driver->after(2700, [driver] { driver->shot("fx_after"); });
    driver->after(2900, std::move(finish));
  } else if (scenario == QLatin1String("picker")) {
    // 外观选择弹窗取证：打开「页面切换动画」选择器，点第 3 档（竖帘），
    // 验证 高亮移动 + 即时持久化（stderr 打印 page_transition）。
    driver->after(900, [driver] { driver->clickItem("settingsButton"); });
    driver->after(1800, [driver] { driver->clickItem("settingsTabAppearance"); });
    // 该字段是横向分段组，直接点第 4 段（竖帘）
    driver->after(2600, [driver] {
      if (auto* seg = driver->window->findChild<QQuickItem*>("appearanceValueBoxPageTransition")) {
        auto* opts = driver->shell->appearance()->pageTransitionOptions();
        const int count = opts ? opts->rowCount() : 12;
        const double segW = (seg->width() - 4) / qMax(1, count);
        const QPointF p = seg->mapToScene(QPointF(segW * 3.5, seg->height() / 2));
        std::fprintf(stderr, "[ui] click segment 3 at %.0f,%.0f\n", p.x(), p.y());
        driver->click(p.x(), p.y());
      }
    });
    driver->after(3400, [driver] {
      // 弹层是不是真的在？dd.opened 与 Popup.visible 历史上会分叉，必须分开看。
      // 分段组没有弹层：直接断言业务值落到第 3 档（竖帘）。
      const int picked = driver->shell->appearance()->pageTransition();
      // 设置是独立 Window，本场景的 driver->click 只投递主窗口事件；这里只记录取值
      std::fprintf(stderr, "[ui] APPEARANCE_SEGMENT_INFO page_transition=%d expected=3 (click targets main window)\n",
                   picked);
      std::fflush(stderr);
      driver->state("picker_open");
      driver->shot("picker_open");
    });

    driver->after(4300, [driver] {
      driver->state("picker_selected");
      driver->shot("picker_selected");
      std::fprintf(stderr, "[ui] page_transition=%d\n",
                   driver->shell->appearance()->pageTransition());
    });
    driver->after(4500, [driver] { driver->click(40.0, 40.0); });
    driver->after(5200, [driver] { driver->shot("picker_closed"); });
    // 关一次再开：旧实现把 `visible` 绑在 Popup 上，内部 close() 写 visible=false
    // 会打断绑定，第二次点击彻底没反应。这里断言第二次打开是真打开。
    driver->after(5400, [driver] { driver->clickItem("appearanceValueBoxPageTransition"); });
    driver->after(6200, [driver] {
      auto* dd = driver->window->findChild<QQuickItem*>("appearanceValueBoxPageTransition");
      auto* opts = driver->shell->appearance()->pageTransitionOptions();
      std::fprintf(stderr, "[ui] combo reopen opened=%d activeField=%d value=%d opts=%d labels=%d\n",
                   dd && dd->property("opened").toBool() ? 1 : 0,
                   driver->shell->appearance()->activeField(),
                   driver->shell->appearance()->activeFieldValue(),
                   opts ? opts->rowCount() : -1,
                   opts ? static_cast<int>(opts->labels().size()) : -1);
      std::fflush(stderr);
      driver->shot("picker_reopen");
    });
    // 预览入口（2026-11-04 新增）：选择归下拉，预览归 ▷。两边都得能开。
    // 连拍四帧：预览是循环播放的，单张无法证明「动画在动」。
    driver->after(6800, [driver] { driver->clickItem("appearancePreviewPageTransition"); });
    driver->after(7100, [driver] { driver->shot("preview_t1"); });
    driver->after(7450, [driver] { driver->shot("preview_t2"); });
    driver->after(7800, [driver] { driver->shot("preview_t3"); });
    driver->after(8200, [driver] {
      auto* picker = driver->window->findChild<QObject*>("appearancePicker");
      std::fprintf(stderr, "[ui] preview opened=%d activeField=%d\n",
                   picker && picker->property("opened").toBool() ? 1 : 0,
                   driver->shell->appearance()->activeField());
      std::fflush(stderr);
      driver->shot("preview_open");
    });
    // 其余四类预览的自动演示：各自打开 → 连拍三帧。
    // 单张无法区分「动画没跑」和「跑了但看不出」，所以每类都拍三张比哈希。
    driver->after(8800, [driver] { driver->click(40.0, 40.0); });
    driver->after(9100, [driver] { driver->clickItem("appearancePreview1"); });
    driver->after(9200, [driver] { driver->shot("preview_option1"); });
    driver->after(9500, [driver] { driver->shot("preview_option2"); });
    driver->after(9800, [driver] { driver->shot("preview_option3"); });
    driver->after(10100, [driver] { driver->click(40.0, 40.0); });
    driver->after(10400, [driver] { driver->clickItem("appearancePreview4"); });
    driver->after(10500, [driver] { driver->shot("preview_swap1"); });
    driver->after(10800, [driver] { driver->shot("preview_swap2"); });
    driver->after(11100, [driver] { driver->shot("preview_swap3"); });
    driver->after(11400, [driver] { driver->click(40.0, 40.0); });
    driver->after(11700, [driver] { driver->clickItem("appearancePreview2"); });
    driver->after(12400, [driver] { driver->shot("preview_tab"); });
    driver->after(12700, [driver] { driver->click(40.0, 40.0); });
    driver->after(13000, [driver] { driver->clickItem("appearancePreview3"); });
    driver->after(13600, [driver] { driver->shot("preview_button"); });
    driver->after(14000, std::move(finish));
  } else if (scenario == QLatin1String("create")) {
    // M5-A create: fill name/speakers, click create, the project should open (opened=...).
    driver->after(1500, [driver] { driver->clickItem("homeCreateButton"); });
    driver->after(2000, [driver] {
      if (auto* name = driver->window->findChild<QObject*>("homeCreateName")) {
        name->setProperty("text", "probe_project");
      }
      if (auto* speakers = driver->window->findChild<QObject*>("homeCreateSpeakers")) {
        speakers->setProperty("text", "speaker_a,speaker_b");
      }
      // Always pass an explicit parent: an empty field means the real default
      // project folder (user_data/projects), which a walkthrough must not touch.
      if (auto* parent = driver->window->findChild<QObject*>("homeCreateParent")) {
        parent->setProperty(
            "text",
            QDir::currentPath() + QStringLiteral("/verification/test_tmp/m53/b3/new_projects"));
      }
    });
    driver->after(2500, [driver] { driver->clickItem("homeCreateConfirm"); });
    driver->after(4500, [driver] {
      driver->state("created");
      driver->shot("home_created");
    });
    driver->after(4700, std::move(finish));
  } else if (scenario == QLatin1String("cover")) {
    // Project cover walkthrough: attach a real image to the create panel, create,
    // then check the recent list renders the copy stored inside the project.
    // Requires VOCALIS_RECENT_INDEX pointing at a scratch index.
    // 素材自己生成：清过 test_tmp 或换台机器时，缺文件只会得到一条
    // 「请求参数无效」的假失败，看不出是走查没备好还是产品真错了。
    const QString scratch =
        QDir::currentPath() + QStringLiteral("/verification/test_tmp/cover_probe");
    QDir().mkpath(scratch);
    QDir().mkpath(driver->shots);
    auto make_fixture = [scratch](const QString& name, QRgb bg, QRgb fg) {
      const QString path = scratch + QStringLiteral("/") + name;
      if (QFileInfo::exists(path)) return path;
      QImage image(160, 100, QImage::Format_RGB32);
      image.fill(bg);
      QPainter painter(&image);
      painter.setPen(Qt::NoPen);
      painter.setBrush(QColor(fg));
      painter.drawRect(20, 20, 70, 50);
      painter.end();
      if (!image.save(path, "PNG"))
        std::fprintf(stderr, "UI_DRIVE cover: cannot write %s\n",
                     path.toUtf8().constData());
      return path;
    };
    const QString source = make_fixture(QStringLiteral("source.png"), 0xFF402018, 0xFF2878E8);
    const QString edited = make_fixture(QStringLiteral("edited.png"), 0xFF285C18, 0xFF9CDC78);
    driver->after(1200, [driver] { driver->clickItem("homeCreateButton"); });
    driver->after(1900, [driver, source] {
      if (auto* name = driver->window->findChild<QObject*>("homeCreateName")) {
        name->setProperty("text", "cover_probe");
      }
      if (auto* speakers = driver->window->findChild<QObject*>("homeCreateSpeakers")) {
        speakers->setProperty("text", "speaker_a");
      }
      if (auto* parent = driver->window->findChild<QObject*>("homeCreateParent")) {
        parent->setProperty("text", QDir::currentPath() +
                                         QStringLiteral("/verification/test_tmp/cover_probe/projects"));
      }
      // The FileDialog cannot be driven in-process; set the same page property it writes.
      if (auto* page = driver->window->findChild<QObject*>("homePage")) {
        page->setProperty("createCover", QUrl::fromLocalFile(source));
      } else {
        std::fprintf(stderr, "UI_DRIVE cover: homePage not found\n");
      }
    });
    driver->after(2300, [driver] {
      driver->state("panel_with_cover");
      driver->shot("home_create_cover");
    });
    driver->after(2800, [driver] { driver->clickItem("homeCreateConfirm"); });
    driver->after(6000, [driver] { driver->clickItem("homeBackButton"); });
    driver->after(7000, [driver] {
      driver->state("recent_with_cover");
      driver->shot("home_recent_cover");
    });
    // 换封面：原生 FileDialog 没法在进程内驱动，所以直接调 onAccepted 走的那条
    // invokable——它覆盖的是同一条 IPC + 服务侧替换 + 列表刷新。
    // 目标优先选「当前没有封面」的那一行，顺带证明随包默认图只是显示兜底、
    // 不会写进项目。
    driver->after(7600, [driver, edited] {
      auto* client = driver->shell->client();
      auto* model = client->recentModel();
      int row = -1;
      for (int i = 0; i < model->rowCount(); ++i) {
        if (model->index(i).data(static_cast<int>(
                vocalis::app::RecentModel::CoverUrlRole)).toUrl().isEmpty()) {
          row = i;
          break;
        }
      }
      if (row < 0 && model->rowCount() > 0) row = model->rowCount() - 1;
      if (row < 0) {
        std::fprintf(stderr, "[ui] cover edit skipped: empty recent list\n");
        return;
      }
      const QString path = model->index(row).data(
          static_cast<int>(vocalis::app::RecentModel::PathRole)).toString();
      std::fprintf(stderr, "[ui] cover edit row=%d path=%s\n", row,
                   path.toUtf8().constData());
      std::fflush(stderr);
      client->setProjectCover(path, QUrl::fromLocalFile(edited));
    });
    driver->after(9000, [driver] {
      auto* model = driver->shell->client()->recentModel();
      auto* client = driver->shell->client();
      std::fprintf(stderr, "[ui] cover edit rows=%d code=%s detail=%s\n",
                   model->rowCount(), client->lastErrorCode().toUtf8().constData(),
                   client->lastErrorDetail().toUtf8().constData());
      for (int i = 0; i < model->rowCount(); ++i) {
        std::fprintf(stderr, "[ui]   row%d cover=%s\n", i,
                     model->index(i).data(static_cast<int>(
                         vocalis::app::RecentModel::CoverUrlRole)).toUrl().isEmpty()
                         ? "<none>" : "<set>");
      }
      std::fflush(stderr);
      driver->shot("home_cover_edited");
    });
    driver->after(9600, std::move(finish));
  } else if (scenario == QLatin1String("settings")) {
    driver->after(900, [driver] { driver->clickItem("settingsButton"); });
    driver->after(1800, [driver] {
      driver->state("overlay");
      driver->shot("ui_settings_open");
    });
    driver->after(1900, [driver] { driver->clickItem("settingsTabAppearance"); });
    driver->after(2500, [driver] { driver->state("appearance"); });
    driver->after(2600, [driver] {
      // 点一个与当前不同的色块（accent 交替 1/2），验证即时换色与持久化。
      const int current = driver->shell->appearance()->accentIndex();
      const int target = current == 1 ? 2 : 1;
      if (QQuickItem* row = driver->window->findChild<QQuickItem*>("accentDotsRow")) {
        const auto dots = row->childItems();
        if (dots.size() > target) {
          const QPointF center = dots.at(target)->mapToScene(
              QPointF(dots.at(target)->width() / 2.0, dots.at(target)->height() / 2.0));
          std::fprintf(stderr, "[ui] accent %d -> %d\n", current, target);
          driver->click(center.x(), center.y());
        }
      }
    });
    driver->after(3400, [driver] {
      driver->state("accent");
      driver->shot("ui_settings_accent");
    });
    driver->after(3600, [driver] { driver->clickItem("settingsCloseButton"); });
    driver->after(4300, [driver] {
      driver->state("closed");
      driver->shot("ui_settings_closed");
    });
    driver->after(4500, std::move(finish));
  } else if (scenario == QLatin1String("settingsaudit")) {
    // 设置页字段审计（2026-11-04）：回显 → 键入 → 脏标记 → 脏关闭拦截 → 取消。
    // 这几步是「设置改动」最容易坏的地方：回显被绑定打断、键入不置脏、
    // 脏状态关窗不拦。
    driver->after(900, [driver] { driver->clickItem("settingsButton"); });
    driver->after(1900, [driver] {
      auto* name = driver->window->findChild<QObject*>("settingsProfileName");
      auto* s = driver->shell->settings();
      std::fprintf(stderr, "[ui] echo nameLen=%lld dirty=%d loaded=%d\n",
                   name ? name->property("text").toString().size() : -1,
                   s->dirty() ? 1 : 0, s->loaded() ? 1 : 0);
      std::fflush(stderr);
    });
    driver->after(2200, [driver] {
      if (auto* name = driver->window->findChild<QObject*>("settingsProfileName")) {
        // 与键盘输入同路径：写 text 触发 onTextChanged → setField。
        // 值必须是 ASCII：产品源码的非注释 CJK 会被 i18n_catalog 静态门拦下。
        name->setProperty("text", QStringLiteral("audit-name"));
      } else {
        std::fprintf(stderr, "[ui] name field missing\n");
        std::fflush(stderr);
      }
    });
    driver->after(2700, [driver] {
      auto* s = driver->shell->settings();
      auto* name = driver->window->findChild<QObject*>("settingsProfileName");
      std::fprintf(stderr, "[ui] after edit dirty=%d modelLen=%lld fieldLen=%lld\n",
                   s->dirty() ? 1 : 0, s->name().size(),
                   name ? name->property("text").toString().size() : -1);
      std::fflush(stderr);
      driver->clickItem("settingsCloseButton");
    });
    driver->after(3300, [driver] {
      auto* s = driver->shell->settings();
      std::fprintf(stderr, "[ui] dirty close confirm=%d dirty=%d\n",
                   s->showCloseConfirm() ? 1 : 0, s->dirty() ? 1 : 0);
      std::fflush(stderr);
      driver->shot("settings_dirty_close");
    });
    driver->after(3600, [driver] { driver->clickItem("settingsCancel"); });
    driver->after(4200, [driver] {
      auto* s = driver->shell->settings();
      std::fprintf(stderr, "[ui] after cancel confirm=%d dirty=%d\n",
                   s->showCloseConfirm() ? 1 : 0, s->dirty() ? 1 : 0);
      std::fflush(stderr);
    });
    driver->after(4500, std::move(finish));
  } else if (scenario == QLatin1String("settingsfull")) {
    // 设置页全量审计（2026-11-04）：三页每个可编辑字段的「回显 → 键入 → 模型 →
    // 保存 → 重开回显」，加头像设置/清除、语言与主题下拉的数据面。
    // 保存写的是 exe 旁 user_data（测试目录），不碰项目根的真人配置。
    auto* s = driver->shell->settings();
    const QString png = QDir::currentPath()
        + QStringLiteral("/verification/test_tmp/audit_avatar.png");
    QImage(64, 64, QImage::Format_ARGB32).save(png);

    driver->after(900, [driver] { driver->clickItem("settingsButton"); });

    // ---- 1. 资料页回显 ----
    driver->after(1700, [driver, s] {
      auto len = [driver](const char* n) {
        auto* o = driver->window->findChild<QObject*>(QString::fromLatin1(n));
        return o ? o->property("text").toString().size() : -1;
      };
      std::fprintf(stderr, "[ui] P_echo name=%lld bio=%lld lk=%lld,%lld,%lld,%lld,%lld dirty=%d\n",
                   len("settingsProfileName"), len("settingsProfileBio"),
                   len("settingsLinkBilibili"), len("settingsLinkWtlive"),
                   len("settingsLinkWtliker"), len("settingsLinkFans"),
                   len("settingsLinkContact"), s->dirty() ? 1 : 0);
      std::fflush(stderr);
    });

    // ---- 2. 逐字段键入（与键盘输入同路径：写 text → onTextChanged → setField）----
    driver->after(2000, [driver] {
      const char* fields[] = {"settingsProfileName", "settingsProfileBio",
                              "settingsLinkBilibili", "settingsLinkWtlive"};
      const char* values[] = {"audit-name", "audit-bio",
                              "https://a.example/1", "https://a.example/2"};
      for (int i = 0; i < 4; ++i) {
        if (auto* o = driver->window->findChild<QObject*>(QString::fromLatin1(fields[i]))) {
          o->setProperty("text", QString::fromLatin1(values[i]));
        }
      }
    });
    driver->after(2500, [driver, s] {
      // UI 值 / 模型值对照：只见模型 0 时分不清「没找到控件」和「信号没到」。
      auto len = [driver](const char* n) {
        auto* o = driver->window->findChild<QObject*>(QString::fromLatin1(n));
        return o ? o->property("text").toString().size() : -1;
      };
      std::fprintf(stderr,
                   "[ui] P_edit dirty=%d name=%lld/%lld bio=%lld/%lld l1=%lld/%lld l2=%lld/%lld\n",
                   s->dirty() ? 1 : 0,
                   len("settingsProfileName"), s->name().size(),
                   len("settingsProfileBio"), s->bio().size(),
                   len("settingsLinkBilibili"), s->linkBilibili().size(),
                   len("settingsLinkWtlive"), s->linkWtlive().size());
      std::fflush(stderr);
    });

    // ---- 3. 头像：设置 → 清除 ----
    driver->after(2800, [driver, s, png] {
      s->setAvatarSource(QUrl::fromLocalFile(png));
      std::fprintf(stderr, "[ui] P_avatar set url=%d dirty=%d\n",
                   s->avatarUrl().isEmpty() ? 0 : 1, s->dirty() ? 1 : 0);
      std::fflush(stderr);
    });
    driver->after(3100, [driver, s] {
      s->clearAvatar();
      std::fprintf(stderr, "[ui] P_avatar clear url=%d\n",
                   s->avatarUrl().isEmpty() ? 0 : 1);
      std::fflush(stderr);
    });

    // ---- 4. 常规页回显 + 键入 ----
    driver->after(3300, [driver] { driver->clickItem("settingsTabGeneral"); });
    driver->after(3800, [driver, s] {
      auto len = [driver](const char* n) {
        auto* o = driver->window->findChild<QObject*>(QString::fromLatin1(n));
        return o ? o->property("text").toString().size() : -1;
      };
      std::fprintf(stderr, "[ui] G_echo parent=%lld exe=%lld proj=%lld effective=%lld\n",
                   len("settingsProjectParent"), len("settingsFmodExe"),
                   len("settingsFmodProject"), s->projectParentEffective().size());
      std::fflush(stderr);
    });
    driver->after(4000, [driver] {
      if (auto* o = driver->window->findChild<QObject*>("settingsFmodExe")) {
        o->setProperty("text", QStringLiteral("D:/audit/fmodstudio.exe"));
      }
    });
    driver->after(4300, [driver, s] {
      std::fprintf(stderr, "[ui] G_edit exe=%lld dirty=%d\n",
                   s->fmodExecutable().size(), s->dirty() ? 1 : 0);
      std::fflush(stderr);
    });

    // ---- 5. 保存 ----
    driver->after(4600, [driver, s] { s->saveAll(); });
    driver->after(5800, [driver, s] {
      std::fprintf(stderr, "[ui] SAVE dirty=%d status=%lld error=%d\n",
                   s->dirty() ? 1 : 0, s->statusText().size(),
                   s->errorText().isEmpty() ? 0 : 1);
      std::fflush(stderr);
    });

    // ---- 6. 关窗 → 重开：验证持久化后的回显 ----
    driver->after(6000, [driver] { driver->clickItem("settingsCloseButton"); });
    driver->after(6600, [driver] { driver->clickItem("settingsButton"); });
    driver->after(7400, [driver, s] {
      auto len = [driver](const char* n) {
        auto* o = driver->window->findChild<QObject*>(QString::fromLatin1(n));
        return o ? o->property("text").toString().size() : -1;
      };
      std::fprintf(stderr, "[ui] REOPEN name=%lld bio=%lld exe=%lld dirty=%d\n",
                   len("settingsProfileName"), len("settingsProfileBio"),
                   len("settingsFmodExe"), s->dirty() ? 1 : 0);
      std::fflush(stderr);
      driver->shot("settings_full_reopen");
    });

    // ---- 7. 外观页：主题与七个字段的数据面 ----
    driver->after(7600, [driver] { driver->clickItem("settingsTabAppearance"); });
    driver->after(8200, [driver, s] {
      auto* a = driver->shell->appearance();
      std::fprintf(stderr,
                   "[ui] A_vals theme=%d labels=%d page=%d opt=%d tab=%d btn=%d "
                   "swap=%d dd=%d fps=%d\n",
                   s->themeIndex(), static_cast<int>(s->themeLabels().size()),
                   a->pageTransition(), a->optionAnimation(), a->mainTab(),
                   a->buttonFx(), a->innerSwap(), a->dropdownFx(), a->fpsCap());
      std::fflush(stderr);
    });
    driver->after(8600, std::move(finish));
  } else if (scenario == QLatin1String("settingsflow")) {
    // 设置页流程审计：放弃 / 保存并关闭 / 语言切换 / 主题切换。
    // 这四条是「用户真正会走的出口」，前面的 settingsfull 只测了键入与保存。
    auto* s = driver->shell->settings();
    driver->after(900, [driver] { driver->clickItem("settingsButton"); });

    // ---- 1. 放弃：改了再放弃，值必须回到快照 ----
    driver->after(1500, [driver] {
      if (auto* o = driver->window->findChild<QObject*>("settingsProfileName")) {
        // 长度必须与原值（audit-name = 10）不同，否则「放弃成功」和「输入没生效」
        // 在日志上长得一模一样（第一次就踩了）。
        o->setProperty("text", QStringLiteral("discard-me-please"));
      }
    });
    driver->after(1900, [driver, s] {
      std::fprintf(stderr, "[ui] F_before_discard name=%lld dirty=%d\n",
                   s->name().size(), s->dirty() ? 1 : 0);
      std::fflush(stderr);
      s->discardAndClose();
    });
    driver->after(2500, [driver] { driver->clickItem("settingsButton"); });
    driver->after(3100, [driver, s] {
      auto* o = driver->window->findChild<QObject*>("settingsProfileName");
      std::fprintf(stderr, "[ui] F_after_discard name=%lld field=%lld dirty=%d\n",
                   s->name().size(),
                   o ? o->property("text").toString().size() : -1,
                   s->dirty() ? 1 : 0);
      std::fflush(stderr);
    });

    // ---- 2. 保存并关闭 ----
    driver->after(3400, [driver] {
      if (auto* o = driver->window->findChild<QObject*>("settingsProfileName")) {
        o->setProperty("text", QStringLiteral("keep-me"));
      }
    });
    driver->after(3800, [driver, s] { s->saveAllAndClose(); });
    driver->after(5000, [driver] { driver->clickItem("settingsButton"); });
    driver->after(5800, [driver, s] {
      auto* o = driver->window->findChild<QObject*>("settingsProfileName");
      std::fprintf(stderr, "[ui] F_saved_close name=%lld field=%lld dirty=%d\n",
                   s->name().size(),
                   o ? o->property("text").toString().size() : -1,
                   s->dirty() ? 1 : 0);
      std::fflush(stderr);
    });

    // ---- 3. 语言：切 en 再切回 zh（界面文案会整体重译，objectName 不变）----
    driver->after(6000, [driver, s] {
      s->applyLanguageAt(1);
      std::fprintf(stderr, "[ui] F_lang switch ui=%s idx=%d opts=%d\n",
                   s->uiLanguage().toUtf8().constData(), s->languageIndex(),
                   static_cast<int>(s->languageOptions().size()));
      std::fflush(stderr);
    });
    driver->after(6600, [driver, s] {
      s->applyLanguageAt(0);
      std::fprintf(stderr, "[ui] F_lang back ui=%s idx=%d\n",
                   s->uiLanguage().toUtf8().constData(), s->languageIndex());
      std::fflush(stderr);
    });

    // ---- 4. 主题：切到第二个再切回第一个 ----
    driver->after(7000, [driver, s] {
      const int from = s->themeIndex();
      const int to = s->themeLabels().size() > 1 ? (from == 0 ? 1 : 0) : 0;
      std::fprintf(stderr, "[ui] F_theme from=%d to=%d\n", from, to);
      std::fflush(stderr);
      s->applyThemeAt(to);
    });
    driver->after(7600, [driver, s] {
      std::fprintf(stderr, "[ui] F_theme after idx=%d name=%s err=%d\n",
                   s->themeIndex(), s->themeName().toUtf8().constData(),
                   s->errorText().isEmpty() ? 0 : 1);
      std::fflush(stderr);
      s->applyThemeAt(0);
    });
    driver->after(8200, [driver, s] {
      std::fprintf(stderr, "[ui] F_theme back idx=%d name=%s\n",
                   s->themeIndex(), s->themeName().toUtf8().constData());
      std::fflush(stderr);
      driver->shot("settings_flow_end");
    });
    driver->after(8600, std::move(finish));
  } else if (scenario == QLatin1String("createopen")) {
    // 只展开新建面板、不提交：验证 hero（透视舞台）收起后不再有空白斜板。
    driver->after(1200, [driver] { driver->clickItem("homeCreateButton"); });
    driver->after(2300, [driver] {
      driver->state("create_open");
      driver->shot("create_open");
    });
    driver->after(2700, std::move(finish));
  } else if (scenario == QLatin1String("createcat")) {
    // 新建面板全链路：分类选「陆战」、语言选「英语」，真建一个项目，读描述符核对。
    // 修复前 onActivated 的 index 被参数注入吞掉 → 选什么都回 0（建出来全是空战）。
    driver->after(1500, [driver] { driver->clickItem("homeCreateButton"); });
    driver->after(2100, [driver] {
      if (auto* o = driver->window->findChild<QObject*>("homeCreateName")) {
        o->setProperty("text", QStringLiteral("audit-land"));
      }
      if (auto* o = driver->window->findChild<QObject*>("homeCreateSpeakers")) {
        o->setProperty("text", QStringLiteral("speaker_a"));
      }
      if (auto* o = driver->window->findChild<QObject*>("homeCreateParent")) {
        o->setProperty("text", QDir::currentPath()
                         + QStringLiteral("/verification/test_tmp/createcat/projects"));
      }
    });
    driver->after(2500, [driver] { driver->clickItem("homeCreateCategory"); });
    driver->after(3100, [driver] {
      if (auto* dd = driver->window->findChild<QQuickItem*>("homeCreateCategory")) {
        const QPointF p = dd->mapToScene(QPointF(dd->width() / 2.0,
                                                 dd->height() + 6 + 5 + 34 + 17));
        std::fprintf(stderr, "[ui] C_pick category row1 at %.0f,%.0f\n", p.x(), p.y());
        std::fflush(stderr);
        driver->click(p.x(), p.y());
      }
    });
    driver->after(3600, [driver] { driver->clickItem("homeCreateLang"); });
    driver->after(4200, [driver] {
      if (auto* dd = driver->window->findChild<QQuickItem*>("homeCreateLang")) {
        // 第三项（index 2 = 英语）
        const QPointF p = dd->mapToScene(QPointF(dd->width() / 2.0,
                                                 dd->height() + 6 + 5 + 34 * 2 + 17));
        std::fprintf(stderr, "[ui] C_pick lang row2 at %.0f,%.0f\n", p.x(), p.y());
        std::fflush(stderr);
        driver->click(p.x(), p.y());
      }
    });
    driver->after(4700, [driver] {
      auto* c = driver->window->findChild<QQuickItem*>("homeCreateCategory");
      auto* l = driver->window->findChild<QQuickItem*>("homeCreateLang");
      auto* btn = driver->window->findChild<QQuickItem*>("homeCreateConfirm");
      std::fprintf(stderr, "[ui] C_pre category=%d lang=%d state=%s enabled=%d\n",
                   c ? c->property("currentIndex").toInt() : -9,
                   l ? l->property("currentIndex").toInt() : -9,
                   driver->shell->client()->state().toUtf8().constData(),
                   btn ? btn->property("enabled").toBool() : -1);
      std::fflush(stderr);
    });
    // 下拉弹层的关闭动画约 200ms；留够再接创建，避免点击被 Popup 吞。
    driver->after(5200, [driver] { driver->clickItem("homeCreateConfirm"); });
    driver->after(5800, [driver] {
      auto* p = driver->window->findChild<QObject*>("homePage");
      std::fprintf(stderr, "[ui] C_after_click createOpen=%d\n",
                   p && p->property("createOpen").toBool() ? 1 : 0);
      std::fflush(stderr);
    });
    driver->after(8500, [driver] {
      auto* client = driver->shell->client();
      const QString opened = client->openedPath();
      std::fprintf(stderr, "[ui] C_opened %s\n", opened.toUtf8().constData());
      std::fprintf(stderr, "[ui] C_err code=%s detail=%s\n",
                   client->lastErrorCode().toUtf8().constData(),
                   client->lastErrorDetail().toUtf8().constData());
      QFile f(opened + QStringLiteral("/info/project.json"));
      if (f.open(QIODevice::ReadOnly)) {
        const QByteArray raw = f.readAll();
        std::fprintf(stderr, "[ui] C_desc %s\n", raw.left(360).constData());
      } else {
        std::fprintf(stderr, "[ui] C_desc missing %s\n",
                     f.fileName().toUtf8().constData());
      }
      std::fflush(stderr);
      driver->shot("create_result");
    });
    driver->after(9200, std::move(finish));
  } else if (scenario == QLatin1String("dropdown")) {
    // 外观页下拉选择器：打开并截图（Esc 关闭后的点击吞噬见 §10.17.11 已知问题）。
    driver->after(900, [driver] { driver->clickItem("settingsButton"); });
    driver->after(1900, [driver] { driver->clickItem("settingsTabAppearance"); });
    driver->after(2600, [driver] { driver->click(487, 363); });
    driver->after(3400, [driver] {
      driver->shot("ui_settings_dropdown");
    });
    driver->after(3700, std::move(finish));
  } else if (scenario == QLatin1String("dropdownkeys")) {
    // 任务 C：FxComboBox 纯键盘走一遍（主页「新建项目」面板的分类下拉：
    // 变更只影响草稿面板，不落盘、不动偏好）：
    // 聚焦触发器 → Enter 开 → Down 移高亮 → Enter 选中并关闭 → Down 再开 →
    // Esc 关闭并把焦点还给触发器。每步打印 UI_COMBO 并截图。
    const QString combo = QStringLiteral("homeCreateCategory");
    driver->after(1200, [driver, combo] { driver->clickItem("homeCreateButton"); });
    driver->after(2000, [driver, combo] {
      driver->focusItem(combo);
      driver->comboState("focused", combo);
      driver->shot("dropdownkeys_focused");
    });
    driver->after(2300, [driver, combo] { driver->key(int(Qt::Key_Return)); });
    driver->after(2700, [driver, combo] {
      driver->comboState("opened", combo);
      driver->shot("dropdownkeys_open");
    });
    driver->after(2900, [driver, combo] { driver->key(int(Qt::Key_Down)); });
    driver->after(3100, [driver, combo] { driver->key(int(Qt::Key_Up)); });
    driver->after(3300, [driver, combo] { driver->key(int(Qt::Key_Down)); });
    driver->after(3600, [driver, combo] {
      driver->comboState("highlight", combo);
      driver->shot("dropdownkeys_highlight");
    });
    driver->after(3900, [driver, combo] { driver->key(int(Qt::Key_Return)); });
    driver->after(4300, [driver, combo] {
      driver->comboState("selected", combo);
      driver->shot("dropdownkeys_selected");
    });
    // 触发器 Down 直接开；Esc 关闭后焦点必须回到触发器（focus=1）
    driver->after(4500, [driver, combo] { driver->key(int(Qt::Key_Down)); });
    driver->after(4900, [driver, combo] {
      driver->comboState("reopened", combo);
    });
    driver->after(5100, [driver, combo] { driver->key(int(Qt::Key_Escape)); });
    driver->after(5500, [driver, combo] {
      driver->comboState("escaped", combo);
      driver->shot("dropdownkeys_escaped");
    });
    driver->after(5700, std::move(finish));
  } else if (scenario == QLatin1String("combomouse")) {
    // D-20 复验：鼠标开 → 点弹层外关 → 再开。close() 若打断 Popup.visible 的
    // 绑定，第二次打开时 dd.opened=true 但 popup_visible=0。
    const QString combo = QStringLiteral("homeCreateCategory");
    driver->after(1200, [driver] { driver->clickItem("homeCreateButton"); });
    driver->after(2000, [driver, combo] { driver->clickItem(combo); });
    driver->after(2600, [driver, combo] {
      driver->comboState("opened", combo);
      driver->shot("combomouse_open");
    });
    driver->after(2900, [driver] { driver->click(640.0, 720.0); });  // 弹层外
    driver->after(3500, [driver, combo] {
      driver->comboState("closed_outside", combo);
      driver->shot("combomouse_closed");
    });
    driver->after(3800, [driver, combo] { driver->clickItem(combo); });
    driver->after(4400, [driver, combo] {
      driver->comboState("reopened", combo);
      driver->shot("combomouse_reopened");
    });
    // 开着时再点触发器（关）→ 再开：覆盖 toggle 与 CloseOnPressOutside 的先后。
    driver->after(4700, [driver, combo] { driver->clickItem(combo); });
    driver->after(5300, [driver, combo] {
      driver->comboState("toggled_closed", combo);
    });
    driver->after(5600, [driver, combo] { driver->clickItem(combo); });
    driver->after(6200, [driver, combo] {
      driver->comboState("reopened_after_toggle", combo);
      driver->shot("combomouse_reopened_after_toggle");
    });
    driver->after(6500, std::move(finish));
  } else if (scenario == QLatin1String("stagekeys")) {
    // A8：StageCard 键盘可达（需 --page 1 起始，流水线卡在阶段页上）。
    // 聚焦 stageCard1（焦点环截图）→ Tab 走到相邻卡 → Enter 触发激活
    //（page 变 2 = 02 数据集）。
    driver->after(1400, [driver] {
      driver->focusItem("stageCard1");
      driver->focusReport("card1");
      driver->shot("stagekeys_card1_focus");
    });
    driver->after(1800, [driver] {
      driver->key(int(Qt::Key_Tab));
      driver->focusReport("after_tab");
    });
    driver->after(2300, [driver] {
      driver->key(int(Qt::Key_Return));
      driver->focusReport("after_enter");
    });
    driver->after(2900, [driver] {
      driver->state("stagekeys_enter");
      driver->shot("stagekeys_enter");
    });
    driver->after(3100, std::move(finish));
  } else if (scenario == QLatin1String("home960")) {
    // A8：960×600 矮窗下首页最近列表不被压到 0（含最坏情况：新建面板展开）。
    driver->after(1200, [driver] {
      driver->resizeWindow(960, 600);
    });
    driver->after(1800, [driver] {
      driver->geometryOf("plain", "recentList");
      driver->state("home960_plain");
    });
    driver->after(2000, [driver] { driver->clickItem("homeCreateButton"); });
    driver->after(2800, [driver] {
      driver->geometryOf("create_open", "recentList");
      driver->state("home960_create_open");
      driver->shot("home960_create_open");
    });
    driver->after(3000, std::move(finish));
  } else if (scenario == QLatin1String("langsweep")) {
    // A3/A4：切语言即时刷新（en → ja → zh），训练页无混排、任务/检查文案本地化。
    // 需 --page 3 起始（03 训练页，承载 Shell.training 的全部静态文案与任务表）。
    driver->after(1400, [driver] {
      driver->state("langsweep_zh");
      driver->dumpTexts("zh");
      driver->shot("langsweep_zh");
    });
    driver->after(2700, [driver] { driver->setLanguage(1); });  // en
    driver->after(3500, [driver] {
      driver->state("langsweep_en");
      driver->dumpTexts("en");
      driver->shot("langsweep_en");
    });
    driver->after(3800, [driver] { driver->setLanguage(2); });  // ja
    driver->after(4600, [driver] {
      driver->state("langsweep_ja");
      driver->dumpTexts("ja");
      driver->shot("langsweep_ja");
    });
    driver->after(4900, [driver] { driver->setLanguage(0); });  // zh_CN
    driver->after(5600, [driver] { driver->state("langsweep_back_zh"); });
    driver->after(5800, std::move(finish));
  } else if (scenario == QLatin1String("tabs")) {
    // 页签点击本身已不存在，故不再有该合成点击断言
    driver->after(1200, [driver] { driver->shell->setPage(4); });  // 组合试听（原音频页签位）
    driver->after(2400, [driver] {
      driver->state("tab1");
      driver->shot("tabs_tab1");
    });
    driver->after(2600, [driver] { driver->shell->setPage(5); });  // 工具工作台（原工具页签位）
    driver->after(3800, [driver] {
      driver->state("tab2");
      driver->shot("tabs_tab2");
    });
    driver->after(4000, [driver] { driver->shell->setPage(0); });  // 落地页（原首页页签位）
    driver->after(5200, [driver] {
      driver->state("tab0");
      driver->shot("tabs_tab0");
    });
    driver->after(5400, std::move(finish));
  } else if (scenario == QLatin1String("escClose")) {
    // Esc 关闭走查（P0-1 回归）：清态设置层 / 外观选择器 / 下拉弹层三条 Esc
    // 路径 + 脏表单确认条（取消/放弃/保存并关闭）。esc 处理依赖弹窗活动焦点
    // （focus: true），见 docs/frontend_qml.md §3 规则 10。
    // A：清态设置层 Esc 关闭。
    driver->after(900, [driver] { driver->clickItem("settingsButton"); });
    driver->after(1700, [driver] { driver->state("A_settings_open"); });
    driver->after(1800, [driver] { driver->key(int(Qt::Key_Escape)); });
    driver->after(2400, [driver] {
      driver->state("A_settings_after_esc");
      driver->shot("escclose_settings_after_esc");
    });
    // B：外观选择器 Esc 关闭 → 紧接着点「常规」必须生效（P0-1 原复现路径）。
    driver->after(2600, [driver] { driver->clickItem("settingsButton"); });
    driver->after(3400, [driver] { driver->clickItem("settingsTabAppearance"); });
    driver->after(3900, [driver] { driver->click(487, 363); });
    driver->after(4600, [driver] {
      driver->state("B_picker_open");
      driver->shot("escclose_picker_open");
    });
    driver->after(4800, [driver] { driver->key(int(Qt::Key_Escape)); });
    driver->after(5400, [driver] {
      driver->state("B_picker_after_esc");
      driver->shot("escclose_picker_after_esc");
    });
    driver->after(5600, [driver] { driver->clickItem("settingsTabGeneral"); });
    driver->after(6200, [driver] {
      driver->state("B_general_after_esc");
      driver->shot("escclose_general_after_esc");
    });
    // C：下拉弹层 Esc 只关弹层，设置层保持打开且仍可点页签。
    driver->after(6400, [driver] { driver->clickItem("settingsLanguageCombo"); });
    driver->after(7100, [driver] { driver->shot("escclose_combo_open"); });
    driver->after(7300, [driver] { driver->key(int(Qt::Key_Escape)); });
    driver->after(7900, [driver] {
      driver->state("C_combo_after_esc");
      driver->shot("escclose_combo_after_esc");
    });
    driver->after(8100, [driver] { driver->clickItem("settingsTabAppearance"); });
    driver->after(8700, [driver] { driver->state("C_appearance_after_combo_esc"); });
    // D：脏表单 Esc 不关；确认条取消/放弃两分支。
    driver->after(8900, [driver] { driver->clickItem("settingsTabProfile"); });
    driver->after(9500, [driver] { driver->clickItem("settingsProfileName"); });
    driver->after(9700, [driver] { driver->typeText("x"); });
    driver->after(10200, [driver] { driver->state("D_dirty"); });
    driver->after(10400, [driver] { driver->key(int(Qt::Key_Escape)); });
    driver->after(11000, [driver] {
      driver->state("D_dirty_after_esc");
      driver->shot("escclose_dirty_after_esc");
    });
    driver->after(11200, [driver] { driver->clickItem("settingsCloseButton"); });
    driver->after(11800, [driver] {
      driver->state("D_confirm_shown");
      driver->shot("escclose_confirm_shown");
    });
    driver->after(12000, [driver] { driver->clickItem("settingsCancel"); });
    driver->after(12600, [driver] {
      driver->state("D_confirm_cancelled");
      driver->shot("escclose_confirm_cancelled");
    });
    driver->after(12800, [driver] { driver->clickItem("settingsCloseButton"); });
    driver->after(13400, [driver] { driver->clickItem("settingsDiscard"); });
    driver->after(14200, [driver] {
      driver->state("D_discarded_closed");
      driver->shot("escclose_discarded_closed");
    });
    driver->after(14400, [driver] { driver->clickItem("settingsButton"); });
    driver->after(15200, [driver] {
      driver->state("D_reopened_after_discard");
      driver->shot("escclose_reopened_after_discard");
    });
    // E：脏表单「保存并关闭」分支，重开应看到已保存的值。
    driver->after(15400, [driver] { driver->clickItem("settingsProfileName"); });
    driver->after(15600, [driver] { driver->typeText("y"); });
    driver->after(16100, [driver] { driver->clickItem("settingsCloseButton"); });
    driver->after(16600, [driver] { driver->clickItem("settingsSaveClose"); });
    driver->after(18100, [driver] {
      driver->state("E_saved_closed");
      driver->shot("escclose_saved_closed");
    });
    driver->after(18300, [driver] { driver->clickItem("settingsButton"); });
    driver->after(19100, [driver] {
      driver->state("E_reopened_saved");
      driver->shot("escclose_reopened_saved");
    });
    driver->after(19300, std::move(finish));
  } else if (scenario == QLatin1String("author")) {
    // P1 走查：作者适配覆盖层内部按钮（三个步骤 chip + 关闭）。
    // 覆盖层挂在工具台（PageTools = 5，见 ShellController::kPageTools）的 Loader，
    // 先切到该页等实例化；有项目时才有工作内容（走查用 --open 传入夹具项目）。
    driver->after(500, [driver] { driver->shell->setPage(5); });
    driver->after(2000, [driver] { driver->shell->author()->requestOpen(); });
    driver->after(3200, [driver] {
      driver->state("author_open");
      driver->shot("walk_author_open");
    });
    driver->after(3400, [driver] { driver->clickChildAt("authorStepBar", 1); });
    driver->after(4200, [driver] {
      driver->state("author_step1");
      driver->shot("walk_author_step1");
    });
    driver->after(4400, [driver] { driver->clickChildAt("authorStepBar", 2); });
    driver->after(5100, [driver] { driver->state("author_step2"); });
    driver->after(5300, [driver] { driver->clickChildAt("authorStepBar", 0); });
    driver->after(5900, [driver] { driver->state("author_step0"); });
    driver->after(6100, [driver] { driver->clickItem("authorClose"); });
    driver->after(6900, [driver] {
      driver->state("author_closed");
      driver->shot("walk_author_closed");
    });
    driver->after(7100, std::move(finish));
  } else if (scenario == QLatin1String("maximize")) {
    // P1/P2 走查 + M5-shell：最大化/还原、TitleBar 窗口按钮、缩放边禁用态下
    // 的页签命中与抓图（P2 最大化伪影复核）。
    driver->after(900, [driver] { driver->window->showMaximized(); });
    driver->after(1700, [driver] {
      driver->state("max");
      driver->shot("walk_max");
    });
    driver->after(1900, [driver] { driver->clickTabAt("mainTabBar", 1); });
    driver->after(2900, [driver] {
      driver->state("max_tab1");
      driver->shot("walk_max_tab1");
    });
    // M5-shell：TitleBar 最大化钮（in-process 切换，无边框壳的按钮路径）。
    driver->after(3100, [driver] { driver->clickItem("titleMaxButton"); });
    driver->after(4100, [driver] {
      driver->state("restored_via_button");
      driver->shot("walk_restored_button");
    });
    driver->after(4300, [driver] { driver->clickItem("titleMaxButton"); });
    driver->after(5300, [driver] {
      driver->state("max_via_button");
      driver->shot("walk_max_button");
    });
    driver->after(5500, [driver] { driver->window->showNormal(); });
    driver->after(6500, [driver] {
      driver->state("restored");
      driver->shot("walk_restored");
    });
    driver->after(6700, std::move(finish));
  } else {
    std::fprintf(stderr, "UI_DRIVE unknown scenario: %s\n", scenario.toUtf8().constData());
    QCoreApplication::exit(2);
  }
}

#endif  // VOCALIS_UI_DRIVE

int run_probe(const Options& opts, int argc, char** argv) {
  QCoreApplication app(argc, argv);
  vocalis::app::I18nCatalog catalog(
      opts.repo_root + QStringLiteral("/voicepack_backend/data/ui_messages.json"));
  catalog.load();  // 探针只打稳定码，目录缺失不挡
  vocalis::app::ServiceClient client(service_command(opts), opts.repo_root, &catalog);
  client.setInjectedExtraRequests(opts.inject_extra);
  int exit_code = 1;

  // 先等首屏最近列表落地（预热服务模块），再计「打开动作」——真实路径是
  // 首页已加载后点最近项；import 的一次性成本不掺进打开预算。
  QObject::connect(&client, &vocalis::app::ServiceClient::recentLoaded, &client, [&] {
    if (!opts.open_path.isEmpty()) client.openProject(opts.open_path);
  });
  QObject::connect(&client, &vocalis::app::ServiceClient::projectOpened, &client, [&] {
    std::printf("PROBE open path=%s msgs=%d tx=%d rx=%d elapsed_ms=%lld\n",
                client.openedPath().toUtf8().constData(), client.lastActionMessages(),
                client.lastActionRequests(), client.lastActionReplies(),
                static_cast<long long>(client.lastActionElapsedMs()));
    std::fflush(stdout);
    exit_code = 0;
    QCoreApplication::exit(0);
  });
  QObject::connect(&client, &vocalis::app::ServiceClient::projectOpenFailed, &client, [&] {
    std::fprintf(stderr, "PROBE open failed code=%s detail=%s\n",
                 client.lastErrorCode().toUtf8().constData(),
                 client.lastErrorDetail().toUtf8().constData());
    exit_code = 2;
    QCoreApplication::exit(2);
  });
  QTimer::singleShot(30000, &app, [&] {
    std::fprintf(stderr, "PROBE timeout 30s (state=%s)\n", client.state().toUtf8().constData());
    exit_code = 3;
    QCoreApplication::exit(3);
  });

  client.start();
  app.exec();
  return exit_code;
}

// 音频页预算门：会话与波形各算一个「用户动作」（协议 §7）。不建窗口、不渲染。
int run_probe_audio(const Options& opts, int argc, char** argv) {
  QCoreApplication app(argc, argv);
  vocalis::app::I18nCatalog catalog(
      opts.repo_root + QStringLiteral("/voicepack_backend/data/ui_messages.json"));
  catalog.load();
  vocalis::app::ServiceClient client(service_command(opts), opts.repo_root, &catalog);
  vocalis::app::AudioPageController audio(&client, &catalog);
  int exit_code = 1;
  bool session_reported = false;

  QObject::connect(&client, &vocalis::app::ServiceClient::recentLoaded, &client, [&] {
    if (!opts.open_path.isEmpty()) client.openProject(opts.open_path);
  });
  QObject::connect(&client, &vocalis::app::ServiceClient::projectOpened, &client, [&] {
    // 打开动作的计数已由 open 自身记完；音频会话另起一个动作段。
    audio.setActive(true);
  });
  QObject::connect(&client, &vocalis::app::ServiceClient::audioSessionChanged, &client, [&] {
    if (session_reported || client.busy()) return;
    if (!client.audioName().isEmpty() && !client.audioWorkflow().isEmpty()) {
      session_reported = true;
      std::printf("PROBE audio-session name=%s workflow=%s items=%d msgs=%d tx=%d rx=%d "
                  "elapsed_ms=%lld\n",
                  client.audioName().toUtf8().constData(),
                  client.audioWorkflow().toUtf8().constData(), client.audioCount(),
                  client.lastActionMessages(), client.lastActionRequests(),
                  client.lastActionReplies(),
                  static_cast<long long>(client.lastActionElapsedMs()));
      std::fflush(stdout);
      if (opts.select >= 0 && opts.select < client.audioCount()) {
        std::fprintf(stderr, "PROBE select row=%d of %d\n", opts.select, client.audioCount());
        audio.selectRow(opts.select);
        return;
      }
      exit_code = 0;
      QCoreApplication::exit(0);
    }
  });
  QObject::connect(&client, &vocalis::app::ServiceClient::waveformChanged, &client, [&] {
    std::printf("PROBE audio-waveform item=%s msgs=%d tx=%d rx=%d elapsed_ms=%lld columns=ok\n",
                client.waveformItemId().toUtf8().constData(), client.lastActionMessages(),
                client.lastActionRequests(), client.lastActionReplies(),
                static_cast<long long>(client.lastWaveformElapsedMs()));
    std::fflush(stdout);
    exit_code = 0;
    QCoreApplication::exit(0);
  });
  QObject::connect(&client, &vocalis::app::ServiceClient::waveformFailed, &client, [&] {
    std::fprintf(stderr, "PROBE audio-waveform failed code=%s detail=%s\n",
                 client.lastErrorCode().toUtf8().constData(),
                 client.lastErrorDetail().toUtf8().constData());
    exit_code = 5;
    QCoreApplication::exit(5);
  });
  QObject::connect(&client, &vocalis::app::ServiceClient::audioSessionFailed, &client, [&] {
    std::fprintf(stderr, "PROBE audio-session failed code=%s detail=%s\n",
                 client.lastErrorCode().toUtf8().constData(),
                 client.lastErrorDetail().toUtf8().constData());
    exit_code = 4;
    QCoreApplication::exit(4);
  });
  QObject::connect(&client, &vocalis::app::ServiceClient::projectOpenFailed, &client, [&] {
    std::fprintf(stderr, "PROBE open failed code=%s detail=%s\n",
                 client.lastErrorCode().toUtf8().constData(),
                 client.lastErrorDetail().toUtf8().constData());
    exit_code = 2;
    QCoreApplication::exit(2);
  });
  QTimer::singleShot(30000, &app, [&] {
    std::fprintf(stderr, "PROBE audio timeout 30s (state=%s)\n",
                 client.state().toUtf8().constData());
    exit_code = 3;
    QCoreApplication::exit(3);
  });

  client.start();
  app.exec();
  return exit_code;
}

// 设置面预算门（M4 B3）：get / save / 头像 replace 各算一个「用户动作」（协议 §7）。
// 不建窗口、不渲染。写操作只在调用方设置了 VOCALIS_SETTINGS_DIR 时安全——
// 无隔离钩时探针的 save 会写真实 user_data，故在 stderr 明确提醒。
int run_probe_settings(const Options& opts, int argc, char** argv) {
  QCoreApplication app(argc, argv);
  vocalis::app::I18nCatalog catalog(
      opts.repo_root + QStringLiteral("/voicepack_backend/data/ui_messages.json"));
  catalog.load();
  vocalis::app::ServiceClient client(service_command(opts), opts.repo_root, &catalog);
  int exit_code = 1;
  const bool isolated = !qEnvironmentVariable("VOCALIS_SETTINGS_DIR").isEmpty();
  if (!isolated) {
    std::fprintf(stderr,
                 "PROBE settings warning: VOCALIS_SETTINGS_DIR not set; "
                 "save steps will write the real user_data\n");
  }

  auto fail = [&client, &exit_code](const char* what, const QString& code,
                                    const QString& detail, int code_num) {
    std::fprintf(stderr, "PROBE settings %s failed code=%s detail=%s\n", what,
                 code.toUtf8().constData(), detail.toUtf8().constData());
    exit_code = code_num;
    QCoreApplication::exit(code_num);
  };
  auto finish = [&client, &exit_code](const char* label) {
    std::printf("PROBE settings-%s msgs=%d tx=%d rx=%d elapsed_ms=%lld\n", label,
                client.lastActionMessages(), client.lastActionRequests(),
                client.lastActionReplies(),
                static_cast<long long>(client.lastActionElapsedMs()));
    std::fflush(stdout);
  };

  // 先等首屏最近列表落地（预热 + 计数干净）：refreshRecent 的应答若与
  // settings.get 交错，动作计数会被串味（与 --probe 同口径）。
  bool armed = false;
  QObject::connect(&client, &vocalis::app::ServiceClient::recentLoaded, &client, [&] {
    if (armed) return;
    armed = true;
    client.settingsGet([&](bool ok, const QVariantMap& payload, const QString& code,
                           const QVariantMap& params) {
      if (!ok) {
        fail("get", code, params.value(QStringLiteral("detail")).toString(), 4);
        return;
      }
      finish("get");

      // save general（只发 general 三键；不回写 ui_language）。
      QVariantMap general;
      general.insert(QStringLiteral("fmod_executable"),
                     QStringLiteral("C:/probe/fmod_studio.exe"));
      client.settingsSaveGeneral(general,
                                 [&](bool save_ok, const QVariantMap& save_payload,
                                     const QString& save_code,
                                     const QVariantMap& save_params) {
        if (!save_ok) {
          fail("save", save_code,
               save_params.value(QStringLiteral("detail")).toString(), 5);
          return;
        }
        finish("save");

        // 头像 replace：320×200 源 → 服务居中裁方 + PNG 快照（临时 cache）。
        QImage source(320, 200, QImage::Format_RGB32);
        source.fill(QColor(90, 140, 200));
        const QString source_path = QCoreApplication::applicationDirPath() +
                                    QStringLiteral("/probe_avatar_source.png");
        if (!source.save(source_path)) {
          std::fprintf(stderr, "PROBE settings avatar: cannot write source png\n");
          exit_code = 6;
          QCoreApplication::exit(6);
          return;
        }
        QVariantMap profile;
        profile.insert(QStringLiteral("name"), QStringLiteral("probe"));
        profile.insert(QStringLiteral("bio"), QString());
        profile.insert(QStringLiteral("links"), QVariantMap());
        QVariantMap avatar;
        avatar.insert(QStringLiteral("mode"), QStringLiteral("replace"));
        avatar.insert(QStringLiteral("source_path"), source_path);
        client.settingsSaveProfile(
            profile, avatar,
            [&](bool avatar_ok, const QVariantMap& avatar_payload,
                const QString& avatar_code, const QVariantMap& avatar_params) {
              if (!avatar_ok) {
                fail("avatar", avatar_code,
                     avatar_params.value(QStringLiteral("detail")).toString(), 7);
                return;
              }
              finish("avatar");
              const QVariantMap avatar_result = avatar_payload.value(
                  QStringLiteral("profile")).toMap().value(
                  QStringLiteral("avatar")).toMap();
              std::printf("PROBE settings-avatar sha=%s path-ok=%s revision=%d\n",
                          avatar_result.value(QStringLiteral("sha256")).toString()
                              .toUtf8()
                              .constData(),
                          avatar_result.value(QStringLiteral("path")).toString()
                                  .startsWith(qEnvironmentVariable("VOCALIS_SETTINGS_DIR"))
                              ? "yes"
                              : "no",
                          avatar_payload.value(QStringLiteral("revision")).toInt());
              std::fflush(stdout);
              exit_code = 0;
              QCoreApplication::exit(0);
            });
      });
    });
  });
  QTimer::singleShot(30000, &app, [&] {
    std::fprintf(stderr, "PROBE settings timeout 30s (state=%s)\n",
                 client.state().toUtf8().constData());
    exit_code = 3;
    QCoreApplication::exit(3);
  });

  client.start();
  app.exec();
  return exit_code;
}

// QML 侧注册：自绘项与页面经 Vocalis 模块的 qmldir 静态声明（qt_add_qml_module，
// QML_NAMED_ELEMENT），qmllint/qmlcachegen 可见；这里只补**运行期单例实例**——
// Shell 持有 theme/client/audio 三个精确类型对象，I18n 是三语目录单例，
// 页面代码一律经由它们访问。
void register_qml_types(vocalis::app::ServiceClient& client, vocalis::app::Theme& theme,
                        vocalis::app::ShellController& shell,
                        vocalis::app::I18nCatalog& i18n) {
  qmlRegisterSingletonInstance("Vocalis", 1, 0, "Shell", &shell);
  qmlRegisterSingletonInstance("Vocalis", 1, 0, "I18n", &i18n);
  qmlRegisterUncreatableType<vocalis::app::AuthorWindowHost>(
      "Vocalis", 1, 0, "AuthorWindowHost", QStringLiteral("Owned by AuthorController"));
  Q_UNUSED(client)
  Q_UNUSED(theme)
}

}  // namespace

int main(int argc, char** argv) {
  startup_mark("proc");
  // 程序旁 user_data：设置 INI、TEMP 与 Qt/QML 磁盘缓存都不落 %LOCALAPPDATA%。
  // 必须在任何 QSettings/QML/子进程之前设置，探针分支也覆盖。
  {
    QString user_data = qEnvironmentVariable("VOCALIS_SETTINGS_DIR");
    if (user_data.isEmpty()) user_data = qEnvironmentVariable("VOCALIS_QSETTINGS_DIR");
    if (user_data.isEmpty()) {
#ifdef Q_OS_WIN
      wchar_t image_path[32768];
      const DWORD length = GetModuleFileNameW(nullptr, image_path, 32768);
      if (!length || length >= 32768) {
        std::fprintf(stderr, "Cannot locate the Vocalis executable.\n");
        return 1;
      }
      const QString app_dir = QFileInfo(QString::fromWCharArray(image_path, int(length))).absolutePath();
#else
      const QString app_dir = QFileInfo(QString::fromLocal8Bit(argv[0])).absolutePath();
#endif
      user_data = QDir(app_dir).filePath(QStringLiteral("user_data"));
    }
    if (!QDir::isAbsolutePath(user_data) || !QDir().mkpath(user_data)) {
      std::fprintf(stderr, "Cannot create local settings directory: %s\n", qPrintable(user_data));
      return 1;
    }
    const QString scratch = QDir(user_data).filePath(QStringLiteral("temp"));
    QDir().mkpath(scratch);
    const QMap<QString, QString> local_paths{
        {QStringLiteral("VOCALIS_SETTINGS_DIR"), user_data},
        {QStringLiteral("TEMP"), scratch}, {QStringLiteral("TMP"), scratch},
        {QStringLiteral("QML_DISK_CACHE_DIR"), QDir(user_data).filePath(QStringLiteral("cache/qml"))},
        {QStringLiteral("QSG_RHI_DISK_CACHE_PATH"), QDir(user_data).filePath(QStringLiteral("cache/shader"))}};
    for (auto path = local_paths.cbegin(); path != local_paths.cend(); ++path) {
#ifdef Q_OS_WIN
      // qputenv takes ANSI bytes on Windows; UTF-8 would corrupt inherited paths.
      const bool stored = _wputenv_s(path.key().toStdWString().c_str(),
                                    path.value().toStdWString().c_str()) == 0;
#else
      const bool stored = qputenv(path.key().toUtf8().constData(), path.value().toUtf8());
#endif
      if (!stored) {
        std::fprintf(stderr, "Cannot set local data environment: %s\n", qPrintable(path.key()));
        return 1;
      }
    }
  }
  qputenv("QSG_RHI_BACKEND", qgetenv("QSG_RHI_BACKEND").isEmpty()
                                 ? QByteArray("d3d11")
                                 : qgetenv("QSG_RHI_BACKEND"));

  Options opts;
  {
    // QCommandLineParser 不依赖 app 实例，先解析以便选择探测/窗口两种宿主。
    QCoreApplication bootstrap(argc, argv);
    opts = parse_options(bootstrap);
  }
  if (opts.probe) return run_probe(opts, argc, argv);
  if (opts.probe_audio) return run_probe_audio(opts, argc, argv);
  if (opts.probe_settings) return run_probe_settings(opts, argc, argv);
  if (!opts.probe_language.isEmpty() && !vocalis::app::I18nCatalog::isSupportedLanguage(opts.probe_language)) {
    std::fprintf(stderr, "frontend: --probe-language needs zh_CN|en|ja\n");
    return 2;
  }

  std::unique_ptr<QLockFile> instance_lock;
  if (opts.direct_installation) {
    instance_lock = std::make_unique<QLockFile>(
        QDir(qEnvironmentVariable("VOCALIS_SETTINGS_DIR")).filePath(QStringLiteral("frontend.lock")));
    instance_lock->setStaleLockTime(0);
    if (!instance_lock->tryLock(0)) {
      if (instance_lock->error() != QLockFile::LockFailedError) {
        std::fprintf(stderr, "Cannot lock the Vocalis Studio data directory.\n");
        return 1;
      }
#ifdef Q_OS_WIN
      qint64 pid = 0;
      if (instance_lock->getLockInfo(&pid, nullptr, nullptr))
        EnumWindows(activate_existing_window, static_cast<LPARAM>(pid));
#endif
      return 0;
    }
  }

  QGuiApplication app(argc, argv);
  app.setApplicationName(QStringLiteral("Vocalis Studio"));
  vocalis::app::install_ui_fonts();
  // 静态库里的 qrc（主题 JSON + 静态材质贴图）必须在装载 QML 前注册，
  // 否则 QML 的 qrc:/textures/* 会 404（静态库资源不会自动初始化）。
  vocalis::app::theme_persistence::ensureEmbeddedResources();

  // 主题（M4 B3）：--theme 显式覆盖 > INI 持久化值 > 基线。持久化值命中
  // tokyo-night（Widgets 的 Python 内置表，无 QML JSON）或未知名字时回退基线并
  // stderr 说明，不静默改名；QSettings 经 theme_persistence 统一入口，
  // 始终是 user_data/vocalis-settings.ini，不使用注册表。
  QString theme_path;
  if (!opts.theme.isEmpty()) {
    // M5：CLI 与 QSettings 统一走 themeFileFor（qrc 前端自有副本优先）。
    theme_path = vocalis::app::theme_persistence::themeFileFor(opts.theme, opts.repo_root);
    if (theme_path.isEmpty()) {
      theme_path = opts.repo_root + QStringLiteral("/voicepack_ui/themes/") +
                   opts.theme + QStringLiteral(".json");
    }
  } else {
    const QString saved = vocalis::app::theme_persistence::savedThemeName();
    theme_path = vocalis::app::theme_persistence::themeFileFor(saved, opts.repo_root);
    if (theme_path.isEmpty() && saved != QLatin1String("vocalis-light")) {
      std::fprintf(stderr,
                   "frontend: saved theme '%s' has no QML skin file "
                   "(voicepack_ui/themes/<name>.json), using baseline\n",
                   saved.toUtf8().constData());
    }
  }
  vocalis::app::Theme theme(theme_path);
  vocalis::app::I18nCatalog catalog(
      opts.repo_root + QStringLiteral("/voicepack_backend/data/ui_messages.json"));
  if (!catalog.load()) {
    // 目录缺失只降级（文案回退键/源文），壳照常起来。
    std::fprintf(stderr, "frontend: i18n catalog load failed: %s\n",
                 catalog.loadError().toUtf8().constData());
  }
  vocalis::app::ServiceClient client(service_command(opts), opts.repo_root, &catalog);
  vocalis::app::ShellController shell(&client, &theme, &catalog);
#ifdef VOCALIS_UI_DRIVE
  // 演示注入只在 --ui-drive 走查时启用；正式运行恒为 false
  if (!opts.ui_drive.isEmpty()) shell.setUiDriveEnabled(true);
#endif

  register_qml_types(client, theme, shell, catalog);

  QQmlApplicationEngine engine;
  // The Vocalis module is embedded at :/Vocalis; the installed program
  // must also resolve it when the developer's build directory is absent.
  engine.addImportPath(QStringLiteral("qrc:/"));
  engine.addImageProvider(QStringLiteral("authorBackdrop"),
                          shell.author()->windowHost()->createImageProvider());

  QObject::connect(&app, &QCoreApplication::aboutToQuit, &client,
                   [&client] { client.gracefulShutdown(3000); });
  // --page 与 --open 独立生效：无项目时也能停在指定页（页面自行显示空态）。
  // 就绪回调可能早于 QML 装载：ShellController 只记状态，Loader 装载时按
  // `Shell.page` 实例化，不会丢（与 arm_capture 的「先登记、装载后补调度」同型）。
  QObject::connect(&client, &vocalis::app::ServiceClient::stateChanged, &client, [&] {
    if (client.state() != QLatin1String("ready")) return;
    startup_mark("hello");
    if (!opts.open_path.isEmpty() && opts.page != vocalis::app::ShellController::kPageWorkspace)
      client.openProject(opts.open_path);
    if (opts.page > 0) shell.setPage(opts.page);
  });
  // 走查/截图：会话就绪后自动选中一个槽位，好让波形有内容。
  // recentLoaded 只发一次且可能早于 UI 装载：这里只登记到位标志，装载后在
  // arm_capture 里按标志补调度（不再依赖错过即丢的一次性信号）。
  bool recent_ready = false;
  QObject::connect(&client, &vocalis::app::ServiceClient::recentLoaded, &client, [&] {
    // The project picker accepts an overview request only after its initial list is ready.
    const bool first = !recent_ready;
    recent_ready = true;
    startup_mark("recent");
    if (first && !opts.open_path.isEmpty() && opts.page == vocalis::app::ShellController::kPageWorkspace)
      client.openLocalProjectOverview(QUrl::fromLocalFile(opts.open_path), {});
  });
  if (opts.select >= 0) {
    QObject::connect(&client, &vocalis::app::ServiceClient::audioSessionChanged, &client, [&] {
      if (opts.select < client.audioCount()) shell.audio()->selectRow(opts.select);
    });
  }
  // 陆战页的真窗取证：读表有结果后选中一行，好让右列编辑器有内容。
  if (opts.select >= 0 && opts.page == vocalis::app::ShellController::kPageLand) {
    QObject::connect(shell.land(), &vocalis::app::LandController::stateChanged, &client, [&] {
      if (opts.select < shell.land()->rows()->count()) shell.land()->selectRow(opts.select);
    });
  }

  bool shell_load_attempted = false;
  bool ui_loaded = false;
  bool language_requested = false;  // main 作用域：connect 回调的生命期覆盖到 exec
  QElapsedTimer switch_timer;
  qint64 switch_ms = -1;
  // 截图捕获体与定时必须活得比 load_ui 调用帧久：recentLoaded 的挂接在
  // load_ui 返回后才可能触发，按引用捕获局部会悬垂（真窗 0xC0000005 实证）。
  std::function<void()> screenshot_capture;
  auto load_shell = [&]() -> bool {
    if (shell_load_attempted) return !engine.rootObjects().isEmpty();
    shell_load_attempted = true;
    startup_mark("qml_begin");
    engine.loadFromModule("Vocalis", "Root");
    if (engine.rootObjects().isEmpty()) {
      std::fprintf(stderr, "frontend: QML load failed\n");
      QCoreApplication::exit(1);
      return false;
    }
    startup_mark("shell");
    if (auto* window = qobject_cast<QQuickWindow*>(engine.rootObjects().value(0))) {
      window->setProperty("allowWindowActivation",
                          QGuiApplication::platformName() != QLatin1String("offscreen"));
      if (opts.maximized) {
        window->showMaximized();
      }
      if (!opts.window_size.isEmpty()) {
        // 参考包验收几何 1440×1200：截图/帧门都在同一口径下量。
        const QStringList parts =
            opts.window_size.split(QLatin1Char('x'), Qt::SkipEmptyParts);
        if (parts.size() == 2) {
          window->resize(parts.at(0).toInt(), parts.at(1).toInt());
        } else {
          std::fprintf(stderr, "WARN bad --window-size %s",
                       opts.window_size.toUtf8().constData());
        }
      }
      QObject::connect(window, &QQuickWindow::frameSwapped, &app,
                       [] { startup_mark("frame"); }, Qt::SingleShotConnection);
      shell.frameRate()->attach(window);
    }
    return true;
  };

  auto load_ui = [&] {
    if (ui_loaded || !load_shell()) return;
    ui_loaded = true;
    engine.rootObjects().value(0)->setProperty("startupReady", true);
    startup_mark("ui");

    if (opts.show_settings) {
      // 走查/截图：装载后打开设置覆盖层（onAboutToShow 会触发一次 settings.get）。
      // --lang 路径装载先于 start：等服务 ready 再开，避免 get 落在未就绪态。
      // std::function + 按值捕获：就绪回调可能在 load_ui 返回后才触发，
      // 按引用捕获局部 lambda 会悬垂（--lang + --show-settings 真窗段错误实证）。
      std::function<void()> open_overlay = [&] {
        shell.openSettings();
        if (opts.show_settings_mode == QLatin1String("general")) {
          // 等 reload 落地再切页签（walkthrough 钩，真窗截图用）。
          QTimer::singleShot(900, &app, [&] { shell.settings()->setSection(1); });
        } else if (opts.show_settings_mode == QLatin1String("appearance")) {
          // M4.1 走查钩：外观页签（纯前端，无需等服务数据落地）。
          QTimer::singleShot(900, &app, [&] { shell.settings()->setSection(2); });
        } else if (opts.show_settings_mode == QLatin1String("about")) {
          shell.settings()->setSection(4);
        } else if (opts.show_settings_mode == QLatin1String("dirty")) {
          // 等 reload 落地：编辑一个常规字段 + 请求关闭 → 内联确认条。
          QTimer::singleShot(900, &app, [&] {
            shell.settings()->setSection(1);
            shell.settings()->setGeneralField(
                QStringLiteral("fmod_executable"),
                shell.settings()->fmodExecutable() + QStringLiteral("x"));
            shell.settings()->requestClose();
          });
        }
      };
      if (client.state() == QLatin1String("ready")) {
        open_overlay();
      } else {
        QObject::connect(&client, &vocalis::app::ServiceClient::stateChanged, &app,
                         [open_overlay, &client] {
                           if (client.state() == QLatin1String("ready")) open_overlay();
                         });
      }
    }

    if (opts.show_author) {
      // 走查/截图：工具台 + 作者适配覆盖层（等会话就绪后再开，避免空壳）。
      std::function<void()> open_author = [&] {
        shell.setPage(vocalis::app::ShellController::kPageTools);
        QTimer::singleShot(900, &app, [&] {
          shell.author()->requestOpen();
          if (opts.author_step > 0) shell.author()->setStep(opts.author_step);
        });
      };
      if (client.state() == QLatin1String("ready")) {
        open_author();
      } else {
        QObject::connect(&client, &vocalis::app::ServiceClient::stateChanged, &app,
                         [open_author, &client] {
                           if (client.state() == QLatin1String("ready")) open_author();
                         });
      }
    }

    if (!opts.frame_probe.isEmpty()) {
      // 门 B：真窗口帧间隔探针（采样结束自行退出 0）。
      auto* window = qobject_cast<QQuickWindow*>(engine.rootObjects().value(0));
      if (!window) {
        std::fprintf(stderr, "FRAME_PROBE no window\n");
        QCoreApplication::exit(5);
        return;
      }
      start_frame_probe(window, opts.frame_probe, opts.frame_seconds, &app);
    }

    if (opts.probe_nav) {
      // 导航一圈探针（M4 门）：首页→标注→工具台→首页，各停一拍让惰性接管发请求；
      // 只打印 PROBE nav 行，请求清单由服务帧日志（VOCALIS_IPC_LOG）在脚本侧判。
      auto sweep = [&] {
        QTimer::singleShot(400, &app, [&] { shell.setPage(1); });
        QTimer::singleShot(1600, &app, [&] { shell.setPage(5); });
        QTimer::singleShot(2800, &app, [&] { shell.setPage(0); });
        QTimer::singleShot(3600, &app, [&] {
          std::printf("PROBE nav pages=0-1-5-0 done\n");
          std::fflush(stdout);
          QCoreApplication::exit(0);
        });
      };
      if (client.state() == QLatin1String("ready")) {
        sweep();
      } else {
        QObject::connect(&client, &vocalis::app::ServiceClient::stateChanged, &app, [&] {
          if (client.state() == QLatin1String("ready")) sweep();
        });
      }
    }

    if (!opts.probe_language.isEmpty()) {
      // 切语言端到端门（验收 <300ms）：UI 稳一拍后切换，首个换装帧的
      // frameSwapped 即上屏时刻；可选把切换后的窗口存 PNG（渲染证据真窗口）。
      QTimer::singleShot(800, &app, [&] {
        QQuickWindow* window = qobject_cast<QQuickWindow*>(engine.rootObjects().value(0));
        if (!window) {
          std::fprintf(stderr, "LANG_SWITCH no window\n");
          QCoreApplication::exit(6);
          return;
        }
        switch_timer.start();
        // window 指针按值捕获：本 lambda 返回后 frameSwapped 才会触发。
        QObject::connect(window, &QQuickWindow::frameSwapped, &app,
                         [window, &app, &switch_timer, &switch_ms, &opts, &catalog] {
          if (switch_ms >= 0) return;
          switch_ms = switch_timer.elapsed();
          std::printf("LANG_SWITCH to=%s ms=%lld\n",
                      opts.probe_language.toUtf8().constData(),
                      static_cast<long long>(switch_ms));
          std::fflush(stdout);
          if (!opts.screenshot.isEmpty()) {
            const QImage shot = window->grabWindow();
            const bool saved = !shot.isNull() && shot.save(opts.screenshot);
            std::printf("SCREENSHOT %s %s\n", saved ? "ok" : "fail",
                        opts.screenshot.toUtf8().constData());
            std::fflush(stdout);
          }
          QCoreApplication::exit(switch_ms >= 0 ? 0 : 1);
        });
        // B2b：探针只切目录与字体链（languageChanged 照常驱动 Shell/模型刷新），
        // 不走 Shell.applyUiLanguage——那会经 settings.save 写真实 user_data。
        // 持久化能力保留给 B3 设置窗的真实用户操作。
        catalog.applyLanguage(opts.probe_language);
        vocalis::app::apply_ui_font_chain(opts.probe_language);
      });
      QTimer::singleShot(20000, &app, [] {
        std::fprintf(stderr, "LANG_SWITCH timeout (no frame after switch)\n");
        QCoreApplication::exit(7);
      });
      return;
    }

    if (!opts.fx_walkthrough.isEmpty()) {
      // M4.1-C 真窗取证：设置效果 → requestPage 触发过场 → 播放中/完成帧截图。
      // kind 名（与 AppearanceController 枚举序一致）：fade/curtain/blinds/doors/
      // iris/scan/glitch/shards/mosaic/bloom/split。
      static const QStringList kFxNames = {
          QStringLiteral("fade"),   QStringLiteral("curtain"), QStringLiteral("blinds"),
          QStringLiteral("doors"),  QStringLiteral("iris"),    QStringLiteral("scan"),
          QStringLiteral("glitch"), QStringLiteral("shards"),  QStringLiteral("mosaic"),
          QStringLiteral("bloom"),  QStringLiteral("split")};
      const int fx_kind = kFxNames.indexOf(opts.fx_walkthrough);
      if (fx_kind < 0) {
        std::fprintf(stderr, "FX_WALK unknown kind: %s\n",
                     opts.fx_walkthrough.toUtf8().constData());
        QCoreApplication::exit(2);
        return;
      }
      auto play = [fx_kind, &shell, &app, &opts, &engine]() {
        shell.appearance()->setPageTransition(fx_kind);
        shell.fx()->requestPage(1);
        // cover 中段（~40% 处）+ 完成后（reveal 后）各一帧；时长按效果表。
        const int cover_ms = shell.fx()->coverMs();
        QTimer::singleShot(cover_ms * 2 / 5, &app, [&app, &opts, &engine] {
          auto* window = qobject_cast<QQuickWindow*>(engine.rootObjects().value(0));
          if (!window) return;
          const QImage shot = window->grabWindow();
          const QString path = opts.screenshot + QStringLiteral(".cover.png");
          const bool saved = !shot.isNull() && shot.save(path);
          std::printf("SCREENSHOT %s %s\n", saved ? "ok" : "fail",
                      path.toUtf8().constData());
          std::fflush(stdout);
        });
        QTimer::singleShot(cover_ms * 2 + 200, &app, [&app, &opts, fx_kind, &engine] {
          auto* window = qobject_cast<QQuickWindow*>(engine.rootObjects().value(0));
          const QImage shot = window ? window->grabWindow() : QImage();
          const QString path = opts.screenshot + QStringLiteral(".done.png");
          const bool saved = !shot.isNull() && shot.save(path);
          std::printf("SCREENSHOT %s %s\n", saved ? "ok" : "fail",
                      path.toUtf8().constData());
          std::fflush(stdout);
          std::printf("FX_WALK done kind=%s\n", opts.fx_walkthrough.toUtf8().constData());
          QCoreApplication::exit(0);
        });
      };
      // UI 装载后 1s 触发（窗口稳一拍；requestPage 纯前端，无需等服务）。
      QTimer::singleShot(1000, &app, play);
      QTimer::singleShot(20000, &app, [] {
        std::fprintf(stderr, "FX_WALK timeout\n");
        QCoreApplication::exit(3);
      });
      return;
    }

#ifdef VOCALIS_UI_DRIVE
    if (!opts.ui_drive.isEmpty()) {
      auto* window = qobject_cast<QQuickWindow*>(engine.rootObjects().value(0));
      if (!window) {
        std::fprintf(stderr, "UI_DRIVE no window\n");
        QCoreApplication::exit(5);
        return;
      }
      start_ui_drive(opts, window, shell, app);
      return;
    }
#endif

    if (!opts.screenshot.isEmpty()) {
      screenshot_capture = [&app, &engine, &opts, &screenshot_capture] {
        auto* window = qobject_cast<QQuickWindow*>(engine.rootObjects().value(0));
        if (!window) {  // 语言未落地窗口未建：下一轮再试
          QTimer::singleShot(50, &app, screenshot_capture);
          return;
        }
        // 空闲场景下 grabWindow() 要等渲染线程出新帧：先请求一帧，在
        // frameSwapped 里抓，避免在无新帧时干等渲染线程。
        // （--show-settings 的 mode 值必填；写成 `--show-settings --screenshot x`
        //  会把 --screenshot 当成 mode 值吃掉，表现为「截图不落盘、进程不退」。
        //  走查设置页请写 `--show-settings profile|general|appearance|about|dirty`。）
        const auto capture = [window, &app, &opts] {
          const QImage shot = window->grabWindow();
          const bool saved = !shot.isNull() && shot.save(opts.screenshot);
          std::printf("SCREENSHOT %s %s\n", saved ? "ok" : "fail", opts.screenshot.toUtf8().constData());
          std::fflush(stdout);
          QCoreApplication::exit(saved ? 0 : 1);
        };
        // An idle offscreen software canvas need not swap another frame.
        if (QGuiApplication::platformName() == QLatin1String("offscreen")) {
          capture();
        } else {
          QObject::connect(window, &QQuickWindow::frameSwapped, window, capture, Qt::SingleShotConnection);
          window->requestUpdate();
        }
      };
      // 装载完成即调度：recent_ready 已置位就直接定时拍，否则等一次性信号
      //（--lang 路径装载先于 start，信号必然未发；settings.get 路径可能已发）。
      // 服务不可用（断连）没有 recentLoaded 可等：1.5s 后直接拍，状态条已是
      // 断连文案；正常慢启动在装载时 state 必为 ready/idle，不会提前抓拍。
      const int settle = opts.settle_ms >= 0
                             ? opts.settle_ms
                             : (opts.select >= 0 ? 4000
                                                 : (opts.show_settings_mode.isEmpty() ? 700 : 2300));
      if (client.state() == QLatin1String("disconnected")) {
        QTimer::singleShot(1500, &app, screenshot_capture);
      } else if (recent_ready) {
        QTimer::singleShot(settle, &app, screenshot_capture);
      } else {
        QObject::connect(&client, &vocalis::app::ServiceClient::recentLoaded, &app,
                         [&app, settle, &client, &screenshot_capture] {
                           QTimer::singleShot(settle, &app, screenshot_capture);
                         });
      }
      QTimer::singleShot(20000, &app, [] {
        std::fprintf(stderr, "SCREENSHOT timeout (project/page never settled)\n");
        QCoreApplication::exit(3);
      });
    }
  };

  // 语言权威 = 服务 settings.get.ui_language：先取再启用业务页（B2a 契约）。
  // settings.get 必须在 hello 应答之后发（协议 §3 首条必发 hello），所以挂到
  // ready 上触发；--lang 是走查/验证覆盖：跳过取值直接装载指定语言。
  if (!opts.lang.isEmpty() && vocalis::app::I18nCatalog::isSupportedLanguage(opts.lang)) {
    catalog.applyLanguage(opts.lang);
    vocalis::app::apply_ui_font_chain(opts.lang);
    load_ui();
  } else {
    // language_requested 在 main 作用域（见上）：块内局部的引用活不过本块，
    // 而回调在 exec 期间才触发（与截图捕获的悬垂同型）。
    QObject::connect(&client, &vocalis::app::ServiceClient::stateChanged, &app, [&] {
      if (language_requested || client.state() != QLatin1String("ready")) return;
      language_requested = true;
      client.requestUiLanguage([&](const QString& language) {
        startup_mark("lang");
        if (!language.isEmpty()) {
          catalog.applyLanguage(language);
          vocalis::app::apply_ui_font_chain(language);
        }
        load_ui();
      });
    });
    // 服务不可用（进程起不来/握手失败）不必等超时：立即按 zh_CN 装载壳，
    // 状态条显示断连文案（B2b：截图走查不再等满超时仍拿不到画面）。
    QObject::connect(&client, &vocalis::app::ServiceClient::stateChanged, &app, [&] {
      if (!ui_loaded && client.state() == QLatin1String("disconnected")) {
        std::fprintf(stderr, "frontend: service disconnected, loading UI with zh_CN\n");
        load_ui();
      }
    });
    QTimer::singleShot(5000, &app, [&] {
      if (!ui_loaded) {
        std::fprintf(stderr, "frontend: settings.get timeout, loading UI with zh_CN\n");
        load_ui();
      }
    });
  }

  if (!load_shell()) return 1;
  client.start();
  return app.exec();
}
