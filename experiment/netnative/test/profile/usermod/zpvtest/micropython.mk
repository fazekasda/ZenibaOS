# SPDX-License-Identifier: Apache-2.0
#
# N18: the profile storage adapter firmware/net/profile_vfs.c with its
# `_zpvtest` binding and a RAM block device, for netnative-profile-tests
# only.
ZPV_NET := $(USERMOD_DIR)/../../../../../../firmware/net
SRC_USERMOD += $(ZPV_NET)/profile_vfs.c
SRC_USERMOD += $(USERMOD_DIR)/modzpvtest.c
CFLAGS_USERMOD += -I$(ZPV_NET)
