# SPDX-License-Identifier: Apache-2.0
#
# N34: the trust anchor reader firmware/net/trust.c with the profile storage
# adapter it shares the volume with, and the `_zttest` binding, for
# netnative-trust-tests only.
ZT_NET := $(USERMOD_DIR)/../../../../../../firmware/net
SRC_USERMOD += $(ZT_NET)/profile_vfs.c
SRC_USERMOD += $(ZT_NET)/trust.c
SRC_USERMOD += $(USERMOD_DIR)/modzttest.c
CFLAGS_USERMOD += -I$(ZT_NET)
