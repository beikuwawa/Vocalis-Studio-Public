// 任务二第一批：播放头推算的纯算术钉（锚点、平滑收敛、大误差直跳、卡住冻结）。
//
// 推算只影响「画光标」：剪切/分段/导出/发给服务端的仍是真实位置。这里先把
// 算术本身在此校验，界面链路由 clipprof 的 CLIP_SMOOTH/CLIP_SYNC 读数验收。
#include <QString>

#include <cmath>
#include <cstdio>

#include "app/playhead_smoother.h"

using vocalis::app::PlayheadSmoother;

namespace {

int g_failures = 0;

void check(bool condition, const char* what) {
  std::printf("[%s] %s\n", condition ? "ok" : "FAIL", what);
  if (!condition) ++g_failures;
}

}  // namespace

int main() {
  // 1. 线性推进：锚点之后按 1 倍速走。
  {
    PlayheadSmoother s;
    s.start(0, 0);
    check(s.advance(100) == 100, "start 后线性推进");
    check(s.advance(250) == 250, "多帧连续推进不错位");
    check(s.active(), "start 后处于推算态");
  }

  // 2. 小误差不起跳：残差保留并衰减，下一帧只前进 ~1ms 的量级。
  {
    PlayheadSmoother s;
    s.start(0, 0);
    const int before = s.advance(40);
    s.noteReal(45, 40);  // 比推算多 5ms：小误差
    const int after = s.advance(41);
    check(before == 40, "noteReal 前推算到 40");
    check(std::abs(after - before) <= 2, "小误差不产生可见跳变");
    check(after >= 40 && after <= 46, "小误差后位置落在真实值附近");
    // 200ms（一个时间常数）后残差已衰减到 2ms 以内。
    const int settled = s.advance(240);
    check(std::abs(settled - 245) <= 2, "残差在一个时间常数内收敛");
  }

  // 3. 大误差（>100ms）直接对齐。
  {
    PlayheadSmoother s;
    s.start(0, 0);
    s.advance(40);
    s.noteReal(500, 50);
    check(s.position() == 500, "误差 >100ms 直接跳到真实位置");
    check(s.advance(51) == 501, "跳完继续线性推进");
  }

  // 4. 播放器卡住：超过 kStallMs 没有真实更新就停在原地，不许跑到前面。
  {
    PlayheadSmoother s;
    s.start(0, 0);
    const int at100 = s.advance(100);
    check(at100 == 100, "卡住前正常推进");
    const int stalled = s.advance(100 + PlayheadSmoother::kStallMs + 50);
    check(stalled == at100, "卡住后冻结在最后一次推算值");
    check(s.advance(100 + PlayheadSmoother::kStallMs + 400) == at100, "卡住期间不再前进");
    // 恢复：卡住期间媒体时间没有前进，所以直接对齐到播放器现在报的位置
    //（不是拿旧锚点外推，也不是把卡住那段补成动画）。
    s.noteReal(160, 100 + PlayheadSmoother::kStallMs + 410);
    check(s.position() == 160, "恢复后第一件事是对齐真实位置");
    check(s.advance(100 + PlayheadSmoother::kStallMs + 411) == 161, "恢复后继续线性推进");
    check(s.advance(1000) == 400, "恢复后不与真实位置脱节");
  }

  // 5. 暂停：停在真实位置且不再推算。
  {
    PlayheadSmoother s;
    s.start(0, 0);
    s.advance(120);
    s.stop(1234);
    check(!s.active(), "stop 后不再是推算态");
    check(s.position() == 1234, "stop 停在传入的真实位置");
    check(s.advance(5000) == 1234, "stop 后 advance 不再改值");
  }

  // 6. 用户定位：立即对齐，无平滑。
  {
    PlayheadSmoother s;
    s.start(0, 0);
    s.advance(30);
    s.snap(900, 10);
    check(s.position() == 900, "snap 立即对齐");
    check(s.advance(11) == 901, "snap 后继续推进");
  }

  // 7. 单调性：正常播放（真实位置每 62.5ms 到一次）中推算位置不得后退。
  {
    PlayheadSmoother s;
    s.start(0, 0);
    int last = -1;
    bool monotonic = true;
    for (int now = 0; now <= 2000; ++now) {
      if (now % 62 == 0 && now > 0) s.noteReal(now, now);
      const int value = s.advance(now);
      if (value < last) monotonic = false;
      last = value;
    }
    check(monotonic, "62ms 更新节拍下推算位置单调不减");
    check(std::abs(last - 2000) <= 70, "2 秒后与真实位置之差在 70ms 内");
  }

  std::printf(g_failures == 0 ? "PASS\n" : "FAIL %d\n", g_failures);
  return g_failures == 0 ? 0 : 1;
}
