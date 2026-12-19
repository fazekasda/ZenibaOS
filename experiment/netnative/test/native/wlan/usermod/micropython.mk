# SPDX-License-Identifier: Apache-2.0
#
# N59: the badge's znet_wlan.c, znet_radio.c and modznet.c (built with
# ZNET_WITH_RADIO and ZNET_WITH_WLAN), zeniba_net_ops.c and zeniba_ops.c
# unchanged, the N52 runtime fake (znrtest.c, from the radio test), the real
# scan.c and scan_service.c over the N26 scripted driver, the `_znwtest`
# binding, and the Rust library (ZENIBA_WLAN_LIB) with the real claim.rs,
# mode.rs and scan.rs.
ZENIBA_RUNTIME_DIR := $(USERMOD_DIR)/../../../../../../firmware/runtime
ZENIBA_NET_DIR := $(USERMOD_DIR)/../../../../../../firmware/net
ZENIBA_TEST_DIR := $(USERMOD_DIR)/../../..
ZENIBA_RADIO_TEST := $(ZENIBA_TEST_DIR)/native/radio/usermod
ZENIBA_SCAN_TEST := $(ZENIBA_TEST_DIR)/scan_service
ZENIBA_SCAN_STUB := $(USERMOD_DIR)/../../../../../network-service/test/scan_stub

SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/zeniba_ops.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/zeniba_net_ops.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/modznet.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/znet_radio.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/znet_wlan.c
SRC_USERMOD += $(ZENIBA_RADIO_TEST)/znrtest.c
SRC_USERMOD += $(ZENIBA_NET_DIR)/scan.c
SRC_USERMOD += $(ZENIBA_NET_DIR)/scan_service.c
SRC_USERMOD += $(ZENIBA_SCAN_TEST)/drv.c
SRC_USERMOD += $(USERMOD_DIR)/znwtest.c
# The scan test's scan_port.h comes first: scan.c includes it with angle
# brackets, and firmware/net has the badge's own.
CFLAGS_USERMOD += -I$(ZENIBA_SCAN_TEST)/include -I$(ZENIBA_SCAN_TEST) -I$(ZENIBA_SCAN_STUB) \
	-I$(ZENIBA_RUNTIME_DIR) -I$(ZENIBA_NET_DIR) -I$(ZENIBA_RADIO_TEST) \
	-DZNET_WITH_RADIO -DZNET_WITH_WLAN -DZNR_TEST_HEADER='"znrtest.h"'
LDFLAGS_USERMOD += $(ZENIBA_WLAN_LIB) -lpthread -ldl
