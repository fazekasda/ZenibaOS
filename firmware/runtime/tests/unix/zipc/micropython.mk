# SPDX-License-Identifier: Apache-2.0
#
# S01 IPC for the unix port: the badge's zeniba_ipc.c and zeniba_ipc_py.c
# unchanged, with test bindings that play the dispatchers. The operation
# table comes from ../zops.
ZENIBA_RUNTIME_DIR := $(USERMOD_DIR)/../../..

SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/zeniba_ipc.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/zeniba_ipc_py.c
SRC_USERMOD += $(USERMOD_DIR)/zitest.c
CFLAGS_USERMOD += -I$(ZENIBA_RUNTIME_DIR)
