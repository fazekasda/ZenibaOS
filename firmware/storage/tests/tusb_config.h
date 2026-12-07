// SPDX-License-Identifier: Apache-2.0
//
// TinyUSB configuration for host_msc.c: the device MSC class only, with the
// image's 4 KiB endpoint buffer (one flash sector per callback).
#pragma once
#define CFG_TUSB_MCU OPT_MCU_NONE
#define CFG_TUSB_OS OPT_OS_NONE
#define CFG_TUSB_DEBUG 0
#define TUP_DCD_ENDPOINT_MAX 8
#define CFG_TUD_ENABLED 1
#define CFG_TUD_MSC 1
#define CFG_TUD_MSC_EP_BUFSIZE 4096
#define CFG_TUD_ENDPOINT0_SIZE 64
