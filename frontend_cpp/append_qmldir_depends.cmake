# 向 qt_add_qml_module 生成的 qmldir 追加 `depends QtQuick auto`（幂等）。
# 背景（2026-10-28 实测，Qt 6.7.3）：qmllint 解析本模块 typeinfo 里的 C++ 项
# （原型 QQuickItem）前必须先加载 QtQuick；Qt 6.7 的 qt_add_qml_module 不接受
# DEPENDS 参数、也不会因为 target_link_libraries(Qt6::Quick) 自动写 depends 行，
# 导致 qmltypes 里的类型对 qmllint 整批不可见（unresolved-type）。
# 该行同时被 QML 运行时用于加载顺序，无副作用。
set(_qmldir "$ENV{VOCALIS_QMLDIR}")
if(NOT EXISTS "${_qmldir}")
  message(FATAL_ERROR "qmldir not found: ${_qmldir}")
endif()
file(READ "${_qmldir}" _content)
if(NOT _content MATCHES "depends ")
  file(APPEND "${_qmldir}" "depends QtQuick auto\n")
endif()
