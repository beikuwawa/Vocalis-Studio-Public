// 统一 UI 字体链（handoff §10.4；链定义与 docs/ui_fonts.md 一致）。
// 概念原样从 Python 侧 theme.py 搬移：数字子集恒首族（逐字符回退实现「只换数字」），
// 其后 Segoe UI → msyh.ttc 实测雅黑族 → 兜底族。ja 时 Yu Gothic UI/Meiryo 紧随
// 数字族——假名/拉丁留在日文字体，数字仍是圆体；语言判定来自服务 settings
//（ui_language），**禁止字体嗅探**（docs/ui_fonts.md 记录的回归根因）。
#pragma once

#include <QString>

namespace vocalis::app {

// 幂等：注册嵌入字体（qrc:/fonts/*）并按默认链设置应用级字体。
void install_ui_fonts();

// 按语言重设应用级字体链（zh_CN/en = 默认链；ja* = 数字族后插 Yu Gothic UI/Meiryo）。
// 即时切换语言时与三语目录同步调用；不重载字体文件，只重排族序。
void apply_ui_font_chain(const QString& language);

}  // namespace vocalis::app
