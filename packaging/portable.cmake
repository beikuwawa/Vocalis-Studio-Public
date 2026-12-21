# Pass this file via CMAKE_PROJECT_INCLUDE only for a Windows portable release.
function(vocalis_portable_resources)
  # The three preview-only entries stay available for development builds.
  set_property(SOURCE app/shell_controller.cpp APPEND PROPERTY COMPILE_DEFINITIONS VOCALIS_LIMITED_PREVIEW=1)
  target_include_directories(vocalis_frontend PRIVATE "${CMAKE_CURRENT_FUNCTION_LIST_DIR}")
  target_sources(vocalis_frontend PRIVATE "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/vocalis.rc")
endfunction()
cmake_language(DEFER CALL vocalis_portable_resources)
