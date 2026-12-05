# SPDX-License-Identifier: Apache-2.0
#
# MicroPython user C module: the ZenibaOS runtime adapter (`_zeniba`) and the
# Rust supervisor it calls. Include this from a board's USER_C_MODULES file.
#
# ZENIBA_RUST_LIB names libzenibaos.a built with the `vm` feature for
# thumbv8m.main-none-eabi. That target uses the soft-float calling convention
# of the vendor MicroPython build; see docs/threaded-vm.md.

if(NOT ZENIBA_RUST_LIB OR NOT EXISTS "${ZENIBA_RUST_LIB}")
    message(FATAL_ERROR "Set ZENIBA_RUST_LIB to libzenibaos.a built with "
        "`cargo build --release --features vm --target thumbv8m.main-none-eabi`")
endif()

add_library(usermod_zeniba INTERFACE)
target_sources(usermod_zeniba INTERFACE ${CMAKE_CURRENT_LIST_DIR}/zeniba_runtime.c)
target_include_directories(usermod_zeniba INTERFACE ${CMAKE_CURRENT_LIST_DIR})
target_link_libraries(usermod_zeniba INTERFACE "${ZENIBA_RUST_LIB}")
target_link_libraries(usermod INTERFACE usermod_zeniba)

# Stop-the-world collection: every call to the port's gc_collect() from another
# object file goes to __wrap_gc_collect in zeniba_runtime.c, which parks the
# other core and then calls the port's collector as __real_gc_collect.
target_link_options(usermod_zeniba INTERFACE "LINKER:--wrap=gc_collect")
