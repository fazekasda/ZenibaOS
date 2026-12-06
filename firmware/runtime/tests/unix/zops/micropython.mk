# SPDX-License-Identifier: Apache-2.0
#
# The operation table and the guest open sequence (zeniba_op_open.h) with
# allocation faults injected, for the unix port.
ZENIBA_RUNTIME_DIR := $(USERMOD_DIR)/../../..

SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/zeniba_ops.c
SRC_USERMOD += $(USERMOD_DIR)/zotest.c
CFLAGS_USERMOD += -I$(ZENIBA_RUNTIME_DIR)
