// 页面切换过场控制器（M4.1-C）：10 种分块过场 + 淡入淡出 + 随机的时序状态机。
//
// 分工（零 JS 纪律）：C++ 管状态机（idle→cover→swap→reveal→idle）、随机抽取、
// 排队（播放中再点只留最后一次，照 components_keep playFx 语义）、参数表；
// QML（PageFxLayer.qml）管声明式动画——每块 NumberAnimation 的 duration/delay
// 绑定本控制器的 baseMs/staggerMs，逐值照搬 settings_preview.html AP_FX_META。
//
// 淡入淡出（kind=Fade）：HTML 是两页交叉 300ms；QML 页面为保活 Loader 不能
// 同屏交叉，落地为「当前页淡出 150ms → 切页 → 新页淡入 150ms」（总时长与规格
// 一致，形态差异登记在 docs/frontend_m4_1_uiux.md 对照表）。
#pragma once

#include <QObject>
#include <QRandomGenerator>

namespace vocalis::app {

class ShellController;

class PageFxController : public QObject {
  Q_OBJECT
  // 状态（Phase 枚举）：QML 用它门控动画 running 与 Loader.active。
  Q_PROPERTY(int phase READ phase NOTIFY phaseChanged)
  // 生效效果（0=Fade，1..10=分块过场；Random 在 requestPage 时已解析成真实效果）。
  Q_PROPERTY(int kind READ kind NOTIFY phaseChanged)
  Q_PROPERTY(int layers READ layers NOTIFY phaseChanged)
  Q_PROPERTY(int baseMs READ baseMs NOTIFY phaseChanged)
  Q_PROPERTY(int staggerMs READ staggerMs NOTIFY phaseChanged)
  // 盖满时刻 = baseMs + staggerMs*(layers-1)（QML 时钟直接绑定）。
  Q_PROPERTY(int coverMs READ coverMs NOTIFY phaseChanged)
  // fade 模式指示（Root 页面容器透明度门控）。
  Q_PROPERTY(bool fadeMode READ fadeMode NOTIFY phaseChanged)

 public:
  enum Phase { Idle = 0, Cover, Reveal };
  Q_ENUM(Phase)

  explicit PageFxController(ShellController* shell, QObject* parent = nullptr);

  int phase() const { return phase_; }
  int kind() const { return kind_; }
  int layers() const { return layers_; }
  int baseMs() const { return base_ms_; }
  int staggerMs() const { return stagger_ms_; }
  int coverMs() const { return base_ms_ + stagger_ms_ * (layers_ - 1); }
  bool fadeMode() const { return kind_ == 0; }

  // 页签触发：idle 才启动；播放中只排队最后一个目标（busy 语义）。
  Q_INVOKABLE void requestPage(int target);
  // QML 时钟回调：盖满 → 切页 + 转 Reveal。
  Q_INVOKABLE void coverDone();
  // QML 时钟回调：揭开完成 → idle + 冲排队目标。
  Q_INVOKABLE void revealDone();
  // ---- 参数表查询（外观页预览舞台本地驱动用）----
  Q_INVOKABLE static int tableLayers(int kind);
  Q_INVOKABLE static int tableBaseMs(int kind);
  Q_INVOKABLE static int tableStaggerMs(int kind);

 signals:
  void phaseChanged();

 private:
  void beginWithKind(int kind, int target);
  void startPending();

  ShellController* shell_ = nullptr;
  int phase_ = Idle;
  int kind_ = 0;
  int layers_ = 1;
  int base_ms_ = 150;
  int stagger_ms_ = 0;
  int target_ = -1;
  int pending_ = -1;
};

}  // namespace vocalis::app
