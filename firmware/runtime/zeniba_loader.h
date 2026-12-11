// SPDX-License-Identifier: Apache-2.0
//
// Per-instance execution contexts (task P05). Every process instance gets
// its own package root and its own cache of loaded package modules, so two
// instances of the same package hold distinct module objects and two
// packages may use the same module and asset names.
//
// The board header routes every import through zeniba_import() by defining
// mp_builtin___import__ (the hook py/builtin.h provides for ports). An
// import made on a thread that the port reports as bound to an instance with
// a context resolves against that instance only: its cache, then
// non-extensible built-in modules, then files under its package root, then
// extensible built-in modules. Anything else raises ImportError. Every other
// import goes to MicroPython's default importer unchanged. sys.modules, the
// working directory and sys.path are never touched for an instance.
//
// This file depends on MicroPython but not on the Pico SDK, so the unix port
// runs it in tests/unix (host_loader). zeniba_runtime.c supplies the port
// functions on the badge.

#ifndef ZENIBA_LOADER_H
#define ZENIBA_LOADER_H

#include <stdbool.h>
#include <stdint.h>

#include "py/obj.h"

#define ZL_SLOTS 2
// Largest module source or asset read() returns, in bytes.
#define ZL_FILE_MAX (64 * 1024)
// Longest package-relative name accepted by resolve() and read().
#define ZL_NAME_MAX 96
// Longest package root.
#define ZL_ROOT_MAX 64

typedef struct {
    uint32_t contexts;       // contexts created
    uint32_t teardowns;      // contexts torn down
    uint32_t loaded;         // package modules executed successfully
    uint32_t cache_hits;     // imports answered from the instance cache
    uint32_t builtins;       // imports answered by a built-in module
    uint32_t rollbacks;      // modules removed from the cache after a failed load
    uint32_t not_found;      // imports refused: not in the package or firmware
    uint32_t files_read;     // package files read (modules and assets)
    uint32_t paths_rejected; // names refused because they escape the root
} zl_stats_t;

// Port functions.
// Slot of the instance bound to the calling thread, or -1 outside a
// callback.
int zl_port_current_slot(void);
// Serializes the loader's filesystem calls across cores. Never held while
// guest code runs.
void zl_port_files_lock(void);
void zl_port_files_unlock(void);

// Clears every context. Call with no instance running.
void zl_reset(void);
// Creates the slot's context for a new instance: package root `root` (an
// absolute path without a trailing slash) and an empty module cache.
// Raises ValueError for an invalid root.
void zl_context_new(uint8_t slot, mp_obj_t root);
bool zl_context_active(uint8_t slot);
// Imports the entry module `entry` ("main.py", "worker.mpy", ...: one file
// directly under the root) into the slot's context and returns it. The
// calling thread must be bound to the slot. Raises whatever the module
// raises; the module is then absent from the cache.
mp_obj_t zl_load_entry(uint8_t slot, mp_obj_t entry);
// Calls the app object's on_event(ctx, kind, arg) and returns its result.
// The callback is optional: without one the event is dropped and the result
// is None. Raises whatever the callback raises.
mp_obj_t zl_call_event(mp_obj_t app, mp_obj_t ctx, uint32_t kind, uint32_t arg);
// Releases the slot's context: the module cache and the root. Its modules
// become garbage unless something else still refers to them.
void zl_teardown(uint8_t slot);
// Absolute path of the package-relative `name`. Raises ValueError if the
// name is empty, absolute, has an empty, "." or ".." component, or is too
// long.
mp_obj_t zl_resolve(uint8_t slot, mp_obj_t name);
// Contents of a package file as bytes, at most ZL_FILE_MAX.
mp_obj_t zl_read(uint8_t slot, mp_obj_t name);
// The slot's module cache (a dict from module name to module), or None.
mp_obj_t zl_modules(uint8_t slot);
mp_obj_t zl_root(uint8_t slot);
zl_stats_t zl_stats(uint8_t slot);

// mp_builtin___import__ for ports that define it as zeniba_import.
mp_obj_t zeniba_import(size_t n_args, const mp_obj_t *args);

#endif // ZENIBA_LOADER_H
