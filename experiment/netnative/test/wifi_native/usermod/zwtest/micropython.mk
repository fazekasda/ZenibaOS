# SPDX-License-Identifier: Apache-2.0
#
# N43: the native Settings and time surface, firmware/runtime/
# zeniba_wifi_native.c unchanged, with the test side `_zwtest` (the rules
# of wifi_rules.rs, a scripted service and the scan C API as a script) and
# the Rust rules library the Nix check builds (ZW_RULES_LIB). The profile
# files come from the real adapter, firmware/net/profile_vfs.c, which the
# `_zpvtest` module of the N18 fixture also provides with its RAM disk.
ZW_RUNTIME := $(USERMOD_DIR)/../../../../../../firmware/runtime
ZW_FIRMWARE := $(USERMOD_DIR)/../../../../../../firmware

SRC_USERMOD += $(ZW_RUNTIME)/zeniba_wifi_native.c
SRC_USERMOD += $(USERMOD_DIR)/zwtest.c
CFLAGS_USERMOD += -I$(ZW_RUNTIME) -I$(ZW_FIRMWARE) -I$(ZW_FIRMWARE)/net
LDFLAGS_EXTRA += $(ZW_RULES_LIB) -lpthread -ldl -lm -lrt -lutil -lgcc_s
