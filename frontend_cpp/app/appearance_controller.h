// 外观偏好控制器（M4.1-B）：7 个外观字段 + 强调色组的唯一真值与持久化。
//
// 归属（docs/frontend_m4_1_uiux.md）：由 ShellController 持有并以 Shell.appearance
// 派发。纯前端偏好走 QSettings appearance/*（与 ui/theme_name 同域先例，
// 不进 app_settings）。选项名走 i18n（appearance.* 键，languageChanged 重算）。
//
// 验证边界（测试钉）：持久化值越界/未知 → 回默认值（启动期防御；UI 侧无效输入
// 只可能来自合法选项）；accent 切换 = Theme.applyAccentSet 六值整组 + 即时持久化。
#pragma once

#include <QAbstractListModel>
#include <QObject>
#include <QString>
#include <QStringList>

#include "app/theme.h"

namespace vocalis::app {

class I18nCatalog;
class Theme;

// 选项表条目（值域 ↔ i18n 键），静态表 + languageChanged 时重建模型。
struct AppearanceOptionSpec {
  int value;
  const char* key;  // appearance.* i18n 键
};

// ---- 外观字段的选项模型（QML Repeater/ListView 直接消费）----
// 每字段一个实例（labels 由 C++ 经 i18n 解析，languageChanged 时整表刷新）。
class AppearanceOptionModel : public QAbstractListModel {
  Q_OBJECT
  Q_PROPERTY(int count READ rowCount NOTIFY countChanged)
  // 纯字符串投影，给 FxComboBox 当 `model: var` 用。模型本身是 label/value
  // 两个 role 的 QAbstractListModel——Qt 文档：多 role 模型不给 textRole 时
  // ComboBox/Repeater 拿不到 modelData（ReferenceError），而 FxComboBox 的
  // delegate 正好只用 modelData。这里开一条只读字符串通道，免得两套组件打架。
  Q_PROPERTY(QStringList labels READ labels NOTIFY labelsChanged)

 public:
  enum Role { LabelRole = Qt::UserRole + 1, ValueRole };
  Q_ENUM(Role)

  explicit AppearanceOptionModel(QObject* parent = nullptr);

  int rowCount(const QModelIndex& parent = QModelIndex()) const override;
  QVariant data(const QModelIndex& index, int role) const override;
  QHash<int, QByteArray> roleNames() const override;

  void resetOptions(QStringList labels, QList<int> values);
  QStringList labels() const { return labels_; }

 signals:
  void countChanged();
  void labelsChanged();

 private:
  QStringList labels_;
  QList<int> values_;
};

// ---- 8 圆色块模型（8 套实色强调色）----
class AccentDotsModel : public QAbstractListModel {
  Q_OBJECT
  Q_PROPERTY(int count READ rowCount NOTIFY countChanged)

 public:
  enum Role { ColorRole = Qt::UserRole + 1, LabelRole, SelectedRole };
  Q_ENUM(Role)

  explicit AccentDotsModel(QObject* parent = nullptr);

  int rowCount(const QModelIndex& parent = QModelIndex()) const override;
  QVariant data(const QModelIndex& index, int role) const override;
  QHash<int, QByteArray> roleNames() const override;

  // accentIndex 变化后调用：刷新 selected 角色（全表 dataChanged）。
  void refreshSelection(int selected);
  // 语言切换后调用：替换 8 个译名（dataChanged 刷新）。
  void retranslate(const QStringList& labels);

 signals:
  void countChanged();

 private:
  QStringList labels_;
  int selected_ = 0;
};

// ---- 外观控制器：7 字段 + accent 的唯一真值 ----
class AppearanceController : public QObject {
  Q_OBJECT
  // 7 个外观字段（值 = 选项表索引；WRITE 持久化即时生效，纯前端偏好不走 dirty）。
  Q_PROPERTY(int pageTransition READ pageTransition WRITE setPageTransition NOTIFY valuesChanged)
  Q_PROPERTY(int optionAnimation READ optionAnimation WRITE setOptionAnimation NOTIFY valuesChanged)
  Q_PROPERTY(int mainTab READ mainTab WRITE setMainTab NOTIFY valuesChanged)
  Q_PROPERTY(int buttonFx READ buttonFx WRITE setButtonFx NOTIFY valuesChanged)
  Q_PROPERTY(int innerSwap READ innerSwap WRITE setInnerSwap NOTIFY valuesChanged)
  Q_PROPERTY(int dropdownFx READ dropdownFx WRITE setDropdownFx NOTIFY valuesChanged)
  Q_PROPERTY(int fpsCap READ fpsCap WRITE setFpsCap NOTIFY valuesChanged)
  Q_PROPERTY(int accentIndex READ accentIndex WRITE setAccentIndex NOTIFY accentIndexChanged)
  // 当前值显示名（QML 值框直接绑定；languageChanged 重算）。
  Q_PROPERTY(QString pageTransitionLabel READ pageTransitionLabel NOTIFY valuesChanged)
  Q_PROPERTY(QString optionAnimationLabel READ optionAnimationLabel NOTIFY valuesChanged)
  Q_PROPERTY(QString mainTabLabel READ mainTabLabel NOTIFY valuesChanged)
  Q_PROPERTY(QString buttonFxLabel READ buttonFxLabel NOTIFY valuesChanged)
  Q_PROPERTY(QString innerSwapLabel READ innerSwapLabel NOTIFY valuesChanged)
  Q_PROPERTY(QString dropdownFxLabel READ dropdownFxLabel NOTIFY valuesChanged)
  Q_PROPERTY(QString fpsCapLabel READ fpsCapLabel NOTIFY valuesChanged)
  // 字段标题（外观页行 label；languageChanged 重算）。
  Q_PROPERTY(QString fieldPageTransition READ fieldPageTransition NOTIFY valuesChanged)
  Q_PROPERTY(QString fieldOptionAnimation READ fieldOptionAnimation NOTIFY valuesChanged)
  Q_PROPERTY(QString fieldMainTab READ fieldMainTab NOTIFY valuesChanged)
  Q_PROPERTY(QString fieldButtonFx READ fieldButtonFx NOTIFY valuesChanged)
  Q_PROPERTY(QString fieldInnerSwap READ fieldInnerSwap NOTIFY valuesChanged)
  Q_PROPERTY(QString fieldDropdownFx READ fieldDropdownFx NOTIFY valuesChanged)
  Q_PROPERTY(QString fieldFpsCap READ fieldFpsCap NOTIFY valuesChanged)
  // 选择弹窗的当前字段（-1=关）。字段索引和值都由 C++ 持有，QML 只读：
  // 之前 QML 用 `fieldValueAt(...)` 现调，函数不是属性、没有 NOTIFY，
  // 点选项后弹窗内的高亮永远不刷新（看着像「点了没反应」）。
  Q_PROPERTY(int activeField READ activeField WRITE setActiveField NOTIFY activeFieldChanged)
  Q_PROPERTY(int activeFieldValue READ activeFieldValue NOTIFY valuesChanged)
  Q_PROPERTY(QString activeFieldTitle READ activeFieldTitle NOTIFY valuesChanged)
  // 选项模型与色块模型（指针属性，QML Repeater/ListView 消费）。
  Q_PROPERTY(AppearanceOptionModel* pageTransitionOptions READ pageTransitionOptions CONSTANT)
  Q_PROPERTY(AppearanceOptionModel* optionAnimationOptions READ optionAnimationOptions CONSTANT)
  Q_PROPERTY(AppearanceOptionModel* mainTabOptions READ mainTabOptions CONSTANT)
  Q_PROPERTY(AppearanceOptionModel* buttonFxOptions READ buttonFxOptions CONSTANT)
  Q_PROPERTY(AppearanceOptionModel* innerSwapOptions READ innerSwapOptions CONSTANT)
  Q_PROPERTY(AppearanceOptionModel* dropdownFxOptions READ dropdownFxOptions CONSTANT)
  Q_PROPERTY(AppearanceOptionModel* fpsCapOptions READ fpsCapOptions CONSTANT)
  Q_PROPERTY(AccentDotsModel* accentDots READ accentDots CONSTANT)

 public:
  // ---- 选择弹窗分派（fieldKind 0..6 → 模型/当前值/写入；QML 零 JS 分支）----
  Q_INVOKABLE AppearanceOptionModel* optionModelAt(int field);
  Q_INVOKABLE int fieldValueAt(int field) const;
  Q_INVOKABLE void applyField(int field, int value);

  // 选项值域（= 选项表索引；QSettings 存这个 int）。
  enum PageTransition { Fade = 0, Curtain, Blinds, Doors, Iris, Scan, Glitch, Shards, Mosaic, Bloom, Split, Random };
  enum OptionAnimation { Jelly = 0, Ink };
  enum MainTab { Elastic = 0, Sweep, Ripple };
  enum ButtonFx { OutlineGrow = 0, FourLine, CircleFill, SweepFill };
  enum InnerSwap { Slide = 0, Push, SwapFade, Flip, Wipe, Stack };
  enum DropdownFx { DdScale = 0, DdStagger, DdSpring };
  enum FpsCap { FpsOff = 0, Fps60, Fps120 };
  Q_ENUM(PageTransition) Q_ENUM(OptionAnimation) Q_ENUM(MainTab) Q_ENUM(ButtonFx)
  Q_ENUM(InnerSwap) Q_ENUM(DropdownFx) Q_ENUM(FpsCap)

 public:
  explicit AppearanceController(Theme* theme, I18nCatalog* i18n, QObject* parent = nullptr);

  // ---- 7 字段读写（setter 持久化；越界 no-op 保当前值）----
  int pageTransition() const { return page_transition_; }
  void setPageTransition(int value);
  int optionAnimation() const { return option_animation_; }
  void setOptionAnimation(int value);
  int mainTab() const { return main_tab_; }
  void setMainTab(int value);
  int buttonFx() const { return button_fx_; }
  void setButtonFx(int value);
  int innerSwap() const { return inner_swap_; }
  void setInnerSwap(int value);
  int dropdownFx() const { return dropdown_fx_; }
  void setDropdownFx(int value);
  int fpsCap() const { return fps_cap_; }
  void setFpsCap(int value);
  int accentIndex() const { return accent_index_; }
  void setAccentIndex(int value);

  // ---- 选择弹窗的当前字段（-1 = 关闭）----
  int activeField() const { return active_field_; }
  void setActiveField(int value);
  int activeFieldValue() const;
  QString activeFieldTitle() const;

  // ---- 显示名（当前值的 i18n 投影）----
  QString pageTransitionLabel() const;
  QString optionAnimationLabel() const;
  QString mainTabLabel() const;
  QString buttonFxLabel() const;
  QString innerSwapLabel() const;
  QString dropdownFxLabel() const;
  QString fpsCapLabel() const;

  // ---- 字段标题（kFieldSpecs label_key 投影；languageChanged 重算）----
  QString fieldPageTransition() const;
  QString fieldOptionAnimation() const;
  QString fieldMainTab() const;
  QString fieldButtonFx() const;
  QString fieldInnerSwap() const;
  QString fieldDropdownFx() const;
  QString fieldFpsCap() const;

  // ---- 选项/色块模型访问器 ----
  AppearanceOptionModel* pageTransitionOptions() const { return page_transition_options_; }
  AppearanceOptionModel* optionAnimationOptions() const { return option_animation_options_; }
  AppearanceOptionModel* mainTabOptions() const { return main_tab_options_; }
  AppearanceOptionModel* buttonFxOptions() const { return button_fx_options_; }
  AppearanceOptionModel* innerSwapOptions() const { return inner_swap_options_; }
  AppearanceOptionModel* dropdownFxOptions() const { return dropdown_fx_options_; }
  AppearanceOptionModel* fpsCapOptions() const { return fps_cap_options_; }
  AccentDotsModel* accentDots() const { return accent_dots_; }

 signals:
  void valuesChanged();
  void accentIndexChanged();
  void activeFieldChanged();

 private:
  void rebuildModels();
  QString labelFor(int field, int value) const;
  QString fieldLabel(int field) const;
  void loadPersisted();
  void applyAccentToTheme();
  static void persist(const char* key, int value);

  Theme* theme_ = nullptr;
  I18nCatalog* i18n_ = nullptr;
  int page_transition_ = Fade;
  int option_animation_ = Jelly;
  int main_tab_ = Elastic;
  int button_fx_ = CircleFill;
  int inner_swap_ = SwapFade;
  int dropdown_fx_ = DdScale;
  int fps_cap_ = FpsOff;
  int accent_index_ = 0;
  // 打开中的选择弹窗字段；-1 = 没有弹窗。只由 QML 的点击/关闭写入。
  int active_field_ = -1;
  AppearanceOptionModel* page_transition_options_ = nullptr;
  AppearanceOptionModel* option_animation_options_ = nullptr;
  AppearanceOptionModel* main_tab_options_ = nullptr;
  AppearanceOptionModel* button_fx_options_ = nullptr;
  AppearanceOptionModel* inner_swap_options_ = nullptr;
  AppearanceOptionModel* dropdown_fx_options_ = nullptr;
  AppearanceOptionModel* fps_cap_options_ = nullptr;
  AccentDotsModel* accent_dots_ = nullptr;
};

}  // namespace vocalis::app

