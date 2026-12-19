# SPDX-License-Identifier: Apache-2.0
#
# N44: the badge's zeniba_net_handover.c, zeniba_net_legacy.c and
# zeniba_ops.c unchanged, with the `_zhtest` binding that plays the
# supervisor, the worker's dispatcher and the module cache.
ZENIBA_RUNTIME_DIR := $(USERMOD_DIR)/../../../../../../firmware/runtime
ZENIBA_NET_DIR := $(USERMOD_DIR)/../../../../../../firmware/net

SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/zeniba_ops.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/zeniba_net_legacy.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/zeniba_net_handover.c
SRC_USERMOD += $(USERMOD_DIR)/zhtest.c
# zhtest_handle_obj replaces the handle conversion of zeniba_op_open.h, to
# inject a failed allocation after the entry exists.
CFLAGS_USERMOD += -I$(ZENIBA_RUNTIME_DIR) -I$(ZENIBA_NET_DIR) -I$(USERMOD_DIR) '-DZR_HANDLE_OBJ(h)=({ extern mp_obj_t zhtest_handle_obj(uint32_t); zhtest_handle_obj(h); })'
LDFLAGS_USERMOD += -lpthread -ldl
