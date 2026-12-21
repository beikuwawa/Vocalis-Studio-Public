// 主题角色（M1 最小实现 → M3 补齐代币层）：读 voicepack_ui/themes/<name>.json。
//
// M3 追加（调研 §1.2 / P1-1）：palette 之外再暴露 motion / radius / space / type /
// control 代币，并把「入场/退场分开 + instant=0」落成属性。缺键回退到白底橙色基线，
// 与 voicepack_ui/theme.py 的同名取值同源（皮肤可以偏离基线幅度由 §1.2 表约束）。
//
// 纪律：暴露给 QML 的属性一律精确类型（QColor/int/QVariantList 常量），不引 `var`
// 承载的可变状态；曲线是常量取值，只在动画启动时读一次。
//
// M4 B3 即时换肤：全部属性 NOTIFY changed（不再 CONSTANT）——设置覆盖层换肤时
// reload() 成功后发一次 changed()，QML 绑定整体重算，不重建窗口/组件。
//
// M4.1-B 强调色组拆分：accent/hover/pressed/accentText/tint/onAccent 六值随外观页
// 「主题颜色选择」运行时切换（含快速连点），通知走独立的 accentChanged() 并经
// NotifyCoalescer 合并（防风暴）；其余代币保持 changed()（即时换肤语义不变）。
// reload() 换肤覆盖 accent 时两个信号都发。
#pragma once

#include <QColor>
#include <QObject>
#include <QString>
#include <QVariantList>

#include "app/notify_coalescer.h"

namespace vocalis::app {

class Theme : public QObject {
  Q_OBJECT
  // ---- palette ----
  Q_PROPERTY(QColor bg READ bg NOTIFY changed)
  Q_PROPERTY(QColor surface READ surface NOTIFY changed)
  Q_PROPERTY(QColor surfaceAlt READ surfaceAlt NOTIFY changed)
  Q_PROPERTY(QColor border READ border NOTIFY changed)
  Q_PROPERTY(QColor text READ text NOTIFY changed)
  Q_PROPERTY(QColor textSecondary READ textSecondary NOTIFY changed)
  // ---- accent 六值组（M4.1-B：NOTIFY accentChanged，经合并器防连点风暴）----
  Q_PROPERTY(QColor accent READ accent NOTIFY accentChanged)
  Q_PROPERTY(QColor accentHover READ accentHover NOTIFY accentChanged)
  Q_PROPERTY(QColor accentPressed READ accentPressed NOTIFY accentChanged)
  Q_PROPERTY(QColor accentText READ accentText NOTIFY accentChanged)
  Q_PROPERTY(QColor tint READ tint NOTIFY accentChanged)
  Q_PROPERTY(QColor onAccent READ onAccent NOTIFY accentChanged)
  Q_PROPERTY(QColor hover READ hover NOTIFY changed)
  Q_PROPERTY(QColor danger READ danger NOTIFY changed)
  Q_PROPERTY(QString name READ name NOTIFY changed)
  Q_PROPERTY(bool animationsEnabled READ animationsEnabled CONSTANT)

  // ---- motion（KDE 四档 + 200ms 上限 + 退场=入场×0.7；`instant` 供「减少动画」）----
  Q_PROPERTY(int durationInstant READ durationInstant NOTIFY changed)
  Q_PROPERTY(int durationFast READ durationFast NOTIFY changed)
  Q_PROPERTY(int durationBase READ durationBase NOTIFY changed)
  Q_PROPERTY(int durationDrawer READ durationDrawer NOTIFY changed)
  Q_PROPERTY(int durationSlow READ durationSlow NOTIFY changed)
  Q_PROPERTY(int durationExitFast READ durationExitFast NOTIFY changed)
  Q_PROPERTY(int durationExitBase READ durationExitBase NOTIFY changed)
  Q_PROPERTY(int durationExitDrawer READ durationExitDrawer NOTIFY changed)
  Q_PROPERTY(int durationExitSlow READ durationExitSlow NOTIFY changed)
  // 6 控制点 BezierSpline（末组必须 1,1）：入场 emphasized-decelerate，
  // 退场 emphasized-accelerate（调研 §1.2 / handoff §10.11）。
  Q_PROPERTY(QVariantList curveEnter READ curveEnter NOTIFY changed)
  Q_PROPERTY(QVariantList curveExit READ curveExit NOTIFY changed)

  // ---- radius / space ----
  Q_PROPERTY(int radiusSm READ radiusSm NOTIFY changed)
  Q_PROPERTY(int radiusMd READ radiusMd NOTIFY changed)
  Q_PROPERTY(int radiusLg READ radiusLg NOTIFY changed)
  Q_PROPERTY(int radiusPill READ radiusPill NOTIFY changed)
  Q_PROPERTY(int spaceXs READ spaceXs NOTIFY changed)
  Q_PROPERTY(int spaceSm READ spaceSm NOTIFY changed)
  Q_PROPERTY(int spaceMd READ spaceMd NOTIFY changed)
  Q_PROPERTY(int spaceLg READ spaceLg NOTIFY changed)
  Q_PROPERTY(int spaceXl READ spaceXl NOTIFY changed)
  Q_PROPERTY(int spaceXxl READ spaceXxl NOTIFY changed)

  // ---- type / control ----
  Q_PROPERTY(int fontMicro READ fontMicro NOTIFY changed)
  Q_PROPERTY(int fontCaption READ fontCaption NOTIFY changed)
  Q_PROPERTY(int fontBody READ fontBody NOTIFY changed)
  Q_PROPERTY(int fontSubtitle READ fontSubtitle NOTIFY changed)
  Q_PROPERTY(int fontTitle READ fontTitle NOTIFY changed)
  Q_PROPERTY(int fontDisplay READ fontDisplay NOTIFY changed)
  Q_PROPERTY(int controlHeight READ controlHeight NOTIFY changed)
  Q_PROPERTY(int controlHeightSm READ controlHeightSm NOTIFY changed)
  Q_PROPERTY(int controlHeightLg READ controlHeightLg NOTIFY changed)
  Q_PROPERTY(int controlIcon READ controlIcon NOTIFY changed)

  // ---- M5 语义/组件色（对照 trainflow-light.json 逐值；缺键回退基线）----
  Q_PROPERTY(QColor textDisabled READ textDisabled NOTIFY changed)
  Q_PROPERTY(QColor borderStrong READ borderStrong NOTIFY changed)
  Q_PROPERTY(QColor success READ success NOTIFY changed)
  Q_PROPERTY(QColor warning READ warning NOTIFY changed)
  Q_PROPERTY(QColor info READ info NOTIFY changed)
  Q_PROPERTY(QColor failure READ failure NOTIFY changed)
  Q_PROPERTY(QColor failureTint READ failureTint NOTIFY changed)
  Q_PROPERTY(QColor failureBorder READ failureBorder NOTIFY changed)
  Q_PROPERTY(QColor warningBadgeBg READ warningBadgeBg NOTIFY changed)
  Q_PROPERTY(QColor warningBadgeText READ warningBadgeText NOTIFY changed)
  Q_PROPERTY(QColor stageChip READ stageChip NOTIFY changed)
  Q_PROPERTY(QColor stageSelected READ stageSelected NOTIFY changed)
  // 暖黄 CTA 组（M5：每页唯一主按钮；品牌橙不作页头 CTA——规格 PROMPT 禁令）。
  Q_PROPERTY(QColor warm READ warm NOTIFY changed)
  Q_PROPERTY(QColor warmHover READ warmHover NOTIFY changed)
  Q_PROPERTY(QColor warmPressed READ warmPressed NOTIFY changed)
  Q_PROPERTY(QColor warmBorder READ warmBorder NOTIFY changed)
  Q_PROPERTY(QColor onWarm READ onWarm NOTIFY changed)
  // 覆盖式滚动条 + 焦点环 + 浮起面（M5 组件层用）。
  Q_PROPERTY(QColor scrollbar READ scrollbar NOTIFY changed)
  Q_PROPERTY(QColor scrollbarHover READ scrollbarHover NOTIFY changed)
  Q_PROPERTY(QColor focusRing READ focusRing NOTIFY changed)
  Q_PROPERTY(QColor elevated READ elevated NOTIFY changed)
  // 卡片阴影（GUIDE §7.1：rgba(28,36,50,28)、blur 28、offset (0,6)）；QML 侧用
  // 低透明矩形层近似（禁 MultiEffect/layer，渲染红线），参数随主题可调。
  Q_PROPERTY(QColor shadowColor READ shadowColor NOTIFY changed)
  Q_PROPERTY(int shadowBlur READ shadowBlur NOTIFY changed)
  Q_PROPERTY(int shadowDy READ shadowDy NOTIFY changed)
  // 无边框壳标题栏高（window.titlebar=40）。
  Q_PROPERTY(int titlebarHeight READ titlebarHeight NOTIFY changed)

 public:
  // themeFile 为空 = 白底橙色基线；构造期给出但读失败 = 同样回退基线（不抛，
  // 界面不因皮肤坏掉白屏）。诊断性失败报告走 reload()。
  explicit Theme(const QString& themeFile, QObject* parent = nullptr);

  // M4 B3 即时换肤：空路径恢复内置基线；文件不可读 / JSON 非对象 / palette 为空
  // 时返回 false、当前主题保持不动、error 给诊断；成功时先复位基线再覆盖 JSON
  // 字段并发 changed()。缺键回退基线的语义与构造路径一致。
  bool reload(const QString& themeFile, QString* error = nullptr);

  // M4.1-B 外观页「主题颜色选择」：运行时整组替换 accent 六值（accent/hover/pressed/
  // accentText/tint/onAccent），其余代币不动。accentChanged() 经合并器（连点色块不风暴）。
  void applyAccentSet(const QColor& accent, const QColor& hover, const QColor& pressed,
                      const QColor& accent_text, const QColor& tint,
                      const QColor& on_accent);

 signals:
  // 非 accent 代币被 reload 覆盖后发一次；QML 绑定（accent 组以外）整体重算。
  void changed();
  // accent 六值组（M4.1-B）：applyAccentSet / reload 覆盖 accent 后发（合并后一次）。
  void accentChanged();

 public:
  QColor bg() const { return bg_; }
  QColor surface() const { return surface_; }
  QColor surfaceAlt() const { return surface_alt_; }
  QColor border() const { return border_; }
  QColor text() const { return text_; }
  QColor textSecondary() const { return text_secondary_; }
  QColor accent() const { return accent_; }
  QColor accentHover() const { return accent_hover_; }
  QColor accentPressed() const { return accent_pressed_; }
  QColor accentText() const { return accent_text_; }
  QColor tint() const { return tint_; }
  QColor onAccent() const { return on_accent_; }
  QColor hover() const { return hover_; }
  QColor danger() const { return danger_; }
  QString name() const { return name_; }
  bool animationsEnabled() const { return animations_enabled_; }

  int durationInstant() const { return duration_instant_; }
  int durationFast() const { return duration_fast_; }
  int durationBase() const { return duration_base_; }
  int durationDrawer() const { return duration_drawer_; }
  int durationSlow() const { return duration_slow_; }
  int durationExitFast() const { return exit_fast_; }
  int durationExitBase() const { return exit_base_; }
  int durationExitDrawer() const { return exit_drawer_; }
  int durationExitSlow() const { return exit_slow_; }
  QVariantList curveEnter() const { return curve_enter_; }
  QVariantList curveExit() const { return curve_exit_; }

  int radiusSm() const { return radius_sm_; }
  int radiusMd() const { return radius_md_; }
  int radiusLg() const { return radius_lg_; }
  int radiusPill() const { return radius_pill_; }
  int spaceXs() const { return space_xs_; }
  int spaceSm() const { return space_sm_; }
  int spaceMd() const { return space_md_; }
  int spaceLg() const { return space_lg_; }
  int spaceXl() const { return space_xl_; }
  int spaceXxl() const { return space_xxl_; }

  int fontMicro() const { return font_micro_; }
  int fontCaption() const { return font_caption_; }
  int fontBody() const { return font_body_; }
  int fontSubtitle() const { return font_subtitle_; }
  int fontTitle() const { return font_title_; }
  int fontDisplay() const { return font_display_; }
  int controlHeight() const { return control_height_; }
  int controlHeightSm() const { return control_height_sm_; }
  int controlHeightLg() const { return control_height_lg_; }
  int controlIcon() const { return control_icon_; }

  QColor textDisabled() const { return text_disabled_; }
  QColor borderStrong() const { return border_strong_; }
  QColor success() const { return success_; }
  QColor warning() const { return warning_; }
  QColor info() const { return info_; }
  QColor failure() const { return failure_; }
  QColor failureTint() const { return failure_tint_; }
  QColor failureBorder() const { return failure_border_; }
  QColor warningBadgeBg() const { return warning_badge_bg_; }
  QColor warningBadgeText() const { return warning_badge_text_; }
  QColor stageChip() const { return stage_chip_; }
  QColor stageSelected() const { return stage_selected_; }
  QColor warm() const { return warm_; }
  QColor warmHover() const { return warm_hover_; }
  QColor warmPressed() const { return warm_pressed_; }
  QColor warmBorder() const { return warm_border_; }
  QColor onWarm() const { return on_warm_; }
  QColor scrollbar() const { return scrollbar_; }
  QColor scrollbarHover() const { return scrollbar_hover_; }
  QColor focusRing() const { return focus_ring_; }
  QColor elevated() const { return elevated_; }
  QColor shadowColor() const { return shadow_color_; }
  int shadowBlur() const { return shadow_blur_; }
  int shadowDy() const { return shadow_dy_; }
  int titlebarHeight() const { return titlebar_height_; }

 private:
  void resetToBaseline();
  bool parseAndApply(const QString& themeFile, QString* error);

  QColor bg_ = QColor("#ffffff");
  QColor surface_ = QColor("#ffffff");
  QColor surface_alt_ = QColor("#f6f7f9");
  QColor border_ = QColor("#e6e8ec");
  QColor text_ = QColor("#1e2329");
  QColor text_secondary_ = QColor("#6b7480");
  QColor accent_ = QColor("#ff7a1a");
  QColor accent_hover_ = QColor("#ff8f3d");
  QColor accent_pressed_ = QColor("#e56f16");
  QColor accent_text_ = QColor("#b55e1f");
  QColor tint_ = QColor("#fdf1e6");
  QColor on_accent_ = QColor("#ffffff");
  QColor hover_ = QColor("#fff4ec");
  QColor danger_ = QColor("#c0392b");
  QString name_ = QStringLiteral("baseline");
  bool animations_enabled_ = true;

  NotifyCoalescer* accent_coalescer_ = nullptr;

  int duration_instant_ = 0;
  int duration_fast_ = 120;
  int duration_base_ = 170;
  int duration_drawer_ = 220;
  int duration_slow_ = 300;
  int exit_fast_ = 84;    // 120 × 0.7
  int exit_base_ = 119;   // 170 × 0.7
  int exit_drawer_ = 154; // 220 × 0.7
  int exit_slow_ = 210;   // 300 × 0.7
  QVariantList curve_enter_ = {0.05, 0.7, 0.1, 1.0, 1.0, 1.0};
  QVariantList curve_exit_ = {0.3, 0.0, 0.8, 0.15, 1.0, 1.0};

  int radius_sm_ = 4;
  int radius_md_ = 8;
  int radius_lg_ = 10;
  int radius_pill_ = 999;
  int space_xs_ = 4;
  int space_sm_ = 8;
  int space_md_ = 12;
  int space_lg_ = 18;
  int space_xl_ = 24;
  int space_xxl_ = 32;

  int font_micro_ = 11;
  int font_caption_ = 12;
  int font_body_ = 14;
  int font_subtitle_ = 16;
  int font_title_ = 20;
  int font_display_ = 28;
  int control_height_ = 32;
  int control_height_sm_ = 27;
  int control_height_lg_ = 38;
  int control_icon_ = 16;

  QColor text_disabled_ = QColor("#a4aab4");
  QColor border_strong_ = QColor("#d4d8df");
  QColor success_ = QColor("#1a8047");
  QColor warning_ = QColor("#a86400");
  QColor info_ = QColor("#176f9e");
  QColor failure_ = QColor("#b4514a");
  QColor failure_tint_ = QColor("#fbedea");
  QColor failure_border_ = QColor("#e3bdb7");
  QColor warning_badge_bg_ = QColor("#f9e8dd");
  QColor warning_badge_text_ = QColor("#a04a16");
  QColor stage_chip_ = QColor("#f8e1cd");
  QColor stage_selected_ = QColor("#f2c9a6");
  QColor warm_ = QColor("#f5d39a");
  QColor warm_hover_ = QColor("#efc987");
  QColor warm_pressed_ = QColor("#e3b66e");
  QColor warm_border_ = QColor("#e4bc7c");
  QColor on_warm_ = QColor("#161821");
  QColor scrollbar_ = QColor("#d4d8df");
  QColor scrollbar_hover_ = QColor("#a4aab4");
  QColor focus_ring_ = QColor("#e77926");
  QColor elevated_ = QColor("#ffffff");
  QColor shadow_color_ = QColor("#1c2432");
  int shadow_blur_ = 28;
  int shadow_dy_ = 6;
  int titlebar_height_ = 40;
};

}  // namespace vocalis::app
