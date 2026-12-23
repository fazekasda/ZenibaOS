// SPDX-License-Identifier: Apache-2.0
// In place of the radio's firmware, which this test does not load.
#define CYW43_WIFI_FW_LEN (1024)
#define CYW43_CLM_LEN (64)
static const uint8_t ctr_firmware[2048];
#define fw_data ((uintptr_t)ctr_firmware)
