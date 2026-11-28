# SPDX-License-Identifier: GPL-3.0-or-later
"""Installed Rpp project exercising File API flags and crate identities."""


def fixture(path):
    for directory in ('consumer', 'core', 'first', 'second'):
        (path / directory).mkdir(parents=True)
    (path / 'CMakeLists.txt').write_text('''cmake_minimum_required(VERSION 3.25)
find_package(Rplusplus CONFIG REQUIRED)
project(ProjectExportFixture LANGUAGES CXX Rpp)
add_subdirectory(core)
add_subdirectory(first)
add_subdirectory(second)
add_library(usage STATIC helper.cpp)
target_compile_options(usage INTERFACE
  "$<$<AND:$<CONFIG:Debug>,$<COMPILE_LANGUAGE:Rpp>>:SHELL:--cfg inherited>")
add_subdirectory(consumer)
if(TEST_UNSUPPORTED)
  add_library(pre STATIC pre.rs)
  set_target_properties(pre PROPERTIES RPP_PREPROCESS ON RPP_CRATE_TYPE rlib)
  add_executable(pre_consumer simple.rs)
  target_link_libraries(pre_consumer PRIVATE pre)
  add_library(opaque STATIC opaque.rs)
  set_target_properties(opaque PROPERTIES RPP_CRATE_TYPE rlib)
  target_compile_options(opaque PRIVATE "--extern=external=${CMAKE_CURRENT_BINARY_DIR}/external.rlib")
  add_executable(opaque_consumer other.rs)
  target_link_libraries(opaque_consumer PRIVATE opaque)
endif()
''')
    (path / 'core/CMakeLists.txt').write_text('''add_library(dep STATIC lib.rs)
set_target_properties(dep PROPERTIES
  RPP_CRATE_TYPE rlib RPP_CRATE_NAME actual_name RPP_EDITION 2021 OUTPUT_NAME distinct_artifact)
add_library(cmake_alias ALIAS dep)
''')
    (path / 'core/lib.rs').write_text('pub fn one() -> i32 { 1 }\n')
    (path / 'helper.cpp').write_text('int unused() { return 0; }\n')
    (path / 'consumer/extra.cpp').write_text('int also_unused() { return 0; }\n')
    (path / 'shared.rs').write_text('''#[cfg(first)] pub fn value() -> i32 { 5 }
#[cfg(second)] pub fn value() -> i32 { 6 }
''')
    for name in ('first', 'second'):
        (path / name / 'CMakeLists.txt').write_text(f'''add_library({name}_lib STATIC "${{CMAKE_SOURCE_DIR}}/shared.rs")
set_target_properties({name}_lib PROPERTIES
  RPP_CRATE_TYPE rlib RPP_CRATE_NAME shared_name OUTPUT_NAME {name}_archive)
target_compile_options({name}_lib PRIVATE --cfg={name})
''')
    (path / 'consumer/CMakeLists.txt').write_text(r'''add_executable(app main.rs extra.cpp)
target_link_libraries(app PRIVATE cmake_alias usage)
target_compile_definitions(app PRIVATE NOT_RUST_CFG=1)
add_custom_target(aliases_ready DEPENDS "$<TARGET_FILE:first_lib>" "$<TARGET_FILE:second_lib>")
add_dependencies(aliases_ready first_lib second_lib)
add_dependencies(app aliases_ready)
if(CMAKE_GENERATOR STREQUAL "Unix Makefiles")
  set(relative_response "relative response.args")
else()
  set(relative_response "consumer/relative response.args")
endif()
target_compile_options(app PRIVATE
  "$<$<COMPILE_LANGUAGE:Rpp>:--cfg=target_flag>"
  "$<$<AND:$<COMPILE_LANGUAGE:Rpp>,$<CONFIG:Debug>>:--cfg=debug_cfg>"
  "$<$<AND:$<COMPILE_LANGUAGE:Rpp>,$<CONFIG:Release>>:--cfg=release_cfg>"
  "$<$<COMPILE_LANGUAGE:Rpp>:SHELL:--extern \"renamed=$<TARGET_FILE:dep>\">"
  "$<$<COMPILE_LANGUAGE:Rpp>:--extern=first_import=$<TARGET_FILE:first_lib>>"
  "$<$<COMPILE_LANGUAGE:Rpp>:--extern=second_import=$<TARGET_FILE:second_lib>>"
  "$<$<COMPILE_LANGUAGE:Rpp>:@${CMAKE_CURRENT_SOURCE_DIR}/response.args>"
  "$<$<COMPILE_LANGUAGE:Rpp>:@${relative_response}>")
set_property(SOURCE main.rs APPEND PROPERTY COMPILE_OPTIONS
  [[--cfg=source_flag]] [[--cfg=feature="word space"]] [[--cfg=feature="x$$y"]]
  [[--cfg=feature="cash$flow # quote\" slash\\ end"]])
set_property(SOURCE main.rs APPEND PROPERTY OBJECT_DEPENDS
  "${CMAKE_CURRENT_SOURCE_DIR}/response.args" "${CMAKE_CURRENT_BINARY_DIR}/relative response.args")
''')
    (path / 'consumer/main.rs').write_text(r'''fn main() {
    assert_eq!(actual_name::one() + renamed::one(), 2);
    assert_eq!((first_import::value(), second_import::value()), (5, 6));
    assert!(cfg!(all(target_flag, source_flag, response_cfg, relative_response_cfg, feature="word space")));
    assert!(cfg!(feature="x$$y"));
    assert!(cfg!(feature="cash$flow # quote\" slash\\ end"));
    assert_eq!(cfg!(debug_cfg), cfg!(inherited));
    assert_ne!(cfg!(debug_cfg), cfg!(release_cfg));
    assert!(!cfg!(NOT_RUST_CFG));
}
''')
    (path / 'consumer/response.args').write_bytes(b'--cfg\0response_cfg\0')
    (path / 'pre.rs').write_text('#define VALUE 3\npub fn value() -> i32 { VALUE }\n')
    (path / 'simple.rs').write_text('fn main() { let _ = pre::value(); }\n')
    (path / 'opaque.rs').write_text('pub fn value() -> i32 { external::value() }\n')
    (path / 'other.rs').write_text('fn main() { let _ = opaque::value(); }\n')
