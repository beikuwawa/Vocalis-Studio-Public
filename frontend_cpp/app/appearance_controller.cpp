#include "app/appearance_controller.h"

#include <QHash>
#include <QSettings>

#include "app/i18n_catalog.h"
#include "app/theme_persistence.h"

namespace vocalis::app {
namespace {

// ---- 选项表（值域 ↔ i18n 键）。值域 = QSettings 持久化值，只增不改 ----
// 来源：settings_preview.html AP_DATA（页面 FX 参数表在 page_fx_controller.cpp）。
constexpr int kFieldCount = 7;
struct FieldSpec {
  const char* persist_key;
  const char* label_key;
  QList<AppearanceOptionSpec> options;
};

const QList<AppearanceOptionSpec> kPageTransitionOptions = {
    {AppearanceController::Fade, "appearance.value.fade"},
    {AppearanceController::Curtain, "appearance.value.curtain"},
    {AppearanceController::Blinds, "appearance.value.blinds"},
    {AppearanceController::Doors, "appearance.value.doors"},
    {AppearanceController::Iris, "appearance.value.iris"},
    {AppearanceController::Scan, "appearance.value.scan"},
    {AppearanceController::Glitch, "appearance.value.glitch"},
    {AppearanceController::Shards, "appearance.value.shards"},
    {AppearanceController::Mosaic, "appearance.value.mosaic"},
    {AppearanceController::Bloom, "appearance.value.bloom"},
    {AppearanceController::Split, "appearance.value.split"},
    {AppearanceController::Random, "appearance.value.random"},
};

const QList<AppearanceOptionSpec> kOptionAnimationOptions = {
    {AppearanceController::Jelly, "appearance.value.jelly"},
    {AppearanceController::Ink, "appearance.value.ink"},
};

const QList<AppearanceOptionSpec> kMainTabOptions = {
    {AppearanceController::Elastic, "appearance.value.elastic"},
    {AppearanceController::Sweep, "appearance.value.sweep"},
    {AppearanceController::Ripple, "appearance.value.ripple"},
};

const QList<AppearanceOptionSpec> kButtonFxOptions = {
    {AppearanceController::OutlineGrow, "appearance.value.outline_grow"},
    {AppearanceController::FourLine, "appearance.value.four_line"},
    {AppearanceController::CircleFill, "appearance.value.circle_fill"},
    {AppearanceController::SweepFill, "appearance.value.sweep_fill"},
};

const QList<AppearanceOptionSpec> kInnerSwapOptions = {
    {AppearanceController::Slide, "appearance.value.slide"},
    {AppearanceController::Push, "appearance.value.push"},
    {AppearanceController::SwapFade, "appearance.value.swap_fade"},
    {AppearanceController::Flip, "appearance.value.flip"},
    {AppearanceController::Wipe, "appearance.value.wipe"},
    {AppearanceController::Stack, "appearance.value.stack"},
};

const QList<AppearanceOptionSpec> kDropdownFxOptions = {
    {AppearanceController::DdScale, "appearance.value.scale"},
    {AppearanceController::DdStagger, "appearance.value.stagger"},
    {AppearanceController::DdSpring, "appearance.value.spring"},
};

const QList<AppearanceOptionSpec> kFpsCapOptions = {
    {AppearanceController::FpsOff, "appearance.value.fps_off"},
    {AppearanceController::Fps60, "appearance.value.fps_60"},
    {AppearanceController::Fps120, "appearance.value.fps_120"},
};

// 字段表：持久化键 + 标签键 + 选项表。
const QList<FieldSpec> kFieldSpecs = {
    {"appearance/page_transition", "appearance.field.page_transition", kPageTransitionOptions},
    {"appearance/option_animation", "appearance.field.option_animation", kOptionAnimationOptions},
    {"appearance/main_tab", "appearance.field.main_tab", kMainTabOptions},
    {"appearance/button_fx", "appearance.field.button_fx", kButtonFxOptions},
    {"appearance/inner_swap", "appearance.field.inner_swap", kInnerSwapOptions},
    {"appearance/dropdown_fx", "appearance.field.dropdown_fx", kDropdownFxOptions},
    {"appearance/fps_cap", "appearance.field.fps_cap", kFpsCapOptions},
};

// 8 圆色块（8 套实色强调色）——AP_DOTS 表逐值照搬。
struct AccentSpec {
  int set_index;
  const char* label_key;
  QColor accent, hover, pressed, accent_text, tint, on_accent;
};

const QList<AccentSpec> kAccentSets = {
    {0, "appearance.accent.warm_orange",
     QColor("#E77926"), QColor("#D66C20"), QColor("#C7651E"), QColor("#A95A1B"), QColor("#FDF1E6"), QColor("#FFFFFF")},
    {1, "appearance.accent.sunny_blue",
     QColor("#3E9BD4"), QColor("#3489BD"), QColor("#2F7DAD"), QColor("#2B6E9E"), QColor("#E3F1FB"), QColor("#FFFFFF")},
    {2, "appearance.accent.coral",
     QColor("#E4675C"), QColor("#CE5B51"), QColor("#BD5249"), QColor("#B84F45"), QColor("#FBE9E6"), QColor("#FFFFFF")},
    {3, "appearance.accent.amber",
     QColor("#E09A1C"), QColor("#CB8B19"), QColor("#B87E17"), QColor("#A8731A"), QColor("#FBEFD7"), QColor("#FFFFFF")},
    {4, "appearance.accent.wine_red",
     QColor("#A75B6C"), QColor("#965061"), QColor("#874857"), QColor("#8F4A5A"), QColor("#F8E7EA"), QColor("#FFFFFF")},
    {5, "appearance.accent.violet",
     QColor("#8D6ADF"), QColor("#7F5DCB"), QColor("#7354BA"), QColor("#6F4CC0"), QColor("#F0E9FC"), QColor("#FFFFFF")},
    {6, "appearance.accent.navy",
     QColor("#E6F1FB"), QColor("#D6E5F2"), QColor("#C2D4E4"), QColor("#E6F1FB"), QColor("#1C2C39"), QColor("#0E1922")},
    {7, "appearance.accent.teal",
     QColor("#1F9D8F"), QColor("#1A8B7F"), QColor("#177A70"), QColor("#177A70"), QColor("#E3F5F2"), QColor("#FFFFFF")},
};

}  // namespace

// ==== AppearanceOptionModel ====
AppearanceOptionModel::AppearanceOptionModel(QObject* parent) : QAbstractListModel(parent) {}

int AppearanceOptionModel::rowCount(const QModelIndex& parent) const {
  return parent.isValid() ? 0 : labels_.size();
}

QVariant AppearanceOptionModel::data(const QModelIndex& index, int role) const {
  if (!index.isValid() || index.row() < 0 || index.row() >= labels_.size()) return {};
  const int row = index.row();
  if (role == LabelRole) return labels_.at(row);
  if (role == ValueRole) return values_.at(row);
  return {};
}

QHash<int, QByteArray> AppearanceOptionModel::roleNames() const {
  return {{LabelRole, "label"}, {ValueRole, "value"}};
}

void AppearanceOptionModel::resetOptions(QStringList labels, QList<int> values) {
  beginResetModel();
  labels_ = std::move(labels);
  values_ = std::move(values);
  endResetModel();
  emit countChanged();
  emit labelsChanged();
}

// ==== AccentDotsModel ====
AccentDotsModel::AccentDotsModel(QObject* parent) : QAbstractListModel(parent) {}

int AccentDotsModel::rowCount(const QModelIndex& parent) const {
  return parent.isValid() ? 0 : kAccentSets.size();
}

QVariant AccentDotsModel::data(const QModelIndex& index, int role) const {
  const int row = index.row();
  if (row < 0 || row >= kAccentSets.size()) return {};
  if (role == ColorRole) return kAccentSets[row].accent;
  if (role == LabelRole) return labels_.value(row);
  if (role == SelectedRole) return row == selected_;
  return {};
}

QHash<int, QByteArray> AccentDotsModel::roleNames() const {
  // 颜色角色名 dotColor：避开 delegate（Rectangle）自身 color 属性。
  return {
      {ColorRole, "dotColor"}, {LabelRole, "label"}, {SelectedRole, "selected"}};
}

void AccentDotsModel::refreshSelection(int selected) {
  if (selected == selected_) return;
  selected_ = selected;
  emit dataChanged(index(0), index(rowCount() - 1), {SelectedRole});
}

void AccentDotsModel::retranslate(const QStringList& labels) {
  labels_ = labels;
  if (!labels_.isEmpty()) {
    emit dataChanged(index(0), index(labels_.size() - 1), {LabelRole});
  }
}

// ==== AppearanceController ====
AppearanceController::AppearanceController(Theme* theme, I18nCatalog* i18n, QObject* parent)
    : QObject(parent), theme_(theme), i18n_(i18n) {
  page_transition_options_ = new AppearanceOptionModel(this);
  option_animation_options_ = new AppearanceOptionModel(this);
  main_tab_options_ = new AppearanceOptionModel(this);
  button_fx_options_ = new AppearanceOptionModel(this);
  inner_swap_options_ = new AppearanceOptionModel(this);
  dropdown_fx_options_ = new AppearanceOptionModel(this);
  fps_cap_options_ = new AppearanceOptionModel(this);
  accent_dots_ = new AccentDotsModel(this);
  loadPersisted();
  rebuildModels();
  if (i18n_) {
    connect(i18n_, &I18nCatalog::languageChanged, this, [this] {
      rebuildModels();
      // 选项表重建只换模型数据；值/字段标题绑定的是 valuesChanged。
      // 不发它，SettingsOverlay 的 NOTIFY 绑定不会重算（切语言后仍是旧文案）。
      emit valuesChanged();
    });
  }
  // accent 启动恢复：持久化索引 → Theme 六值（基线暖橙 = 第 0 套，恢复第 0 套时
  // 值相同不切换）。越界索引回 0（暖橙基线），与 loadPersisted 的防御一致；
  // 上界含第 8 套 teal（索引 7）——写成 < 7 会把 teal 的恢复丢掉。
  if (theme_ && accent_index_ > 0 && accent_index_ < 8) {
    applyAccentToTheme();
  }
  // 换肤防覆盖：主题 reload 会把 accent 六值重置回主题 JSON 的基线（用户实测：
  // 选了紫、一切肤就变回橙）。accent_index_ > 0 时在每次换肤后重贴强调色套；
  // 颜色没变就跳过，避免 applyAccentSet → changed → 重贴的死循环。
  if (theme_) {
    connect(theme_, &Theme::changed, this, [this] {
      if (accent_index_ <= 0 || accent_index_ >= 8) return;
      const AccentSpec& spec = kAccentSets[accent_index_];
      // 只比 accent：hover/stageChip/… 现在由 applyAccentSet 从 accent 派生，
      // 再拿它跟 spec.hover（强调色悬停档）比就永远不相等，守卫形同虚设。
      if (theme_->accent() == spec.accent) return;
      applyAccentToTheme();
    });
  }
}

void AppearanceController::loadPersisted() {
  const QSettings settings = theme_persistence::makeSettings();
  const auto read = [&settings](const char* key, int fallback, int max) {
    bool ok = false;
    const int value = settings.value(QLatin1String(key), fallback).toInt(&ok);
    return ok && value >= 0 && value <= max ? value : fallback;
  };
  // New profiles follow the approved motion reference; explicit saved choices remain authoritative.
  page_transition_ = read("appearance/page_transition", Fade, Random);
  option_animation_ = read("appearance/option_animation", Jelly, Ink);
  main_tab_ = read("appearance/main_tab", Elastic, Ripple);
  button_fx_ = read("appearance/button_fx", CircleFill, SweepFill);
  inner_swap_ = read("appearance/inner_swap", SwapFade, Stack);
  dropdown_fx_ = read("appearance/dropdown_fx", DdScale, DdSpring);
  fps_cap_ = read("appearance/fps_cap", FpsOff, Fps120);
  bool accent_ok = false;
  const int accent = settings.value(QLatin1String("appearance/accent"), 0).toInt(&accent_ok);
  accent_index_ = accent_ok && accent >= 0 && accent < 8 ? accent : 0;
}

void AppearanceController::rebuildModels() {
  for (int field = 0; field < kFieldCount; ++field) {
    AppearanceOptionModel* model = nullptr;
    const FieldSpec& spec = kFieldSpecs[field];
    switch (field) {
      case 0: model = page_transition_options_; break;
      case 1: model = option_animation_options_; break;
      case 2: model = main_tab_options_; break;
      case 3: model = button_fx_options_; break;
      case 4: model = inner_swap_options_; break;
      case 5: model = dropdown_fx_options_; break;
      case 6: model = fps_cap_options_; break;
    }
    QStringList labels;
    QList<int> values;
    for (const AppearanceOptionSpec& option : spec.options) {
      labels << (i18n_ ? i18n_->text(QLatin1String(option.key)) : QLatin1String(option.key));
      values << option.value;
    }
    model->resetOptions(labels, values);
  }
  QStringList accent_labels;
  for (const AccentSpec& set : kAccentSets) {
    accent_labels << (i18n_ ? i18n_->text(QLatin1String(set.label_key))
                            : QLatin1String(set.label_key));
  }
  accent_dots_->retranslate(accent_labels);
  accent_dots_->refreshSelection(accent_index_);
}

QString AppearanceController::labelFor(int field, int value) const {
  const FieldSpec& spec = kFieldSpecs[field];
  for (const AppearanceOptionSpec& option : spec.options) {
    if (option.value == value) {
      return i18n_ ? i18n_->text(QLatin1String(option.key)) : QLatin1String(option.key);
    }
  }
  return {};
}

void AppearanceController::persist(const char* key, int value) {
  theme_persistence::makeSettings().setValue(QLatin1String(key), value);
}

// ==== setters：越界 no-op，合法值即存即生效 ====
void AppearanceController::setPageTransition(int value) {
  if (value < Fade || value > Random || value == page_transition_) return;
  page_transition_ = value;
  persist("appearance/page_transition", value);
  emit valuesChanged();
}

void AppearanceController::setOptionAnimation(int value) {
  if (value < Jelly || value > Ink || value == option_animation_) return;
  option_animation_ = value;
  persist("appearance/option_animation", value);
  emit valuesChanged();
}

void AppearanceController::setMainTab(int value) {
  if (value < Elastic || value > Ripple || value == main_tab_) return;
  main_tab_ = value;
  persist("appearance/main_tab", value);
  emit valuesChanged();
}

void AppearanceController::setButtonFx(int value) {
  if (value < OutlineGrow || value > SweepFill || value == button_fx_) return;
  button_fx_ = value;
  persist("appearance/button_fx", value);
  emit valuesChanged();
}

void AppearanceController::setInnerSwap(int value) {
  if (value < Slide || value > Stack || value == inner_swap_) return;
  inner_swap_ = value;
  persist("appearance/inner_swap", value);
  emit valuesChanged();
}

void AppearanceController::setDropdownFx(int value) {
  if (value < DdScale || value > DdSpring || value == dropdown_fx_) return;
  dropdown_fx_ = value;
  persist("appearance/dropdown_fx", value);
  emit valuesChanged();
}

void AppearanceController::setFpsCap(int value) {
  if (value < FpsOff || value > Fps120 || value == fps_cap_) return;
  // F（handoff 已登记）：帧数控制只存储不接线（机制已裁决放弃），GUI 无「暂不可用」文案。
  fps_cap_ = value;
  persist("appearance/fps_cap", value);
  emit valuesChanged();
}

void AppearanceController::setAccentIndex(int value) {
  // 8 套实色，越界 no-op。
  if (value < 0 || value >= 8 || value == accent_index_) return;
  accent_index_ = value;
  persist("appearance/accent", value);
  applyAccentToTheme();
  accent_dots_->refreshSelection(value);
  emit accentIndexChanged();
}

void AppearanceController::applyAccentToTheme() {
  if (!theme_) return;
  const AccentSpec& spec = kAccentSets[accent_index_];
  theme_->applyAccentSet(spec.accent, spec.hover, spec.pressed, spec.accent_text, spec.tint,
                         spec.on_accent);
}

// ==== 显示名投影 ====
QString AppearanceController::pageTransitionLabel() const {
  return labelFor(0, page_transition_);
}
QString AppearanceController::optionAnimationLabel() const {
  return labelFor(1, option_animation_);
}
QString AppearanceController::mainTabLabel() const { return labelFor(2, main_tab_); }
QString AppearanceController::buttonFxLabel() const { return labelFor(3, button_fx_); }
QString AppearanceController::innerSwapLabel() const { return labelFor(4, inner_swap_); }
QString AppearanceController::dropdownFxLabel() const { return labelFor(5, dropdown_fx_); }
QString AppearanceController::fpsCapLabel() const { return labelFor(6, fps_cap_); }

// 字段标题（kFieldSpecs label_key 投影）。
QString AppearanceController::fieldLabel(int field) const {
  if (field < 0 || field >= kFieldCount) return {};
  return i18n_ ? i18n_->text(QLatin1String(kFieldSpecs[field].label_key))
               : QLatin1String(kFieldSpecs[field].label_key);
}
QString AppearanceController::fieldPageTransition() const { return fieldLabel(0); }
QString AppearanceController::fieldOptionAnimation() const { return fieldLabel(1); }
QString AppearanceController::fieldMainTab() const { return fieldLabel(2); }
QString AppearanceController::fieldButtonFx() const { return fieldLabel(3); }
QString AppearanceController::fieldInnerSwap() const { return fieldLabel(4); }
QString AppearanceController::fieldDropdownFx() const { return fieldLabel(5); }
QString AppearanceController::fieldFpsCap() const { return fieldLabel(6); }

// ---- 选择弹窗分派（fieldKind 0..6）----
AppearanceOptionModel* AppearanceController::optionModelAt(int field) {
  switch (field) {
    case 0: return page_transition_options_;
    case 1: return option_animation_options_;
    case 2: return main_tab_options_;
    case 3: return button_fx_options_;
    case 4: return inner_swap_options_;
    case 5: return dropdown_fx_options_;
    case 6: return fps_cap_options_;
  }
  return nullptr;
}

int AppearanceController::fieldValueAt(int field) const {
  switch (field) {
    case 0: return page_transition_;
    case 1: return option_animation_;
    case 2: return main_tab_;
    case 3: return button_fx_;
    case 4: return inner_swap_;
    case 5: return dropdown_fx_;
    case 6: return fps_cap_;
  }
  return 0;
}

void AppearanceController::applyField(int field, int value) {
  switch (field) {
    case 0: setPageTransition(value); break;
    case 1: setOptionAnimation(value); break;
    case 2: setMainTab(value); break;
    case 3: setButtonFx(value); break;
    case 4: setInnerSwap(value); break;
    case 5: setDropdownFx(value); break;
    case 6: setFpsCap(value); break;
  }
}

void AppearanceController::setActiveField(int value) {
  // 只认 -1 和有效字段索引；越界一律当关闭，避免 QML 传错值把弹窗卡成
  // 「永远打不开」——这里宁可关掉也不留一个半开状态。
  const int next = (value >= 0 && value < kFieldCount) ? value : -1;
  if (next == active_field_) return;
  active_field_ = next;
  emit activeFieldChanged();
  // 标题和当前值都挂在 valuesChanged 上（它们随字段切换而变），而 activeField
  // 自身的 NOTIFY 不会触发那两条绑定——不补这一发，预览窗打开时标题是空的。
  emit valuesChanged();
}

int AppearanceController::activeFieldValue() const {
  return active_field_ >= 0 ? fieldValueAt(active_field_) : 0;
}

QString AppearanceController::activeFieldTitle() const {
  return active_field_ >= 0 ? fieldLabel(active_field_) : QString();
}

}  // namespace vocalis::app
