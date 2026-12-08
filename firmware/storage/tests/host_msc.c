// SPDX-License-Identifier: Apache-2.0
//
// USB disk mode through the pinned TinyUSB MSC class driver (task S02).
// This file includes the class driver source itself (msc_device.c, from the
// tree the build passes: the S02 image's patched copy, or the unpatched one
// for the negative control) with the USB device stack around it stubbed.
// Commands go in as Command Block Wrappers through mscd_xfer_cb(), exactly
// as the device stack delivers them; WRITE10 data, busy retries (TinyUSB's
// own fake transfer-complete events) and status all take the driver's real
// paths. The callbacks are the S02 ones: zeniba_blockdev.c over the flash
// service, against the simulated port in host_sim.c.
//
// Checks: the sense the host reads after a failed READ10/WRITE10 is the one
// the callback chose (range: 05/21/00, write error: 03/0C/00), never the
// driver's NOT READY default; a busy service is retried through the driver
// and the command passes; a service that stays busy fails the command after
// ZF_MSC_BUSY_RETRIES calls with a bounded number of erases; the budget
// belongs to the command, so a BOT reset or bus reset during a busy WRITE10
// followed by the same WRITE10 gets the full budget again.

#include "class/msc/msc_device.c"

#include <stdio.h>
#include <stdlib.h>

#include "host_sim.h"
#include "zeniba_blockdev.h"
#include "zeniba_flash.h"

static int failures, checks;
#define CHECK(c) do { checks++; if (!(c)) { printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #c); failures++; } } while (0)
#define CHECK_EQ(a, b) do { long long a_ = (long long)(a), b_ = (long long)(b); checks++; \
        if (a_ != b_) { printf("FAIL %s:%d: %s == %s (%lld != %lld)\n", __FILE__, __LINE__, #a, #b, a_, b_); failures++; } \
} while (0)

#define EP_OUT 0x01
#define EP_IN 0x81
#define BLOCK 4096u

// ---- the device stack around the class driver ----

static struct {
    bool pending;
    uint8_t ep;
    uint32_t len;
} event;
static uint8_t *xfer_buf;
static uint16_t xfer_len;
static uint8_t xfer_ep;
static bool stalled_in, stalled_out;
static uint8_t in_data[BLOCK];     // the last READ10 data the device sent

bool usbd_open_edpt_pair(uint8_t rhport, uint8_t const *p_desc, uint8_t ep_count, uint8_t xfer_type, uint8_t *ep_out,
    uint8_t *ep_in) {
    (void)rhport, (void)p_desc, (void)ep_count, (void)xfer_type;
    *ep_out = EP_OUT;
    *ep_in = EP_IN;
    return true;
}

bool usbd_edpt_xfer(uint8_t rhport, uint8_t ep_addr, uint8_t *buffer, uint16_t total_bytes, bool is_isr) {
    (void)rhport, (void)is_isr;
    xfer_ep = ep_addr;
    xfer_buf = buffer;
    xfer_len = total_bytes;
    if (ep_addr == EP_IN && _mscd_itf.stage == MSC_STAGE_DATA && total_bytes <= BLOCK) {
        memcpy(in_data, buffer, total_bytes);
    }
    return true;
}

bool usbd_edpt_busy(uint8_t rhport, uint8_t ep_addr) {
    (void)rhport, (void)ep_addr;
    return false;
}

void usbd_edpt_stall(uint8_t rhport, uint8_t ep_addr) {
    (void)rhport;
    if (ep_addr == EP_IN) {
        stalled_in = true;
    } else {
        stalled_out = true;
    }
}

bool usbd_edpt_stalled(uint8_t rhport, uint8_t ep_addr) {
    (void)rhport;
    return ep_addr == EP_IN ? stalled_in : stalled_out;
}

void dcd_event_handler(dcd_event_t const *e, bool in_isr) {
    (void)in_isr;
    if (e->event_id == DCD_EVENT_XFER_COMPLETE) {
        event.pending = true;
        event.ep = e->xfer_complete.ep_addr;
        event.len = e->xfer_complete.len;
    }
}

void usbd_defer_func(osal_task_func_t func, void *param, bool in_isr) {
    (void)in_isr;
    func(param);
}

bool tud_control_xfer(uint8_t rhport, tusb_control_request_t const *request, void *buffer, uint16_t len) {
    (void)rhport, (void)request, (void)buffer, (void)len;
    return true;
}

bool tud_control_status(uint8_t rhport, tusb_control_request_t const *request) {
    (void)rhport, (void)request;
    return true;
}

// ---- the S02 callbacks (msc_disk.c's, over zeniba_blockdev.c) ----

// tud_msc_new_command_cb() in host_msc_cb.c resets this: the S02 image's
// TinyUSB calls it for each valid CBW and on BOT and bus resets. The
// unpatched driver never does.
zf_msc_retry_t host_msc_retry;
uint32_t host_msc_new_commands;
#define retry host_msc_retry
#define new_commands host_msc_new_commands
static uint32_t write_calls;

static void set_sense(uint8_t lun, zf_sense_t sense) {
    uint8_t key, asc, ascq;
    zf_msc_sense_codes(sense, &key, &asc, &ascq);
    if (key) {
        tud_msc_set_sense(lun, key, asc, ascq);
    }
}

int32_t tud_msc_read10_cb(uint8_t lun, uint32_t lba, uint32_t offset, void *buffer, uint32_t bufsize) {
    zf_sense_t sense;
    int32_t ret = zf_msc_read(lba, offset, buffer, bufsize, &sense);
    set_sense(lun, sense);
    return ret;
}

int32_t tud_msc_write10_cb(uint8_t lun, uint32_t lba, uint32_t offset, uint8_t *buffer, uint32_t bufsize) {
    write_calls++;
    zf_sense_t sense;
    int32_t ret = zf_msc_write(&retry, lba, offset, buffer, bufsize, &sense);
    set_sense(lun, sense);
    return ret;
}

void tud_msc_capacity_cb(uint8_t lun, uint32_t *block_count, uint16_t *block_size) {
    (void)lun;
    *block_count = ZF_PUBLIC_BYTES / BLOCK;
    *block_size = BLOCK;
}

bool tud_msc_test_unit_ready_cb(uint8_t lun) {
    (void)lun;
    return true;
}

int32_t tud_msc_scsi_cb(uint8_t lun, uint8_t const scsi_cmd[16], void *buffer, uint16_t bufsize) {
    (void)lun, (void)scsi_cmd, (void)buffer, (void)bufsize;
    return -1;
}


// ---- the host side ----

static uint8_t data[BLOCK];

// Delivers fake transfer-complete events the driver queued for itself (its
// busy retry) until none is left or `limit` were delivered.
static void drain_events(int limit) {
    while (event.pending && limit-- > 0) {
        event.pending = false;
        mscd_xfer_cb(0, event.ep, XFER_RESULT_SUCCESS, event.len);
    }
}

// What the host does after a stalled endpoint: CLEAR_FEATURE(ENDPOINT_HALT),
// which the class driver handles in mscd_control_xfer_cb().
static void clear_stall(uint8_t ep) {
    tusb_control_request_t req;
    memset(&req, 0, sizeof(req));
    req.bmRequestType_bit.type = TUSB_REQ_TYPE_STANDARD;
    req.bmRequestType_bit.recipient = TUSB_REQ_RCPT_ENDPOINT;
    req.bRequest = TUSB_REQ_CLEAR_FEATURE;
    req.wValue = TUSB_REQ_FEATURE_EDPT_HALT;
    req.wIndex = ep;
    if (ep == EP_IN) {
        stalled_in = false;
    } else {
        stalled_out = false;
    }
    mscd_control_xfer_cb(0, CONTROL_STAGE_SETUP, &req);
}

// The class request a host sends for BOT reset recovery (BOT 3.1), followed
// by clearing both endpoint halts.
static void bot_reset(void) {
    tusb_control_request_t req;
    memset(&req, 0, sizeof(req));
    req.bmRequestType_bit.type = TUSB_REQ_TYPE_CLASS;
    req.bmRequestType_bit.recipient = TUSB_REQ_RCPT_INTERFACE;
    req.bRequest = MSC_REQ_RESET;
    req.wIndex = _mscd_itf.itf_num;
    CHECK(mscd_control_xfer_cb(0, CONTROL_STAGE_SETUP, &req));
    clear_stall(EP_IN);
    clear_stall(EP_OUT);
}

// Sends a CBW. The device then wants data, retries, or answers.
static void send_cbw(bool write, uint32_t lba, uint16_t blocks) {
    // The host read the previous failure's sense, which clears it.
    tud_msc_set_sense(0, 0, 0, 0);
    msc_cbw_t cbw;
    memset(&cbw, 0, sizeof(cbw));
    cbw.signature = MSC_CBW_SIGNATURE;
    cbw.tag = 0x1234;
    cbw.total_bytes = (uint32_t)blocks * BLOCK;
    cbw.dir = write ? 0 : TUSB_DIR_IN_MASK;
    cbw.cmd_len = 10;
    cbw.command[0] = write ? SCSI_CMD_WRITE_10 : SCSI_CMD_READ_10;
    cbw.command[2] = (uint8_t)(lba >> 24);
    cbw.command[3] = (uint8_t)(lba >> 16);
    cbw.command[4] = (uint8_t)(lba >> 8);
    cbw.command[5] = (uint8_t)lba;
    cbw.command[7] = (uint8_t)(blocks >> 8);
    cbw.command[8] = (uint8_t)blocks;
    memcpy(_mscd_epbuf.buf, &cbw, sizeof(cbw));
    _mscd_itf.csw.status = 0xff;
    mscd_xfer_cb(0, EP_OUT, XFER_RESULT_SUCCESS, sizeof(cbw));
}

// Runs the host side until the CSW arrives, delivering at most
// `retries` of the driver's own busy-retry events (-1: no limit). Returns
// the CSW status, or 0xff if the command did not finish.
static uint8_t run_host(int retries) {
    for (int guard = 0; guard < 1000; guard++) {
        if (event.pending) {
            if (retries == 0) {
                return 0xff;
            }
            if (retries > 0) {
                retries--;
            }
            drain_events(1);
        } else if (_mscd_itf.stage == MSC_STAGE_DATA && xfer_ep == EP_OUT) {
            memcpy(xfer_buf, data, xfer_len);
            mscd_xfer_cb(0, EP_OUT, XFER_RESULT_SUCCESS, xfer_len);
        } else if (_mscd_itf.stage == MSC_STAGE_DATA && xfer_ep == EP_IN) {
            mscd_xfer_cb(0, EP_IN, XFER_RESULT_SUCCESS, xfer_len);
        } else if (_mscd_itf.stage == MSC_STAGE_STATUS && stalled_in) {
            clear_stall(EP_IN);   // the driver now sends the CSW
        } else if (_mscd_itf.stage == MSC_STAGE_STATUS_SENT) {
            uint8_t status = _mscd_itf.csw.status;
            mscd_xfer_cb(0, EP_IN, XFER_RESULT_SUCCESS, sizeof(msc_csw_t));
            if (stalled_out) {
                clear_stall(EP_OUT);
            }
            return status;
        } else {
            return 0xff;
        }
    }
    return 0xff;
}

// One READ10 or WRITE10 of `blocks` blocks at `lba`. Returns the CSW status.
static uint8_t command(bool write, uint32_t lba, uint16_t blocks) {
    send_cbw(write, lba, blocks);
    return run_host(-1);
}

static void expect_sense(uint8_t key, uint8_t asc, uint8_t ascq, const char *what) {
    printf("   %s: sense %02x/%02x/%02x\n", what, _mscd_itf.sense_key, _mscd_itf.add_sense_code,
        _mscd_itf.add_sense_qualifier);
    CHECK_EQ(_mscd_itf.sense_key, key);
    CHECK_EQ(_mscd_itf.add_sense_code, asc);
    CHECK_EQ(_mscd_itf.add_sense_qualifier, ascq);
}

int main(void) {
    setvbuf(stdout, NULL, _IOLBF, 0);
    sim_reset();
    sim_bind_core(0);
    mscd_init();
    uint8_t desc[sizeof(tusb_desc_interface_t) + 2 * sizeof(tusb_desc_endpoint_t)];
    memset(desc, 0, sizeof(desc));
    tusb_desc_interface_t *itf = (tusb_desc_interface_t *)desc;
    itf->bLength = sizeof(tusb_desc_interface_t);
    itf->bDescriptorType = TUSB_DESC_INTERFACE;
    itf->bNumEndpoints = 2;
    itf->bInterfaceClass = TUSB_CLASS_MSC;
    itf->bInterfaceSubClass = MSC_SUBCLASS_SCSI;
    itf->bInterfaceProtocol = MSC_PROTOCOL_BOT;
    CHECK(mscd_open(0, itf, sizeof(desc)) == sizeof(desc));

    const uint32_t last = ZF_PUBLIC_BYTES / BLOCK - 1;
    for (uint32_t i = 0; i < BLOCK; i++) {
        data[i] = (uint8_t)(i * 13 + 7);
    }

    printf("-- WRITE10 and READ10 that pass\n");
    CHECK_EQ(command(true, last, 1), MSC_CSW_STATUS_PASSED);
    CHECK(memcmp(sim_flash + ZF_PUBLIC_OFFSET + last * BLOCK, data, BLOCK) == 0);
    CHECK_EQ(command(false, last, 1), MSC_CSW_STATUS_PASSED);
    CHECK(memcmp(in_data, data, BLOCK) == 0);

    printf("-- an access past the last block\n");
    CHECK_EQ(command(true, last + 1, 1), MSC_CSW_STATUS_FAILED);
    expect_sense(0x05, 0x21, 0x00, "WRITE10 past the end");
    CHECK_EQ(command(false, last + 1, 1), MSC_CSW_STATUS_FAILED);
    expect_sense(0x05, 0x21, 0x00, "READ10 past the end");

    printf("-- the service busy twice, then free\n");
    // Refuse the next two parks at once: the first call is refused before
    // its erase, the second after it; the third goes through.
    sim_cfg.refuse_every = 0;
    memset(&retry, 0, sizeof(retry));
    write_calls = 0;
    data[0] ^= 0xff;
    zf_stats_t before, after;
    zf_get_stats(&before);
    // Every park refused: the first two callbacks are busy, then the
    // service is free again.
    sim_cfg.refuse_every = 1;
    send_cbw(true, 40, 1);
    uint8_t st = run_host(1);                 // call 1 busy, call 2 busy
    CHECK_EQ(st, 0xff);
    CHECK(event.pending);
    sim_cfg.refuse_every = 0;
    st = run_host(-1);                         // call 3 written
    zf_get_stats(&after);
    CHECK_EQ(st, MSC_CSW_STATUS_PASSED);
    CHECK_EQ(write_calls, 3);
    CHECK_EQ(after.erased_sectors - before.erased_sectors, 1);
    CHECK(memcmp(sim_flash + ZF_PUBLIC_OFFSET + 40 * BLOCK, data, BLOCK) == 0);
    printf("   3 callbacks through the driver's busy retry, 1 erase, CSW passed\n");

    printf("-- the service busy for good\n");
    memset(&retry, 0, sizeof(retry));
    write_calls = 0;
    zf_get_stats(&before);
    sim_cfg.refuse_every = 1;
    CHECK_EQ(command(true, 41, 1), MSC_CSW_STATUS_FAILED);
    sim_cfg.refuse_every = 0;
    zf_get_stats(&after);
    CHECK_EQ(write_calls, ZF_MSC_BUSY_RETRIES);
    CHECK(after.erased_sectors - before.erased_sectors <= ZF_MSC_BUSY_RETRIES);
    CHECK_EQ(retry.gave_up, 1);
    expect_sense(0x03, 0x0c, 0x00, "WRITE10 that stays busy");
    printf("   %u callbacks, %u erases, then failed\n", write_calls, after.erased_sectors - before.erased_sectors);

    printf("-- the next command after a failure starts afresh\n");
    CHECK_EQ(command(true, 41, 1), MSC_CSW_STATUS_PASSED);
    CHECK_EQ(_mscd_itf.sense_key, 0);

    // A host that gives up on a busy WRITE10 resets the device and sends the
    // same command again. The new command gets the whole budget, not what
    // the abandoned one left.
    const char *resets[] = { "BOT reset", "bus reset" };
    for (int k = 0; k < 2; k++) {
        printf("-- a %s during a busy WRITE10, then the same WRITE10\n", resets[k]);
        memset(&retry, 0, sizeof(retry));
        new_commands = 0;
        write_calls = 0;
        sim_cfg.refuse_every = 1;
        send_cbw(true, 42, 1);
        st = run_host(4);                      // 5 busy callbacks, no answer yet
        CHECK_EQ(st, 0xff);
        CHECK_EQ(write_calls, 5);
        // The reset aborts the transfer: the driver's queued busy retry is
        // never delivered.
        event.pending = false;
        if (k == 0) {
            bot_reset();
        } else {
            mscd_reset(0);
            CHECK(mscd_open(0, itf, sizeof(desc)) == sizeof(desc));
        }
        CHECK_EQ(_mscd_itf.stage, MSC_STAGE_CMD);
        write_calls = 0;
        zf_get_stats(&before);
        CHECK_EQ(command(true, 42, 1), MSC_CSW_STATUS_FAILED);
        zf_get_stats(&after);
        sim_cfg.refuse_every = 0;
        printf("   new command: %u callbacks before it failed (budget %u), %u erases, command-scope calls %u\n",
            write_calls, ZF_MSC_BUSY_RETRIES, after.erased_sectors - before.erased_sectors, new_commands);
        CHECK_EQ(write_calls, ZF_MSC_BUSY_RETRIES);
        CHECK(after.erased_sectors - before.erased_sectors <= ZF_MSC_BUSY_RETRIES);
        expect_sense(0x03, 0x0c, 0x00, "the same WRITE10, still busy");
        // And with the service free the same command passes.
        CHECK_EQ(command(true, 42, 1), MSC_CSW_STATUS_PASSED);
        CHECK(memcmp(sim_flash + ZF_PUBLIC_OFFSET + 42 * BLOCK, data, BLOCK) == 0);
    }

    printf("%d checks, %d failed\n", checks, failures);
    if (failures) {
        return 1;
    }
    printf("host_msc: ok\n");
    return 0;
}
