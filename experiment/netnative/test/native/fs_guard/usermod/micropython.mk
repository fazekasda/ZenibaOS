# FSG_SRC is the directory with the zeniba_fs_guard.c under test. FSG_WRAP are
# the linker's options that run.sh reads from it, as default.nix does.
SRC_USERMOD_C += $(USERMOD_DIR)/fsgtest.c
CFLAGS_USERMOD += -I$(USERMOD_DIR) -I$(FSG_SRC) -I$(FSG_STUCK)
LDFLAGS_USERMOD += $(FSG_WRAP)
