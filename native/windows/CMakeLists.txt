cmake_minimum_required(VERSION 3.24)
project(OfflineSubtitlesNative VERSION 0.1.0 LANGUAGES CXX)

if(NOT WIN32)
  message(FATAL_ERROR "This native host targets Windows 10 and 11.")
endif()

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")

include(FetchContent)
set(JSON_BuildTests OFF CACHE INTERNAL "")
set(JSON_Install OFF CACHE INTERNAL "")
FetchContent_Declare(nlohmann_json
  URL https://codeload.github.com/nlohmann/json/tar.gz/9cca280a4d0ccf0c08f47a99aa71d1b0e52f8d03
  URL_HASH SHA256=0dbc5e40a01ff142e7e68c03e85247a4dcede2f592d12d3677dee3664d17975a
  DOWNLOAD_EXTRACT_TIMESTAMP FALSE
)
FetchContent_MakeAvailable(nlohmann_json)

add_executable(offline-subtitles-native WIN32
  main.cpp process_controller.cpp settings.cpp task_storage.cpp file_hash.cpp)
target_include_directories(offline-subtitles-native PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}")
target_compile_definitions(offline-subtitles-native PRIVATE
  UNICODE _UNICODE WIN32_LEAN_AND_MEAN NOMINMAX _WIN32_WINNT=0x0A00)
target_link_libraries(offline-subtitles-native PRIVATE
  nlohmann_json::nlohmann_json comctl32 comdlg32 shell32 ole32 uuid gdi32 advapi32 bcrypt)
if(MSVC)
  target_compile_options(offline-subtitles-native PRIVATE /W4 /permissive- /utf-8 /EHsc)
  target_link_options(offline-subtitles-native PRIVATE /MANIFEST:EMBED
    "/MANIFESTINPUT:${CMAKE_CURRENT_SOURCE_DIR}/app.manifest")
elseif(MINGW)
  enable_language(RC)
  target_sources(offline-subtitles-native PRIVATE app.rc)
  target_compile_options(offline-subtitles-native PRIVATE -Wall -Wextra -Wpedantic)
  target_link_options(offline-subtitles-native PRIVATE -municode -static)
endif()
install(TARGETS offline-subtitles-native RUNTIME DESTINATION .)
install(FILES "${nlohmann_json_SOURCE_DIR}/LICENSE.MIT"
  DESTINATION licenses RENAME nlohmann-json-MIT.txt)
install(FILES "${CMAKE_CURRENT_SOURCE_DIR}/../../LICENSE" DESTINATION .)

option(NATIVE_BUILD_TESTS "Build Windows process-protocol regression tests" OFF)
if(NATIVE_BUILD_TESTS)
  enable_testing()
  add_executable(native-process-smoke tests/process_smoke.cpp process_controller.cpp settings.cpp)
  target_compile_definitions(native-process-smoke PRIVATE
    UNICODE _UNICODE WIN32_LEAN_AND_MEAN NOMINMAX _WIN32_WINNT=0x0A00)
  target_link_libraries(native-process-smoke PRIVATE nlohmann_json::nlohmann_json shell32 ole32 uuid)
  if(MSVC)
    target_compile_options(native-process-smoke PRIVATE /W4 /permissive- /utf-8 /EHsc)
  elseif(MINGW)
    target_link_options(native-process-smoke PRIVATE -municode -static)
  endif()
  add_test(NAME native-process-protocol COMMAND native-process-smoke)
  set_tests_properties(native-process-protocol PROPERTIES TIMEOUT 30)
  add_executable(native-backend-protocol tests/backend_protocol.cpp)
  target_link_libraries(native-backend-protocol PRIVATE nlohmann_json::nlohmann_json)
  if(MSVC)
    target_compile_options(native-backend-protocol PRIVATE /W4 /permissive- /utf-8 /EHsc)
  endif()
  add_test(NAME native-backend-capabilities COMMAND native-backend-protocol)
  add_executable(native-file-hash tests/file_hash.cpp file_hash.cpp)
  target_compile_definitions(native-file-hash PRIVATE
    UNICODE _UNICODE WIN32_LEAN_AND_MEAN NOMINMAX _WIN32_WINNT=0x0A00)
  target_link_libraries(native-file-hash PRIVATE bcrypt)
  if(MSVC)
    target_compile_options(native-file-hash PRIVATE /W4 /permissive- /utf-8 /EHsc)
  elseif(MINGW)
    target_link_options(native-file-hash PRIVATE -static)
  endif()
  add_test(NAME native-overwrite-fingerprint COMMAND native-file-hash)
  add_executable(native-progress-estimate tests/progress_estimate.cpp)
  if(MSVC)
    target_compile_options(native-progress-estimate PRIVATE /W4 /permissive- /utf-8 /EHsc)
  endif()
  add_test(NAME native-progress-estimation COMMAND native-progress-estimate)
  add_executable(native-task-storage tests/task_storage.cpp task_storage.cpp settings.cpp)
  target_compile_definitions(native-task-storage PRIVATE
    UNICODE _UNICODE WIN32_LEAN_AND_MEAN NOMINMAX _WIN32_WINNT=0x0A00)
  target_link_libraries(native-task-storage PRIVATE nlohmann_json::nlohmann_json shell32 ole32 uuid advapi32)
  if(MSVC)
    target_compile_options(native-task-storage PRIVATE /W4 /permissive- /utf-8 /EHsc)
  elseif(MINGW)
    target_link_options(native-task-storage PRIVATE -static)
  endif()
  add_test(NAME native-task-storage-policy COMMAND native-task-storage)
  set_tests_properties(native-task-storage-policy PROPERTIES TIMEOUT 60)
  add_test(NAME native-dpi-layout COMMAND offline-subtitles-native --layout-smoke
    "${CMAKE_CURRENT_BINARY_DIR}/native-layout-report.json")
  set_tests_properties(native-dpi-layout PROPERTIES TIMEOUT 30)
endif()
