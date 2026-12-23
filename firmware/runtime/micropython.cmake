# SPDX-License-Identifier: Apache-2.0
#
# MicroPython user C module: the ZenibaOS runtime adapter (`_zeniba`), its
# per-instance loader and operation table, the guest IPC module
# (`zeniba_ipc`), and the Rust supervisor it calls.
# Include this from a board's USER_C_MODULES file. The board header must also
# define mp_builtin___import__ as zeniba_import (see zeniba_loader.h).
#
# ZENIBA_RUST_LIB names libzenibaos.a built with the `vm` feature for
# thumbv8m.main-none-eabi. That target uses the soft-float calling convention
# of the vendor MicroPython build; see docs/threaded-vm.md.

if(NOT ZENIBA_RUST_LIB OR NOT EXISTS "${ZENIBA_RUST_LIB}")
    message(FATAL_ERROR "Set ZENIBA_RUST_LIB to libzenibaos.a built with "
        "`cargo build --release --features vm --target thumbv8m.main-none-eabi`")
endif()

add_library(usermod_zeniba INTERFACE)
target_sources(usermod_zeniba INTERFACE
    ${CMAKE_CURRENT_LIST_DIR}/zeniba_runtime.c
    ${CMAKE_CURRENT_LIST_DIR}/zeniba_panic.c
    ${CMAKE_CURRENT_LIST_DIR}/zeniba_relay.c
    ${CMAKE_CURRENT_LIST_DIR}/zeniba_loader.c
    ${CMAKE_CURRENT_LIST_DIR}/zeniba_ops.c
    ${CMAKE_CURRENT_LIST_DIR}/zeniba_ipc.c
    ${CMAKE_CURRENT_LIST_DIR}/zeniba_ipc_py.c
)
target_include_directories(usermod_zeniba INTERFACE ${CMAKE_CURRENT_LIST_DIR})
target_link_libraries(usermod_zeniba INTERFACE "${ZENIBA_RUST_LIB}")
target_link_libraries(usermod INTERFACE usermod_zeniba)

# Every call to these functions from another object file goes to the
# adapter's __wrap_* version, which reaches the original as __real_*:
#   gc_collect          stop-the-world collection with deferred finalisers
#   gc_free, gc_realloc keep the finaliser queue exact
#   mp_thread_create    the adapter owns core 1's life cycle: parkable start,
#                       stack rooted until reset, reuse only after departure
#   mp_thread_deinit    a soft reset retires core 1 at a safepoint first
target_link_options(usermod_zeniba INTERFACE
    "LINKER:--wrap=gc_collect"
    "LINKER:--wrap=gc_free"
    "LINKER:--wrap=gc_realloc"
    "LINKER:--wrap=mp_thread_create"
    "LINKER:--wrap=mp_thread_deinit"
)
