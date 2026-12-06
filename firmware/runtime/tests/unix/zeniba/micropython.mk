# SPDX-License-Identifier: Apache-2.0
#
# The ZenibaOS loader and its host test bindings for the unix port.
ZENIBA_RUNTIME_DIR := $(USERMOD_DIR)/../../..

SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/zeniba_loader.c
SRC_USERMOD += $(USERMOD_DIR)/zltest.c
CFLAGS_USERMOD += -I$(ZENIBA_RUNTIME_DIR)
