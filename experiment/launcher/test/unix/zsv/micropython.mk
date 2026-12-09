# SPDX-License-Identifier: Apache-2.0
#
# U01 host fixtures: the Rust supervisor, built for the host with the `vm`
# feature, behind the same zeniba_sv_* C functions zeniba_runtime.c calls.
# ZENIBA_SV_LIB names the static library; ZENIBA_RUNTIME_DIR the directory
# with zeniba_supervisor.h.
SRC_USERMOD += $(USERMOD_DIR)/zsvtest.c
CFLAGS_USERMOD += -I$(ZENIBA_RUNTIME_DIR)
LDFLAGS_USERMOD += $(ZENIBA_SV_LIB)
