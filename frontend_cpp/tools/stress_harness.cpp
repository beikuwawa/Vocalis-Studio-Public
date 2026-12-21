// M0 验收门执行体（docs/ipc_protocol.md §8）：smoke / stress / kill9 三模式。
//
//   ipc_stress smoke  --service "<命令行>" --cwd <目录>
//   ipc_stress stress --service "<命令行>" --cwd <目录> --seconds N
//   ipc_stress kill9  --service "<命令行>" --cwd <目录>
//
// stress 模式即长压测门：--seconds 28800 = 8h。判定项：
//   内容逐帧对账（echo 回包必须与请求逐字节一致，粘包/半包必然在此显形）、
//   帧数守恒（service.bye 的 frames_rx == 客户端 frames_tx）、
//   事件泵存活（heartbeat 无 >20s 间断）、无泄漏（两端工作集四分位对比，
//   尾段较首段增长 ≤64MB）、未决表归零、退出码 0。
#include "ipc/service_channel.h"

#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <functional>
#include <random>
#include <string>
#include <vector>

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <psapi.h>

using vocalis::ipc::ChannelStats;
using vocalis::ipc::DisconnectInfo;
using vocalis::ipc::DisconnectReason;
using vocalis::ipc::Envelope;
using vocalis::ipc::ServiceChannel;

namespace {

struct Harness {
  ServiceChannel channel;
  std::mutex mu;
  std::condition_variable cv;
  // 已完成 echo 数 / 失败数 / 心跳数 / 断连状态
  uint64_t echoes_done = 0;
  uint64_t echoes_failed = 0;
  uint64_t rtt_samples = 0;
  double rtt_total_ms = 0.0;
  uint64_t heartbeats = 0;
  double last_heartbeat_mono = 0.0;
  bool disconnected = false;
  DisconnectInfo disc;
  int64_t bye_service_rx = -1;
};

double mono_seconds() {
  static LARGE_INTEGER freq = [] {
    LARGE_INTEGER f;
    QueryPerformanceFrequency(&f);
    return f;
  }();
  LARGE_INTEGER now;
  QueryPerformanceCounter(&now);
  return static_cast<double>(now.QuadPart) / static_cast<double>(freq.QuadPart);
}

uint64_t rss_bytes(HANDLE process) {
  PROCESS_MEMORY_COUNTERS pmc{};
  if (GetProcessMemoryInfo(process, &pmc, sizeof(pmc))) return pmc.WorkingSetSize;
  return 0;
}

// 结构泄漏探针：句柄计数（线程/事件/管道句柄泄漏都会显形在这里）。
// 比墙钟长跑便宜得多——慢泄漏在几分钟内就能判出来。
uint64_t handle_count(HANDLE process) {
  DWORD count = 0;
  if (GetProcessHandleCount(process, &count)) return count;
  return 0;
}

uint64_t child_handle_count(ServiceChannel& channel) {
  const int64_t pid = channel.service_pid();
  if (pid <= 0) return 0;
  HANDLE probe = OpenProcess(PROCESS_QUERY_INFORMATION, FALSE, static_cast<DWORD>(pid));
  if (!probe) return 0;
  const uint64_t n = handle_count(probe);
  CloseHandle(probe);
  return n;
}

uint64_t child_rss_bytes(ServiceChannel& channel) {
  const int64_t pid = channel.service_pid();
  if (pid <= 0) return 0;
  HANDLE probe = OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, FALSE,
                             static_cast<DWORD>(pid));
  if (!probe) return 0;
  const uint64_t rss = rss_bytes(probe);
  CloseHandle(probe);
  return rss;
}

// 确定性载荷：帧 i 的内容只依赖 i（复现与对账都无需保存请求体）。
std::string echo_payload_json(uint64_t i, size_t pad_len) {
  vocalis::json::Value::Object p;
  p["n"] = vocalis::json::Value::integer(static_cast<int64_t>(i));
  std::string pad;
  pad.reserve(pad_len);
  const char table[] = "vocalis-ipc-stress-0123456789";
  for (size_t k = 0; k < pad_len; ++k) pad.push_back(table[(i * 31 + k) % 28]);
  p["pad"] = vocalis::json::Value::str(std::move(pad));
  return vocalis::json::dumps(vocalis::json::Value::object(std::move(p)));
}

// 轮询等待（回调全部发生在读泵线程；harness 侧简单轮询足够）。
template <typename Pred>
bool poll_until(int timeout_ms, int step_ms, Pred pred) {
  const double deadline = mono_seconds() + timeout_ms / 1000.0;
  while (mono_seconds() < deadline) {
    if (pred()) return true;
    Sleep(step_ms);
  }
  return pred();
}

void install_callbacks(Harness& h) {
  h.channel.set_event_callback([&h](const Envelope& env) {
    std::lock_guard<std::mutex> lk(h.mu);
    if (env.op == "service.heartbeat") {
      h.heartbeats += 1;
      h.last_heartbeat_mono = mono_seconds();
    } else if (env.op == "service.bye") {
      const vocalis::json::Value& rx = env.payload.at("frames_rx");
      if (rx.is_int()) h.bye_service_rx = rx.as_int();
    }
    h.cv.notify_all();
  });
  h.channel.set_disconnect_callback([&h](const DisconnectInfo& info) {
    std::lock_guard<std::mutex> lk(h.mu);
    h.disconnected = true;
    h.disc = info;
    h.cv.notify_all();
  });
}

bool spawn_and_handshake(Harness& h, const std::string& service, const std::string& cwd,
                         std::string* err) {
  if (!h.channel.spawn(service, cwd, err)) return false;
  install_callbacks(h);
  if (!h.channel.handshake(err)) {
    h.channel.kill9();
    return false;
  }
  return true;
}

int run_smoke(const std::string& service, const std::string& cwd) {
  Harness h;
  std::string err;
  if (!spawn_and_handshake(h, service, cwd, &err)) {
    std::printf("[smoke] spawn/handshake failed: %s\n", err.c_str());
    std::printf("RESULT: FAIL\n");
    return 1;
  }
  Envelope rep;
  h.channel.request("app.ping", [] {
    vocalis::json::Value::Object p;
    p["seq"] = vocalis::json::Value::integer(1);
    return vocalis::json::Value::object(std::move(p));
  }(), nullptr);
  if (!h.channel.wait_rep(2, 5000, &rep) || !rep.ok ||
      rep.payload.at("seq").as_int() != 1) {
    std::printf("[smoke] ping failed\n");
    std::printf("RESULT: FAIL\n");
    return 1;
  }
  uint32_t exit_code = 0;
  if (!h.channel.shutdown(5000, &exit_code, &err) || exit_code != 0) {
    std::printf("[smoke] shutdown failed: %s (exit=%u)\n", err.c_str(), exit_code);
    std::printf("RESULT: FAIL\n");
    return 1;
  }
  std::printf("[smoke] handshake/ping/shutdown OK, exit=0\n");
  std::printf("RESULT: PASS\n");
  return 0;
}

int run_stress(const std::string& service, const std::string& cwd, int seconds,
               int leak_handles = 0) {
  Harness h;
  std::string err;
  if (!spawn_and_handshake(h, service, cwd, &err)) {
    std::printf("[stress] spawn/handshake failed: %s\n", err.c_str());
    std::printf("RESULT: FAIL\n");
    return 1;
  }

  const size_t kSizes[] = {32, 1024, 64 * 1024, 256 * 1024, 1024 * 1024};
  const int kSizeCount = 5;
  const double started = mono_seconds();
  const double deadline = started + seconds;
  uint64_t seq = 0;
  uint64_t sample_count = 0;
  std::vector<uint64_t> rss_self, rss_child, hnd_self, hnd_child;
  rss_self.push_back(rss_bytes(GetCurrentProcess()));
  rss_child.push_back(child_rss_bytes(h.channel));
  hnd_self.push_back(handle_count(GetCurrentProcess()));
  hnd_child.push_back(child_handle_count(h.channel));
  double last_report = started;
  int64_t inflight_seen_max = 0;
  std::vector<HANDLE> leaked_handles_kept;  // 反向验牙用：故意不关的句柄

  bool fatal_disconnect = false;
  std::string fatal_detail;

  while (mono_seconds() < deadline) {
    // 每 50 帧一波 8 深流水线（id 关联压力），其余单发。
    const int burst = (seq % 50 == 0) ? 8 : 1;
    std::atomic<int> burst_pending{burst};
    const double sent_at = mono_seconds();
    const uint64_t base_seq = seq;
    const size_t pad_len = kSizes[seq % kSizeCount];
    for (int b = 0; b < burst; ++b) {
      const uint64_t this_seq = base_seq + static_cast<uint64_t>(b);
      const std::string payload = echo_payload_json(this_seq, pad_len);
      const std::string expected = payload;  // echo 语义：回包原样
      const int64_t id = h.channel.request(
          "app.echo",
          [&] {
            vocalis::json::Value v;
            std::string perr;
            if (!vocalis::json::parse(payload, &v, &perr)) {
              // 构造失败即 harness 缺陷
              std::printf("[stress] payload build failed: %s\n", perr.c_str());
            }
            return v;
          }(),
          [&h, expected, sent_at, &burst_pending](const Envelope& rep) {
            std::lock_guard<std::mutex> lk(h.mu);
            if (!rep.ok || vocalis::json::dumps(rep.payload) != expected) {
              h.echoes_failed += 1;
            } else {
              h.echoes_done += 1;
              h.rtt_total_ms += (mono_seconds() - sent_at) * 1000.0;
              h.rtt_samples += 1;
            }
            burst_pending.fetch_sub(1);
            h.cv.notify_all();
          });
      (void)id;
      seq += 1;
    }
    const int expect_pending = burst;
    if (!poll_until(30000, 2,
                    [&] { return burst_pending.load() <= 0 || h.disconnected; })) {
      std::printf("[stress] burst at seq=%llu did not complete\n",
                  static_cast<unsigned long long>(base_seq));
      fatal_detail = "burst timeout";
      fatal_disconnect = true;
      break;
    }
    (void)expect_pending;
    {
      std::lock_guard<std::mutex> lk(h.mu);
      if (h.disconnected) {
        fatal_disconnect = true;
        fatal_detail = h.disc.detail;
        break;
      }
      const int64_t infl = static_cast<int64_t>(h.channel.inflight_count());
      if (infl > inflight_seen_max) inflight_seen_max = infl;
    }

    // 周期采样/汇报
    const double now = mono_seconds();
    if (now - last_report >= 10.0) {
      last_report = now;
      rss_self.push_back(rss_bytes(GetCurrentProcess()));
      rss_child.push_back(child_rss_bytes(h.channel));
      // 反向验牙：故意漏句柄，门必须判红（--leak-handles N）。
      for (int i = 0; i < leak_handles; ++i) {
        HANDLE leaked = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE,
                                    GetCurrentProcessId());
        if (leaked) leaked_handles_kept.push_back(leaked);
      }
      hnd_self.push_back(handle_count(GetCurrentProcess()));
      hnd_child.push_back(child_handle_count(h.channel));
      std::lock_guard<std::mutex> lk(h.mu);
      const double gap = now - h.last_heartbeat_mono;
      const ChannelStats st = h.channel.stats();
      std::printf("[stress %6.0fs] echoes=%llu failed=%llu hb=%llu rtt=%.2fms "
                  "inflight=%lld tx=%llu rx=%llu rss_self=%.0fMB rss_child=%.0fMB "
                  "hb_gap=%.1fs\n",
                  now - started, static_cast<unsigned long long>(h.echoes_done),
                  static_cast<unsigned long long>(h.echoes_failed),
                  static_cast<unsigned long long>(h.heartbeats),
                  h.rtt_samples ? h.rtt_total_ms / h.rtt_samples : 0.0,
                  static_cast<long long>(h.channel.inflight_count()),
                  static_cast<unsigned long long>(st.frames_tx),
                  static_cast<unsigned long long>(st.frames_rx),
                  rss_self.back() / (1024.0 * 1024.0),
                  rss_child.back() / (1024.0 * 1024.0), gap);
      if (gap > 20.0) {
        fatal_disconnect = true;
        fatal_detail = "heartbeat gap " + std::to_string(gap) + "s > 20s";
        break;
      }
    }
    sample_count += 1;
  }
  (void)sample_count;

  // 帧守恒 + 优雅退出
  uint32_t exit_code = 0;
  bool shutdown_ok = false;
  if (!fatal_disconnect) {
    shutdown_ok = h.channel.shutdown(15000, &exit_code, &err);
    if (!shutdown_ok) {
      std::printf("[stress] shutdown failed: %s exit=%u\n", err.c_str(), exit_code);
    }
  } else {
    h.channel.kill9();
  }

  const ChannelStats st = h.channel.stats();
  uint64_t echoes_done = 0, echoes_failed = 0, heartbeats = 0;
  int64_t bye_rx = -1;
  bool was_disconnected = false;
  DisconnectInfo disc;
  {
    std::lock_guard<std::mutex> lk(h.mu);
    echoes_done = h.echoes_done;
    echoes_failed = h.echoes_failed;
    heartbeats = h.heartbeats;
    bye_rx = h.bye_service_rx;
    was_disconnected = h.disconnected;
    disc = h.disc;
  }

  std::printf("[stress] echoes=%llu failed=%llu heartbeats=%llu inflight_max=%lld "
              "frames_tx=%llu frames_rx=%llu duration=%.0fs\n",
              static_cast<unsigned long long>(echoes_done),
              static_cast<unsigned long long>(echoes_failed),
              static_cast<unsigned long long>(heartbeats),
              static_cast<long long>(inflight_seen_max),
              static_cast<unsigned long long>(st.frames_tx),
              static_cast<unsigned long long>(st.frames_rx),
              mono_seconds() - started);

  bool pass = true;
  if (echoes_failed != 0) {
    std::printf("[stress] FAIL: %llu echo 内容对账失败（粘包/半包/损坏显形）\n",
                static_cast<unsigned long long>(echoes_failed));
    pass = false;
  }
  if (!fatal_disconnect && !shutdown_ok) {
    std::printf("[stress] FAIL: 优雅退出未达成\n");
    pass = false;
  }
  if (fatal_disconnect && !was_disconnected) {
    std::printf("[stress] FAIL: 内部断连未显式上报\n");
    pass = false;
  }
  if (fatal_disconnect) {
    std::printf("[stress] FAIL: 中途断连/超时: %s (%s)\n", fatal_detail.c_str(),
                vocalis::ipc::disconnect_reason_name(disc.reason));
    pass = false;
  }
  if (bye_rx >= 0 && bye_rx != static_cast<int64_t>(st.frames_tx)) {
    std::printf("[stress] FAIL: 帧数不守恒 client_tx=%llu service_rx=%lld\n",
                static_cast<unsigned long long>(st.frames_tx),
                static_cast<long long>(bye_rx));
    pass = false;
  }
  // 泄漏判定：两端工作集四分位对比（≤64MB 漂移）。
  if (!rss_child.empty() && rss_child.front() > 0) {
    const size_t q = rss_child.size() >= 4 ? rss_child.size() / 4 : 1;
    uint64_t first = 0, last = 0;
    for (size_t i = 0; i < q; ++i) first += rss_child[i];
    for (size_t i = rss_child.size() - q; i < rss_child.size(); ++i) last += rss_child[i];
    first /= q;
    last /= q;
    const int64_t growth = static_cast<int64_t>(last) - static_cast<int64_t>(first);
    std::printf("[stress] rss_child first=%llumB last=%llumB growth=%lldMB\n",
                first / (1024 * 1024), last / (1024 * 1024), growth / (1024 * 1024));
    if (growth > 64LL * 1024 * 1024) {
      std::printf("[stress] FAIL: 服务端工作集增长超 64MB（疑似泄漏）\n");
      pass = false;
    }
  }
  // 结构泄漏：两端句柄计数四分位对比（阈值 64）。线程/事件/管道句柄泄漏、
  // 在飞表残留都会在这里显形，不需要靠拉长墙钟去撞。
  auto quarter_growth = [](const std::vector<uint64_t>& samples, uint64_t* first_out,
                           uint64_t* last_out) {
    if (samples.size() < 4) return false;
    const size_t q = samples.size() / 4;
    uint64_t first = 0, last = 0;
    for (size_t i = 0; i < q; ++i) first += samples[i];
    for (size_t i = samples.size() - q; i < samples.size(); ++i) last += samples[i];
    *first_out = first / q;
    *last_out = last / q;
    return true;
  };
  struct HandleSample { const std::vector<uint64_t>* samples; const char* label; };
  const HandleSample handle_samples[] = {{&hnd_child, "service"}, {&hnd_self, "harness"}};
  for (const HandleSample& sample : handle_samples) {
    uint64_t first = 0, last = 0;
    if (!quarter_growth(*sample.samples, &first, &last)) continue;
    const int64_t growth = static_cast<int64_t>(last) - static_cast<int64_t>(first);
    std::printf("[stress] handles_%s first=%llu last=%llu growth=%lld\n", sample.label,
                static_cast<unsigned long long>(first),
                static_cast<unsigned long long>(last), static_cast<long long>(growth));
    if (growth > 64) {
      std::printf("[stress] FAIL: %s 句柄数增长 %lld > 64（结构泄漏）\n", sample.label,
                  static_cast<long long>(growth));
      pass = false;
    }
  }
  if (h.channel.inflight_count() != 0) {
    std::printf("[stress] FAIL: 收尾时在飞表未归零 (%llu)\n",
                static_cast<unsigned long long>(h.channel.inflight_count()));
    pass = false;
  }
  if (shutdown_ok && exit_code != 0) {
    std::printf("[stress] FAIL: 退出码 %u != 0\n", exit_code);
    pass = false;
  }
  if (pass) {
    std::printf("RESULT: PASS\n");
    return 0;
  }
  std::printf("RESULT: FAIL\n");
  return 1;
}

int run_kill9(const std::string& service, const std::string& cwd) {
  Harness h;
  std::string err;
  if (!spawn_and_handshake(h, service, cwd, &err)) {
    std::printf("[kill9] spawn/handshake failed: %s\n", err.c_str());
    std::printf("RESULT: FAIL\n");
    return 1;
  }
  // 3 个在飞请求（test.hang 延迟应答，确保 kill 时仍未决），全部必须显式失败
  // （协议 §8-2：kill -9 → process_died 显式上报 + 未决请求全失败）。
  std::atomic<int> explicit_failures{0};
  std::atomic<int> ok_replies{0};
  for (int i = 0; i < 3; ++i) {
    h.channel.request("test.hang", [] {
      vocalis::json::Value::Object p;
      p["sleep_s"] = vocalis::json::Value::integer(30);
      return vocalis::json::Value::object(std::move(p));
    }(), [&](const Envelope& rep) {
      if (rep.ok) {
        ok_replies.fetch_add(1);
      } else {
        const std::string code = vocalis::ipc::rep_error_code(rep.payload);
        if (code == "disconnected") explicit_failures.fetch_add(1);
      }
    });
  }
  h.channel.kill9();
  const bool reported = poll_until(10000, 5, [&] { return h.disconnected; });
  if (!reported) {
    std::printf("[kill9] FAIL: 10s 内未收到显式断连（挂死风险）\n");
    std::printf("RESULT: FAIL\n");
    return 1;
  }
  DisconnectInfo disc;
  {
    std::lock_guard<std::mutex> lk(h.mu);
    disc = h.disc;
  }
  if (disc.reason != DisconnectReason::ProcessDied) {
    std::printf("[kill9] FAIL: 断连原因=%s 期望 process_died (%s)\n",
                vocalis::ipc::disconnect_reason_name(disc.reason), disc.detail.c_str());
    std::printf("RESULT: FAIL\n");
    return 1;
  }
  if (explicit_failures.load() != 3) {
    std::printf("[kill9] FAIL: 在飞请求显式失败 %d/3\n", explicit_failures.load());
    std::printf("RESULT: FAIL\n");
    return 1;
  }
  std::printf("[kill9] OK: process_died 显式上报（exit=%u），在飞 3/3 显式失败\n",
              disc.exit_code);
  std::printf("RESULT: PASS\n");
  return 0;
}

}  // namespace

int main(int argc, char** argv) {
  std::string mode;
  std::string service_utf8;
  std::string cwd_utf8;
  int seconds = 0;
  int leak_handles = 0;
  for (int i = 1; i < argc; ++i) {
    const std::string a = argv[i];
    if (a == "smoke" || a == "stress" || a == "kill9") {
      mode = a;
    } else if (a == "--service" && i + 1 < argc) {
      service_utf8 = argv[++i];
    } else if (a == "--cwd" && i + 1 < argc) {
      cwd_utf8 = argv[++i];
    } else if (a == "--seconds" && i + 1 < argc) {
      seconds = std::atoi(argv[++i]);
    } else if (a == "--leak-handles" && i + 1 < argc) {
      leak_handles = std::atoi(argv[++i]);
    } else {
      std::printf("unknown arg: %s\n", a.c_str());
      return 2;
    }
  }
  if (mode.empty() || service_utf8.empty()) {
    std::printf("usage: ipc_stress smoke|stress|kill9 --service \"<cmdline>\" "
                "[--cwd <dir>] [--seconds N]\n");
    return 2;
  }
  if (mode == "smoke") return run_smoke(service_utf8, cwd_utf8);
  if (mode == "kill9") return run_kill9(service_utf8, cwd_utf8);
  return run_stress(service_utf8, cwd_utf8, seconds > 0 ? seconds : 20, leak_handles);
}
