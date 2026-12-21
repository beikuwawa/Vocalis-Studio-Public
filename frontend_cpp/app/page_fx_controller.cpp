#include "app/page_fx_controller.h"

#include <cstdio>

#include "app/shell_controller.h"

namespace vocalis::app {
namespace {

bool fx_debug() {
  static const bool enabled = qEnvironmentVariableIsSet("VOCALIS_FX_DEBUG");
  return enabled;
}

// FX 参数表（settings_preview.html AP_FX_META 逐值照搬）：
// index = AppearanceController::PageTransition 枚举值（1..10）。
// {layers, base_ms, stagger_ms}
struct FxSpec {
  int layers;
  int base_ms;
  int k_stagger_ms;
};

constexpr FxSpec kFxTable[11] = {
    {1, 150, 0},   // 0 Fade：出+入各 150ms（规格 300ms 交叉的保活 Loader 等效）
    {6, 340, 32},   // 1 Curtain 竖帘
    {8, 300, 24},   // 2 Blinds  百叶
    {2, 420, 60},   // 3 Doors   对开
    {1, 460, 0},    // 4 Iris    光圈
    {1, 420, 0},    // 5 Scan    扫描
    {10, 200, 20},  // 6 Glitch  故障
    {5, 330, 36},   // 7 Shards  斜切
    {24, 190, 12},  // 8 Mosaic  马赛克
    {1, 440, 0},    // 9 Bloom   绽放
    {2, 380, 55},   // 10 Split  上下对开
};

}  // namespace

PageFxController::PageFxController(ShellController* shell, QObject* parent)
    : QObject(parent), shell_(shell) {}

void PageFxController::requestPage(int target) {
  if (target < 0 || target >= ShellController::kPageCount) return;
  // The production shell owns continuous-space motion; keep the same guarded route.
  const auto projectPage = [](int page) {
    return (page >= ShellController::kPageAnnotate && page <= ShellController::kPageTraining)
        || page == ShellController::kPageLand || page == ShellController::kPageWorkspace
        || page == ShellController::kPageAir || page == ShellController::kPagePackaging;
  };
  const bool continuous = shell_->workspaceWorkflow() == QLatin1String("gsv")
      && ((projectPage(shell_->page()) && (projectPage(target) || target == ShellController::kPageHome))
          || (shell_->page() == ShellController::kPageHome && projectPage(target)));
  const bool toolsLanding = shell_->workspaceWorkflow() == QLatin1String("tools")
      && ((shell_->page() == ShellController::kPageWorkspace && target == ShellController::kPageHome)
          || (shell_->page() == ShellController::kPageHome && target == ShellController::kPageWorkspace));
  if (continuous || toolsLanding) {
    phase_ = Idle;
    target_ = pending_ = -1;
    emit phaseChanged();
    shell_->setPage(target);
    return;
  }
  if (fx_debug()) std::fprintf(stderr, "[fx] requestPage target=%d phase=%d\n", target, phase_);
  if (phase_ != Idle) {
    pending_ = target;  // 播放中再点：只留最后一个目标
    return;
  }
  if (target == shell_->page()) return;
  // Random（11）：播放时在 11 个真实效果中抽取（0=fade，1..10=分块）。
  const int mode = shell_->appearance()->pageTransition();
  int kind = mode;
  if (mode == AppearanceController::Random) {
    kind = static_cast<int>(QRandomGenerator::system()->bounded(0, 11));
  }
  beginWithKind(kind, target);
}

void PageFxController::beginWithKind(int kind, int target) {
  kind_ = kind;
  layers_ = kFxTable[kind].layers;
  base_ms_ = kFxTable[kind].base_ms;
  stagger_ms_ = kFxTable[kind].k_stagger_ms;
  target_ = target;
  phase_ = Cover;
  if (fx_debug()) std::fprintf(stderr, "[fx] begin kind=%d target=%d coverMs=%d\n", kind, target, coverMs());
  emit phaseChanged();
}

void PageFxController::coverDone() {
  if (fx_debug()) std::fprintf(stderr, "[fx] coverDone phase=%d\n", phase_);
  if (phase_ != Cover) return;
  if (shell_ && target_ >= 0) shell_->setPage(target_);
  if (kind_ == 0) {
    // Fade 没有分块遮罩层（PageFxLayer 在 fade 模式不可见，其时钟不跑）：
    // 页面容器的 150ms 淡入由 Root 绑定 phase 驱动，这里盖满即收尾，
    // 否则 phase 永远停在 Reveal（页面 opacity 恒 0、后续页签只排队不切换）。
    phase_ = Idle;
    target_ = -1;
    emit phaseChanged();
    startPending();
    return;
  }
  phase_ = Reveal;
  emit phaseChanged();
}

void PageFxController::revealDone() {
  if (fx_debug()) std::fprintf(stderr, "[fx] revealDone phase=%d\n", phase_);
  if (phase_ != Reveal) return;
  phase_ = Idle;
  target_ = -1;
  emit phaseChanged();
  startPending();
}

void PageFxController::startPending() {
  if (pending_ < 0) return;
  const int next = pending_;
  pending_ = -1;
  if (next == shell_->page()) return;
  // 排队目标照常走随机解析。
  const int mode = shell_->appearance()->pageTransition();
  int kind = mode;
  if (mode == AppearanceController::Random) {
    kind = static_cast<int>(QRandomGenerator::system()->bounded(0, 11));
  }
  beginWithKind(kind, next);
}

int PageFxController::tableLayers(int kind) {
  return kFxTable[kind >= 0 && kind <= 10 ? kind : 0].layers;
}

int PageFxController::tableBaseMs(int kind) {
  return kFxTable[kind >= 0 && kind <= 10 ? kind : 0].base_ms;
}

int PageFxController::tableStaggerMs(int kind) {
  return kFxTable[kind >= 0 && kind <= 10 ? kind : 0].k_stagger_ms;
}

}  // namespace vocalis::app
