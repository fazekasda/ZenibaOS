# SPDX-License-Identifier: Apache-2.0
#
# N45: the production native network service, the shell's loader, the real
# Rust supervisor and the S05 disk module, together with the `_nsvctest`
# board fake extended for the workflow test. The Rust rules, lwIP core and
# Mbed TLS come from static libraries built by run.sh, passed in ZSVC_*.
ZSVC_FW := $(ZSVC_ROOT)/firmware
ZSVC_NET := $(ZSVC_FW)/net
ZSVC_RUNTIME := $(ZSVC_FW)/runtime
ZSVC_HOST := $(ZSVC_ROOT)/experiment/netnative/test/native/service_host/usermod
ZSVC_WF := $(ZSVC_ROOT)/experiment/netnative/test/native/service_workflow/usermod

# The production network leaves.
SRC_USERMOD += $(ZSVC_NET)/station.c
SRC_USERMOD += $(ZSVC_NET)/ipconfig.c
SRC_USERMOD += $(ZSVC_NET)/resolver.c
SRC_USERMOD += $(ZSVC_NET)/udp.c
SRC_USERMOD += $(ZSVC_NET)/time_query.c
SRC_USERMOD += $(ZSVC_NET)/scan.c
SRC_USERMOD += $(ZSVC_NET)/scan_service.c
SRC_USERMOD += $(ZSVC_NET)/tcp_connect.c
SRC_USERMOD += $(ZSVC_NET)/tcp_rx.c
SRC_USERMOD += $(ZSVC_NET)/tcp_tx.c
SRC_USERMOD += $(ZSVC_NET)/tcp_close.c
SRC_USERMOD += $(ZSVC_NET)/tls_bio.c
SRC_USERMOD += $(ZSVC_NET)/tls_client.c
SRC_USERMOD += $(ZSVC_NET)/trust.c
SRC_USERMOD += $(ZSVC_NET)/profile_vfs.c

# The production runtime bindings, service and handover, plus the loader and
# supervisor binding the shell fixtures drive.
SRC_USERMOD += $(ZSVC_RUNTIME)/modznet.c
SRC_USERMOD += $(ZSVC_RUNTIME)/zeniba_ops.c
SRC_USERMOD += $(ZSVC_RUNTIME)/zeniba_net_ops.c
SRC_USERMOD += $(ZSVC_RUNTIME)/zeniba_net_life.c
SRC_USERMOD += $(ZSVC_RUNTIME)/zeniba_net_legacy.c
SRC_USERMOD += $(ZSVC_RUNTIME)/zeniba_net_handover.c
SRC_USERMOD += $(ZSVC_RUNTIME)/zeniba_wifi_native.c
SRC_USERMOD += $(ZSVC_RUNTIME)/zeniba_net_service.c
SRC_USERMOD += $(ZSVC_RUNTIME)/zeniba_net_cover.c
SRC_USERMOD += $(ZSVC_RUNTIME)/zeniba_cyw43_hook.c

# The shutdown cover's watchdog registers as plain memory.
ZSVC_FAKEHW := $(ZSVC_ROOT)/experiment/netnative/test/native/shutdown_cover/fakehw
SRC_USERMOD += $(ZSVC_FAKEHW)/znc_fake_hw.c
SRC_USERMOD += $(ZSVC_RUNTIME)/zeniba_loader.c
# The images' scheduler lock around the loader's files lock, linked as they link it.
SRC_USERMOD += $(ZSVC_RUNTIME)/zeniba_files_guard.c
SRC_USERMOD += $(ZSVC_WF)/zltest_port.c
SRC_USERMOD += $(ZSVC_ROOT)/experiment/launcher/test/unix/zsv/zsvtest.c

# The S05 disk module with its simulated hardware hooks and the profile
# volume's RAM block device module.
SRC_USERMOD += $(ZSVC_ROOT)/firmware/usbdisk/zeniba_disk.c
SRC_USERMOD += $(ZSVC_ROOT)/firmware/usbdisk/modzeniba_disk.c
SRC_USERMOD += $(ZSVC_ROOT)/experiment/netnative/test/profile/usermod/zpvtest/modzpvtest.c

# The shared host board fake, extended for the workflow.
SRC_USERMOD += $(ZSVC_HOST)/nsvctest.c

CFLAGS_USERMOD += -std=gnu11 -DZSVC_WORKFLOW -DZD_DEVICE=0 -include $(ZSVC_WF)/thread_shim.h
CFLAGS_USERMOD += -I$(ZSVC_FAKEHW)
CFLAGS_USERMOD += -I$(ZSVC_HOST) -I$(ZSVC_WF) -I$(ZSVC_FW) -I$(ZSVC_NET) -I$(ZSVC_RUNTIME)
CFLAGS_USERMOD += -I$(ZSVC_FW)/usbdisk -I$(ZSVC_FW)/storage
CFLAGS_USERMOD += -I$(ZSVC_CYW43_DIR)/src -I$(ZSVC_LWIP_DIR)/src/include
CFLAGS_USERMOD += -I$(ZSVC_MPY)/ports/rp2/mbedtls -I$(ZSVC_MBED)/include -I$(ZSVC_MBED)/library
CFLAGS_USERMOD += -DMBEDTLS_CONFIG_FILE='"mbedtls_config_port.h"' -DZWN_NETERROR_FROM_LEGACY
# nsvctest.c is the files lock and observes it around the trust anchor and
# saved-network reads.
LDFLAGS_USERMOD += -Wl,--wrap=zl_port_files_lock -Wl,--wrap=zl_port_files_unlock
LDFLAGS_USERMOD += -Wl,--wrap=zt_load -Wl,--wrap=zpv_read -Wl,--wrap=zpv_write -Wl,--wrap=zpv_rename
LDFLAGS_USERMOD += $(ZSVC_RUST_LIB) $(ZSVC_LWIP_LIB) $(ZSVC_MBED_LIB)
LDFLAGS_USERMOD += -lpthread -ldl -lm -lrt -lutil -lgcc_s
