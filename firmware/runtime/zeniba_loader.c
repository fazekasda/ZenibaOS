// SPDX-License-Identifier: Apache-2.0
//
// Per-instance execution contexts and the package import resolver. See
// zeniba_loader.h and docs/instance-loader.md.

#include <string.h>

#include "py/bc.h"
#include "py/builtin.h"
#include "py/compile.h"
#include "py/lexer.h"
#include "py/objmodule.h"
#include "py/persistentcode.h"
#include "py/runtime.h"
#include "py/stream.h"
#include "extmod/vfs.h"

#include "zeniba_loader.h"

#if !MICROPY_ENABLE_COMPILER || !MICROPY_VFS
#error "the ZenibaOS loader needs the compiler and the VFS"
#endif

// The package root of each slot's instance (a str), its module cache (a
// dict from full module name to module) and its owner token. All three are
// MP_OBJ_NULL while the slot has no context. Only the slot's own dispatcher
// writes them.
MP_REGISTER_ROOT_POINTER(mp_obj_t zeniba_pkg_root[2]);
MP_REGISTER_ROOT_POINTER(mp_obj_t zeniba_pkg_modules[2]);
MP_REGISTER_ROOT_POINTER(mp_obj_t zeniba_pkg_owner[2]);

#define ROOT(slot) (MP_STATE_VM(zeniba_pkg_root)[slot])
#define CACHE(slot) (MP_STATE_VM(zeniba_pkg_modules)[slot])
#define OWNER(slot) (MP_STATE_VM(zeniba_pkg_owner)[slot])

// Every context gets a new owner token, an object of this type with no
// contents. Each module the context creates stores it in its globals under
// __zeniba_owner__ before any of its code runs. The token is compared by
// identity, so a context that reuses a slot, another instance of the same
// package and an instance whose root shares a prefix all have different
// tokens. A token stays alive as long as a module that carries it, so its
// address is never reused while one of those modules can still run.
static MP_DEFINE_CONST_OBJ_TYPE(zl_owner_type, MP_QSTR___zeniba_owner__, MP_TYPE_FLAG_NONE);

// Modules of each slot whose load() is running, innermost first. The nodes
// live on load()'s stack. Only the slot's own dispatcher imports for the slot.
typedef struct zl_loading {
    mp_obj_t module;
    struct zl_loading *next;
} zl_loading_t;

static zl_loading_t *loading[ZL_SLOTS];

#define READ_CHUNK 512

static zl_stats_t stats[ZL_SLOTS];

// ---- names and paths ----

// A package-relative path: non-empty components separated by '/', none of
// them "." or "..", no backslash or NUL, not absolute.
static bool valid_relative(const char *s, size_t len, size_t max) {
    if (len == 0 || len > max || s[0] == '/') {
        return false;
    }
    size_t start = 0;
    for (size_t i = 0; i <= len; ++i) {
        if (i == len || s[i] == '/') {
            size_t n = i - start;
            if (n == 0 || (n == 1 && s[start] == '.') || (n == 2 && s[start] == '.' && s[start + 1] == '.')) {
                return false;
            }
            start = i + 1;
        } else if (s[i] == '\\' || s[i] == '\0') {
            return false;
        }
    }
    return true;
}

static bool is_identifier(const char *s, size_t len) {
    if (len == 0 || (s[0] >= '0' && s[0] <= '9')) {
        return false;
    }
    for (size_t i = 0; i < len; ++i) {
        char c = s[i];
        if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_')) {
            return false;
        }
    }
    return true;
}

static void reject_path(uint8_t slot) {
    stats[slot].paths_rejected++;
    mp_raise_ValueError(MP_ERROR_TEXT("path outside the package"));
}

// root + "/" + rel. Leaves room for a ".mpy" suffix within the port's
// path limit.
static void join(vstr_t *path, const char *base, size_t base_len, const char *rel, size_t rel_len) {
    if (base_len + 1 + rel_len + 5 > MICROPY_ALLOC_PATH_MAX) {
        mp_raise_ValueError(MP_ERROR_TEXT("path too long"));
    }
    vstr_add_strn(path, base, base_len);
    vstr_add_char(path, '/');
    vstr_add_strn(path, rel, rel_len);
}

static const char *root_str(uint8_t slot, size_t *len) {
    if (slot >= ZL_SLOTS || ROOT(slot) == MP_OBJ_NULL) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("no package context"));
    }
    return mp_obj_str_get_data(ROOT(slot), len);
}

// ---- filesystem, serialized across cores ----

static mp_import_stat_t locked_stat(const char *path) {
    zl_port_files_lock();
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        mp_import_stat_t st = mp_import_stat(path);
        nlr_pop();
        zl_port_files_unlock();
        return st;
    }
    zl_port_files_unlock();
    nlr_jump(nlr.ret_val);
}

// Reads the whole file at `path` into `out`, at most ZL_FILE_MAX bytes.
static void locked_read(uint8_t slot, const char *path, size_t path_len, vstr_t *out) {
    mp_obj_t args[2] = {mp_obj_new_str(path, path_len), MP_OBJ_NEW_QSTR(MP_QSTR_rb)};
    vstr_init(out, READ_CHUNK);
    mp_obj_t volatile file = MP_OBJ_NULL;
    bool volatile too_large = false;
    zl_port_files_lock();
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        file = mp_vfs_open(2, args, (mp_map_t *)&mp_const_empty_map);
        for (;;) {
            char *p = vstr_add_len(out, READ_CHUNK);
            int err = 0;
            mp_uint_t n = mp_stream_rw(file, p, READ_CHUNK, &err, MP_STREAM_RW_READ);
            if (n == MP_STREAM_ERROR) {
                mp_raise_OSError(err);
            }
            vstr_cut_tail_bytes(out, READ_CHUNK - n);
            if (out->len > ZL_FILE_MAX) {
                too_large = true;
                break;
            }
            if (n < READ_CHUNK) {
                break;
            }
        }
        mp_obj_t f = file;
        file = MP_OBJ_NULL;
        mp_stream_close(f);
        nlr_pop();
    } else {
        if (file != MP_OBJ_NULL) {
            nlr_buf_t inner;
            if (nlr_push(&inner) == 0) {
                mp_stream_close(file);
                nlr_pop();
            }
        }
        zl_port_files_unlock();
        nlr_jump(nlr.ret_val);
    }
    zl_port_files_unlock();
    if (too_large) {
        mp_raise_ValueError(MP_ERROR_TEXT("file too large"));
    }
    stats[slot].files_read++;
}

// ---- loading ----

static mp_obj_t new_module(uint8_t slot, qstr name) {
    mp_module_context_t *o = m_new_obj(mp_module_context_t);
    memset(o, 0, sizeof(*o));
    o->module.base.type = &mp_type_module;
    o->module.globals = MP_OBJ_TO_PTR(mp_obj_new_dict(MICROPY_MODULE_DICT_SIZE));
    mp_obj_t g = MP_OBJ_FROM_PTR(o->module.globals);
    mp_obj_dict_store(g, MP_OBJ_NEW_QSTR(MP_QSTR___name__), MP_OBJ_NEW_QSTR(name));
    mp_obj_dict_store(g, MP_OBJ_NEW_QSTR(MP_QSTR___zeniba_owner__), OWNER(slot));
    return MP_OBJ_FROM_PTR(o);
}

static bool is_loading(uint8_t slot, mp_obj_t module) {
    for (const zl_loading_t *l = loading[slot]; l != NULL; l = l->next) {
        if (l->module == module) {
            return true;
        }
    }
    return false;
}

// Removes the parent's binding `level` if it is `module`.
static void detach(mp_obj_t outer, qstr level, mp_obj_t module) {
    if (outer == MP_OBJ_NULL || !mp_obj_is_type(outer, &mp_type_module)) {
        return;
    }
    mp_map_t *g = &mp_obj_module_get_globals(outer)->map;
    if (g->is_fixed) {
        return;
    }
    mp_map_elem_t *e = mp_map_lookup(g, MP_OBJ_NEW_QSTR(level), MP_MAP_LOOKUP);
    if (e != NULL && e->value == module) {
        mp_map_lookup(g, MP_OBJ_NEW_QSTR(level), MP_MAP_LOOKUP_REMOVE_IF_FOUND);
    }
}

#if MICROPY_PERSISTENT_CODE_LOAD
// As builtinimport.c's do_execute_proto_fun().
static void run_proto(mp_module_context_t *ctx, mp_proto_fun_t proto_fun) {
    mp_obj_dict_t *globals = ctx->module.globals;
    nlr_jump_callback_node_globals_locals_t saved;
    saved.globals = mp_globals_get();
    saved.locals = mp_locals_get();
    mp_globals_set(globals);
    mp_locals_set(globals);
    nlr_push_jump_callback(&saved.callback, mp_globals_locals_set_from_nlr_jump_callback);
    mp_obj_t fun = mp_make_function_from_proto_fun(proto_fun, ctx, NULL);
    mp_call_function_0(fun);
    nlr_pop_jump_callback(true);
}
#endif

static bool has_suffix(const char *s, size_t len, const char *suffix) {
    size_t n = strlen(suffix);
    return len >= n && memcmp(s + len - n, suffix, n) == 0;
}

// Executes the .py or .mpy file at `path` in the module's globals.
static void execute(uint8_t slot, mp_obj_t module, const char *path, size_t path_len) {
    mp_module_context_t *ctx = MP_OBJ_TO_PTR(module);
    vstr_t src;
    locked_read(slot, path, path_len, &src);
    qstr file = qstr_from_strn(path, path_len);
    #if MICROPY_MODULE___FILE__
    mp_store_attr(module, MP_QSTR___file__, MP_OBJ_NEW_QSTR(file));
    #endif
    if (has_suffix(path, path_len, ".mpy")) {
        #if MICROPY_PERSISTENT_CODE_LOAD
        mp_compiled_module_t cm;
        cm.context = ctx;
        mp_raw_code_load_mem((const byte *)src.buf, src.len, &cm);
        run_proto(cm.context, cm.rc);
        #else
        mp_raise_msg(&mp_type_ImportError, MP_ERROR_TEXT(".mpy not supported"));
        #endif
    } else {
        // The lexer reads the source from the buffer, which stays reachable
        // through it until parsing ends.
        mp_lexer_t *lex = mp_lexer_new_from_str_len(file, src.buf, src.len, 0);
        mp_parse_compile_execute(lex, MP_PARSE_FILE_INPUT, ctx->module.globals, ctx->module.globals);
    }
}

// Finds "<base>.py" or "<base>.mpy". Leaves the found path in `path`.
static bool find_source(vstr_t *path) {
    size_t base = path->len;
    vstr_add_str(path, ".py");
    if (locked_stat(vstr_null_terminated_str(path)) == MP_IMPORT_STAT_FILE) {
        return true;
    }
    #if MICROPY_PERSISTENT_CODE_LOAD
    path->len = base;
    vstr_add_str(path, ".mpy");
    if (locked_stat(vstr_null_terminated_str(path)) == MP_IMPORT_STAT_FILE) {
        return true;
    }
    #endif
    path->len = base;
    return false;
}

// Creates module `full`, enters it in the cache before running any of its
// code, so a circular import finds the partly initialised module, and runs
// it. A package directory gets __path__ and runs its __init__ if present.
// While it runs the module is listed in loading[slot], and attach() never
// binds it to a parent. If loading raises, the module leaves the cache, and
// the parent `outer` if it is bound there as `level`, and the exception
// propagates. Modules it imported successfully stay.
static mp_obj_t load(uint8_t slot, qstr full, vstr_t *path, bool is_dir, mp_obj_t outer, qstr level) {
    mp_obj_t cache = CACHE(slot);
    mp_obj_t module = new_module(slot, full);
    mp_obj_dict_store(cache, MP_OBJ_NEW_QSTR(full), module);
    zl_loading_t self = {module, loading[slot]};
    loading[slot] = &self;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        if (is_dir) {
            mp_store_attr(module, MP_QSTR___path__, mp_obj_new_str(path->buf, path->len));
            vstr_add_str(path, "/__init__");
            if (find_source(path)) {
                execute(slot, module, path->buf, path->len);
            }
        } else {
            execute(slot, module, path->buf, path->len);
        }
        nlr_pop();
    } else {
        if (loading[slot] == &self) {
            loading[slot] = self.next;
        }
        mp_map_t *map = mp_obj_dict_get_map(cache);
        mp_map_elem_t *e = mp_map_lookup(map, MP_OBJ_NEW_QSTR(full), MP_MAP_LOOKUP);
        if (e != NULL && e->value == module) {
            mp_map_lookup(map, MP_OBJ_NEW_QSTR(full), MP_MAP_LOOKUP_REMOVE_IF_FOUND);
        }
        detach(outer, level, module);
        stats[slot].rollbacks++;
        nlr_jump(nlr.ret_val);
    }
    if (loading[slot] == &self) {
        loading[slot] = self.next;
    }
    stats[slot].loaded++;
    return module;
}

// Binds a cached submodule to its parent package if the parent lacks the
// name. A package whose __init__ raised after importing a submodule leaves
// the cache while the submodule stays. The next import creates a new parent
// module, and its submodule imports are then answered from the cache, which
// would leave the new parent without the attribute. The submodule keeps its
// identity. A name the package bound itself, in its __init__ or later, is
// never overwritten, and a parent that is not a package of this instance (no
// __path__ in its own globals) is left alone. A submodule that is still
// loading, reached through a circular import, is returned but not bound: as
// in CPython, the parent gets it only once it has loaded.
static void attach(uint8_t slot, mp_obj_t outer, qstr level, mp_obj_t module) {
    if (!mp_obj_is_type(outer, &mp_type_module) || is_loading(slot, module)) {
        return;
    }
    mp_map_t *g = &mp_obj_module_get_globals(outer)->map;
    if (g->is_fixed || mp_map_lookup(g, MP_OBJ_NEW_QSTR(MP_QSTR___path__), MP_MAP_LOOKUP) == NULL) {
        return;
    }
    if (mp_map_lookup(g, MP_OBJ_NEW_QSTR(level), MP_MAP_LOOKUP) == NULL) {
        mp_obj_dict_store(MP_OBJ_FROM_PTR(mp_obj_module_get_globals(outer)), MP_OBJ_NEW_QSTR(level), module);
    }
}

MP_NORETURN static void not_found(uint8_t slot, qstr name) {
    stats[slot].not_found++;
    mp_raise_msg_varg(&mp_type_ImportError, MP_ERROR_TEXT("no module named '%q'"), name);
}

// One component of a dotted import, as builtinimport.c's
// process_import_at_level() but against the instance: its cache, then
// non-extensible built-ins, then the package, then extensible built-ins.
static mp_obj_t import_level(uint8_t slot, qstr full, qstr level, mp_obj_t outer) {
    mp_map_elem_t *e = mp_map_lookup(mp_obj_dict_get_map(CACHE(slot)), MP_OBJ_NEW_QSTR(full), MP_MAP_LOOKUP);
    if (e != NULL) {
        stats[slot].cache_hits++;
        if (outer != MP_OBJ_NULL) {
            attach(slot, outer, level, e->value);
        }
        return e->value;
    }
    size_t level_len;
    const char *level_str = (const char *)qstr_data(level, &level_len);
    if (!is_identifier(level_str, level_len)) {
        not_found(slot, full);
    }
    VSTR_FIXED(path, MICROPY_ALLOC_PATH_MAX);
    if (outer == MP_OBJ_NULL) {
        mp_obj_t builtin = mp_module_get_builtin(level, false);
        if (builtin != MP_OBJ_NULL) {
            stats[slot].builtins++;
            return builtin;
        }
        size_t root_len;
        const char *root = root_str(slot, &root_len);
        join(&path, root, root_len, level_str, level_len);
    } else {
        // Only a package of this instance has a __path__ to search.
        mp_obj_t dest[2];
        mp_load_method_maybe(outer, MP_QSTR___path__, dest);
        if (dest[0] == MP_OBJ_NULL) {
            not_found(slot, full);
        }
        size_t base_len;
        const char *base = mp_obj_str_get_data(dest[0], &base_len);
        join(&path, base, base_len, level_str, level_len);
    }
    mp_import_stat_t st = locked_stat(vstr_null_terminated_str(&path));
    bool is_dir = st == MP_IMPORT_STAT_DIR;
    if (!is_dir && !find_source(&path)) {
        #if MICROPY_HAVE_REGISTERED_EXTENSIBLE_MODULES
        if (outer == MP_OBJ_NULL) {
            mp_obj_t builtin = mp_module_get_builtin(level, true);
            if (builtin != MP_OBJ_NULL) {
                stats[slot].builtins++;
                return builtin;
            }
        }
        #endif
        not_found(slot, full);
    }
    mp_obj_t module = load(slot, full, &path, is_dir, outer, level);
    if (outer != MP_OBJ_NULL) {
        mp_store_attr(outer, level, module);
    }
    return module;
}

// Whether globals `g` are those of a module this instance's context
// created: a cached module, or one that a failed import removed from the
// cache. Code of such a detached module stays reachable through modules that
// imported it during a circular import. Modules of an earlier instance in
// the same slot and of another instance carry another owner token.
static bool owns_globals(uint8_t slot, mp_map_t *g) {
    mp_map_elem_t *e = mp_map_lookup(g, MP_OBJ_NEW_QSTR(MP_QSTR___zeniba_owner__), MP_MAP_LOOKUP);
    return e != NULL && OWNER(slot) != MP_OBJ_NULL && e->value == OWNER(slot);
}

// Turns a relative import into an absolute one, as builtinimport.c's
// evaluate_relative_import(). The importing module must belong to this
// instance.
static qstr resolve_relative(uint8_t slot, mp_int_t level, const char *name, size_t name_len, mp_obj_t globals) {
    if (!mp_obj_is_type(globals, &mp_type_dict)) {
        mp_raise_TypeError(NULL);
    }
    mp_map_t *g = mp_obj_dict_get_map(globals);
    mp_map_elem_t *e = mp_map_lookup(g, MP_OBJ_NEW_QSTR(MP_QSTR___name__), MP_MAP_LOOKUP);
    if (e == NULL || !mp_obj_is_str(e->value) || !owns_globals(slot, g)) {
        mp_raise_msg(&mp_type_ImportError, MP_ERROR_TEXT("can't perform relative import"));
    }
    size_t cur_len;
    const char *cur = mp_obj_str_get_data(e->value, &cur_len);
    if (mp_map_lookup(g, MP_OBJ_NEW_QSTR(MP_QSTR___path__), MP_MAP_LOOKUP) != NULL) {
        // A package's relative imports start inside it.
        --level;
    }
    const char *p = cur + cur_len;
    while (level && p > cur) {
        if (*--p == '.') {
            --level;
        }
    }
    if (p == cur) {
        mp_raise_msg(&mp_type_ImportError, MP_ERROR_TEXT("can't perform relative import"));
    }
    size_t base = (size_t)(p - cur);
    vstr_t out;
    vstr_init(&out, base + 1 + name_len);
    vstr_add_strn(&out, cur, base);
    if (name_len != 0) {
        vstr_add_char(&out, '.');
        vstr_add_strn(&out, name, name_len);
    }
    qstr q = qstr_from_strn(out.buf, out.len);
    vstr_clear(&out);
    return q;
}

mp_obj_t zeniba_import(size_t n_args, const mp_obj_t *args) {
    int bound = zl_port_current_slot();
    if (bound < 0 || bound >= ZL_SLOTS || CACHE(bound) == MP_OBJ_NULL) {
        return mp_builtin___import___default(n_args, args);
    }
    uint8_t slot = (uint8_t)bound;
    mp_obj_t fromtuple = mp_const_none;
    mp_int_t level = 0;
    if (n_args >= 4) {
        fromtuple = args[3];
        if (n_args >= 5) {
            level = MP_OBJ_SMALL_INT_VALUE(args[4]);
            if (level < 0) {
                mp_raise_ValueError(NULL);
            }
        }
    }
    size_t len;
    const char *name = mp_obj_str_get_data(args[0], &len);
    if (level != 0) {
        mp_obj_t globals = n_args >= 2 && args[1] != mp_const_none ? args[1] : MP_OBJ_FROM_PTR(mp_globals_get());
        qstr abs = resolve_relative(slot, level, name, len, globals);
        name = qstr_str(abs);
        len = strlen(name);
    }
    if (len == 0) {
        mp_raise_ValueError(NULL);
    }
    mp_obj_t top = MP_OBJ_NULL, outer = MP_OBJ_NULL;
    size_t start = 0;
    for (size_t i = 1; i <= len; ++i) {
        if (i == len || name[i] == '.') {
            qstr full = qstr_from_strn(name, i);
            qstr level_name = qstr_from_strn(name + start, i - start);
            outer = import_level(slot, full, level_name, outer);
            if (top == MP_OBJ_NULL) {
                top = outer;
            }
            start = i + 1;
        }
    }
    return fromtuple != mp_const_none ? outer : top;
}

// ---- contexts ----

void zl_reset(void) {
    for (size_t i = 0; i < ZL_SLOTS; ++i) {
        ROOT(i) = MP_OBJ_NULL;
        CACHE(i) = MP_OBJ_NULL;
        OWNER(i) = MP_OBJ_NULL;
        loading[i] = NULL;
    }
    memset(stats, 0, sizeof(stats));
}

void zl_context_new(uint8_t slot, mp_obj_t root) {
    if (slot >= ZL_SLOTS) {
        mp_raise_ValueError(NULL);
    }
    size_t len;
    const char *s = mp_obj_str_get_data(root, &len);
    if (len < 2 || len > ZL_ROOT_MAX || s[0] != '/' || !valid_relative(s + 1, len - 1, ZL_ROOT_MAX)) {
        mp_raise_ValueError(MP_ERROR_TEXT("invalid package root"));
    }
    mp_obj_t cache = mp_obj_new_dict(0);
    mp_obj_base_t *owner = mp_obj_malloc(mp_obj_base_t, &zl_owner_type);
    ROOT(slot) = mp_obj_new_str(s, len);
    CACHE(slot) = cache;
    OWNER(slot) = MP_OBJ_FROM_PTR(owner);
    loading[slot] = NULL;
    stats[slot].contexts++;
}

bool zl_context_active(uint8_t slot) {
    return slot < ZL_SLOTS && CACHE(slot) != MP_OBJ_NULL;
}

mp_obj_t zl_load_entry(uint8_t slot, mp_obj_t entry) {
    size_t len, root_len;
    const char *s = mp_obj_str_get_data(entry, &len);
    const char *root = root_str(slot, &root_len);
    size_t stem;
    if (has_suffix(s, len, ".py")) {
        stem = len - 3;
    #if MICROPY_PERSISTENT_CODE_LOAD
    } else if (has_suffix(s, len, ".mpy")) {
        stem = len - 4;
    #endif
    } else {
        mp_raise_ValueError(MP_ERROR_TEXT("entry must be a .py file in the package root"));
    }
    if (!is_identifier(s, stem)) {
        mp_raise_ValueError(MP_ERROR_TEXT("entry must be a .py file in the package root"));
    }
    qstr name = qstr_from_strn(s, stem);
    mp_map_elem_t *e = mp_map_lookup(mp_obj_dict_get_map(CACHE(slot)), MP_OBJ_NEW_QSTR(name), MP_MAP_LOOKUP);
    if (e != NULL) {
        return e->value;
    }
    VSTR_FIXED(path, MICROPY_ALLOC_PATH_MAX);
    join(&path, root, root_len, s, len);
    if (locked_stat(vstr_null_terminated_str(&path)) != MP_IMPORT_STAT_FILE) {
        not_found(slot, name);
    }
    return load(slot, name, &path, false, MP_OBJ_NULL, MP_QSTRnull);
}

mp_obj_t zl_call_event(mp_obj_t app, mp_obj_t ctx, uint32_t kind, uint32_t arg) {
    mp_obj_t on_event[5];
    // The shell posts events the app never asked for, so an app that handles
    // none must not be stopped by them. The protected load also takes an
    // AttributeError from the app's own __getattr__ for "no callback"; it ends
    // before the call, so the callback's own errors still get out.
    mp_load_method_protected(app, MP_QSTR_on_event, on_event, false);
    if (on_event[0] == MP_OBJ_NULL) {
        return mp_const_none;
    }
    on_event[2] = ctx;
    on_event[3] = mp_obj_new_int_from_uint(kind);
    on_event[4] = mp_obj_new_int_from_uint(arg);
    return mp_call_method_n_kw(3, 0, on_event);
}

void zl_teardown(uint8_t slot) {
    if (slot >= ZL_SLOTS) {
        return;
    }
    if (CACHE(slot) != MP_OBJ_NULL) {
        stats[slot].teardowns++;
    }
    CACHE(slot) = MP_OBJ_NULL;
    ROOT(slot) = MP_OBJ_NULL;
    OWNER(slot) = MP_OBJ_NULL;
    loading[slot] = NULL;
}

mp_obj_t zl_resolve(uint8_t slot, mp_obj_t name) {
    size_t len, root_len;
    const char *s = mp_obj_str_get_data(name, &len);
    const char *root = root_str(slot, &root_len);
    if (!valid_relative(s, len, ZL_NAME_MAX)) {
        reject_path(slot);
    }
    VSTR_FIXED(path, MICROPY_ALLOC_PATH_MAX);
    join(&path, root, root_len, s, len);
    return mp_obj_new_str(path.buf, path.len);
}

mp_obj_t zl_read(uint8_t slot, mp_obj_t name) {
    mp_obj_t path = zl_resolve(slot, name);
    size_t len;
    const char *p = mp_obj_str_get_data(path, &len);
    vstr_t data;
    locked_read(slot, p, len, &data);
    return mp_obj_new_bytes_from_vstr(&data);
}

mp_obj_t zl_modules(uint8_t slot) {
    return slot < ZL_SLOTS && CACHE(slot) != MP_OBJ_NULL ? CACHE(slot) : mp_const_none;
}

mp_obj_t zl_root(uint8_t slot) {
    return slot < ZL_SLOTS && ROOT(slot) != MP_OBJ_NULL ? ROOT(slot) : mp_const_none;
}

zl_stats_t zl_stats(uint8_t slot) {
    zl_stats_t none = {0};
    return slot < ZL_SLOTS ? stats[slot] : none;
}
