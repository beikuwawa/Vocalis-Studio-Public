#include "app/theme.h"

#include <QFile>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QJsonParseError>
#ifdef Q_OS_WIN
#include <windows.h>
#endif

namespace vocalis::app {
namespace {

QColor pick(const QJsonObject& palette, const char* key, const QColor& fallback) {
  const QJsonValue v = palette.value(QLatin1String(key));
  if (!v.isString()) return fallback;
  const QColor c(v.toString());
  return c.isValid() ? c : fallback;
}

int pickInt(const QJsonObject& group, const char* key, int fallback) {
  const QJsonValue v = group.value(QLatin1String(key));
  return v.isDouble() ? static_cast<int>(v.toDouble()) : fallback;
}

// 暗色面（判据同 QColor::lightness 的中点）。
bool is_dark_surface(const QColor& surface) { return surface.lightness() < 128; }

// 暗色主题不能用浅色 tint：取 surface×0.82 + accent×0.18 的暗底，
// 让 theme.text 仍是「浅字压深底」。
QColor dark_tint(const QColor& surface, const QColor& accent) {
  auto mix = [](int s, int a) { return (s * 82 + a * 18) / 100; };
  return QColor(mix(surface.red(), accent.red()), mix(surface.green(), accent.green()),
                mix(surface.blue(), accent.blue()));
}

// 换强调色时把「带色相的主题色」整族转色相：饱和度与明度原样保留，所以对比关系
// 不动，只有色相跟着走（Material 的 tonal spot / color-cast 同一套路）。
// 纯灰（S<3%）与语义状态色（成功/警告/失败/危险）不参与——后者必须保持自己的含义。
QColor hue_cast(const QColor& base, const QColor& accent) {
  if (!base.isValid() || !accent.isValid()) return base;
  // Qt 6.7 的 QColor 没有 hslLightness()/setHueF()：走 getHslF + fromHslF，
  // 取 accent 的色相、配 base 自己的饱和度与明度重组（对比关系原样保留）。
  float bh = 0, bs = 0, bl = 0, ba = 1;
  float ah = 0, as = 0, al = 0, aa = 1;
  base.getHslF(&bh, &bs, &bl, &ba);
  accent.getHslF(&ah, &as, &al, &aa);
  if (bs < 0.03f || as < 0.03f) return base;   // 纯灰与无彩色强调不参与
  return QColor::fromHslF(ah, bs, bl, ba);
}

// 6 控制点曲线；末组强制 1,1（Qt BezierSpline 要求，写错会在动画里静默退化）。
QVariantList pickCurve(const QJsonObject& group, const char* key, const QVariantList& fallback) {
  const QJsonValue v = group.value(QLatin1String(key));
  if (!v.isArray()) return fallback;
  const QJsonArray array = v.toArray();
  if (array.size() != 6) return fallback;
  QVariantList out;
  out.reserve(6);
  for (const QJsonValue& item : array) {
    if (!item.isDouble()) return fallback;
    out.append(item.toDouble());
  }
  if (out.at(4).toDouble() != 1.0 || out.at(5).toDouble() != 1.0) out = fallback;
  return out;
}

}  // namespace

Theme::Theme(const QString& themeFile, QObject* parent) : QObject(parent) {
#ifdef Q_OS_WIN
  // Same read-only preference as voicepack_ui/motion.py. No system setting is
  // changed. New native-style transitions can become instantaneous at startup.
  BOOL enabled = TRUE;
  if (SystemParametersInfoW(SPI_GETCLIENTAREAANIMATION, 0, &enabled, 0))
    animations_enabled_ = enabled != FALSE;
#endif
  accent_coalescer_ = new NotifyCoalescer(this);
  connect(accent_coalescer_, &NotifyCoalescer::fire, this, [this](int flags) {
    if (flags & NotifyCoalescer::Accent) emit accentChanged();
  });
  resetToBaseline();
  if (!themeFile.isEmpty()) {
    // 构造路径保持 M1 语义：文件坏了静默回基线（不抛、不报错出口）；
    // 需要诊断的换肤路径走 reload()。
    QString error;
    parseAndApply(themeFile, &error);
  }
}

void Theme::resetToBaseline() {
  name_ = QStringLiteral("baseline");
  bg_ = QColor("#faf9f6");
  surface_ = QColor("#ffffff");
  surface_alt_ = QColor("#f5f3f0");
  border_ = QColor("#e7e2db");
  text_ = QColor("#1e2329");
  text_secondary_ = QColor("#6b7480");
  accent_ = QColor("#ff7a1a");
  accent_hover_ = QColor("#ff8f3d");
  accent_pressed_ = QColor("#e56f16");
  accent_text_ = QColor("#8e4217");
  tint_ = QColor("#fdf1e6");
  on_accent_ = QColor("#2a1608");
  hover_ = QColor("#fff4ec");
  danger_ = QColor("#c0392b");

  duration_instant_ = 0;
  duration_fast_ = 120;
  duration_base_ = 170;
  duration_drawer_ = 220;
  duration_slow_ = 300;
  exit_fast_ = 84;    // 120 × 0.7
  exit_base_ = 119;   // 170 × 0.7
  exit_drawer_ = 154; // 220 × 0.7
  exit_slow_ = 210;   // 300 × 0.7
  curve_enter_ = {0.05, 0.7, 0.1, 1.0, 1.0, 1.0};
  curve_exit_ = {0.3, 0.0, 0.8, 0.15, 1.0, 1.0};

  radius_sm_ = 4;
  radius_md_ = 8;
  radius_lg_ = 10;
  radius_pill_ = 999;
  space_xs_ = 4;
  space_sm_ = 8;
  space_md_ = 12;
  space_lg_ = 18;
  space_xl_ = 24;
  space_xxl_ = 32;

  font_micro_ = 11;
  font_caption_ = 12;
  font_body_ = 14;
  font_subtitle_ = 16;
  font_title_ = 21;
  font_display_ = 26;
  control_height_ = 32;
  control_height_sm_ = 27;
  control_height_lg_ = 38;
  control_icon_ = 16;

  // M5 语义/组件色基线 = trainflow-light 契约值（M5 旗舰主题；缺键回退口径）。
  text_disabled_ = QColor("#a4aab4");
  border_strong_ = QColor("#d4d8df");
  success_ = QColor("#1a8047");
  warning_ = QColor("#a86400");
  info_ = QColor("#176f9e");
  failure_ = QColor("#b4514a");
  failure_tint_ = QColor("#fbedea");
  failure_border_ = QColor("#e3bdb7");
  warning_badge_bg_ = QColor("#f9e8dd");
  warning_badge_text_ = QColor("#a04a16");
  stage_chip_ = QColor("#f8e1cd");
  stage_selected_ = QColor("#f2c9a6");
  warm_ = QColor("#f5d39a");
  warm_hover_ = QColor("#efc987");
  warm_pressed_ = QColor("#e3b66e");
  warm_border_ = QColor("#e4bc7c");
  on_warm_ = QColor("#161821");
  scrollbar_ = QColor("#d4d8df");
  scrollbar_hover_ = QColor("#a4aab4");
  focus_ring_ = QColor("#e77926");
  elevated_ = QColor("#ffffff");
  // 不透明 RGB：强度由 ListCard 的分层 opacity 控制。8 位值会被 QColor 当作
  // #AARRGGBB（通道错位/暗色 alpha=0），不要在这里写 #RRGGBBAA。
  shadow_color_ = QColor("#1c2432");
  shadow_blur_ = 28;
  shadow_dy_ = 6;
  titlebar_height_ = 40;
}

bool Theme::reload(const QString& themeFile, QString* error) {
  if (themeFile.isEmpty()) {
    resetToBaseline();
    emit changed();
    return true;
  }
  if (!parseAndApply(themeFile, error)) {
    // 失败路径当前主题不动：parseAndApply 只在校验全过后才覆盖字段。
    return false;
  }
  emit changed();
  emit accentChanged();
  return true;
}

bool Theme::parseAndApply(const QString& themeFile, QString* error) {
  QFile f(themeFile);
  if (!f.open(QIODevice::ReadOnly)) {
    if (error) *error = QStringLiteral("cannot open theme file: %1").arg(themeFile);
    return false;
  }
  QJsonParseError parse_error{};
  const QJsonDocument doc = QJsonDocument::fromJson(f.readAll(), &parse_error);
  if (parse_error.error != QJsonParseError::NoError || !doc.isObject()) {
    if (error) {
      *error = QStringLiteral("theme JSON is not an object: %1 (%2)")
                   .arg(themeFile, parse_error.errorString());
    }
    return false;
  }
  const QJsonObject root = doc.object();
  const QJsonObject palette = root.value(QLatin1String("palette")).toObject();
  if (palette.isEmpty()) {
    if (error) *error = QStringLiteral("theme palette missing or empty: %1").arg(themeFile);
    return false;
  }

  // 校验全过后才动字段：先复位基线（缺键回退基线），再覆盖 JSON 给出的键。
  resetToBaseline();
  name_ = root.value(QLatin1String("name")).toString(name_);
  bg_ = pick(palette, "bg", bg_);
  surface_ = pick(palette, "surface", surface_);
  surface_alt_ = pick(palette, "surface_alt", surface_alt_);
  border_ = pick(palette, "border", border_);
  text_ = pick(palette, "text", text_);
  text_secondary_ = pick(palette, "text_secondary", text_secondary_);
  accent_ = pick(palette, "primary", accent_);
  accent_hover_ = pick(palette, "primary_hover", accent_hover_);
  accent_pressed_ = pick(palette, "primary_pressed", accent_pressed_);
  on_accent_ = pick(palette, "on_primary", on_accent_);
  hover_ = pick(palette, "selection", hover_);
  danger_ = pick(palette, "error", danger_);

  // ---- M5 语义/组件色（缺键回退基线；trainflow-light 全键命中规格契约值）----
  text_disabled_ = pick(palette, "text_disabled", text_disabled_);
  border_strong_ = pick(palette, "border_strong", border_strong_);
  success_ = pick(palette, "success", success_);
  warning_ = pick(palette, "warning", warning_);
  info_ = pick(palette, "info", info_);
  failure_ = pick(palette, "failure", failure_);
  failure_tint_ = pick(palette, "failure_tint", failure_tint_);
  failure_border_ = pick(palette, "failure_border", failure_border_);
  warning_badge_bg_ = pick(palette, "warning_badge_bg", warning_badge_bg_);
  warning_badge_text_ = pick(palette, "warning_badge_text", warning_badge_text_);
  stage_chip_ = pick(palette, "stage_chip", stage_chip_);
  stage_selected_ = pick(palette, "stage_selected", stage_selected_);
  warm_ = pick(palette, "primary_warm", warm_);
  warm_hover_ = pick(palette, "primary_warm_hover", warm_hover_);
  warm_pressed_ = pick(palette, "primary_warm_pressed", warm_pressed_);
  warm_border_ = pick(palette, "primary_warm_border", warm_border_);
  on_warm_ = pick(palette, "primary_warm_text", pick(palette, "on_primary", on_warm_));
  scrollbar_ = pick(palette, "scrollbar", scrollbar_);
  scrollbar_hover_ = pick(palette, "scrollbar_hover", scrollbar_hover_);
  focus_ring_ = pick(palette, "focus_ring", focus_ring_);
  elevated_ = pick(palette, "elevated", elevated_);
  shadow_color_ = pick(palette, "shadow_color", shadow_color_);
  shadow_blur_ = pickInt(palette, "shadow_blur", shadow_blur_);
  shadow_dy_ = pickInt(palette, "shadow_dy", shadow_dy_);
  // M4.1 起 accent_text/tint 由外观页色块组管理（索引>0 时启动覆盖）；索引 0
  //（默认态）下主题自带值生效——trainflow-light 的 accent/accent_tint 即规格值。
  accent_text_ = pick(palette, "accent_text", pick(palette, "accent", accent_text_));
  tint_ = pick(palette, "accent_tint", tint_);
  // 缺 accent_tint 的暗色主题：从主题强调色派生暗底，避免浅色 tint 配浅色字。
  if (!palette.contains(QLatin1String("accent_tint")) && is_dark_surface(surface_)) {
    tint_ = dark_tint(surface_, accent_text_);
  }

  // ---- window 节（M5 壳）：titlebar 高 ----
  const QJsonObject window = root.value(QLatin1String("window")).toObject();
  if (!window.isEmpty()) {
    titlebar_height_ = pickInt(window, "titlebar", titlebar_height_);
  }

  // ---- motion：fast/base/drawer/slow 四档；退场默认 ×0.7，皮肤可用 *_exit 覆盖 ----
  const QJsonObject motion = root.value(QLatin1String("motion")).toObject();
  if (!motion.isEmpty()) {
    duration_instant_ = pickInt(motion, "instant", duration_instant_);
    duration_fast_ = pickInt(motion, "fast", duration_fast_);
    duration_base_ = pickInt(motion, "base", duration_base_);
    duration_drawer_ = pickInt(motion, "drawer", duration_drawer_);
    duration_slow_ = pickInt(motion, "slow", duration_slow_);
    exit_fast_ = pickInt(motion, "fast_exit", duration_fast_ * 7 / 10);
    exit_base_ = pickInt(motion, "base_exit", duration_base_ * 7 / 10);
    exit_drawer_ = pickInt(motion, "drawer_exit", duration_drawer_ * 7 / 10);
    exit_slow_ = pickInt(motion, "slow_exit", duration_slow_ * 7 / 10);
    curve_enter_ = pickCurve(motion, "curve_enter", curve_enter_);
    curve_exit_ = pickCurve(motion, "curve_exit", curve_exit_);
  }
  // 频繁交互上限 200ms（KDE 口径）：fast/base 超过即夹到 200，避免皮肤把节奏拖垮。
  if (duration_fast_ > 200) duration_fast_ = 200;
  if (duration_base_ > 200) duration_base_ = 200;

  const QJsonObject radius = root.value(QLatin1String("radius")).toObject();
  if (!radius.isEmpty()) {
    radius_sm_ = pickInt(radius, "sm", radius_sm_);
    radius_md_ = pickInt(radius, "md", radius_md_);
    radius_lg_ = pickInt(radius, "lg", radius_lg_);
    radius_pill_ = pickInt(radius, "pill", radius_pill_);
  }

  const QJsonObject space = root.value(QLatin1String("space")).toObject();
  if (!space.isEmpty()) {
    space_xs_ = pickInt(space, "xs", space_xs_);
    space_sm_ = pickInt(space, "sm", space_sm_);
    space_md_ = pickInt(space, "md", space_md_);
    space_lg_ = pickInt(space, "lg", space_lg_);
    space_xl_ = pickInt(space, "xl", space_xl_);
    space_xxl_ = pickInt(space, "xxl", space_xxl_);
  }

  const QJsonObject type = root.value(QLatin1String("type")).toObject();
  const QJsonObject sizes = type.value(QLatin1String("sizes")).toObject();
  if (!sizes.isEmpty()) {
    font_micro_ = pickInt(sizes, "micro", font_micro_);
    font_caption_ = pickInt(sizes, "caption", font_caption_);
    font_body_ = pickInt(sizes, "body", font_body_);
    font_subtitle_ = pickInt(sizes, "subtitle", font_subtitle_);
    font_title_ = pickInt(sizes, "title", font_title_);
    font_display_ = pickInt(sizes, "display", font_display_);
  }

  const QJsonObject control = root.value(QLatin1String("control")).toObject();
  if (!control.isEmpty()) {
    control_height_ = pickInt(control, "height", control_height_);
    control_height_sm_ = pickInt(control, "height_sm", control_height_sm_);
    control_height_lg_ = pickInt(control, "height_lg", control_height_lg_);
    control_icon_ = pickInt(control, "icon", control_icon_);
  }
  return true;
}

void Theme::applyAccentSet(const QColor& accent, const QColor& hover, const QColor& pressed,
                           const QColor& accent_text, const QColor& tint,
                           const QColor& on_accent) {
  accent_ = accent;
  accent_hover_ = hover;
  accent_pressed_ = pressed;
  // 外观页的浅色 tint / 深色 accent_text 只适用于浅色面；暗色面按强调色派生
  // 暗底，并让强调文字用强调色本身（与 theme.text 同侧，避免奶油底+浅字）。
  if (is_dark_surface(surface_)) {
    accent_text_ = accent;
    tint_ = dark_tint(surface_, accent);
  } else {
    accent_text_ = accent_text;
    tint_ = tint;
  }
  on_accent_ = on_accent;
  // 整套带色相的主题色都跟着强调色走：主题 JSON 里的洗底/徽标/描边/滚动条是按默认
  // 强调色调好的橙，只换六值的话用户选紫后「列表悬停底、V 徽标、按钮描边、焦点环」
  // 仍是橙（2026-11-03 用户实测截图指出的就是这个）。色相换成强调色、S/L 原样保留，
  // 对比关系不动；语义状态色（成功/警告/失败/危险）与墨色 text 系不参与。
  bg_ = hue_cast(bg_, accent);
  surface_ = hue_cast(surface_, accent);
  surface_alt_ = hue_cast(surface_alt_, accent);
  elevated_ = hue_cast(elevated_, accent);
  border_ = hue_cast(border_, accent);
  border_strong_ = hue_cast(border_strong_, accent);
  hover_ = hue_cast(hover_, accent);
  stage_chip_ = hue_cast(stage_chip_, accent);
  stage_selected_ = hue_cast(stage_selected_, accent);
  scrollbar_ = hue_cast(scrollbar_, accent);
  scrollbar_hover_ = hue_cast(scrollbar_hover_, accent);
  focus_ring_ = accent;
  if (!accent_coalescer_) {
    accent_coalescer_ = new NotifyCoalescer(this);
  }
  accent_coalescer_->request(NotifyCoalescer::Accent);
  // 上面那批色相族属性的 NOTIFY 是 changed（不是 accentChanged），不发它们界面不会重绑。
  // 外观钩子按 accent 值做幂等守卫，这里同步发 changed 不会形成回贴死循环。
  emit changed();
}

}  // namespace vocalis::app
