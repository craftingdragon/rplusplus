cmake_minimum_required(VERSION 3.25)
find_package(Rplusplus CONFIG REQUIRED)
project(RppSensor LANGUAGES CXX Rpp)

add_library(units STATIC rust/units.rs)
set_target_properties(units PROPERTIES RPP_CRATE_TYPE rlib)
add_library(stats STATIC rust/stats.rs)
set_target_properties(stats PROPERTIES RPP_CRATE_TYPE rlib
  RPP_RUSTC_ENV "BUILD_CONFIGURATION=$<CONFIG>")
target_link_libraries(stats PRIVATE units)
target_compile_options(stats PRIVATE "$<$<CONFIG:Debug>:--cfg=sensor_debug>")

add_executable(sensor cpp/main.cpp rust/bridge.rs)
set_target_properties(sensor PROPERTIES RPP_ENTRY_LANGUAGE CXX)
target_compile_features(sensor PRIVATE cxx_std_17)
target_include_directories(sensor PRIVATE cpp)
target_link_libraries(sensor PRIVATE stats)

enable_testing()
add_test(NAME sensor-result COMMAND sensor)
