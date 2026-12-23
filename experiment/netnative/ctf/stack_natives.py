# SPDX-License-Identifier: Apache-2.0
"""The calls through pointers of every native call of the native networking images (K03).

stack.py adds these to its own tables, which cover the access point. tufty2350-netnative
has a part of these functions; tufty2350-ctf has them all. The entries have the form that
stack.py describes, and two more:

  "@table"       every function that a constant table of the image names
  "@table:part"  those of them with part in their name
  (f, g, h)      in EDGES: h, with the frames of f and g above it

A new native call needs no entry here: stack.py takes them from the link map. A new
call through a pointer does. The check names the function and how it got there.
"""

S = "(znet_radio_service.c)"
D = "(znet_radio_dispatch.c)"
N = "(zeniba_net_service.c)"

SETTINGS = ["@settings_service"]
CIPHER = ["@aes_info", "@gcm_aes_info"]
PK = ("rsa", "eckey", "ecdsa", "eckeydh")
SUMS = ["ssl_update_checksum_start", "ssl_update_checksum_sha256", "ssl_update_checksum_sha384"]
PRF = ["tls_prf_sha256", "tls_prf_sha384"]
VERIFY = ["ssl_calc_verify_tls_sha256", "ssl_calc_verify_tls_sha384"]
FINISHED = ["ssl_calc_finished_tls_sha256", "ssl_calc_finished_tls_sha384"]
RNG = ["mbedtls_ctr_drbg_random"]
STREAM = ["@vfs_fat_textio_stream_p", "@vfs_fat_fileio_stream_p"]
BUS_READ, BUS_WRITE = "_ZN12_GLOBAL__N_18bus_readEPvPhj", "_ZN12_GLOBAL__N_19bus_writeEPvPKhjb"
READER = ["mp_reader_mem_readbyte"]

# zeniba_wifi_native.c: the calls of Python, the table of the runtime, the Rust
# service. zw_NAME calls lk_NAME, and that one znx_wifi_NAME.
RULES = ("load valid save select forget replace edit start reconnect request result poll join_network "
         "cancel_join trial disable forget_network forget_all source").split()

CALLS = {"lk_" + r: ["znx_wifi_" + r] for r in RULES + ["reset", "attach"]}
CALLS.update({"zw_" + r: ["lk_" + r] for r in RULES if r not in ("valid", "request", "result", "trial", "source")})
CALLS.update({"znx_wifi_" + r: SETTINGS for r in RULES + ["attach"]})
CALLS.update({"zn_time_" + r: ["znx_time_" + r] for r in "query cancel result rtt_ms shutdown utc wait_ms ignored".split()})
CALLS.update({
    "lk_poll": ["znx_wifi_poll", "znx_wifi_trial"],
    "lk_join_network": ["znx_wifi_join_network", "znx_wifi_trial"],
    "lk_cancel_join": ["znx_wifi_cancel_join", "znx_wifi_trial"],
    "zw_current": ["lk_load"], "valid": ["lk_valid"], "result_of": ["lk_result"], "fa_result": ["lk_result"],
    # The bodies that zw_save, zw_select and zw_forget share with the facade.
    "save_call": ["lk_save"], "select_call": ["lk_select"], "forget_call": ["lk_forget"],
    "trial_or_none": ["lk_trial"], "zw_set_power_save": ["sv_set_power_save"],
    "zw_status": ["lk_load", "lk_source", "sv_details", "sv_failure", "sv_link", "sv_live_transfers", "sv_network"],
    "fa_reconnect": ["lk_request"], "fa_link": ["sv_link"], "network_attr": ["sv_link"],
    "query_settle": ["sv_time_result", "sv_time_rtt"],
    "tq_utc": ["sv_time_utc"], "tq_cancel": ["zwn_port_system", "sv_time_cancel"], "tq_attr": ["sv_time_ignored"],
    "sv_time_wait_ms(zeniba_wifi_native.c)": ["sv_time_wait_ms" + N], "sv_query_time": ["zwn_port_system", "sv_time_query"],
    "zwn_attach": ["lk_attach", "sv_set_power_save"], "zwn_reset": ["lk_reset", "sv_time_cancel"], "zwn_init": ["lk_reset"],
    "znr_saved_join_settle": ["zwn_port_lock", "zwn_port_unlock"],
    "_ZN79_$LT$zenibaos..net..ffi..wifi..CSvc$u20$as$u20$zenibaos..net..join..Service$GT$9configure": SETTINGS,
    "_ZN8zenibaos3net4join4Wifi10go_offline": SETTINGS, "_ZN8zenibaos3net4join4Wifi9reconnect": SETTINGS,
    # Without link time optimization (tufty2350-netnative) the service's calls stay in
    # these, and Rust writes the number of an error through a trait object.
    "_ZN8zenibaos3net3ffi4sync13Cell$LT$T$GT$4with": SETTINGS,
    "_ZN8zenibaos3net4join4Wifi11cancel_join": SETTINGS, "_ZN8zenibaos3net4join4Wifi12join_network": SETTINGS,
    "_ZN8zenibaos3net4join4Wifi4poll": SETTINGS, "_ZN8zenibaos3net4join4Wifi5start": SETTINGS,
    "_ZN8zenibaos3net4join4Wifi7disable": SETTINGS,
    "_ZN4core3fmt9Formatter12pad_integral": [256], "_ZN4core3fmt9Formatter12pad_integral12write_prefix": [256],
    # Transfers, and what an app holds when it stops. Nothing here sets a hook for a
    # cancelled operation (zo_set_cancel_hook()) or for a stopped slot.
    "facade_open": ["lg_validate", "lg_open", "lg_close"], "facade_transfer": ["lg_find"],
    "live_state": ["lg_live"], "transfer_close": ["lg_close"], "transfer_header": ["lg_header"],
    "transfer_readinto": ["lg_read"],
    "znlg_owner_stopped": ["lg_owner_stopped"], "znlg_shutdown": ["lg_shutdown"],
    "cancel_all": [], "zo_cancel_slot": [], "znl_reset": [], "znl_stop_slot": [],
    "found": ["resolver_signal"],
    "zn_tls_bio_recv": ["lock" + N, "unlock" + N], "zn_tls_bio_send": ["lock" + N, "unlock" + N],
    # The HTTP server's transport (CTF11).
    "znht_step": ["@transport"], "peer_tx_flush": ["t_send"], "znht_http_listen": ["t_listen_open"],
    "step_drain_peer_closes": ["t_close"], "step_drain_listener_closes": ["t_listen_close"],
    "open_here": [], "t_accept": [],
    # The radio's calls of Python.
    "svc_claim" + D: ["svc_claim" + S], "svc_release" + D: ["svc_release" + S], "svc_switch" + D: ["svc_switch" + S],
    "svc_configure" + D: ["svc_configure" + S], "svc_clients" + D: ["svc_clients" + S],
    "svc_capabilities" + D: ["svc_capabilities" + S], "svc_owner_stopped" + D: ["svc_owner_stopped" + S],
    "svc_force_stop" + D: ["svc_force_stop" + S], "svc_reset" + D: ["svc_reset" + S],
    "znr_capabilities": ["svc_capabilities" + D], "znr_claim_radio": ["svc_claim" + D, "svc_release" + D],
    "radio_clients": ["svc_clients" + D], "radio_off": ["svc_switch" + D], "radio_release": ["svc_release" + D],
    "send_target": ["svc_switch" + D, "svc_switch" + S],
    # Time and scan.
    "now(time_query.c)": ["port_now"], "lock(time_query.c)": ["lock" + N], "unlock(time_query.c)": ["unlock" + N],
    "running": ["znx_time_running"], "settle": ["znx_time_result"],
    "send_request": ["port_random", "znx_time_io_failed", "znx_time_resolved"], "zn_time_step": ["@time_rules"],
    "zn_scansvc_request": ["scan_set_active", "znx_scan_request", "znx_scan_started"],
    "zn_scansvc_step": ["znx_scan_ended", "znx_scan_running"], "zn_scansvc_state": ["znx_scan_state"],
    "zn_scansvc_cancel": ["znx_scan_cancel"],
    # Mbed TLS. No callback of an app, no timer (DTLS) and no async key is set.
    "mbedtls_calloc": ["m_tracked_calloc"],
    "mbedtls_cipher_finish_padded": CIPHER + ["add_pkcs_padding", "get_no_padding", "mbedtls_get_pkcs_padding"],
    "mbedtls_cipher_setkey": CIPHER, "mbedtls_cipher_setup": CIPHER, "mbedtls_cipher_update": CIPHER,
    "mbedtls_ctr_drbg_reseed_internal": ["mbedtls_entropy_func"], "entropy_gather_internal": ["mbedtls_hardware_poll"],
    "mbedtls_mpi_core_fill_random": RNG, "mbedtls_rsa_rsaes_pkcs1_v15_encrypt": RNG,
    "mbedtls_mpi_mul_mod": ["ecp_mod_p" + c for c in "192 224 256 384 521 192k1 224k1 256k1".split()],
    "mbedtls_asn1_traverse_sequence_of": ["asn1_get_sequence_of_cb"],
    "mbedtls_x509_crt_parse_der_internal": [], "x509_crt_verify_restartable_ca_cb": [],
    "mbedtls_ssl_check_timer": [], "mbedtls_ssl_set_timer": [], "mbedtls_ssl_handshake_wrapup": [], "mbedtls_ssl_read": [],
    "mbedtls_ssl_add_hs_hdr_to_checksum": SUMS, "mbedtls_ssl_update_handshake_status": SUMS,
    "mbedtls_ssl_write_handshake_msg_ext": SUMS, "mbedtls_ssl_write_client_hello": RNG + SUMS,
    "mbedtls_ssl_handshake_client_step": RNG + SUMS + VERIFY + PRF, "mbedtls_ssl_derive_keys": PRF + VERIFY,
    "mbedtls_ssl_parse_finished": FINISHED, "mbedtls_ssl_write_finished": FINISHED, "ssl_calc_finished_tls_generic": PRF,
    "mbedtls_ssl_encrypt_buf": RNG,
    "mbedtls_ssl_fetch_input": ["zn_tls_bio_recv"], "mbedtls_ssl_flush_output": ["zn_tls_bio_send"],
    # Files: the FAT file system on the flash, through MicroPython's objects.
    "mp_vfs_blockdev_call_rw": ["rp2_flash_readblocks", "rp2_flash_writeblocks"], "mp_vfs_import_stat": ["@fat_vfs_proto"],
    "mp_stream_rw": STREAM, "mp_stream_close": STREAM, "mp_stream_raise_error": STREAM, "stream_flush": STREAM,
    # MicroPython, for the types that these paths hand it.
    "mp_print_str": ["plat_print_strn", "vstr_add_strn"], "mp_get_buffer": ["array_get_buffer", "mp_obj_str_get_buffer"],
    "mp_load_method_maybe": ["module_attr", "mp_obj_instance_attr", "type_attr"], "module_attr_try_delegation": [],
    "mp_store_attr": ["module_attr"], "mp_call_function_n_kw": ["fun_bc_call"],
    "mp_unary_op": ["instance_unary_op"], "mp_obj_is_true": ["instance_unary_op"], "mp_obj_len_maybe": ["instance_unary_op"],
    "mp_obj_equal_not_equal": [], "mp_obj_subscr": ["dict_subscr", "list_subscr", "mp_obj_tuple_subscr"],
    "nlr_pop_jump_callback": ["mp_globals_locals_set_from_nlr_jump_callback"],
    "next_char": READER, "read_byte": READER, "read_bytes": READER, "read_uint": READER,
    # Drivers.
    "zb_rtc_bus_read": [BUS_READ], "zb_rtc_bus_set": [BUS_READ, BUS_WRITE], "zb_rtc_bus_set_clocks": [BUS_READ, BUS_WRITE],
    "zb_rtc_sync_aon": ["_ZN12_GLOBAL__N_17aon_setEPvm", "_ZN12_GLOBAL__N_17aon_getEPvPm"],
    "i2c_read_blocking_internal": ["check_single_timeout_us"], "i2c_write_blocking_internal": ["check_single_timeout_us"],
    "tud_rhport_init": ["@_usbd_driver"],
    "run_unit": [],  # no client registers with the flash service in this image
    "flash_devinfo_ptr": [64],  # the boot ROM
})
for op, part in {"can_do": "can_do", "get_bitlen": "bitlen", "setup": "alloc", "encrypt": "encrypt", "decrypt": "decrypt",
                 "sign_restartable": "sign", "verify_restartable": "verify"}.items():
    CALLS["mbedtls_pk_" + op] = ["@mbedtls_%s_info:%s" % (k, part) for k in PK]

# A method of a file or a block device, found by name and called like one of Python.
CALL = ("mp_call_function_n_kw", "fun_builtin_var_call")
METHOD = ("mp_call_method_n_kw",) + CALL
FILES = [METHOD + (f,) for f in ("fat_vfs_open", "fat_vfs_remove", "fat_vfs_rename", "mp_stream_close", "stream_readinto",
                                 "stream_write_method", "stream_flush")]
EDGES = {
    # A collection only queues a finaliser. It runs from mp_handle_pending (stack.py).
    ("gc_collect_end", "__mp_load_method_maybe_veneer"): None,
    ("gc_collect_end", "__mp_call_function_1_protected_veneer"): None,
    ("gc_collect_end", "mp_load_method_maybe"): None,
    ("gc_collect_end", "mp_call_function_1_protected"): None,
    # The keys of these maps are strings, and the numbers are integers.
    ("mp_map_lookup", "mp_unary_op"): None,
    ("mp_map_lookup", "mp_obj_equal"): "mp_obj_str_equal",
    ("mp_unary_op", "mp_obj_is_true"): None,
    ("mp_obj_int_binary_op_extra_cases", "mp_binary_op"): None,
    ("encode", "mp_binary_op"): "mp_obj_int_binary_op",
    ("guarded", "mp_call_method_n_kw"): FILES,
    ("mp_vfs_blockdev_ioctl", "mp_call_method_n_kw"): [METHOD + ("rp2_flash_ioctl",)],
    ("mp_vfs_blockdev_call_rw", "mp_call_method_n_kw"): [METHOD + ("rp2_flash_readblocks",), METHOD + ("rp2_flash_writeblocks",)],
    # The badge is the client.
    ("mbedtls_ssl_handshake_step", "mbedtls_ssl_handshake_server_step"): None,
}
# A number is what the function takes of core 0's stack.
ENDS = {
    "zf_trampoline": 16,  # goes on on the stack of the flash service
    # As deep as the source is nested. The guard is for these.
    "mp_parse_compile_execute": "the compiler",
    "mp_builtin___import___default": "the import of MicroPython",
    # A C++ exception, which nothing catches.
    "__cxa_throw": "stop", "__cxa_rethrow": "stop", "__cxa_end_cleanup": "stop", "__cxa_call_unexpected": "stop",
    "_Unwind_RaiseException": "stop", "_Unwind_Resume": "stop", "_Unwind_Resume_or_Rethrow": "stop",
    "__restore_core_regs": "stop",
    "drr_core": 64,  # sine and cosine of the Pico SDK, written by hand
}
LOOPS = {
    "encode": (8, "a message of nested lists: ZI_NEST_MAX"),
    "decode": (8, "a message of nested lists: ZI_NEST_MAX"),
    "mp_map_rehash": (1, "goes into the larger map, which has room"),
    "mp_obj_is_subclass_fast": (4, "a class with several bases, four levels up"),
    "mp_obj_class_lookup": (4, "a class with several bases, four levels up"),
    "instance_unary_op": (1, "the native object inside an instance"),
    "mp_obj_instance_attr": (1, "the native object inside an instance"),
    "type_attr": (1, "whether what it found has __get__"),
    "load_obj": (4, "a constant tuple in a tuple"),
    "load_raw_code": (8, "a compiled app: a function in a function"),
    "_ZN8zenibaos10supervisor10Supervisor12request_stop": (1, "an app and its worker"),
    "mbedtls_cipher_setup": (1, "the AES context inside GCM"),
    "mbedtls_gcm_setkey": (1, "the AES context inside GCM"),
    "mbedtls_gcm_update": (1, "the AES context inside GCM"),
}
# These call mp_cstack_check(): behind it the depth is Python's again. A chain ends
# with their own frame.
CHECKED = ("fun_bc_call", "mp_obj_print_helper", "mp_obj_gen_resume", "mp_iternext", "_compilecode", "mp_quicksort",
           "fun_native_call", "fun_viper_call", "mp_obj_str_format_helper")
# Not on core 0's stack.
ELSEWHERE = ("zeniba_core1_entry",  # core 1's
             "run_masked")          # the stack of the flash service
