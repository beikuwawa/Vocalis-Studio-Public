// 2026-11-13：预处理期间用户主动作业排队（无 IPC、无窗口）。
//
// 真实 1080p 长素材首次打开时 probe→thumbnail→filmstrip 链要跑 60s+，
// 期间点「静音检测 / 导出」原本会被 tools_clip_busy 打回或静默丢失。
// 这里用假 ServiceClient 钉四件事：
//   1. 域忙时点击 → 不立即发请求，queued=true；
//   2. 域空闲后 → 自动补发一次，且只发一次；
//   3. 同类连点去重（不会导出两遍）；
//   4. 取消 / 切素材清队列，不会把 A 素材的请求错发到 B。
#include <QCoreApplication>
#include <QEventLoop>
#include <QTimer>
#include <QVariantList>
#include <QVariantMap>

#include <cstdio>

#include "app/clip_tool_controller.h"
#include "app/service_client.h"

using vocalis::app::ClipToolController;
using vocalis::app::ServiceClient;

namespace {

int g_failures = 0;

void check(bool condition, const char* what) {
  std::printf("[%s] %s\n", condition ? "ok" : "FAIL", what);
  if (!condition) ++g_failures;
}

// 只记录发出的 op，不回任何响应：控制器的 busy_ 由 applyEvent 直接注入。
class RecordingClient : public ServiceClient {
 public:
  RecordingClient() : ServiceClient(QStringLiteral("<not-started>"), QStringLiteral(".")) {}
  QStringList sent;
  void toolsRequest(const QString& op, const QVariantMap&, PackReply) override {
    sent.append(op);
  }
};

QVariantMap running(const QString& stage) {
  return {{QStringLiteral("phase"), QStringLiteral("running")},
          {QStringLiteral("operation"), QStringLiteral("filmstrip")},
          {QStringLiteral("stage"), stage}};
}

QVariantMap done() {
  // filmstrip 是预处理链最后一环：它的 done 不会再发起下一环作业。
  return {{QStringLiteral("phase"), QStringLiteral("done")},
          {QStringLiteral("operation"), QStringLiteral("filmstrip")},
          {QStringLiteral("result"), QVariantMap{}}};
}

QVariantMap library_with_asset(const QString& path) {
  QVariantList assets;
  assets << QVariantMap{{QStringLiteral("path"), path},
                        {QStringLiteral("name"), QStringLiteral("clip")},
                        {QStringLiteral("folder"), QStringLiteral("clips")},
                        {QStringLiteral("size"), 1024},
                        {QStringLiteral("duration_ms"), 1420075}};
  return {{QStringLiteral("assets"), assets},
          {QStringLiteral("root"), QStringLiteral("D:/lib")},
          {QStringLiteral("speakers"), QVariantList{}},
          {QStringLiteral("count"), 1}};
}

QVariantMap one_exportable_segment() {
  return {{QStringLiteral("segments"),
           QVariantList{QVariantMap{{QStringLiteral("start"), 0},
                                    {QStringLiteral("end"), 1420075},
                                    {QStringLiteral("export"), true}}}}};
}

void pump(int ms) {
  QEventLoop loop;
  QTimer::singleShot(ms, &loop, &QEventLoop::quit);
  loop.exec();
}

// request() 对未 ready 的客户端会 400ms×3 退避；补发断言要等这条链跑完。
constexpr int kSettleMs = 3200;

}  // namespace

int main(int argc, char** argv) {
  QCoreApplication app(argc, argv);
  std::setvbuf(stdout, nullptr, _IONBF, 0);

  // ---- 1) 域忙时点击：排队；域空闲后补发且各一次 ----
  {
    RecordingClient client;
    ClipToolController clip(&client, nullptr);
    clip.applyLibrary(library_with_asset(QStringLiteral("D:/lib/a.mp4")));
    clip.selectAsset(0);
    clip.applyTimeline(one_exportable_segment());
    client.sent.clear();

    clip.applyEvent(running(QStringLiteral("filmstrip")));
    check(clip.busy(), "running event marks domain busy");

    clip.detectSilence();
    check(clip.queued(), "click while busy is queued");
    clip.detectSilence();  // 连点同类，应去重
    clip.exportChecked();
    check(client.sent.isEmpty(), "queueing emits no request while busy");

    pump(400);
    check(clip.queued(), "queue stays pending while domain still busy");
    check(!client.sent.contains(QStringLiteral("tools.clip.silence")),
          "no replay while domain busy");

    clip.applyEvent(done());  // 预处理链结束，域空闲
    check(!clip.busy(), "done event clears busy");
    pump(kSettleMs);
    check(!clip.queued(), "queue drains after domain becomes idle");
    check(client.sent.count(QStringLiteral("tools.clip.silence")) == 1,
          "silence request replayed exactly once (duplicate click de-duped)");
    check(client.sent.count(QStringLiteral("tools.clip.export.start")) == 1,
          "export request replayed exactly once");
  }

  // ---- 2) 取消清空挂起项 ----
  {
    RecordingClient client;
    ClipToolController clip(&client, nullptr);
    clip.applyLibrary(library_with_asset(QStringLiteral("D:/lib/a.mp4")));
    clip.selectAsset(0);
    clip.applyTimeline(one_exportable_segment());
    client.sent.clear();
    clip.applyEvent(running(QStringLiteral("filmstrip")));
    clip.detectSilence();
    check(clip.queued(), "queued before cancel");
    clip.cancel();
    check(!clip.queued(), "cancel clears the pending queue");
    clip.applyEvent(done());
    pump(kSettleMs);
    check(!client.sent.contains(QStringLiteral("tools.clip.silence")),
          "cancelled queue is never replayed");
  }

  // ---- 3) 切素材清空挂起项 ----
  {
    RecordingClient client;
    ClipToolController clip(&client, nullptr);
    clip.applyLibrary(library_with_asset(QStringLiteral("D:/lib/a.mp4")));
    clip.selectAsset(0);
    clip.applyTimeline(one_exportable_segment());
    client.sent.clear();
    clip.applyEvent(running(QStringLiteral("filmstrip")));
    clip.exportChecked();
    check(clip.queued(), "queued before switching asset");
    clip.applyLibrary(library_with_asset(QStringLiteral("D:/lib/b.mp4")));
    clip.selectAsset(0);
    check(!clip.queued(), "switching asset clears pending ops");
    clip.applyEvent(done());
    pump(kSettleMs);
    check(!client.sent.contains(QStringLiteral("tools.clip.export.start")),
          "stale asset request is not replayed");
  }

  // ---- 4) B8：可见失败必须解锁忙态——request 回执失败（终态事件永不来）----
  {
    class ErrorReplyClient : public ServiceClient {
     public:
      ErrorReplyClient() : ServiceClient(QStringLiteral("<not-started>"), QStringLiteral(".")) {}
      QStringList sent;
      void toolsRequest(const QString& op, const QVariantMap&, PackReply cb) override {
        sent.append(op);
        cb(false, {}, QStringLiteral("tools_clip_target_count_mismatch"), {});
      }
    };
    ErrorReplyClient client;
    ClipToolController clip(&client, nullptr);
    // B6：缺省后端 mini_onnx → 预估按 mini 系数（1.2x + 1s）；
    // 真实值随 separation.get 刷新（服务未就绪时请求在控制器里退避重发）。
    check(clip.separationBackend() == QLatin1String("mini_onnx"),
          "default backend is mini_onnx");
    check(clip.separationEstimateSeconds() == 1,
          "default estimate follows mini_onnx coefficients (1.2x + 1s)");
    clip.applyLibrary(library_with_asset(QStringLiteral("D:/lib/a.mp4")));
    clip.selectAsset(0);
    clip.applyTimeline(one_exportable_segment());
    int state_signals = 0;
    QObject::connect(&clip, &ClipToolController::stateChanged,
                     [&state_signals] { ++state_signals; });
    clip.exportChecked();
    pump(kSettleMs);  // request() 对未 ready 客户端退避重发，等回执真正发生
    check(!clip.busy(), "failed request reply unlocks busy (button not stuck)");
    check(clip.jobPhase().isEmpty(), "failed request reply clears job phase");
    check(state_signals > 0, "stateChanged emitted for the visible failure");

    // 终态 failed 事件同样解锁：jobPhase 保留终态名（QML 的 done 检查不受影响）。
    clip.applyEvent(running(QStringLiteral("filmstrip")));
    check(clip.busy(), "running event marks domain busy again");
    clip.applyEvent(QVariantMap{{QStringLiteral("phase"), QStringLiteral("failed")},
                                {QStringLiteral("operation"), QStringLiteral("export")},
                                {QStringLiteral("error_code"), QStringLiteral("job_failed")},
                                {QStringLiteral("detail"), QStringLiteral("boom")}});
    check(!clip.busy(), "terminal failed event unlocks busy");
    check(clip.jobPhase() == QLatin1String("failed"),
          "terminal failed keeps jobPhase = failed");
    std::printf("[ok] B8 unlock-on-failure scenario\n");
  }

  std::printf("CLIP_QUEUE_RESULT %s\n", g_failures == 0 ? "PASS" : "FAIL");
  return g_failures == 0 ? 0 : 1;
}
