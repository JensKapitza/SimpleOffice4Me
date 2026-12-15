# SPDX-License-Identifier: GPL-3.0-or-later
cmake_minimum_required(VERSION 3.22.1)
project(SimpleOfficeAndroidPiper LANGUAGES C CXX)

if(NOT ANDROID OR NOT ESPEAK_DIR OR NOT PIPER_DIR OR NOT ORT_DIR)
    message(FATAL_ERROR "Configure through tools/build_android_piper.sh with pinned dependencies")
endif()
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)
foreach(opt BUILD_SHARED_LIBS ENABLE_TESTS BUILD_TESTING COMPILE_INTONATIONS
            USE_ASYNC USE_LIBPCAUDIO USE_LIBSONIC USE_MBROLA USE_KLATT USE_SPEECHPLAYER)
    set(${opt} OFF CACHE BOOL "Only offline Piper phonemes are needed" FORCE)
endforeach()
add_subdirectory("${ESPEAK_DIR}" espeak EXCLUDE_FROM_ALL)
add_library(piper_onnx SHARED IMPORTED)
set_target_properties(piper_onnx PROPERTIES
    IMPORTED_LOCATION "${ORT_DIR}/jni/${ANDROID_ABI}/libonnxruntime.so"
    INTERFACE_INCLUDE_DIRECTORIES "${ORT_DIR}/headers")
add_library(simpleoffice_piper SHARED
    android_piper.cpp
    "${PIPER_DIR}/libpiper/src/piper.cpp"
    "${PIPER_DIR}/libpiper/src/chinese_phonemizer.cpp")
target_include_directories(simpleoffice_piper PRIVATE
    "${PIPER_DIR}/libpiper/include" "${ESPEAK_DIR}/src/include")
target_compile_definitions(simpleoffice_piper PRIVATE PIPER_VERSION="1.8.0")
# eSpeak's private compatibility headers must not shadow the NDK's C headers
# while compiling Piper. Keep the configured eSpeak target and its link deps.
add_library(piper_espeak_link INTERFACE)
target_link_libraries(piper_espeak_link INTERFACE "$<LINK_ONLY:espeak-ng>")
target_link_libraries(simpleoffice_piper PRIVATE piper_onnx piper_espeak_link)
set_target_properties(simpleoffice_piper PROPERTIES CXX_VISIBILITY_PRESET hidden
    VISIBILITY_INLINES_HIDDEN TRUE)
target_link_options(simpleoffice_piper PRIVATE "-Wl,--exclude-libs,ALL" "-Wl,-z,max-page-size=16384")

add_executable(piper_native_acceptance native_acceptance.cpp)
target_link_libraries(piper_native_acceptance PRIVATE simpleoffice_piper)
target_link_options(piper_native_acceptance PRIVATE "-Wl,-z,max-page-size=16384")
