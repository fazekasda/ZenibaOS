# SPDX-License-Identifier: Apache-2.0
#
# S05 for the unix port: the badge's zeniba_disk.c and modzeniba_disk.c
# unchanged, built without ZD_DEVICE, so the hooks that read hardware are
# simulated (_zeniba_disk._sim) and the VFS check runs on the port's own
# mount table.
ZENIBA_DISK_DIR := $(USERMOD_DIR)/../../..
ZENIBA_STORAGE_DIR := $(ZENIBA_DISK_DIR)/../storage

SRC_USERMOD += $(ZENIBA_DISK_DIR)/zeniba_disk.c
SRC_USERMOD += $(ZENIBA_DISK_DIR)/modzeniba_disk.c
CFLAGS_USERMOD += -I$(ZENIBA_DISK_DIR) -I$(ZENIBA_STORAGE_DIR) -DZD_DEVICE=0
