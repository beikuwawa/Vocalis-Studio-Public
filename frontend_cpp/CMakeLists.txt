cmake_minimum_required(VERSION 3.24)
project(vocalis_frontend_cpp LANGUAGES CXX)

# M0：纯 C++17 IPC 帧库 + 通道 + 压测 harness，无 Qt 无第三方依赖。
# M1：Qt/QML 前端（QProcess 传输 + 首页壳）；找不到 Qt6 时只跳过 Qt 目标，
# M0 的 harness/单测照旧可构建。构建产物 verification/ipc_build/ 不入库。

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

# Ninja matches /showIncludes as bytes. CMake's console-codepage conversion
# can corrupt the localized prefix when MSVC runs with redirected output.
# Missing header dependencies can link callers and constructors with different
# object sizes even though an incremental build reports success.
if(CMAKE_CXX_COMPILER_ID STREQUAL "MSVC" AND CMAKE_GENERATOR MATCHES "^Ninja")
  set(_probe_dir "${CMAKE_CURRENT_BINARY_DIR}/CMakeFiles/vocalis-includes")
  file(MAKE_DIRECTORY "${_probe_dir}")
  file(WRITE "${_probe_dir}/probe.h" "")
  file(WRITE "${_probe_dir}/probe.cpp" "#include \"probe.h\"\n")
  execute_process(COMMAND "${CMAKE_CXX_COMPILER}" /nologo /showIncludes /Zs probe.cpp
    WORKING_DIRECTORY "${_probe_dir}"
    RESULT_VARIABLE _result OUTPUT_VARIABLE _includes ENCODING NONE)
  if(NOT _result EQUAL 0 OR NOT _includes MATCHES "(^|\n)([^\r\n]+:[ \t]+)[A-Za-z]:[/\\\\][^\r\n]*[/\\\\]probe\\.h")
    message(FATAL_ERROR "Cannot determine the MSVC header dependency prefix for Ninja: ${_includes}")
  endif()
  # Ninja needs the exact bytes, including a localized UTF-8 prefix. Invalid
  # console bytes cannot be serialized to rules.ninja by CMake.
  set(_prefix "${CMAKE_MATCH_2}")
  file(WRITE "${_probe_dir}/prefix.txt" "${_prefix}")
  file(STRINGS "${_probe_dir}/prefix.txt" _utf8_prefix ENCODING UTF-8)
  if(_prefix STREQUAL _utf8_prefix)
    set(CMAKE_CL_SHOWINCLUDES_PREFIX "${_prefix}")
  endif()
endif()

# Keep the normal test build enabled. A source-only UI checkout may explicitly
# disable it; missing test sources must not silently turn a test build green.
option(VOCALIS_BUILD_TESTS "Build and register frontend tests (requires test sources)" ON)

if(MSVC)
  add_compile_options(/utf-8 /W4 /permissive-)
  add_compile_definitions(NOMINMAX WIN32_LEAN_AND_MEAN UNICODE _UNICODE)
else()
  add_compile_options(-Wall -Wextra)
endif()

add_library(vocalis_ipc STATIC
  src/ipc/json.cpp
  src/ipc/frame_codec.cpp
  src/ipc/envelope.cpp
  src/ipc/service_channel.cpp
  src/ipc/win32_pipe_transport.cpp
)
target_include_directories(vocalis_ipc PUBLIC src)
if(WIN32)
  target_link_libraries(vocalis_ipc PUBLIC psapi)
endif()

if(VOCALIS_BUILD_TESTS)
  enable_testing()
  add_executable(test_json tests/test_json.cpp)
  target_link_libraries(test_json PRIVATE vocalis_ipc)
  add_test(NAME json COMMAND test_json)

  add_executable(test_frame_codec tests/test_frame_codec.cpp)
  target_link_libraries(test_frame_codec PRIVATE vocalis_ipc)
  add_test(NAME frame_codec COMMAND test_frame_codec)
endif()

add_executable(ipc_stress tools/stress_harness.cpp)
target_link_libraries(ipc_stress PRIVATE vocalis_ipc)

# ---------------------------------------------------------------------------
# M1/M3：Qt/QML 前端（可选；缺 Qt6 时跳过）
#   M3 起改走 qt_add_qml_module：模块化 QML（qmlcachegen 生效，绑定在构建期编译），
#   替代 M1 的 qt_add_resources("qrc:/qml/Home.qml") 裸资源加载（调研 §9.3 的缺口）。
# ---------------------------------------------------------------------------
find_package(Qt6 COMPONENTS Core Gui Quick Qml Multimedia Network QUIET)
if(Qt6_FOUND)
  message(STATUS "Qt6 ${Qt6_VERSION} found -> building Qt frontend")
  set(CMAKE_AUTOMOC ON)

  add_library(vocalis_frontend_core STATIC
    src/qt/qprocess_transport.cpp
    app/service_client.cpp
    app/recent_model.cpp
    app/audio_model.cpp
    app/audio_page_controller.cpp
    app/annotate_controller.cpp
    app/annotation_review_controller.cpp
    app/components_controller.cpp
    app/tools_hub_controller.cpp
    app/manual_export_controller.cpp
    app/tool_packages_controller.cpp
    app/clip_tool_controller.cpp
    app/video_download_controller.cpp
    app/clip_timeline_view.cpp
    app/video_preview_item.cpp
    app/installer_controller.cpp
    app/dataset_controller.cpp
    app/infer_controller.cpp
    app/reference_management_controller.cpp
    app/land_controller.cpp
    app/playback_controller.cpp
    app/track_gain_output.cpp
    app/shell_controller.cpp
    app/settings_controller.cpp
    app/update_notice.cpp
    app/project_wizard_controller.cpp
    app/project_audio_settings_controller.cpp
    app/appearance_controller.cpp
    app/pack_issue_model.cpp
    app/pack_controller.cpp
    app/author_models.cpp
    app/author_related.cpp
    app/author_controller.cpp
    app/author_window_host.cpp
    app/training_controller.cpp
    app/page_fx_controller.cpp
    app/frame_monitor.cpp
    app/loss_chart_item.cpp
    app/i18n_catalog.cpp
    app/waveform_item.cpp
    app/wave_workspace_host.cpp
    app/desk_glass_host.cpp
    app/audio_desk_controller.cpp
    app/desk_wave_model.cpp
    app/desk_wave_item.cpp
    app/theme.cpp
    app/theme_persistence.cpp
    app/fonts.cpp
    app/notify_coalescer.cpp
  )
  target_include_directories(vocalis_frontend_core PUBLIC . src PRIVATE app)
  target_link_libraries(vocalis_frontend_core PUBLIC vocalis_ipc Qt6::Core Qt6::Gui
    Qt6::Quick Qt6::Qml Qt6::Multimedia Qt6::Network)
  if(WIN32)
    target_link_libraries(vocalis_frontend_core PRIVATE user32 dwmapi gdi32 windowsapp CoreMessaging dxguid crypt32)
  endif()
  # 提取 core 库的元类型：exe 上的 qt_add_qml_module 会扫「已提取元类型的链接库」，
  # 把 QML_NAMED_ELEMENT(WaveformItem) 收进模块的 qmltypes（qmllint/qmlcachegen 可见）。
  qt_extract_metatypes(vocalis_frontend_core)

  # QML 模块 Vocalis 挂在 core 库上：WaveformItem（QML_NAMED_ELEMENT）与页面
  # 同属一个模块，生成的 qmltypes 才能包含 C++ 自绘项（挂 exe 上时元类型合并
  # 不会跨静态库传播，qmltypes 会是空的）。QT_QML_OUTPUT_DIRECTORY 把模块的
  # qmldir/qmltypes 落到构建目录 Vocalis/ 下，qmllint 用 -I <build> 即可解析。
  set(QT_QML_OUTPUT_DIRECTORY "${CMAKE_CURRENT_BINARY_DIR}")
  # 玻璃背景引用是 QML 单例：pragma Singleton 之外还要显式登记 singleton 类型，
  # 否则 `GlassBackdrop.layer` 读到 undefined（卡片会拿到空采样源、渲染成黑块）。
  set_source_files_properties(qml/GlassBackdrop.qml PROPERTIES
    QT_QML_SINGLETON_TYPE TRUE)
  qt_add_qml_module(vocalis_frontend_core
    URI Vocalis
    VERSION 1.0
    QML_FILES
      qml/Root.qml
      qml/TitleBar.qml
      qml/PageHome.qml
      qml/WaveVLogo.qml
      qml/ContinuousSpaceBackdrop.qml
      qml/ProjectCreationPopup.qml
      qml/WizardSpeakerImport.qml
      qml/ProjectTtsSelection.qml
      qml/ProjectWorkspacePage.qml
qml/WorkflowCanvas.qml
    qml/CanvasAnnotationPane.qml
    qml/WorkspaceAudit.qml
    qml/WorkflowModelPair.qml
    qml/AnnotationListActions.qml
      qml/ProjectHeader.qml
      qml/WorkspaceTabs.qml
      qml/ToolsWorkspaceHeader.qml
      qml/ToolsModuleHub.qml
      qml/WaveProjects.qml
    qml/PatchProjects.qml
    qml/PatchWorkflow.qml
    qml/PatchDiff.qml
    qml/PatchDesk.qml
      qml/ModuleToolCard.qml
      qml/PageAnnotate.qml
      qml/AnnotationReviewDialog.qml
      qml/PageDataset.qml
      qml/PageInfer.qml
      qml/ReferenceManager.qml
      qml/PageTools.qml
      qml/PageVoiceTools.qml
      qml/PagePackaging.qml
      qml/PageAudit.qml
      qml/PageBuild.qml
      qml/PackagingConfirmPopup.qml
      qml/ToolsHub.qml
      qml/ManualPanel.qml
      qml/PreparationRemedyDialog.qml
      qml/ToolPackagesPanel.qml
      qml/ClipToolPanel.qml
      qml/InstallerPanel.qml
      qml/PageLand.qml
      qml/PageAir.qml
      qml/ProductionWorkbench.qml
      qml/AirProductionDesk.qml
      qml/AirProductionStage.qml
      qml/BatchGenerationControls.qml
      qml/AirProductionBatch.qml
      qml/BatchGenerationPopup.qml
      qml/ProductionRowAction.qml
      qml/AudioStatusFilterBar.qml
      qml/AudioStatusBadge.qml
      qml/AudioStatusEmptyState.qml
      qml/ProductionTrackDrawer.qml
      qml/LandThreeColumnPreview.qml
      qml/ProductionReveal.qml
      qml/ProductionDialogs.qml
      qml/ProductionTableActions.qml
      qml/ProductionLineEdit.qml
      qml/AirKillEffectsHeader.qml
      qml/LyricsPresetPicker.qml
      qml/CurrentTrackEditor.qml
      qml/DeskWindowFrame.qml
      qml/DeskGlassButton.qml
      qml/AudioDeskWindow.qml
      qml/VideoDownloadWindow.qml
      qml/DeskSlotTransfer.qml
      qml/DeskWaveEditor.qml
      qml/DeskSpeechPanel.qml
      qml/DeskTranslatorSettings.qml
      qml/ToolsProductionWorkbench.qml
      qml/ToolsTrackStatusDot.qml
      qml/ProjectAudioSettingsPanel.qml
      qml/ProductionDebugPanel.qml
      qml/CurrentModelSelector.qml
      qml/NavTab.qml
      qml/NavTabBar.qml
      qml/PipelineRow.qml
      qml/StageCard.qml
      qml/NextStepBar.qml
      qml/I18nText.qml
      qml/FxSwitch.qml
      qml/ListCard.qml
      qml/CoverTile.qml
      qml/SettingsOverlay.qml
      qml/SettingsWindow.qml
      qml/SettingsComponentsPage.qml
      qml/SeparationModelPicker.qml
      qml/LocalGsvSettings.qml
      qml/AsrModelsSettings.qml
      qml/AsrRecognitionControls.qml
      qml/ComponentDebugPage.qml
      qml/ProjectLocationDialogs.qml
      qml/SettingsEditor.qml
      qml/SettingsCredits.qml
      qml/CreditPortrait.qml
      qml/CreditDialog.qml
      qml/AvatarCropDialog.qml
      qml/SettingsLinkField.qml
      qml/VScrollBar.qml
      qml/PrimaryButton.qml
      qml/FailureBar.qml
      qml/FxTextField.qml
      qml/FrameRateBadge.qml
      qml/CardShadow.qml
      qml/GlassRect.qml
      qml/StageBadge.qml
      qml/PanelCard.qml
      qml/PageHeader.qml
      qml/StatusBar.qml
      qml/PageFxLayer.qml
      qml/FxButton.qml
      qml/FxProgressBar.qml
      qml/FxComboBox.qml
      qml/OptionSwitcher.qml
      # 设计层组件
      qml/FxCard.qml
      qml/FxDialog.qml
      qml/FxStatStrip.qml
      qml/FxKvRow.qml
      qml/FxSegmented.qml
      qml/FxBanner.qml
      qml/FxStatusDot.qml
      qml/FxEmptyState.qml
      qml/InnerSwap.qml
      qml/AppearancePicker.qml
      qml/AppearanceFieldRow.qml
      qml/ModuleCard.qml
      qml/ModuleGlyph.qml
      qml/PerspectiveSlab.qml
      qml/LiquidGlass.qml
      qml/GlassBackdrop.qml
      qml/GlassBackdropLayer.qml
      qml/Glow.qml
      qml/AuthorOverlay.qml
      qml/AuthorEditor.qml
      qml/AuthorWindow.qml
      qml/AuthorCardPreview.qml
      qml/TrainingWorkflow.qml
      qml/ExternalModelPopup.qml
      qml/TrainingLossPanel.qml
      qml/TrainingProgressPanel.qml
      qml/TrainingWeightCandidates.qml
      qml/WeightSaveSettings.qml
      qml/PageTraining.qml
    RESOURCES
      qml/shaders/liquid_glass.frag.qsb
      qml/shaders/husliquidglass.vert.qsb
      qml/shaders/projective.vert.qsb
      qml/shaders/projective.frag.qsb
      qml/shaders/glow.frag.qsb
  )
  # 三语键映射（前端键 → 中文源）随 core 库嵌入 qrc:/i18n/；权威目录
  # voicepack_backend/data/ui_messages.json 仍在磁盘读（唯一权威，不复制进 qrc）。
  # 静态库资源要显式初始化：i18n_catalog.cpp 顶层 Q_INIT_RESOURCE(vocalis_i18n)。
  # 仓外路径进资源必须给别名（与 fonts 同法）：:/i18n/i18n_keys.json。
  set_source_files_properties(assets/i18n_keys.json PROPERTIES
    QT_RESOURCE_ALIAS "i18n_keys.json")
  qt_add_resources(vocalis_frontend_core "vocalis_i18n"
    PREFIX "/i18n"
    FILES assets/i18n_keys.json
  )
  # M5：前端自有主题副本（5 套 JSON，qrc :/themes/<name>.json）。voicepack_ui/themes/
  # 是 Widgets 主程序的（对照只读红线）；QML 前端以本目录为权威。查找链在
  # theme_persistence::themeFileFor（qrc 优先，仓库共享目录兜底）。
  set(VOCALIS_THEME_JSONS
    assets/themes/vocalis-light.json
    assets/themes/vocalis-night.json
    assets/themes/trainflow-light.json
    assets/themes/neon-noir.json
    assets/themes/editorial-light.json)
  foreach(_theme IN LISTS VOCALIS_THEME_JSONS)
    get_filename_component(_theme_name "${_theme}" NAME)
    set_source_files_properties("${_theme}" PROPERTIES QT_RESOURCE_ALIAS "${_theme_name}")
  endforeach()
  qt_add_resources(vocalis_frontend_core "vocalis_themes"
    PREFIX "/themes"
    FILES ${VOCALIS_THEME_JSONS}
  )
  # M5-B：静态材质贴图（固定种子生成，见 tools/gen_noise_textures.py）。
  # 运行期零生成成本：Image.Tile 由场景图平铺，resize 不需要重画。
  # 静态库资源同 themes：main 里 theme_persistence::ensureEmbeddedResources() 注册。
  set(VOCALIS_TEXTURES
    assets/textures/noise-light.png
    assets/textures/noise-dark.png
    assets/textures/badge-glow.png)
  foreach(_texture IN LISTS VOCALIS_TEXTURES)
    get_filename_component(_texture_name "${_texture}" NAME)
    set_source_files_properties("${_texture}" PROPERTIES QT_RESOURCE_ALIAS "${_texture_name}")
  endforeach()
  qt_add_resources(vocalis_frontend_core "vocalis_textures"
    PREFIX "/textures"
    FILES ${VOCALIS_TEXTURES}
  )
  # 随包图片资源（默认封面等）：qrc:/assets/<name>，静态库同样要显式初始化。
  # 默认封面由 voicepack_backend/cover_image.py 归一化生成（长边≤512 的真 PNG，
  # 与项目内 info/cover.png 同一口径），所以它不进任何项目目录，只做界面兜底。
  set_source_files_properties(assets/default-cover.png PROPERTIES
    QT_RESOURCE_ALIAS "default-cover.png")
  set_source_files_properties(assets/tools-voice-envelope.png PROPERTIES
    QT_RESOURCE_ALIAS "tools-voice-envelope.png")
  set_source_files_properties(assets/wave-remix-logo.svg PROPERTIES
    QT_RESOURCE_ALIAS "wave-remix-logo.svg")
  qt_add_resources(vocalis_frontend_core "vocalis_assets"
    PREFIX "/assets"
    FILES assets/default-cover.png assets/tools-voice-envelope.png assets/wave-remix-logo.svg
  )
  # 生成的 qmldir 缺 `depends QtQuick auto`（6.7 的 qt_add_qml_module 不给写），
  # 没有它 qmllint 解析不了 typeinfo 里的 QQuickItem 原型 → 整批 C++ 类型不可见。
  # 构建后幂等补行；原因与实测记录写在 append_qmldir_depends.cmake 头注释。
  add_custom_command(TARGET vocalis_frontend_core POST_BUILD
    COMMAND "${CMAKE_COMMAND}" -E env "VOCALIS_QMLDIR=${CMAKE_CURRENT_BINARY_DIR}/Vocalis/qmldir"
            "${CMAKE_COMMAND}" -P "${CMAKE_CURRENT_SOURCE_DIR}/append_qmldir_depends.cmake")

  qt_add_executable(vocalis_frontend app/main.cpp)
  qt_add_resources(vocalis_frontend "credits"
    PREFIX "/"
    FILES
      assets/credits/credits.json
      assets/credits/beiku.jpg assets/credits/grifons416.png assets/credits/diderde.jpg
      assets/credits/naofu.jpg assets/credits/red.jpg assets/credits/aimer.jpg assets/credits/lian.jpg
      assets/credits/chatgpt.png assets/credits/dafeiyu.png assets/credits/tibo.jpg
  )
# main.cpp 已接近 COFF 节数上限：/bigobj 只放宽对象文件格式限制，不改变任何运行语义
if(MSVC)
  target_compile_options(vocalis_frontend PRIVATE /bigobj)
endif()
  if(WIN32)
    set_target_properties(vocalis_frontend PROPERTIES WIN32_EXECUTABLE TRUE)
  endif()
  target_link_libraries(vocalis_frontend PRIVATE vocalis_frontend_core Qt6::Quick Qt6::Qml)
  # main.cpp 单体（含验收驱动场景）超出 MSVC 默认 section 数上限，需 /bigobj。
  if(MSVC)
    target_compile_options(vocalis_frontend PRIVATE /bigobj)
  endif()
  # UI 走查钩默认关闭：CLI选项、驱动和场景整体排除；仅隔离验证构建开启并链接Qt Test。
  option(VOCALIS_UI_DRIVE "Build the in-process UI driver hook (links Qt Test)" OFF)
  if(VOCALIS_UI_DRIVE)
    find_package(Qt6 COMPONENTS Test REQUIRED)
    target_link_libraries(vocalis_frontend PRIVATE Qt6::Test)
    target_compile_definitions(vocalis_frontend PRIVATE VOCALIS_UI_DRIVE=1)
  endif()
  # 可分发字体（OFL）随可执行体嵌入，与 Python 侧 assets/fonts 同源同文件。
  set(_vocalis_fonts
    "${CMAKE_CURRENT_SOURCE_DIR}/../voicepack_ui/assets/fonts/digits/VocalisDigitSans-Regular.ttf"
    "${CMAKE_CURRENT_SOURCE_DIR}/../voicepack_ui/assets/fonts/digits/VocalisDigitSans-Bold.ttf"
    "${CMAKE_CURRENT_SOURCE_DIR}/../voicepack_ui/assets/fonts/cascadia/CascadiaMono-Regular.ttf"
    "${CMAKE_CURRENT_SOURCE_DIR}/../voicepack_ui/assets/fonts/cascadia/CascadiaMono-Bold.ttf")
  # 仓外绝对路径进资源必须给别名：:/fonts/<文件名>，与 app/fonts.cpp 的路径一致。
  foreach(_font IN LISTS _vocalis_fonts)
    get_filename_component(_font_name "${_font}" NAME)
    set_source_files_properties("${_font}" PROPERTIES QT_RESOURCE_ALIAS "${_font_name}")
  endforeach()
  qt_add_resources(vocalis_frontend "fonts"
    PREFIX "/fonts"
    FILES ${_vocalis_fonts})

  if(VOCALIS_BUILD_TESTS)
  file(TO_CMAKE_PATH "${CMAKE_CURRENT_SOURCE_DIR}/.." VOCALIS_REPO_ROOT_CMAKE)
  # 运行期需要 Qt6Core.dll：把 Qt bin 前置进测试进程 PATH（不污染系统环境）。
  get_target_property(_qt_qmake Qt6::qmake IMPORTED_LOCATION)
  get_filename_component(_qt_bin_dir "${_qt_qmake}" DIRECTORY)

  add_executable(test_qprocess_channel tests/test_qprocess_channel.cpp)
  target_link_libraries(test_qprocess_channel PRIVATE vocalis_frontend_core Qt6::Core)
  target_compile_definitions(test_qprocess_channel PRIVATE
    VOCALIS_REPO_ROOT="${VOCALIS_REPO_ROOT_CMAKE}")
  add_test(NAME qprocess_channel COMMAND test_qprocess_channel)

  # M3：peaks 跨语言契约 + 播放头换算 + 条目模型派生角色（无窗口、无音频设备）。
  add_executable(test_audio_waveform tests/test_audio_waveform.cpp)
  target_link_libraries(test_audio_waveform PRIVATE vocalis_frontend_core Qt6::Core)
  target_compile_definitions(test_audio_waveform PRIVATE
    VOCALIS_REPO_ROOT="${VOCALIS_REPO_ROOT_CMAKE}")
  add_test(NAME audio_waveform COMMAND test_audio_waveform)

  # M4 B2a：三语目录 6 项钉（加载/回退/占位符一致/QML 绑定捕获/模型刷新/零中文字面量）。
  add_executable(test_i18n_catalog tests/test_i18n_catalog.cpp)
  target_link_libraries(test_i18n_catalog PRIVATE vocalis_frontend_core Qt6::Core)
  target_compile_definitions(test_i18n_catalog PRIVATE
    VOCALIS_REPO_ROOT="${VOCALIS_REPO_ROOT_CMAKE}")
  add_test(NAME i18n_catalog COMMAND test_i18n_catalog)

  # M4 B3：设置面端到端 + Theme 重载 + 主题持久化隔离（三个 env 钩全落临时目录）。
  add_executable(test_settings_controller tests/test_settings_controller.cpp)
  target_link_libraries(test_settings_controller PRIVATE vocalis_frontend_core Qt6::Core)
  target_compile_definitions(test_settings_controller PRIVATE
    VOCALIS_REPO_ROOT="${VOCALIS_REPO_ROOT_CMAKE}")
  add_test(NAME settings_controller COMMAND test_settings_controller)

  # M4.1-B：Theme accent 六值组 + AppearanceController 真值/持久化/越界防御。
  add_executable(test_appearance_controller tests/test_appearance_controller.cpp)
  target_link_libraries(test_appearance_controller PRIVATE vocalis_frontend_core Qt6::Core)
  target_compile_definitions(test_appearance_controller PRIVATE
    VOCALIS_REPO_ROOT="${VOCALIS_REPO_ROOT_CMAKE}")
  add_test(NAME appearance_controller COMMAND test_appearance_controller)

  # M5-b：Theme 语义/组件色新角色（基线/覆盖/缺键回退/qrc 查找链/全 5 套可用）。
  add_executable(test_theme_tokens tests/test_theme_tokens.cpp)
  target_link_libraries(test_theme_tokens PRIVATE vocalis_frontend_core Qt6::Core)
  target_compile_definitions(test_theme_tokens PRIVATE
    VOCALIS_REPO_ROOT="${VOCALIS_REPO_ROOT_CMAKE}")
  add_test(NAME theme_tokens COMMAND test_theme_tokens)

  # M4.1-C：PageFxController 状态机（排队/随机域/参数表）。
  add_executable(test_page_fx_controller tests/test_page_fx_controller.cpp)
  target_link_libraries(test_page_fx_controller PRIVATE vocalis_frontend_core Qt6::Core)
  target_compile_definitions(test_page_fx_controller PRIVATE
    VOCALIS_REPO_ROOT="${VOCALIS_REPO_ROOT_CMAKE}")
  add_test(NAME page_fx_controller COMMAND test_page_fx_controller)
  # M4 B5：PackController 投影/门/确认状态（无 IPC：事件直接注入快照）。
  add_executable(test_pack_controller tests/test_pack_controller.cpp)
  target_link_libraries(test_pack_controller PRIVATE vocalis_frontend_core Qt6::Core)
  target_compile_definitions(test_pack_controller PRIVATE
    VOCALIS_REPO_ROOT="${VOCALIS_REPO_ROOT_CMAKE}")
  add_test(NAME pack_controller COMMAND test_pack_controller)

  # M4 B6：AuthorController 投影/门/确认/切语言（无 IPC：作业结果直接注入）。
  add_executable(test_author_controller tests/test_author_controller.cpp)
  target_link_libraries(test_author_controller PRIVATE vocalis_frontend_core Qt6::Core)
  target_compile_definitions(test_author_controller PRIVATE
    VOCALIS_REPO_ROOT="${VOCALIS_REPO_ROOT_CMAKE}")
  add_test(NAME author_controller COMMAND test_author_controller)

  # M4 T5b：训练页投影/任务/损失/事件（无 IPC：快照与事件直接注入）。
  # M5.3：四阶段控制器（标注/数据集/推理投影 + 多序列 loss）。
  add_executable(test_flow_controllers tests/test_flow_controllers.cpp)
  target_link_libraries(test_flow_controllers PRIVATE vocalis_frontend_core Qt6::Core)
  target_compile_definitions(test_flow_controllers PRIVATE
    VOCALIS_REPO_ROOT="${VOCALIS_REPO_ROOT_CMAKE}")
  add_test(NAME flow_controllers COMMAND test_flow_controllers)
  # 本测试引用 AnnotateController → 静态库把 playback_controller.obj（Qt6::Multimedia）
  # 拉进可执行体，运行期需要 Qt bin 在 PATH 上（与 qml_lint 同法，不污染系统环境）。
  set_tests_properties(flow_controllers PROPERTIES
    ENVIRONMENT_MODIFICATION "PATH=path_list_prepend:${_qt_bin_dir}")

  add_executable(test_training_controller tests/test_training_controller.cpp)
  target_link_libraries(test_training_controller PRIVATE vocalis_frontend_core Qt6::Core)
  target_compile_definitions(test_training_controller PRIVATE
    VOCALIS_REPO_ROOT="${VOCALIS_REPO_ROOT_CMAKE}")
  add_test(NAME training_controller COMMAND test_training_controller)

  # M6：陆战工作台投影/分页/选中/CAS 冲突/台词表确认门（无 IPC：投影直接注入）。
  add_executable(test_land_controller tests/test_land_controller.cpp)
  target_link_libraries(test_land_controller PRIVATE vocalis_frontend_core Qt6::Core)
  target_compile_definitions(test_land_controller PRIVATE
    VOCALIS_REPO_ROOT="${VOCALIS_REPO_ROOT_CMAKE}")
  add_test(NAME land_controller COMMAND test_land_controller)

  # 任务 D · M4：时间轴视口算术（缩放锚点 / 平移夹紧 / 胶片带单格序号）。
  # 链了 frontend_core（ClipToolController 在同一库里），运行期同样要 Qt bin。
  add_executable(test_clip_timeline_view tests/test_clip_timeline_view.cpp)
  target_link_libraries(test_clip_timeline_view PRIVATE vocalis_frontend_core Qt6::Core)
  add_test(NAME clip_timeline_view COMMAND test_clip_timeline_view)

  # M5.1：帧率统计口径（60fps 目标 / 慢帧分级 / 滚动窗口）。
  add_executable(test_frame_rate_tracker tests/test_frame_rate_tracker.cpp)
  target_link_libraries(test_frame_rate_tracker PRIVATE vocalis_frontend_core)
  add_test(NAME frame_rate_tracker COMMAND test_frame_rate_tracker)

  # M5.1：QML 字体/控件一致性静态门（禁原生 TextField/ComboBox/Button、
  # 数字字号、额外字体族、无字号 Text）。
  add_executable(test_qml_typography tests/test_qml_typography.cpp)
  target_link_libraries(test_qml_typography PRIVATE Qt6::Core)
  target_compile_definitions(test_qml_typography PRIVATE
    VOCALIS_REPO_ROOT="${VOCALIS_REPO_ROOT_CMAKE}")
  add_test(NAME qml_typography COMMAND test_qml_typography)

  set_tests_properties(qprocess_channel audio_waveform i18n_catalog settings_controller appearance_controller page_fx_controller theme_tokens frame_rate_tracker qml_typography pack_controller author_controller training_controller land_controller clip_timeline_view PROPERTIES
    ENVIRONMENT_MODIFICATION "PATH=path_list_prepend:${_qt_bin_dir}")

  # M3：qmllint 门（P0 类清零后入库；unqualified 见 .qmllint.ini 的说明）。
  get_target_property(_qt_qmllint Qt6::qmllint IMPORTED_LOCATION)
  if(_qt_qmllint)
    file(GLOB _vocalis_qml_files "${CMAKE_CURRENT_SOURCE_DIR}/qml/*.qml")
    add_test(NAME qml_lint
      COMMAND "${_qt_qmllint}" -I "${CMAKE_CURRENT_BINARY_DIR}"
              -I "${_qt_bin_dir}/../qml" ${_vocalis_qml_files})
    set_tests_properties(qml_lint PROPERTIES
      ENVIRONMENT_MODIFICATION "PATH=path_list_prepend:${_qt_bin_dir}")
  else()
    message(STATUS "qmllint not found -> skipping qml_lint test")
  endif()
  endif() # VOCALIS_BUILD_TESTS
else()
  message(STATUS "Qt6 not found -> skipping Qt frontend targets")
endif()

