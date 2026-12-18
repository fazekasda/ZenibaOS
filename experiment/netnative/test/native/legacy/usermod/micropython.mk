# SPDX-License-Identifier: Apache-2.0
#
# N41: the badge's zeniba_net_legacy.c and zeniba_ops.c unchanged, with the
# `_zlgtest` binding that plays the runtime and core 0, and the Rust bridge
# (ZENIBA_LEGACY_LIB) that runs the real transfer.rs behind the service.
ZENIBA_RUNTIME_DIR := $(USERMOD_DIR)/../../../../../../firmware/runtime
ZENIBA_NET_DIR := $(USERMOD_DIR)/../../../../../../firmware/net

SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/zeniba_ops.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/zeniba_net_legacy.c
SRC_USERMOD += $(USERMOD_DIR)/zlgtest.c
# zlgtest.h replaces the string allocation of the facade, to inject a failure
# after the service created the transfer.
CFLAGS_USERMOD += -I$(ZENIBA_RUNTIME_DIR) -I$(ZENIBA_NET_DIR) -I$(USERMOD_DIR) -DZNLG_TEST_HEADER='"zlgtest.h"'
LDFLAGS_USERMOD += $(ZENIBA_LEGACY_LIB) -lpthread -ldl
