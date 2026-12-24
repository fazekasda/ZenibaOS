#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""How deep a native networking image takes core 0's stack (CTF12, K03).

This reads the disassembly of the linked image, so it covers C and Rust alike, with
inlining and link time optimization as they are. For each function it follows every
branch and notes how deep the stack is at each call. A chain is the sum over its calls.

The stack has two parts (k03-port-stack.patch). Python stops itself in the upper one,
PYTHON_LIMIT bytes deep: mp_cstack_check(). A native call can come at any depth up to
there. What it takes has to fit below, together with PendSV, which runs the driver's
poll, lwIP and, in the CTF image, the DHCP server, and one more interrupt. The guard
faults on the first byte that does not fit (stack/zeniba_stack_guard.h).

What the disassembly does not say is written down below and in stack_natives.py. The
figure is not a bound for all that the image can run. It covers ZenibaOS's own natives,
the entries of the access point, PendSV and the interrupts in IRQS. There a call through
a pointer that nothing explains fails, and so does a name that a chain reaches and the
image does not have. The vendor's functions are followed only where their pointer calls
have an entry. The other pointer calls, the frames of a size that is only known when
they run, and the loops without an entry count as nothing. The report gives their
number, which VENDOR_GAPS pins. The compiler, an import, and the finalisers and Python
callbacks that run at a wait count as nothing too. The guard faults when any of these
does not fit.

  CALLS   where a call through a pointer goes. A number stands for a depth in bytes.
  ENDS    functions that count as nothing, with the reason.
  EDGES   calls that take only one branch of the callee.
  HANDS_UP  where the driver runs lwIP while it waits, and how often on top of itself.
  LOOPS   functions that a chain can reach again from itself: how often at most,
          and why. The bytes of one round are added that often.

The natives are all functions of ZenibaOS that a table or an object of the image
names; the link map tells them from those of the vendor. ROOTS are the entries of the
access point on core 0, each through the binding that calls it, in the CTF image.
Every function of the image has a frame limit. test_ap.py has the parser's own cases.

usage: stack.py [--station] <image.dis> <image.elf> <image.elf.map> [chains]
       --station  an image with no access point (tufty2350-netnative)
"""
import bisect
import importlib.util
import pathlib
import re
import struct
import sys

_spec = importlib.util.spec_from_file_location("ctf_stack_natives", pathlib.Path(__file__).with_name("stack_natives.py"))
natives = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(natives)

STACK = 26624
LABEL = re.compile(r"^([0-9a-f]{8}) <(.+)>:$")
LINE = re.compile(r"^([0-9a-f]{8}):\t([0-9a-f ]+?)\s*\t([a-z][a-z0-9.]*)(?:\t(.*))?$")
DATA = re.compile(r"^([0-9a-f]{8}):\t([0-9a-f]+)\s*\t\.(?:word|short|byte)\t")
TARGET = re.compile(r"([0-9a-f]{8}) <([^>+]+)(?:\+0x[0-9a-f]+)?>")
CONDS = "eq ne cs hs cc lo mi pl vs vc hi ls ge lt gt le".split()


S = "(znet_radio_service.c)"
D = "(znet_radio_dispatch.c)"
N = "(zeniba_net_service.c)"
RECV = ["on_recv(tcp_rx.c)", "on_recv(tcp_connect.c)", "on_recv(tcp_close.c)",
        "on_queued_recv", "tcp_recv_null"]
ERR = ["on_err(tcp_rx.c)", "on_err(tcp_connect.c)", "on_err(tcp_close.c)", "on_queued_err"]
FILTER = ["cyw43_netif_update_igmp_mac_filter"]
CALLS = {
    # znet_ctf_radio.c: the radio's table, and what the network service lends.
    "znrc_step": ["svc_holder" + S, "svc_owner_stopped" + S],
    "zrb_retire": ["radio_station_off", "radio_published", "radio_interface"],
    "zrb_publish": ["radio_interface", "radio_station_resume"],
    "znr_holder": ["svc_holder" + D, "svc_holder" + S],
    # znet_ctf_udp.c asks who holds the radio.
    "udp_holds": ["svc_holder" + D, "svc_holder" + S],
    # The adapter's table, and its ports in znet_radio_board.c.
    "znr_lifecycle_quiesce": ["svc_owner_stopped" + S, "svc_force_stop" + S],
    "znr_lifecycle_resume": ["svc_reset" + S],
    "svc_switch" + S: ["p_check_target", "p_reserve"],
    "svc_configure" + S: ["p_configure"],
    "svc_clients" + S: ["p_clients"],
    "svc_capabilities" + S: ["p_capabilities"],
    "znr_radio_dispatch_poll": ["svc_claim" + S, "svc_release" + S, "svc_switch" + S, "svc_configure" + S,
                                "svc_clients" + S, "svc_capabilities" + S],
    "svc_holder" + D: ["svc_holder" + S],
    "svc_reset" + S: ["p_vm_epoch"],
    "enter" + S: ["p_lock", "p_unlock", "p_caller"],
    "leave": ["p_unlock"],
    "now" + S: ["p_now"],
    "probe" + S: ["p_probe"],
    "publish_now": ["p_fill", "p_publish"],
    "carry": ["p_run", "p_poll", "p_reboot"],
    "znr_radio_service_step": ["p_poll"],
    "znr_radio_service_init": ["p_vm_epoch"],
    "zrb_busy_probe": ["znr_lifecycle_settings_busy"],
    "znx_wifi_trial": ["sv_network"],
    # Rust writes the text of a trial into a fixed buffer. The writers behind it
    # have no stable name. The deepest one takes less than this.
    "_ZN4core3fmt5write": [256],
    # firmware/net: the signals of the network service, and its lock.
    "notify(tcp_connect.c)": ["signal_none" + N],
    "notify(tcp_rx.c)": ["signal_none" + N],
    "zn_tcp_listen_interface": ["signal_none" + N],
    "zn_udp_interface": ["signal_none" + N],
    "on_accept": ["signal_none" + N],
    "on_sent": ["signal_none" + N],
    "on_poll": ["signal_none" + N],
    "recv_cb": ["signal_none" + N],
    "lock(resolver.c)": ["lock" + N],
    "unlock(resolver.c)": ["unlock" + N],
    "zn_resolver_epoch": ["resolver_signal"],
    "station": ["scan_read"],
    "apply": ["scan_set_active", "scan_notify"],
    # lwIP: the driver's interfaces, and the callbacks of the sockets.
    "ethernet_output": ["cyw43_netif_output"],
    "ip4_output_if_opt_src": ["etharp_output"],
    "ip4_frag": ["etharp_output"],
    "ip6_output_if_src": ["ethip6_output"],
    "ip6_frag": ["ethip6_output"],
    "nd6_send_q": ["ethip6_output"],
    "netif_add": ["cyw43_netif_init"],
    "netif_invoke_ext_callback": ["mp_network_netif_status_cb", "mdns_netif_ext_status_callback"],
    "igmp_start": FILTER,
    "igmp_stop": FILTER,
    "igmp_joingroup_netif": FILTER,
    "igmp_leavegroup_netif": FILTER,
    "mld6_stop": ["cyw43_macfilter"],
    "mld6_joingroup_netif": ["cyw43_macfilter"],
    "mld6_leavegroup_netif": ["cyw43_macfilter"],
    "tcp_abandon": ERR,
    # K06 uses TCP extension data. measure() checks that the callback
    # setter is absent, so these lwIP dispatches have no destinations.
    "tcp_ext_arg_invoke_callbacks_destroyed": [],
    "tcp_ext_arg_invoke_callbacks_passive_open": [],
    "tcp_input": RECV + ERR + ["on_sent", "on_connected", "on_accept"],
    "tcp_input_delayed_close": ERR,
    "tcp_process_refused_data": RECV,
    "tcp_slowtmr": ERR + ["on_poll", "half_open_late", "on_queued_poll"],
    "udp_input": ["dhcp_recv", "dns_recv", "mdns_recv", "dhcp_server_process", "recv_cb", "znu_recv"],
    "sys_check_timeouts": ["lwip_cyclic_timer", "tcpip_tcp_timer",
                           "mdns_handle_tc_question", "mdns_probe_and_announce"],
    "lwip_cyclic_timer": ["tcp_tmr", "etharp_tmr", "dhcp_coarse_tmr", "dhcp_fine_tmr",
                          "igmp_tmr", "dns_tmr", "nd6_tmr", "mld6_tmr"],
    "cyw43_cb_process_async_event": ["on_result"],
    "cyw43_cb_process_ethernet": ["ethernet_input"],
    # Callbacks that nobody sets in this image.
    "dns_call_found": [],
    "zn_scansvc_reset": [],
    "netif_do_set_ipaddr": [],
    "netif_ip6_addr_set_state": [],
    "netif_set_up": [],
    "netif_set_down": [],
    "pbuf_free": [],
    "raw_input": [],
    "cyw43_cb_tcpip_init": [],
    "mdns_probe_conflict": [],
    "mdns_probe_and_announce": [],
    "dcd_event_handler": [],
    "mdns_handle_response": [],
    "mdns_prepare_txtdata": [],
    # Mbed TLS, when a transfer ends.
    "mbedtls_platform_zeroize": ["memset"],
    "mbedtls_free": ["m_tracked_free"],
    "mbedtls_pk_free": ["rsa_free_wrap", "eckey_free_wrap"],
    "mbedtls_cipher_free": ["aes_ctx_free", "gcm_ctx_free"],
    # USB, which the driver's waits keep alive (zeniba_cyw43_hook.c).
    "configuration_reset": ["cdcd_reset", "mscd_reset"],
    "invoke_class_control": ["cdcd_control_xfer_cb", "mscd_control_xfer_cb"],
    "tud_task_ext": ["cdcd_xfer_cb", "mscd_xfer_cb"],
    "mp_print_strn": ["plat_print_strn"],
    "mp_vprintf": ["plat_print_strn"],
    # Interrupts.
    "PendSV_Handler": ["cyw43_poll_func", "soft_timer_handler"],
    "soft_timer_handler": ["mp_network_soft_timer_callback"],
    "mp_pairheap_meld": ["soft_timer_lt"],
    # The alarm pool serves sleeps of the Pico SDK, machine.Timer and the double tap of
    # RESET. lightsleep() and the soft timer have a hardware alarm of their own.
    "alarm_pool_irq_handler": ["alarm_callback", "alarm_clear_double_tap", "sleep_until_callback"],
    "hardware_alarm_irq_handler": ["alarm_sleep_callback", "soft_timer_hardware_callback"],
    # Turns the interrupt off again when its Python handler failed.
    "mp_irq_handler": ["machine_pin_irq_trigger", "machine_i2c_target_irq_trigger", "rp2_dma_irq_trigger",
                       "rp2_pio_irq_trigger", "rp2_state_machine_irq_trigger", "uart_irq_trigger"],
    # A call into the boot ROM.
    "rom_get_boot_random": [64],
}
ENDS = {
    # Does not come back: a panic stops the badge, and an exception unwinds.
    "panic": "stop", "mp_pico_panic": "stop", "__assert_func": "stop",
    "hard_assertion_failure": "stop", "nlr_jump_fail": "stop",
    "nlr_jump": "raise", "mp_raise_msg": "raise", "mp_raise_msg_varg": "raise",
    "mp_raise_OSError": "raise",
    # No frozen module and no app of the image uses these.
    "mp_usbd_runtime_string_cb": "machine.USBDevice",
    "usbd_get_buffer_in_cb": "machine.USBDevice",
    "mp_irq_dispatch": "machine.Timer",
    "cyw43_bluetooth_hci_process": "Bluetooth",
    "mp_os_dupterm_tx_strn": "a second console (WebREPL)",
    "mp_print_float": "no message of these paths has a %f",
    # A callback of Python is counted with the Python above. A native finaliser runs from
    # here too, at a wait inside a native call, and counts as nothing: docs/ctf-flash.md.
    "mp_handle_pending": "a callback of Python or a finaliser",
}
# A call that takes one branch of the callee only.
EDGES = {
    # The access point ends the station and never makes it join (radio_station_off()).
    ("zn_station_run", "station_join"): None,
    # The USB disk opens after the network is shut down, and its writes run on a stack
    # of their own.
    ("tud_msc_write10_cb", "zf_msc_write"): None,
    ("tud_msc_read10_cb", "zf_msc_read"): None,
    # The other branch starts the chip. A packet has an interface, and an interface
    # ends before the power does (zrb_radio_off()).
    ("cyw43_send_ethernet", "cyw43_ensure_up"): "cyw43_ll_bus_sleep",
    # An exception of a USB class written in Python, see ENDS.
    ("mp_usbd_task_inner", "mp_obj_print_exception"): None,
    ("mp_usbd_task_inner", "mp_printf"): None,
}
# Arithmetic of the Pico SDK, written by hand, with the state of the coprocessor.
ASSEMBLY, ASSEMBLY_BYTES = re.compile(r"^__(wrap_)?___?aeabi_|^__aeabi_|^generic_(save|restore)_state"), 64
RUST_PANIC = re.compile(r"9panicking|\dpanic_|unwrap_failed|_fail(_rt)?17h")
# What only the access point has.
AP_ONLY = ("dhcp_server_process",)
# What only the station's interface has: the DHCP client, addresses of IPv6
# (cyw43_cb_tcpip_init()), and the mDNS responder (ctf12-cyw43-ap.patch).
STATION_ONLY = ("dhcp_recv", "dhcp_coarse_tmr", "dhcp_fine_tmr", "nd6_duplicate_addr_detected",
                "netif_ip6_addr_set_state", "mdns_handle_question", "mdns_handle_response",
                "mdns_handle_tc_question", "mdns_probe_and_announce")
LOOPS = {
    "mdns_readname_loop": (5, "a compressed name, which it follows five times"),
    "nd6_send_ns": (1, "goes to a multicast address, which needs no question of its own"),
    "mbedtls_cipher_free": (1, "the AES context inside GCM"),
}
# What the driver hands up while a command or a packet of its own waits. Each of these
# runs lwIP on top of the code that waits.
HANDS_UP = {
    ("cyw43_do_ioctl", "cyw43_cb_process_ethernet"): 0,
    ("cyw43_do_ioctl", "cyw43_cb_process_async_event"): 1,
    ("cyw43_sdpcm_send_common", "cyw43_cb_process_async_event"): 1,
}
# (packets, events) on top of each other. The answer to a packet of the access point
# needs no command, so one is all. On the station a packet can say that an IPv6 address
# is taken. That sends a command only if it leaves the address's multicast group, once
# for each group, and lwIP takes the group off its list first. The addresses that the
# badge makes itself share one group. An address that an app sets by hand
# (WLAN.ipconfig(addr6=...)), one at a time, can have a second. So a third packet is the
# last. An event sends something only if it says that the link is up.
HANDED_UP_AP = (1, 1)
HANDED_UP_STATION = (3, 1)

# PendSV does not run between these two on the same core.
HOLDS = {"lwip_lock_acquire": 1, "pendsv_suspend": 1, "lwip_lock_release": -1, "pendsv_resume": -1}

# The entries of the access point, each with the C binding above it.
ROOTS = {
    "boot and wake": ("zns_start", "znrc_start"),
    "each step": ("sv_poll", "znrc_step"),
    "Sleep, USB and shutdown": ("sv_shutdown", "stop_service", "znrc_stop"),
    "soft reset": ("zns_vm_end", "stop_service", "znrc_stop"),
}
# The interrupt handlers of the image. They have the SDK's default priority, so one of
# them at a time comes over PendSV or over Python. The park interrupt has PendSV's, the
# lowest. The watchdog of the CTF radio has the highest and can come over another, but it
# restarts the badge. The handlers of a shared interrupt (GPIO, DMA, USB) run one after
# the other, each on the SDK's stub, which keeps CHAIN bytes. A hard=True handler in
# Python counts as nothing here (mp_irq_dispatch in ENDS).
IRQS = ("dcd_rp2040_irq", "display_dma_irq", "display_te_irq", "input_gpio_irq", "gpio_irq_handler", "gpio_irq",
        "alarm_pool_irq_handler", "hardware_alarm_irq_handler", "rp2_dma_irq_handler", "dma_irq0_handler",
        "dma_irq1_handler", "uart0_irq_handler", "uart1_irq_handler", "pio0_irq0", "pio1_irq0", "pio2_irq0",
        "i2c_target_irq_handler", "multicore_lockout_handler", "zeniba_park_isr_c")
CHAIN = 8
AP_IRQS = ("guard_expired",)
# Python's own limit (mp_cstack_init_with_top() in main()), and what the last call that
# passes it can add: the frames of mp_execute_bytecode, fun_bc_call and
# mp_call_method_n_kw, 72 bytes of state, and the call of a builtin.
PYTHON_LIMIT = 12032
PYTHON = 264
BUILTIN = 16
EXCEPTION = 108  # what the processor pushes, with the floating point registers
# The most that each may take, and what has to stay free. The margin is for the calls of
# MicroPython between Python's last check and the native call, such as map().
LIMITS = {"PendSV, station": 5376, "PendSV, access point": 3328, "another interrupt": 384,
          "native calls": 8192, "native calls, then PendSV": 4608,
          "calls of the vendor": 7680, "calls of the vendor, then PendSV": 4352}
LIMIT_ROOT = 6144
LIMIT_BEFORE_PENDSV = 1408
MARGIN = 3072
# The most that one function may take, and those that take more: in every image, only
# in the CTF image and only in the station's. The two build the same Rust differently.
FRAME = 1024
FRAMES_AP = {
    "znx_wifi_forget_all": (1664, "the names of the networks, moved from step to step"),
    "znx_wifi_forget_network": (1536, "the names of the networks, moved from step to step"),
    "znx_xfer_open": (1280, "a transfer with its host and path"),
}
FRAMES_STATION = {
    # znx_xfer_open()'s closure, which is not inlined here.
    "_ZN8zenibaos3net3ffi4sync13Cell$LT$T$GT$4with": (1344, "a transfer with its host and path"),
}
FRAMES = {
    # The vendor's.
    "mdns_handle_probe_tiebreaking": (1592, "a packet of the mDNS responder"),
    "mdns_handle_response": (1120, "a packet of the mDNS responder"),
    "mbedtls_rsa_rsaes_pkcs1_v15_decrypt": (1080, "a block of RSA"),
    "_ZN10picovectorL9blur_spanEPNS_7image_tEPNS_12blur_brush_tEiiiPKh": (2456, "drawing"),
    "_ZN10picovector7image_t4waveEiifb": (1200, "drawing"),
    "_ZN10picovector7image_t7duotoneENS_7color_tES1_": (1072, "drawing"),
    "BreakoutPMW3901_frame_capture": (1280, "a frame of the motion sensor"),
    "two_way_long_needle": (1088, "strstr() of the C library"),
}
# Functions whose stack this cannot follow.
UNREAD = {
    "_call_xip_setup": "written by hand, at the start",
    "double2int_z_entry": "arithmetic of the Pico SDK, written by hand",
    "double2uint_z_entry": "arithmetic of the Pico SDK, written by hand",
    "drr_core": "arithmetic of the Pico SDK, written by hand",
    "mp_execute_bytecode": "jumps through a table of labels; PYTHON has its frame",
    "zf_trampoline": "changes to the stack of the flash service",
    "__restore_core_regs": "the unwinder of C++",
}
# What the walk of the vendor's functions skips: how many functions have a pointer call
# that CALLS does not name or a frame of a size only known when it runs, and how many
# loops LOOPS does not name. More or fewer fails, so that a change is seen.
VENDOR_GAPS = (353, 22)
# Fewer native calls than this, and the link map was not read right.
NATIVES, STATION_NATIVES = 300, 250


class Unknown(Exception):
    pass


def registers(text):
    """The number of registers of a list like {r4, r5, lr} or {d8-d11}."""
    n = 0
    for part in text.strip("{} ").split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-")
            n += int(b[1:]) - int(a[1:]) + 1
        else:
            n += 1
    return n


class Function:
    def __init__(self, name, start):
        self.name, self.start = name, start
        self.code = []  # (address, halfwords, mnemonic, operands)
        self.words = {}  # address -> literal
        self.data = {}   # address -> byte, of the literals and tables


def symbols(elf):
    """(address -> source file of a static function, name -> addresses). A name can
    stand for several functions, and the compiler gives one body to equal ones."""
    shoff, = struct.unpack_from("<I", elf, 32)
    size, count = struct.unpack_from("<HH", elf, 46)
    heads = [struct.unpack_from("<10I", elf, shoff + i * size) for i in range(count)]
    sources, places = {}, {}
    for h in heads:
        if h[1] != 2:  # SHT_SYMTAB
            continue
        names, source = heads[h[6]][4], None
        for at in range(h[4], h[4] + h[5], 16):
            name, value, _, info = struct.unpack_from("<IIIB", elf, at)
            if info & 15 == 4:  # STT_FILE
                source = elf[names + name:elf.index(b"\0", names + name)].decode()
            elif info & 15 == 2:  # a function
                label = elf[names + name:elf.index(b"\0", names + name)].decode()
                places.setdefault(label, set()).add(value & ~1)
                if info == 2:  # a static one
                    file = pathlib.PurePath(source or "?").name
                    sources[value & ~1] = file
                    places.setdefault("%s(%s)" % (label, file), set()).add(value & ~1)
    return sources, places


def tables(elf):
    """What the data of the image holds: (words, objects). words has every aligned word
    of the loaded sections, as (address, value). objects has the place and size of each
    named object."""
    shoff, = struct.unpack_from("<I", elf, 32)
    size, count = struct.unpack_from("<HH", elf, 46)
    heads = [struct.unpack_from("<10I", elf, shoff + i * size) for i in range(count)]
    words, objects = {}, {}
    for h in heads:
        if h[1] == 1 and h[2] & 2 and not h[3] & 3:  # SHT_PROGBITS, SHF_ALLOC
            words.update(zip(range(h[3], h[3] + h[5] - 3, 4), struct.unpack_from("<%dI" % (h[5] // 4), elf, h[4])))
        elif h[1] == 2:
            names = heads[h[6]][4]
            for at in range(h[4], h[4] + h[5], 16):
                name, value, length, info = struct.unpack_from("<IIIB", elf, at)
                if info & 15 == 1:  # STT_OBJECT
                    label = elf[names + name:elf.index(b"\0", names + name)].decode()
                    objects.setdefault(label, set()).add((value, length))
    return words, objects


def linked(text):
    """Where the link map puts each piece of code: sorted (address, size, object)."""
    out = re.findall(r"^ \.(?:text|time_critical)\S*\s+0x([0-9a-f]{8,16})\s+0x([0-9a-f]+) (\S+)$", text, re.M)
    return sorted((int(a, 16), int(n, 16), o) for a, n, o in out if int(a, 16) and int(n, 16))


def parse(lines, sources):
    """name -> Function, and address -> name of every function. Static functions of
    one name are told apart by their file: enter(znet_radio_service.c)."""
    lines = list(lines)
    count = {}
    for line in lines:
        m = LABEL.match(line)
        if m:
            count[m.group(2)] = count.get(m.group(2), 0) + 1
    functions, starts, f = {}, {}, None
    for line in lines:
        m = LABEL.match(line)
        if m:
            start = int(m.group(1), 16)
            f = Function(m.group(2), start)
            if count[f.name] > 1 and start in sources:
                f.name = "%s(%s)" % (f.name, sources[start])
            if f.name in functions:
                f.name = "%s@%x" % (f.name, start)
            functions[f.name] = f
            starts[start] = f.name
            continue
        if f is None:
            continue
        m = DATA.match(line)
        if m:
            at, value, size = int(m.group(1), 16), int(m.group(2), 16), len(m.group(2)) // 2
            if size == 4:
                f.words[at] = value
            for k in range(size):
                f.data[at + k] = value >> 8 * k & 0xFF
            continue
        m = LINE.match(line)
        if m:
            ops = (m.group(4) or "").split("@")[0].split(";")[0].strip()
            f.code.append((int(m.group(1), 16), m.group(2).split(), m.group(3), ops))
    return functions, starts


def split_condition(op):
    """(mnemonic without width and condition, conditional)."""
    base = op.split(".")[0]
    for stem in ("pop", "bx", "blx", "add", "sub", "b", "ldr", "ldmia", "mov", "bl"):
        for c in CONDS:
            if base == stem + c:
                return stem, True
    if base in ("cbz", "cbnz"):
        return base, True
    return base, False


def immediate(ops):
    m = re.search(r"#(-?\d+)", ops)
    return int(m.group(1)) if m else None


def table_targets(f, at, op):
    """The targets of tbb or tbh. The table begins behind it and ends at the first."""
    base, width, out = at + 4, 1 if op == "tbb" else 2, set()
    here = base
    while here + width <= min(out, default=here + width) and here + width - 1 in f.data:
        v = f.data[here] | (f.data[here + 1] << 8 if width == 2 else 0)
        here += width
        if v or not out:
            out.add(base + 2 * v)
    return out


def flow(f, starts, order):
    """(calls, frame): calls is a set of (depth, target, held), with the target's name,
    or None for a call through a pointer, and whether the function holds PendSV off
    then. frame is the deepest stack of the function itself. order is sorted(starts)."""

    def called(m):
        return starts[order[bisect.bisect(order, int(m.group(1), 16)) - 1]]
    index = {c[0]: i for i, c in enumerate(f.code)}
    calls, frame, seen = set(), 0, {}
    work = [(0, 0, None, 0)]
    while work:
        i, depth, fp, held = work.pop()
        while i < len(f.code):
            if seen.get((i, held), -1) >= depth:
                break
            seen[i, held] = depth
            if depth > STACK:
                raise Unknown("%s takes more than all of core 0's stack" % f.name)
            at, hw, op, ops = f.code[i]
            base, cond = split_condition(op)
            frame = max(frame, depth)
            ends = False
            m = TARGET.search(ops)
            if base == "push":
                depth += 4 * registers(ops)
            elif base == "vpush":
                depth += (8 if "d" in ops else 4) * registers(ops)
            elif base == "stmdb" and ops.startswith("sp!"):
                depth += 4 * registers(ops[ops.index("{"):])
            elif base in ("sub", "subw") and ops.startswith("sp,"):
                n = immediate(ops)
                if n is None:
                    calls.add((depth, "*variable frame*", held > 0))
                else:
                    depth += n
            elif base in ("add", "addw") and ops.startswith("sp,") and not cond:
                n = immediate(ops)
                if "r7" in ops and fp is not None:
                    depth = fp - (n or 0)
                elif n is None:
                    calls.add((depth, "*variable frame*", held > 0))
                else:
                    depth -= n
            elif base == "mov" and ops.startswith("sp,"):
                if fp is None:
                    raise Unknown("%s: sp from %s" % (f.name, ops))
                depth = fp
            elif base in ("add", "mov") and re.match(r"r7, sp", ops):
                fp = depth - (immediate(ops) or 0)
            elif base in ("add", "adds", "addw") and re.match(r"r7, (r7, )?#", ops) and fp is not None:
                fp -= immediate(ops)
            elif base in ("str", "strd", "vstmdb") and re.search(r"\[sp, #-\d+\]!", ops):
                depth += -int(re.search(r"\[sp, #(-\d+)\]!", ops).group(1))
            elif base in ("ldr", "ldrd") and re.search(r"\[sp\], #\d+", ops) and not cond:
                if ops.startswith("pc"):
                    ends = True
                depth -= int(re.search(r"\[sp\], #(\d+)", ops).group(1))
            elif base == "ldr" and re.match(r"pc, \[r\d+, r\d+, lsl #2\]", ops):
                # A switch: its table stands in the literals of the function.
                for w in f.words.values():
                    if index.get(w & ~1):  # not its own start
                        work.append((index[w & ~1], depth, fp, held))
                ends = True
            elif base == "ldr" and ops.startswith("pc, ["):
                word = f.words.get(int(m.group(1), 16)) if m else None
                if word is None and hw and len(f.words) == 1:
                    word = next(iter(f.words.values()))
                calls.add((depth, starts.get(word & ~1) if word else None, held > 0))
                ends = not cond
            elif base in ("pop", "ldmia") and (base == "pop" or ops.startswith("sp!")):
                if not cond:
                    depth -= 4 * registers(ops[ops.index("{"):])
                    ends = "pc" in ops
            elif base == "vpop" and not cond:
                depth -= (8 if "d" in ops else 4) * registers(ops)
            elif base in ("bl", "blx") and m:
                calls.add((depth, called(m), held > 0))
                held = max(0, held + HOLDS.get(called(m), 0))
            elif base == "blx":
                calls.add((depth, None, held > 0))
            elif base == "bx":
                if ops != "lr":
                    calls.add((depth, None, held > 0))
                ends = not cond
            elif base in ("b", "cbz", "cbnz") and m:
                target = int(m.group(1), 16)
                if target in index and target != f.start:
                    work.append((index[target], depth, fp, held))
                elif target == f.start:
                    work.append((0, depth, fp, held))
                else:
                    calls.add((depth, called(m), held > 0))
                ends = not cond
            elif base in ("tbb", "tbh"):
                for t in table_targets(f, at, base):
                    if t in index:
                        work.append((index[t], depth, fp, held))
                ends = True
            elif base == "udf":
                ends = True
            if ends:
                break
            if i + 1 < len(f.code) and f.code[i + 1][0] != at + 2 * len(hw):
                break  # data follows
            i += 1
    reached = {i for i, _ in seen}
    missed = [c[0] for i, c in enumerate(f.code) if i not in reached and c[2] in ("bl", "blx", "b.w")]
    if missed:
        raise Unknown("%s: no branch leads to the call at %x" % (f.name, missed[0]))
    return calls, frame


def plain(name):
    """The name in the source: without the marks of a copy that the compiler made,
    and without the hash of a Rust name."""
    name = re.sub(r"\.(constprop|isra|part|lto_priv|llvm)\b[^(]*", "", name)
    return re.sub(r"17h[0-9a-f]{16}E(?=$|\()", "", name)


class Image:
    def __init__(self, lines, elf, pointers, ends=(), loops={}, edges={}, hands_up={}, budget=(),
                 checked=(), like=None, partial=False):
        """like is another view of the same image, whose reading this one shares.
        partial is an image with a part of what the tables name: a target of a
        pointer that it does not have cannot be called there."""
        if like is None:
            sources, self.places = symbols(elf) if elf else ({}, {})
            self.functions, self.starts = parse(lines, sources)
            self.words, self.objects = tables(elf) if elf else ({}, {})
            self.order, self.flows = sorted(self.starts), {}
            self.sources = sources
        else:
            for part in ("places", "functions", "starts", "words", "objects", "order", "flows", "sources"):
                setattr(self, part, getattr(like, part))
        self.checked = frozenset(checked)
        self.pointers, self.ends = dict(pointers), ends
        self.expanded, self.partial = {}, partial
        self.loops, self.edges = loops, edges
        self.hands_up, self.budget = hands_up, tuple(budget)
        self.memo = {}
        self.undeclared, self.cycles = {}, {}

    def table(self, name):
        """The functions that a constant table of the image names. With "table:part"
        those with part in their name."""
        name, _, part = name.partition(":")
        places = self.objects.get(name, ())
        found = sorted({self.starts[w & ~1] for at, size in places for a in range(at, at + size, 4)
                        for w in [self.words.get(a, 0)] if w & 1 and w & ~1 in self.starts})
        found = [f for f in found if part in f]
        if not found and not (part and places):
            raise Unknown("the image has no table %s" % name)
        return found

    def named_by(self, target):
        """The functions of one entry of CALLS."""
        if isinstance(target, str) and target[:1] == "@":
            name = target[1:].partition(":")[0]
            return [] if self.partial and name not in self.objects else self.table(target[1:])
        return [target]

    def has(self, target):
        """Whether the image has the function that a target names."""
        if not isinstance(target, str):
            return True
        try:
            self.resolve(target)
        except Unknown:
            return False
        return True

    def named(self):
        """Every function that a word of the image's data points to."""
        return {self.starts[w & ~1] for w in self.words.values() if w & 1 and w & ~1 in self.starts}

    def flow(self, name):
        if name not in self.flows:
            calls, frame = flow(self.functions[name], self.starts, self.order)
            self.flows[name] = sorted(calls, key=str), frame
        return self.flows[name]

    def targets(self, name, target, path):
        if target is not None and target != "*variable frame*":
            to = self.edges.get((plain(name), plain(target)), target)
            return to if isinstance(to, list) else [to]
        key = plain(name)
        if key not in self.pointers:  # a static one that no other of its name stands beside
            f = self.functions.get(name)
            key = "%s(%s)" % (key, self.sources.get(f.start)) if f else key
        if key in self.pointers:
            if key not in self.expanded:  # "@table" is the functions of a table of the image
                found = [f for t in self.pointers[key] for f in self.named_by(t)]
                self.expanded[key] = [f for f in found if not self.partial or self.has(f)]
            return self.expanded[key]
        self.undeclared[name] = path
        return []

    def resolve(self, name):
        """The function of a name in CALLS: an equal one, or a copy of it."""
        if name in self.functions:
            return name
        found = self.places.get(name, ())
        if len(found) == 1:
            return self.starts.get(min(found), name)
        copy = next((n for n in self.functions if n.startswith(name + ".")), None)
        if copy is None:
            raise Unknown("the image has no function %s" % name)
        return copy

    def is_end(self, name):
        name = plain(name)
        return name in self.ends or RUST_PANIC.search(name + "17h") is not None

    def deepest(self, name):
        """(bytes, chain) below the call of name. Chain is [(bytes, function)]."""
        return self.search(name, (), 0, self.budget)[:2]

    def search(self, name, path, below, budget, free=False):
        """deepest(), and the first place in path that the result depends on. path is
        what is on the stack, as (function, bytes above it), and budget how often the
        driver may still hand something up. free leaves out the calls that are made
        while PendSV is held off."""
        if name is None or self.is_end(name):
            n = self.ends.get(plain(name or ""), 0) if isinstance(self.ends, dict) else 0
            return n if isinstance(n, int) else 0, (), len(path)
        if ASSEMBLY.search(name):
            return ASSEMBLY_BYTES, ((ASSEMBLY_BYTES, name),), len(path)
        name = self.resolve(name)
        on = [n for n, _, _ in path]
        if (name, budget) in [(n, b) for n, _, b in path]:
            at = max(i for i, (n, _, b) in enumerate(path) if (n, b) == (name, budget))
            times = max((self.loops[plain(n)][0] for n in on[at:] if plain(n) in self.loops), default=0)
            if times == 0:
                self.cycles.setdefault(frozenset(on[at:]), on[at:])
            extra = times * (below - path[at][1])
            return extra, ((extra, "again %s" % name),), at
        if plain(name) in self.checked:
            frame = self.flow(name)[1]
            return frame, ((frame, name),), len(path)
        if (name, budget, free) in self.memo:
            return self.memo[name, budget, free] + (len(path),)
        try:
            calls, frame = self.flow(name)
        except Unknown as e:
            raise Unknown("%s, called by %s" % (e, " > ".join(on[-6:]))) from None
        best, first = (frame, ((frame, name),)), len(path)
        for depth, target, held in calls:
            if free and held:
                continue
            for t in self.targets(name, target, on):
                left = budget
                if isinstance(t, int):
                    n, chain = t, ()
                elif isinstance(t, tuple):  # through each of these to the last
                    via = sum(self.flow(self.resolve(f))[1] for f in t[:-1])
                    n, chain, at = self.search(t[-1], path + ((name, below, budget),), below + depth + via, budget,
                                                  free)
                    n, chain, first = n + via, ((via, "a call of Python's"),) + chain, min(first, at)
                else:
                    kind = self.hands_up.get((plain(name), plain(t or "")))
                    if kind is not None:
                        if budget[kind] == 0:
                            continue
                        left = tuple(b - (i == kind) for i, b in enumerate(budget))
                    n, chain, at = self.search(t, path + ((name, below, budget),), below + depth, left, free)
                    first = min(first, at)
                if depth + n > best[0]:
                    best = (depth + n, ((depth, name),) + chain)
        if first == len(path):  # else it was cut short, and holds for this path only
            self.memo[name, budget, free] = best
        return best + (first,)

    def before_pendsv(self, name):
        """deepest() at the points where PendSV can come in."""
        return self.search(name, (), 0, self.budget, True)[0]

    def depth_at(self, caller, callee):
        """How deep caller's stack is when it calls callee."""
        caller, callee = self.resolve(caller), self.resolve(callee)
        found = [d for d, t, _ in self.flow(caller)[0] if t == callee]
        if not found:
            raise Unknown("%s does not call %s" % (caller, callee))
        return max(found)


def image(lines, elf, ends, budget, like=None, partial=False):
    return Image(lines, elf, {**CALLS, **natives.CALLS}, {**dict.fromkeys(ENDS, 0), **natives.ENDS, **dict.fromkeys(ends, 0)},
                 {**LOOPS, **natives.LOOPS}, {**EDGES, **natives.EDGES}, HANDS_UP, budget, natives.CHECKED, like, partial)


def ours(img, linkmap):
    """The native calls of ZenibaOS, and what else the image's data points to. The build
    compiles ZenibaOS's sources from the Nix store and the vendor's from its own tree."""
    places = [(a, a + n) for a, n, o in linked(linkmap) if "/nix/store/" in o and (o[0] != "/" or "/libzenibaos" in o)]
    own, vendor = set(), set()
    for name in img.named() - set(natives.ELSEWHERE):
        at = img.functions[name].start
        i = bisect.bisect(places, (at, 1 << 32)) - 1
        (own if i >= 0 and places[i][0] <= at < places[i][1] else vendor).add(name)
    return sorted(own), sorted(vendor - {"mp_execute_bytecode"})  # the labels of its table are no calls


def measure(lines, elf, linkmap, ap=True):
    """({what: bytes}, {what: chain}, problems, gaps of the vendor). A root has two
    figures: its deepest point, and with ", then PendSV" the deepest one where PendSV can
    come in. The code that waits for the radio holds PendSV off, so the two do not add
    up. ap is False for an image with no access point."""
    lines, problems, size, chains = list(lines), [], {}, {}
    img = image(lines, elf, AP_ONLY, HANDED_UP_STATION, partial=not ap)
    if img.has("tcp_ext_arg_set_callbacks"):
        problems.append("TCP extension callbacks are linked without stack call targets")
    images = {"station": img}
    if ap:
        images["access point"] = image(lines, elf, STATION_ONLY, HANDED_UP_AP, img)

    def note(what, n, chain):
        if n > size.get(what, 0):
            size[what], chains[what] = n, chain
    for what, path in ROOTS.items() if ap else ():
        for i in images.values():
            above = sum(i.depth_at(a, b) for a, b in zip(path, path[1:]))
            n, chain = i.deepest(path[-1])
            note(what, above + n, chain)
            note(what + ", then PendSV", above + i.before_pendsv(path[-1]), ())
    for mode, i in images.items():
        size["PendSV, " + mode], chains["PendSV, " + mode] = i.deepest("PendSV_Handler")
    size["another interrupt"] = CHAIN + max(img.deepest(i)[0] for i in IRQS + (AP_IRQS if ap else ()))
    own, vendor = ours(img, linkmap)
    if len(own) < (NATIVES if ap else STATION_NATIVES):
        problems.append("only %d native calls found: the link map is not read right" % len(own))
    for name in own:
        for i in images.values():
            note("native calls", *i.deepest(name))
            n, chain, _ = i.search(name, (), 0, i.budget, True)
            note("native calls, then PendSV", n, chain)
    for i in images.values():
        problems += ["%s calls through a pointer that CALLS does not name (%s)" % (k, " > ".join(v[-4:]))
                     for k, v in sorted(i.undeclared.items())]
        problems += ["a loop that LOOPS does not name: " + " > ".join(v) for v in i.cycles.values()]
    # The vendor's as far as the calls have a name or an entry above.
    known = set(img.undeclared), set(img.cycles)
    for name in vendor:
        note("calls of the vendor", *img.deepest(name))
        n, chain, _ = img.search(name, (), 0, img.budget, True)
        note("calls of the vendor, then PendSV", n, chain)
    gaps = len(set(img.undeclared) - known[0]), len(set(img.cycles) - known[1])
    if gaps != VENDOR_GAPS:
        problems.append("the walk skips %d pointer calls or variable frames and %d loops of the vendor, "
                        "not the %d and %d of VENDOR_GAPS" % (gaps + VENDOR_GAPS))
    return size, chains, sorted(set(problems)) + frames(img, ap) + guard(img, elf), gaps


def frames(img, ap=True):
    """Every function of the image whose frame is over the limit."""
    problems, known, exceptions = [], set(), {**FRAMES, **(FRAMES_AP if ap else FRAMES_STATION)}
    for name in img.functions:
        if ASSEMBLY.search(name):
            continue
        try:
            n = img.flow(name)[1]
        except Unknown as e:
            if plain(name) not in UNREAD:
                problems.append("the frame of %s cannot be read: %s" % (name, e))
            continue
        limit = exceptions.get(plain(name), (FRAME,))[0]
        if n > limit:
            problems.append("%s takes a frame of %d bytes, more than %d" % (name, n, limit))
        elif n > FRAME:
            known.add(plain(name))
    present = {plain(n) for n in img.functions}
    return problems + ["FRAMES names %s, which needs no exception" % n for n in sorted((set(exceptions) & present) - known)]


def values(elf):
    """name -> value of each symbol. A static name can stand for several."""
    shoff, = struct.unpack_from("<I", elf, 32)
    size, count = struct.unpack_from("<HH", elf, 46)
    heads = [struct.unpack_from("<10I", elf, shoff + i * size) for i in range(count)]
    out = {}
    for h in heads:
        if h[1] == 2:
            names = heads[h[6]][4]
            for at in range(h[4], h[4] + h[5], 16):
                name, value = struct.unpack_from("<II", elf, at)
                if name:
                    out[elf[names + name:elf.index(b"\0", names + name)].decode()] = value
    return out


def guard(img, elf):
    """Whether the image has the stack and the guard that the figures stand on."""
    at, problems = values(elf), []

    def need(ok, text):
        if not ok:
            problems.append(text)
    code = {n: img.functions[n].code if n in img.functions else [] for n in ("main", "zsg_boot", "HardFault_Handler")}
    bottom, top = at.get("__StackBottom", 0), at.get("__StackTop", 0)
    need(top - bottom == STACK, "core 0's stack has %d bytes, not %d" % (top - bottom, STACK))
    need(0 < at.get("__GcHeapEnd", 0) <= bottom, "the heap reaches into core 0's stack")
    need(any(op.startswith("mov") and ops.endswith("#%d" % PYTHON_LIMIT) for _, _, op, ops in code["main"]),
         "main() does not stop Python at %d bytes" % PYTHON_LIMIT)
    need(any(op == "msr" and ops.startswith("MSPLIM") for _, _, op, ops in code["zsg_boot"])
         and bottom in img.functions["zsg_boot"].words.values(), "zsg_boot() does not set the limit of core 0's stack")
    boot = [img.starts.get(img.words.get(a, 0) & ~1) for a in range(at.get("__init_array_start", 0), at.get("__init_array_end", 0), 4)]
    need("zsg_boot_constructor" in boot, "nothing calls zsg_boot() at the start")
    vector = img.words.get(at.get("__vectors", 0) + 12, 0)
    need(img.starts.get(vector & ~1) == "HardFault_Handler"
         and any("<zsg_fault>" in ops for _, _, _, ops in code["HardFault_Handler"]), "a hard fault does not go to the guard")
    for name in natives.CHECKED:
        if name not in img.functions:
            continue
        need(any("<mp_cstack_check>" in ops or "<__mp_cstack_check_veneer>" in ops for _, _, _, ops in img.functions[name].code),
             "%s() does not check Python's limit" % name)
    return problems


def total(size):
    """The most that core 0 can have on its stack: Python at its limit, the deepest
    native call or the one that leaves PendSV the least, and one more interrupt."""
    pendsv = EXCEPTION + max(n for what, n in size.items() if what.startswith("PendSV, "))
    worst = max(max(size[w], size[w + ", then PendSV"] + pendsv) for w in ("native calls", "calls of the vendor"))
    return PYTHON_LIMIT + PYTHON + BUILTIN + worst + EXCEPTION + size["another interrupt"]


def limits(size):
    """What is over its limit."""
    problems = []
    for what, n in size.items():
        limit = LIMITS.get(what, LIMIT_BEFORE_PENDSV if what.endswith(", then PendSV") else LIMIT_ROOT)
        if n > limit:
            problems.append("%s takes %d bytes of core 0's stack, more than %d" % (what, n, limit))
    if total(size) > STACK - MARGIN:
        problems.append("core 0's stack: %d of %d bytes, which leaves less than %d"
                        % (total(size), STACK, MARGIN))
    return problems


def check(lines, elf, linkmap, show=False, ap=True):
    """(report, problems)."""
    try:
        size, chains, problems, gaps = measure(lines, elf, linkmap, ap)
    except Unknown as e:
        return [], ["core 0's stack: %s" % e]
    report = []
    for what, n in size.items():
        report.append("core 0 stack: %-38s %5d bytes" % (what, n))
        if show and chains.get(what):
            report.append("   " + " > ".join("%s %d" % (f, d) for d, f in chains[what] if d))
    report.append("core 0 stack: all of it, with Python at its limit of %d: %d of %d bytes, %d free"
                  % (PYTHON_LIMIT, total(size), STACK, STACK - total(size)))
    report.append("core 0 stack: not followed in the vendor's code: %d pointer calls or variable frames, %d loops" % gaps)
    return report, problems + limits(size)


def main(*args):
    ap = "--station" not in args
    dis, elf, linkmap, *show = [a for a in args if a != "--station"]
    dis, elf, linkmap = (pathlib.Path(p) for p in (dis, elf, linkmap))
    report, problems = check(dis.read_text().splitlines(), elf.read_bytes(), linkmap.read_text(), show, ap)
    print("\n".join(report + ["FAIL " + p for p in problems]))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
