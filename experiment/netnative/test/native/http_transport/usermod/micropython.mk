# SPDX-License-Identifier: Apache-2.0
#
# CTF11: the N45 workflow user module (the production service, bindings,
# leaves, supervisor and the `_nsvctest` board fake) from a source tree that
# run.sh patched as the CTF image does, plus the HTTP server binding, its lwIP
# transport and the `_nhttest` clients.
ZNHT_TEST_DIR := $(USERMOD_DIR)

# Before the N45 directories: this test's lwipopts.h comes first.
CFLAGS_USERMOD += -I$(ZNHT_TEST_DIR)

include $(ZSVC_ROOT)/experiment/netnative/test/native/service_workflow/usermod/micropython.mk

SRC_USERMOD += $(ZSVC_RUNTIME)/znet_http_server.c
SRC_USERMOD += $(ZSVC_RUNTIME)/znet_http_lwip.c
SRC_USERMOD += $(ZSVC_NET)/tcp_listen.c
SRC_USERMOD += $(ZNHT_TEST_DIR)/nhttest.c

# The seams of the transport: the core a guest call runs on, the wait of core 1,
# in which the test plays core 0, and the smallest segment it accepts.
CFLAGS_USERMOD += -DZNET_WITH_HTTP_SERVER -DZNHT_ANSWER_DEADLINE -include $(ZNHT_TEST_DIR)/seams.h
