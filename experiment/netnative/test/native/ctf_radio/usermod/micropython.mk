# SPDX-License-Identifier: Apache-2.0
#
# CTF12: the N45 service user module from a source tree that run.sh patched as
# the CTF image does, plus the HTTP server with its lwIP transport, the radio
# runtime, the pinned driver's control, low-level and lwIP files and the patched DHCP server
# of the access point. chip.h plays the radio chip, the phones and the runtime.
CTR_DIR := $(USERMOD_DIR)
CTR_HOST := $(ZSVC_ROOT)/experiment/netnative/test/native/service_host/usermod
CTR_DRIVER := $(ZSVC_CYW43_DIR)/src

# Before the N45 directories: the headers of this test come first.
CFLAGS_USERMOD += -I$(CTR_DIR) -DZNSVC_CHIP='"chip.h"'

USERMOD_DIR := $(CTR_HOST)
include $(CTR_HOST)/micropython.mk

SRC_USERMOD += $(ZSVC_RUNTIME)/znet_http_server.c
SRC_USERMOD += $(ZSVC_RUNTIME)/znet_http_lwip.c
SRC_USERMOD += $(ZSVC_NET)/tcp_listen.c
SRC_USERMOD += $(ZSVC_RUNTIME)/znet_radio.c
SRC_USERMOD += $(ZSVC_RUNTIME)/znet_radio_dispatch.c
SRC_USERMOD += $(ZSVC_RUNTIME)/znet_radio_service.c
SRC_USERMOD += $(ZSVC_RUNTIME)/znet_radio_board.c
SRC_USERMOD += $(ZSVC_RUNTIME)/znet_radio_runtime.c
SRC_USERMOD += $(ZSVC_RUNTIME)/znet_radio_lifecycle.c
SRC_USERMOD += $(ZSVC_RUNTIME)/znet_radio_admission.c
SRC_USERMOD += $(ZSVC_RUNTIME)/znet_saved_join.c
SRC_USERMOD += $(ZSVC_RUNTIME)/znet_ctf_radio.c
SRC_USERMOD += $(ZSVC_RUNTIME)/znet_ctf_guard.c
SRC_USERMOD += $(ZSVC_RUNTIME)/znet_ctf_udp.c
SRC_USERMOD += $(ZSVC_NET)/ap.c
SRC_USERMOD += $(CTR_DRIVER)/cyw43_ctrl.c
SRC_USERMOD += $(CTR_DRIVER)/cyw43_lwip.c
SRC_USERMOD += $(CTR_DIR)/cyw43_ll_host.c
SRC_USERMOD += $(CTR_DIR)/dhcpserver_host.c
SRC_USERMOD += $(CTR_DIR)/ctfradiotest.c

CFLAGS_USERMOD += -I$(ZSVC_MPY)/shared/netutils -include $(CTR_DIR)/seams.h \
	-include $(ZSVC_ROOT)/experiment/netnative/test/native/service_workflow/usermod/thread_shim.h
CFLAGS_USERMOD += -DZNET_WITH_HTTP_SERVER -DZNHT_ANSWER_DEADLINE -DZNET_WITH_RADIO
CFLAGS_USERMOD += -DZNR_RADIO_LIFECYCLE=1 -DZNR_HOTSPOT_ONLY=1 -DZRB_STOCK_AP_DHCP_OFF=1
CFLAGS_USERMOD += $(CTR_FLAGS)
# The model looks at the power when the hook on the air returns (chip.h).
LDFLAGS_USERMOD += -Wl,--wrap=zeniba_ap_after_up -Wl,--wrap=zrb_dhcp_start
